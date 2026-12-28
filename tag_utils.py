import os
import re
import threading
from concurrent.futures import ThreadPoolExecutor
from mimetypes import guess_type
from typing import Callable, Dict, Iterable, List, Mapping, NamedTuple, Optional, Sequence, Tuple

from mutagen.id3 import (
    APIC, Frames, ID3, ID3NoHeaderError, TALB, TCON, TDRC, TIT2, TPE1, TRCK,
    TextFrame, UrlFrame,
)
from mutagen.id3._tags import ID3Header


FRAME_MAP = {
    "title": ("TIT2", TIT2),
    "artist": ("TPE1", TPE1),
    "album": ("TALB", TALB),
    "year": ("TDRC", TDRC),
    "track": ("TRCK", TRCK),
    "genre": ("TCON", TCON),
}

Stamp = Tuple[int, int]
ProgressFn = Callable[[int, int], None]

WRITTEN = "written"
UNCHANGED = "unchanged"

_PATH_LOCKS = tuple(threading.Lock() for _ in range(64))
_FRAME_ID_RE = re.compile(rb"[A-Z][A-Z0-9]{3}")
_YEAR_RE = re.compile(r"[0-9]{4}")
_DATE_RE = re.compile(r"[0-9]{4}(-[0-9]{2}){0,2}")
_UTF16_BOMS = (b"\xff\xfe", b"\xfe\xff")
_FIELD_BY_FRAME = {
    **{frame_id.encode("ascii"): field for field, (frame_id, _) in FRAME_MAP.items()},
    b"TYER": "year",
}
_KNOWN_FRAMES = frozenset(name.encode("ascii") for name in Frames)
# The fast reader looks at a file in blocks of this size and seeks over the rest.
_READ_BLOCK = 4096
# Frames the fast reader may seek over without parsing them. Whatever is inside, they
# cannot change the text fields or make mutagen reject the tag. Others can: a broken
# RVA2 aborts the whole read, CHAP/CTOC hold nested frames, TDAT/TIME change the year.
_SKIPPABLE_FRAMES = frozenset(
    name.encode("ascii") for name, frame_cls in Frames.items()
    if (issubclass(frame_cls, (TextFrame, UrlFrame)) and name not in ("TDAT", "TIME"))
    or name in ("APIC", "GEOB", "IPLS", "MCDI", "PCNT", "POPM", "PRIV", "SYLT", "TIPL",
                "TMCL", "UFID", "USLT", "WXXX")
)

# Thai Unicode block: U+0E00–U+0E7F
_THAI_RE = re.compile(r"[\u0e00-\u0e7f]")


class MP3TreeEntry(NamedTuple):
    kind: str
    path: str
    relative_path: str
    parent_relative: str
    name: str
    depth: int


class CoverArt(NamedTuple):
    mime: str
    data: bytes
    description: str = "Cover"
    picture_type: int = 3


class TagRead(NamedTuple):
    tags: Dict[str, str]
    normalized: bool
    stamp: Optional[Stamp]


class BulkResult(NamedTuple):
    written: List[str]
    unchanged: List[str]
    errors: List[Tuple[str, str]]
    skipped: List[str]


def _path_lock(path: str):
    return _PATH_LOCKS[hash(os.path.normcase(path)) % 64]


def _stamp(stat_result: os.stat_result) -> Stamp:
    return stat_result.st_mtime_ns, stat_result.st_size


def _try_fix_thai_encoding(text: str) -> str:
    """Fix cp874/TIS-620 text incorrectly stored as Latin-1 in old ID3 tags.

    Some Thai software (e.g. old WinAMP players) writes tags with encoding=0
    (Latin-1) but stores cp874 bytes. Mutagen returns garbled Latin-1 strings.
    We detect this and re-decode from cp874.
    """
    if text.isascii() or _THAI_RE.search(text):
        return text  # plain ASCII or already correct Unicode Thai, nothing to do
    try:
        raw = text.encode("latin-1")
        fixed = raw.decode("cp874")
        if _THAI_RE.search(fixed):
            return fixed
    except (UnicodeEncodeError, UnicodeDecodeError):
        pass
    return text


def list_mp3_tree(folder: str, *, cancel: Optional[threading.Event] = None,
                  progress: Optional[Callable[[int], None]] = None) -> List[MP3TreeEntry]:
    if not os.path.isdir(folder):
        return []

    files_found = 0

    def report(count: int) -> None:
        nonlocal files_found
        files_found += count
        if progress is not None:
            progress(files_found)

    entries = _walk_mp3_tree(folder, "", 0, cancel, report)
    if entries is None or (cancel is not None and cancel.is_set()):
        return []
    return entries


def _walk_mp3_tree(
    current_dir: str,
    relative_dir: str,
    depth: int,
    cancel: Optional[threading.Event],
    report: Callable[[int], None],
) -> Optional[List[MP3TreeEntry]]:
    if cancel is not None and cancel.is_set():
        return None

    entries: List[MP3TreeEntry] = []

    try:
        with os.scandir(current_dir) as scan:
            children = sorted(
                list(scan),
                key=lambda entry: (
                    not entry.is_dir(follow_symlinks=False),
                    entry.name.lower(),
                ),
            )
    except OSError:
        return entries

    directories = []
    mp3_files = []

    for child in children:
        try:
            if child.is_dir(follow_symlinks=False):
                directories.append(child)
            elif child.is_file(follow_symlinks=False) and child.name.lower().endswith(".mp3"):
                mp3_files.append(child)
        except OSError:
            continue

    report(len(mp3_files))
    for directory in directories:
        child_relative = os.path.join(relative_dir, directory.name) if relative_dir else directory.name
        descendant_entries = _walk_mp3_tree(directory.path, child_relative, depth + 1, cancel, report)
        if descendant_entries is None:
            return None
        if not descendant_entries:
            continue

        entries.append(
            MP3TreeEntry(
                kind="folder",
                path=directory.path,
                relative_path=child_relative,
                parent_relative=relative_dir,
                name=directory.name,
                depth=depth,
            )
        )
        entries.extend(descendant_entries)

    for mp3_file in mp3_files:
        file_relative = os.path.join(relative_dir, mp3_file.name) if relative_dir else mp3_file.name
        entries.append(
            MP3TreeEntry(
                kind="file",
                path=mp3_file.path,
                relative_path=file_relative,
                parent_relative=relative_dir,
                name=mp3_file.name,
                depth=depth,
            )
        )

    return entries


def file_stamp(path: str) -> Optional[Stamp]:
    try:
        return _stamp(os.stat(path))
    except OSError:
        return None


def _read_id3(path: str) -> Tuple[Optional[ID3], Optional[Stamp]]:
    stamp = None
    try:
        with open(path, "rb") as handle:
            stamp = _stamp(os.fstat(handle.fileno()))
            return ID3(fileobj=handle), stamp
    except Exception:
        return None, stamp


def _cover_art(tags: Optional[ID3]) -> Optional[CoverArt]:
    if tags is None:
        return None

    pictures = tags.getall("APIC")
    if not pictures:
        return None

    picture = next((frame for frame in pictures if frame.type == 3), pictures[0])
    return CoverArt(
        mime=picture.mime or "image/jpeg",
        data=bytes(picture.data),
        description=picture.desc or "Cover",
        picture_type=int(picture.type),
    )


def get_cover_art(file_path: str) -> Optional[CoverArt]:
    with _path_lock(file_path):
        tags, _ = _read_id3(file_path)
    return _cover_art(tags)


def _frame_text(tags: ID3, frame_id: str) -> str:
    frame = tags.get(frame_id)
    if frame is None:
        return ""
    try:
        if hasattr(frame, "text") and frame.text:
            return _try_fix_thai_encoding(str(frame.text[0]).strip())
    except Exception:
        pass
    return ""


def _tag_values(tags: Optional[ID3]) -> Dict[str, str]:
    return {
        field: _frame_text(tags, frame_id) if tags is not None else ""
        for field, (frame_id, _) in FRAME_MAP.items()
    }


def load_mp3_tags(file_path: str) -> Dict[str, str]:
    """Read ID3 tags without writing to disk. Returns empty strings if no tags."""
    return read_tags(file_path, fast=False).tags


def load_tags_and_cover(path: str) -> Tuple[Dict[str, str], Optional[CoverArt], Optional[Stamp]]:
    with _path_lock(path):
        tags, stamp = _read_id3(path)
    return _tag_values(tags), _cover_art(tags), stamp


def _syncsafe_size(data: bytes) -> int:
    return (data[0] << 21) | (data[1] << 14) | (data[2] << 7) | data[3]


def _validate_text(encoding: int, data: bytes) -> None:
    # A UTF-16 value with encoding 1 carries its own byte-order mark.
    # Encoding 2 specifies big-endian byte order in the encoding byte.
    if encoding in (1, 2) and len(data) % 2:
        raise ValueError("Odd-length UTF-16 frame")
    if encoding == 1:
        start = 0
        for offset in range(0, len(data) + 1, 2):
            if offset == len(data) or data[offset:offset + 2] == b"\x00\x00":
                if offset == start == len(data) and start:
                    break
                value = data[start:offset]
                if not value.startswith(_UTF16_BOMS):
                    raise ValueError("Missing UTF-16 byte-order mark")
                value.decode("utf-16")
                start = offset + 2
    else:
        data.decode(("latin-1", "utf-16", "utf-16-be", "utf-8")[encoding])


def _syncsafe_layout_is_certain(headers, end: int, known_count: int) -> bool:
    # Mutagen also tries ordinary integers for v2.4 sizes. A valid syncsafe
    # layout wins ties. Follow the other layout using only headers already
    # read, and bound its possible score if it enters an unread payload.
    position = 10
    integer_count = 0
    while position < end - 10:
        header = headers.get(position)
        if header is None:
            remaining_headers = (end - position - 1) // 10
            return integer_count + remaining_headers <= known_count
        if header == b"\x00" * 10:
            break
        integer_count += header[:4].decode("ascii") in Frames
        if integer_count > known_count:
            return False
        position += 10 + int.from_bytes(header[4:8], "big")
    return True


def _plain_value(name: bytes, body: bytes) -> Optional[Tuple[str, bool]]:
    """Decode a text frame that holds one ordinary value.

    Returns (value, stored exactly like that in UTF-8), or None when Mutagen would do
    more than decode the text: several values, "(17)" genres, dates with a time.
    """
    encoding = body[0]
    if encoding == 3 or encoding == 0:
        raw = body[1:-1] if body[-1] == 0 else body[1:]
        text = raw.decode("utf-8" if encoding else "latin-1")
    elif encoding == 1 and body[1:3] in _UTF16_BOMS:
        text = body[1:].decode("utf-16").removesuffix("\x00")
    else:
        return None
    if "\x00" in text or len(body) == 1:
        return None

    if name == b"TDRC" or name == b"TYER":
        if not (_DATE_RE if name == b"TDRC" else _YEAR_RE).fullmatch(text):
            return None
    elif name == b"TCON" and (
        not text or text[0] == "(" or "\n" in text or text.isdecimal() or text in ("CR", "RX")
    ):
        return None
    value = _try_fix_thai_encoding(text.strip())
    return value, encoding == 3 and value == text


def _unusual_values(frame_context: ID3Header, bodies: Mapping[bytes, bytes]) -> Dict[str, str]:
    """Let Mutagen convert the frames `_plain_value` declined; ValueError if it is unsure."""
    tags = ID3()
    for name, body in bodies.items():
        if body[0] > 3:
            raise ValueError("Unknown text encoding")
        _validate_text(body[0], body[1:])
        frame = Frames[name.decode("ascii")]._fromData(frame_context, 0, body)
        if name == b"TYER" and not all(_YEAR_RE.fullmatch(text) for text in frame.text):
            raise ValueError("Unusual year")
        tags.add(frame)
    tags.update_to_v24()
    return {field: value for field, value in _tag_values(tags).items() if value}


def _fast_read_tags(path: str) -> Optional[TagRead]:
    # Plain descriptors: opening is most of the cost, and open() does more of it.
    fd = os.open(path, os.O_RDONLY | getattr(os, "O_BINARY", 0))
    try:
        return _parse_tags(fd)
    finally:
        os.close(fd)


def _parse_tags(fd: int) -> Optional[TagRead]:
    stat_result = os.fstat(fd)
    block = os.read(fd, _READ_BLOCK)
    block_start = 0
    if len(block) < 10 or block[:3] != b"ID3":
        return None
    major, revision, flags = block[3:6]
    if major not in (3, 4) or flags or any(byte & 0x80 for byte in block[6:10]):
        return None
    end = 10 + _syncsafe_size(block[6:10])
    if end > stat_result.st_size:
        return None

    def read_at(position: int, size: int) -> bytes:
        nonlocal block, block_start
        offset = position - block_start
        if offset + size > len(block):
            os.lseek(fd, position, os.SEEK_SET)
            block = os.read(fd, max(size, _READ_BLOCK))
            block_start, offset = position, 0
            if len(block) < size:
                raise EOFError("file ends inside the tag")
        return block[offset:offset + size]

    values = dict.fromkeys(FRAME_MAP, "")
    normalized = True
    seen = set()
    unusual = {}
    check_id3v1 = False
    headers = {}
    known_count = 0
    ambiguous_sizes = False
    position = 10
    while position + 10 <= end:
        header = read_at(position, 10)
        name = header[:4]
        if major == 4:
            headers[position] = header
        if name == b"\x00" * 4:
            if major == 4 and header != b"\x00" * 10:
                return None
            break
        known = name in _KNOWN_FRAMES
        if not known and not _FRAME_ID_RE.fullmatch(name):
            return None

        frame_size = integer_size = int.from_bytes(header[4:8], "big")
        if major == 4:
            if integer_size & 0x80808080:
                return None
            frame_size = _syncsafe_size(header[4:8])
            ambiguous_sizes |= integer_size != frame_size
            known_count += known and position < end - 10

        body_start = position + 10
        position = body_start + frame_size
        if position > end:
            return None
        if frame_size == 0 or not known:
            continue
        if header[9]:  # compressed, encrypted or unsynchronised frame
            return None

        field = _FIELD_BY_FRAME.get(name)
        if field is None:
            if name not in _SKIPPABLE_FRAMES:
                return None
            continue
        if field in seen:
            return None
        seen.add(field)
        body = read_at(body_start, frame_size)
        plain = _plain_value(name, body)
        if plain is None:
            unusual[name] = body
            normalized = False
        else:
            values[field], stored_as_is = plain
            normalized &= stored_as_is or not plain[0]
        if name == b"TYER":
            normalized = False
            # In a v2.4 tag an ID3v1 year is merged before TYER becomes TDRC, and wins.
            check_id3v1 = major == 4

    if ambiguous_sizes and not _syncsafe_layout_is_certain(headers, end, known_count):
        return None
    if unusual:
        frame_context = ID3Header()
        frame_context.version = (2, major, revision)
        values.update(_unusual_values(frame_context, unusual))

    if check_id3v1 or not all(values.values()):
        # Mutagen fills missing fields from an ID3v1 tag at the end of the file.
        tail_size = min(131, stat_result.st_size)
        os.lseek(fd, stat_result.st_size - tail_size, os.SEEK_SET)
        tail = os.read(fd, tail_size)
        if len(tail) != tail_size or b"TAG" in tail:
            return None
    return TagRead(values, normalized, _stamp(stat_result))


def _try_fast_read(path: str) -> Optional[TagRead]:
    try:
        return _fast_read_tags(path)
    except Exception:
        return None


def fast_read_tags(path: str) -> Optional[TagRead]:
    with _path_lock(path):
        return _try_fast_read(path)


def read_tags(path: str, *, fast: bool = True) -> TagRead:
    with _path_lock(path):
        if fast:
            result = _try_fast_read(path)
            if result is not None:
                return result
        tags, stamp = _read_id3(path)
    return TagRead(_tag_values(tags), False, stamp)


class _UntranslatedID3(ID3):
    """Count parsed frames before Mutagen merges frames with the same key."""

    def __init__(self, file_path):
        self.frame_counts = {}
        super().__init__(file_path, translate=False)

    def _add(self, frame, strict):
        frame_id = frame.FrameID
        self.frame_counts[frame_id] = self.frame_counts.get(frame_id, 0) + 1
        return super()._add(frame, strict)


def _matches_text_frame(tags: _UntranslatedID3, frame_id: str, values: List[str]) -> bool:
    frame = tags.get(frame_id)
    return (
        tags.frame_counts.get(frame_id) == 1
        and frame is not None
        and frame.encoding == 3
        and [str(text) for text in frame.text] == values
    )


def _save_tags(file_path: str, form_data: Mapping[str, str]) -> str:
    replacements = {}
    for key, value in form_data.items():
        if not value:
            continue
        frame_id, frame_cls = FRAME_MAP[key]
        replacements[frame_id] = frame_cls(encoding=3, text=[value])

    try:
        tags = _UntranslatedID3(file_path)
    except ID3NoHeaderError:
        if not replacements:
            return UNCHANGED
        tags = ID3()
    else:
        if all(
            _matches_text_frame(tags, frame_id, [str(text) for text in frame.text])
            for frame_id, frame in replacements.items()
        ):
            return UNCHANGED
        tags.update_to_v24()

    for frame_id, frame in replacements.items():
        tags.setall(frame_id, [frame])
    tags.save(file_path)
    return WRITTEN


def save_tags(file_path: str, form_data: Mapping[str, str]) -> str:
    """Write non-empty fields to the file's ID3 tags using UTF-8 encoding."""
    with _path_lock(file_path):
        return _save_tags(file_path, form_data)


def _read_cover_image(image_path: str) -> Tuple[bytes, str]:
    mime, _ = guess_type(image_path)
    if mime not in {"image/jpeg", "image/png"}:
        raise ValueError("Only JPG and PNG cover images are supported")

    with open(image_path, "rb") as image_file:
        return image_file.read(), mime


def set_cover_art(file_path: str, image_data: bytes, mime: str) -> str:
    with _path_lock(file_path):
        try:
            tags = _UntranslatedID3(file_path)
        except ID3NoHeaderError:
            tags = ID3()
        else:
            pictures = tags.getall("APIC")
            if tags.frame_counts.get("APIC") == 1 and len(pictures) == 1:
                picture = pictures[0]
                if (picture.data, picture.mime, picture.type, picture.desc) == (
                    image_data, mime, 3, "Cover",
                ):
                    return UNCHANGED
            tags.update_to_v24()

        tags.delall("APIC")
        tags.add(
            APIC(
                encoding=3,
                mime=mime,
                type=3,
                desc="Cover",
                data=image_data,
            )
        )
        tags.save(file_path)
        return WRITTEN


def remove_cover_art(file_path: str) -> str:
    with _path_lock(file_path):
        try:
            tags = ID3(file_path)
        except ID3NoHeaderError:
            return UNCHANGED

        if not tags.getall("APIC"):
            return UNCHANGED

        tags.delall("APIC")
        tags.save(file_path)
        return WRITTEN


def _run_bulk(paths, operation, *, progress, cancel):
    unique = {}
    for path in paths:
        unique.setdefault(os.path.normcase(path), path)
    ordered_paths = list(unique.values())
    total = len(ordered_paths)
    if not total:
        return []

    done = 0
    progress_lock = threading.Lock()

    def worker(path):
        nonlocal done
        if cancel is not None and cancel.is_set():
            return path, None, None

        try:
            value, error = operation(path), None
        except Exception as exc:
            value, error = None, str(exc)

        if progress is not None:
            with progress_lock:
                done += 1
                try:
                    progress(done, total)
                except Exception:
                    pass
        return path, value, error

    with ThreadPoolExecutor(max_workers=4) as pool:
        return list(pool.map(worker, ordered_paths))


def read_tags_bulk(paths, *, fast: bool = True, progress=None, cancel=None) -> Dict[str, TagRead]:
    return {
        path: value
        for path, value, _ in _run_bulk(
            paths, lambda path: read_tags(path, fast=fast), progress=progress, cancel=cancel,
        )
        if value is not None
    }


def _write_bulk(paths, operation, *, progress, cancel) -> BulkResult:
    result = BulkResult([], [], [], [])
    for path, status, error in _run_bulk(paths, operation, progress=progress, cancel=cancel):
        if error is not None:
            result.errors.append((path, error))
        elif status == WRITTEN:
            result.written.append(path)
        elif status == UNCHANGED:
            result.unchanged.append(path)
        else:
            result.skipped.append(path)
    return result


def save_drafts_bulk(drafts: Mapping[str, Mapping[str, str]], *, fast: bool = False,
                     progress=None, cancel=None) -> BulkResult:
    def save_draft(path):
        draft = drafts[path]
        if not fast:
            return save_tags(path, draft)

        with _path_lock(path):
            result = _try_fast_read(path)
            if result is not None and result.normalized and all(
                not value or result.tags.get(field) == value for field, value in draft.items()
            ):
                return UNCHANGED
            return _save_tags(path, draft)

    return _write_bulk(drafts, save_draft, progress=progress, cancel=cancel)


def fill_titles_bulk(paths, *, progress=None, cancel=None) -> BulkResult:
    def fill_title(path):
        title = build_title_from_filename(os.path.basename(path))
        return save_tags(path, {"title": title})

    return _write_bulk(paths, fill_title, progress=progress, cancel=cancel)


def apply_cover_bulk(paths, image_path: str, *, progress=None, cancel=None) -> BulkResult:
    image_data, mime = _read_cover_image(image_path)
    return _write_bulk(
        paths, lambda path: set_cover_art(path, image_data, mime),
        progress=progress, cancel=cancel,
    )


def remove_cover_bulk(paths, *, progress=None, cancel=None) -> BulkResult:
    return _write_bulk(paths, remove_cover_art, progress=progress, cancel=cancel)


def build_title_from_filename(filename: str) -> str:
    stem, _ = os.path.splitext(filename)
    cleaned = re.sub(r"^\d+[\s\.\-_]+", "", stem).strip()
    return cleaned or stem.strip()


def rename_mp3_file(file_path: str, new_name: str) -> str:
    clean_name = new_name.strip()
    if not clean_name:
        raise ValueError("Rename value cannot be empty")

    invalid_chars = set('<>:"/\\|?*')
    if any(char in invalid_chars for char in clean_name):
        raise ValueError('Filename contains invalid characters: <>:"/\\|?*')

    folder = os.path.dirname(file_path)
    _, extension = os.path.splitext(file_path)
    extension = extension or ".mp3"
    new_path = os.path.join(folder, clean_name + extension)

    with _path_lock(file_path):
        if os.path.normcase(new_path) == os.path.normcase(file_path):
            return file_path
        if os.path.exists(new_path):
            raise FileExistsError("A file with this name already exists")

        os.rename(file_path, new_path)
    return new_path
