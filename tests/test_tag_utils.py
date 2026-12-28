import os
import random
import tempfile
import threading
import unittest
import zlib
from pathlib import Path
from unittest.mock import patch

from mutagen.id3 import APIC, ID3, ID3NoHeaderError, TALB, TCON, TDRC, TIT2, TPE1, TRCK

import tag_utils as tu


_AUDIO = b"\xff\xfb\x90\x00" + b"\x55" * 252
_VALUES = {"title": "Song", "artist": "Artist", "album": "Album", "year": "2020",
           "track": "1", "genre": "Rock"}


def _syncsafe(number):
    return bytes((number >> shift) & 0x7f for shift in (21, 14, 7, 0))


def _frame(name, body, version=4, flags=b"\x00\x00", integer_size=False):
    size = (len(body).to_bytes(4, "big")
            if version == 3 or integer_size else _syncsafe(len(body)))
    return name + size + flags + body


def _text(name, value, version=4, encoding=3):
    codec = ("latin-1", "utf-16", "utf-16-be", "utf-8")[encoding]
    terminator = b"\x00\x00" if encoding in (1, 2) else b"\x00"
    return _frame(name, bytes([encoding]) + value.encode(codec) + terminator, version)


def _tag(frames, version=4, flags=0):
    body = b"".join(frames)
    return b"ID3" + bytes([version, 0, flags]) + _syncsafe(len(body)) + body


def _v1():
    return (b"TAG" + b"V1 title".ljust(30, b"\x00") + b"V1 artist".ljust(30, b"\x00")
            + b"V1 album".ljust(30, b"\x00") + b"1999" + b"\x00" * 28 + b"\x00\x07\x11")


def _full_frames(version=4):
    return [
        _text(frame_id.encode("ascii"), _VALUES[field], version)
        for field, (frame_id, _) in tu.FRAME_MAP.items()
    ]


def _write_as_before(path, form):
    try:
        tags = ID3(path)
    except ID3NoHeaderError:
        tags = ID3()
    for key, value in form.items():
        if not value:
            continue
        frame_id, frame_cls = tu.FRAME_MAP[key]
        tags.setall(frame_id, [frame_cls(encoding=3, text=[value])])
    tags.save(path)


class TagUtilsTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)

    def make_file(self, name, data=_AUDIO):
        path = self.root / name
        path.write_bytes(data)
        return str(path)

    def assert_reader_agrees(self, path, expect_fast=None):
        result = tu.fast_read_tags(path)
        expected = tu.load_mp3_tags(path)
        if expect_fast is True:
            self.assertIsNotNone(result)
        elif expect_fast is False:
            self.assertIsNone(result)
        if result is not None:
            self.assertEqual(result.tags, expected)
            self.assertEqual(result.stamp, tu.file_stamp(path))
            if result.normalized and any(result.tags.values()):
                tags = tu._UntranslatedID3(path)
                for field, value in result.tags.items():
                    if value:
                        frame_id, frame_cls = tu.FRAME_MAP[field]
                        wanted = frame_cls(encoding=3, text=[value])
                        self.assertTrue(tu._matches_text_frame(
                            tags, frame_id, [str(text) for text in wanted.text],
                        ))
        self.assertEqual(tu.read_tags(path).tags, expected)
        self.assertFalse(tu.read_tags(path, fast=False).normalized)
        return result

    def test_mutagen_versions_and_encodings(self):
        for version in (3, 4):
            for encoding in range(4):
                with self.subTest(version=version, encoding=encoding):
                    path = self.make_file("normal.mp3")
                    tags = ID3()
                    tags.add(TIT2(encoding=encoding, text=["Song"]))
                    tags.add(TPE1(encoding=encoding, text=["Artist"]))
                    tags.add(TALB(encoding=encoding, text=["Album"]))
                    tags.add(TDRC(encoding=encoding, text=["2020"]))
                    tags.add(TRCK(encoding=encoding, text=["1"]))
                    tags.add(TCON(encoding=encoding, text=["Rock"]))
                    tags.save(path, v2_version=version)
                    self.assert_reader_agrees(path, True)

        for encoding in range(4):
            with self.subTest(raw_encoding=encoding):
                title = "เพลง" if encoding else "Song"
                path = self.make_file("encoding.mp3", _tag([
                    _text(b"TIT2", title, encoding=encoding),
                ]) + _AUDIO)
                result = self.assert_reader_agrees(path, True)
                self.assertEqual(result.tags["title"], title)
                self.assertEqual(result.normalized, encoding == 3)

    def test_fast_text_conversions(self):
        thai = "เพลง"
        cases = [
            (_frame(b"TIT2", b"\x00" + thai.encode("cp874") + b"\x00"), "title", thai, False),
            (_text(b"TIT2", " Song "), "title", "Song", False),
            (_text(b"TIT2", "Song\x00Second"), "title", "Song", False),
            (_text(b"TIT2", ""), "title", "", True),
            (_text(b"TCON", "(17)"), "genre", "Rock", False),
            (_text(b"TCON", "17"), "genre", "Rock", False),
            (_text(b"TCON", "(4)Eurodisco"), "genre", "Disco", False),
            (_text(b"TCON", "\x00Rock\x00Jazz"), "genre", "Rock", False),
            (_text(b"TDRC", "2020"), "year", "2020", True),
            (_text(b"TDRC", "2020-05-01"), "year", "2020-05-01", True),
            (_text(b"TDRC", "20"), "year", None, None),
            (_text(b"TYER", "2020"), "year", "2020", False),
        ]
        for frame, field, value, normalized in cases:
            with self.subTest(frame=frame):
                path = self.make_file("text.mp3", _tag([frame]) + _AUDIO)
                result = self.assert_reader_agrees(path, True)
                if value is not None:
                    self.assertEqual(result.tags[field], value)
                    self.assertEqual(result.normalized, normalized)
        path = self.make_file("year-v23.mp3", _tag([
            _text(b"TYER", "2020", 3, encoding=0),
        ], 3) + _AUDIO)
        self.assertEqual(self.assert_reader_agrees(path, True).tags["year"], "2020")

    def test_a_genre_of_non_decimal_digits_reads_the_same_as_mutagen(self):
        path = self.make_file("superscript.mp3", _tag([_text(b"TIT2", "Song"), _text(b"TCON", "\u00b2")]))
        self.assertEqual(tu.fast_read_tags(path).tags, tu.load_mp3_tags(path))

    def test_cover_order_and_combined_read(self):
        image = b"\x99" * (512 * 1024)
        picture = _frame(b"APIC", b"\x03image/jpeg\x00\x03Cover\x00" + image)
        for frames in ([picture] + _full_frames(), _full_frames() + [picture]):
            with self.subTest(cover_first=frames[0] == picture):
                path = self.make_file("cover.mp3", _tag(frames) + _AUDIO)
                original = Path(path).read_bytes(), tu.file_stamp(path)
                result = self.assert_reader_agrees(path, True)
                self.assertTrue(result.normalized)
                with patch.object(tu, "ID3", wraps=ID3) as id3:
                    tags, cover, stamp = tu.load_tags_and_cover(path)
                    id3.assert_called_once()
                self.assertEqual(tags, result.tags)
                self.assertEqual(cover, tu.CoverArt("image/jpeg", image))
                self.assertEqual(cover, tu.get_cover_art(path))
                self.assertEqual(stamp, original[1])
                self.assertEqual((Path(path).read_bytes(), tu.file_stamp(path)), original)

    def test_hostile_tags_and_fallback(self):
        v23_year_and_date = [
            _text(frame_id.encode("ascii"), _VALUES[field], 3, encoding=0)
            for field, (frame_id, _) in tu.FRAME_MAP.items()
            if field != "year"
        ] + [_text(b"TYER", "2020", 3, encoding=0), _text(b"TDAT", "0105", 3, encoding=0)]
        compressed = zlib.compress(b"\x03Compressed\x00")
        valid = _tag(_full_frames())
        cases = {
            "date-last": _tag(v23_year_and_date, 3),
            "time-last": _tag(_full_frames(3) + [_text(b"TIME", "1030", 3)], 3),
            "duplicate-last": _tag(_full_frames() + [_text(b"TIT2", "Duplicate")]),
            "year-alias-duplicate": _tag(_full_frames() + [_text(b"TYER", "2020")]),
            "invalid-tyer": _tag([_text(b"TYER", "20")]),
            "v1-only": _AUDIO + _v1(),
            "partial-v2-and-v1": _tag([_text(b"TIT2", "V2 title")]) + _AUDIO + _v1(),
            "no-tag": _AUDIO,
            "empty": b"",
            "truncated": valid[:-1],
            "unsync": _tag(_full_frames(), flags=0x80),
            "extended": _tag([_syncsafe(6), b"\x01\x00", *_full_frames()], flags=0x40),
            "footer-flag": _tag(_full_frames(), flags=0x10),
            "v22": _tag([b"TT2\x00\x00\x05\x00Song"], 2),
            "integer-size": _tag([_frame(b"TIT2", b"\x03" + b"x" * 129, integer_size=True)]),
            "compressed": _tag([_frame(
                b"TIT2", _syncsafe(12) + compressed, flags=b"\x00\x09",
            )]),
            "invalid-id": _tag([_frame(b"tIT2", b"\x03Song")]),
            "bad-encoding": _tag([_frame(b"TIT2", b"\x04Song")]),
            "bad-utf8": _tag([_frame(b"TIT2", b"\x03\xff")]),
            "odd-utf16": _tag([_frame(b"TIT2", b"\x01\xff\xfeS")]),
            "missing-bom": _tag([_frame(b"TIT2", b"\x01S\x00")]),
            "frame-overrun": _tag([b"TIT2" + _syncsafe(500) + b"\x00\x00\x03"]),
            "bad-header-size": valid[:6] + bytes([valid[6] | 0x80]) + valid[7:],
        }
        for name, data in cases.items():
            with self.subTest(name=name):
                path = self.make_file("hostile.mp3", data)
                self.assert_reader_agrees(path, False)

        path = self.make_file("padded.mp3", _tag([
            _frame(b"TIT2", b""), *_full_frames(), b"\x00" * 131,
        ]) + _AUDIO)
        self.assertTrue(self.assert_reader_agrees(path, True).normalized)

    def test_v24_size_heuristic_can_prefer_integers(self):
        # 00 00 01 00 means 128 syncsafe and 256 as an ordinary integer.
        # The integer boundary exposes more known frames. No alternative
        # boundary may be read from inside a skipped frame.
        initial = b"APIC\x00\x00\x01\x00\x00\x00"
        fake_body = b"\x03image/png\x00\x03\x00"
        fake_body = fake_body.ljust(128, b"\x55")
        integer_tail = _text(b"TIT2", "Integer") + _text(b"TPE1", "Artist")
        path = self.make_file("ambiguous.mp3", _tag([
            initial, fake_body, b"\x00" * 128, integer_tail, b"\x00" * 30,
        ]) + _AUDIO)
        self.assertEqual(tu.load_mp3_tags(path)["title"], "Integer")
        self.assert_reader_agrees(path, False)

    def test_seeded_fuzz(self):
        rng = random.Random(0x1D3)
        seeds = [
            _tag(_full_frames(version) + [b"\x00" * 40], version) + _AUDIO
            for version in (3, 4)
        ]
        seeds.extend([
            _tag([_text(b"TCON", "17\x00(4)Eurodisco"), _text(b"TIT2", "เพลง", encoding=1),
                  _text(b"TDRC", "2020-05-01")]) + _AUDIO + _v1(),
            _tag([_frame(b"APIC", b"\x03image/png\x00\x03Cover\x00" + b"\xaa" * 400),
                  *_full_frames()]) + _AUDIO,
            _tag([_text(b"TYER", "2020", 3, encoding=0), _text(b"TDAT", "0105", 3),
                  _text(b"TIME", "1122", 3), b"\x00" * 32], 3) + _AUDIO,
        ])
        fast_count = 0
        for index in range(2000):
            data = bytearray(rng.choice(seeds))
            for _ in range(rng.randint(1, 3)):
                action = rng.randrange(3)
                offset = rng.randrange(len(data) + 1)
                if action == 0 and offset < len(data):
                    data[offset] ^= 1 << rng.randrange(8)
                elif action == 1:
                    data[offset:offset] = rng.randbytes(rng.randint(1, 4))
                else:
                    del data[offset:]
            path = self.make_file("fuzz.mp3", data)
            result = tu.fast_read_tags(path)
            if result is not None:
                fast_count += 1
                self.assertEqual(result.tags, tu.load_mp3_tags(path), f"seeded case {index}")
        self.assertGreater(fast_count, 100)

    def test_random_tags_read_the_same_as_mutagen(self):
        """Well-formed tags in random shapes: order, encodings, duplicates, extra frames."""
        rng = random.Random(0x7A6)
        texts = ["Song", "เพลงไทย", " padded ", "", "(17)", "17", "(4)Euro", "CR", "((x)", "2020",
                 "2020-05", "2020-05-01", "2020-05-01T10:20", "0105", "1/12", "a\nb", "café", "๑๗"]
        text_ids = [b"TIT2", b"TPE1", b"TALB", b"TDRC", b"TYER", b"TRCK", b"TCON", b"TPE2",
                    b"TORY", b"TCOM"]
        fast_count = 0
        for index in range(1500):
            version = rng.choice((3, 4))
            frames = []
            for _ in range(rng.randint(0, 8)):
                if rng.random() < 0.8:
                    encoding = rng.randrange(4)
                    codec = ("cp874", "utf-16", "utf-16-be", "utf-8")[encoding]
                    values = rng.choices(texts, k=rng.choice((1, 1, 1, 2)))
                    zero = b"\x00\x00" if encoding in (1, 2) else b"\x00"
                    body = zero.join(value.encode(codec, "replace") for value in values)
                    body = bytes([encoding]) + body + zero * rng.choice((0, 1, 1, 2))
                    frames.append(_frame(rng.choice(text_ids), body, version))
                else:
                    name = rng.choice((b"PRIV", b"POPM", b"UFID", b"COMM", b"USLT", b"APIC",
                                       b"TXXX", b"WXXX", b"RVA2", b"TDAT", b"ZZZZ", b"GEOB"))
                    frames.append(_frame(name, rng.randbytes(rng.choice((1, 20, 200, 6000))),
                                         version))
            frames.append(b"\x00" * rng.choice((0, 0, 7, 300)))
            tail = _AUDIO + (_v1() if rng.random() < 0.2 else b"")
            path = self.make_file("random.mp3", _tag(frames, version) + tail)
            with self.subTest(index=index):
                fast_count += self.assert_reader_agrees(path) is not None
        self.assertGreater(fast_count, 400)

    def test_skipped_frames_never_change_or_abort_a_read(self):
        """The fast reader seeks over these unread, so nothing inside them may matter."""
        rng = random.Random(0x5C1)
        pieces = [b"\x00", b"\x00\x00", b"\xff\xfe", b"\xfe\xff", b"image/png\x00", b"eng",
                  b"\x01", b"\x02", b"\x03", b"\xff", b"TIT2\x00\x00\x00\x05\x00\x02\x03abcd"]
        names = sorted(tu._SKIPPABLE_FRAMES - set(tu._FIELD_BY_FRAME))
        self.assertGreater(len(names), 50)
        for unsafe in (b"RVA2", b"CHAP", b"CTOC", b"TDAT", b"TIME"):
            self.assertNotIn(unsafe, names)
        for name in names:
            for version in (3, 4):
                for _ in range(6):
                    body = b"".join(rng.choice(pieces) for _ in range(rng.randint(1, 8)))
                    path = self.make_file("skipped.mp3", _tag(
                        [_frame(name, body, version), *_full_frames(version)], version) + _AUDIO)
                    with self.subTest(name=name, version=version, body=body):
                        self.assert_reader_agrees(path, True)

    def test_an_empty_draft_still_reports_an_unreadable_file(self):
        missing = str(self.root / "missing.mp3")
        result = tu.save_drafts_bulk({missing: {"title": ""}})
        self.assertEqual([path for path, _ in result.errors], [missing])
        self.assertEqual(result.unchanged, [])

    def test_missing_and_tagless_reads(self):
        missing = str(self.root / "missing.mp3")
        values, cover, stamp = tu.load_tags_and_cover(missing)
        self.assertTrue(all(value == "" for value in values.values()))
        self.assertIsNone(cover)
        self.assertIsNone(stamp)
        self.assertIsNone(tu.read_tags(missing).stamp)

        path = self.make_file("tagless.mp3")
        before = Path(path).read_bytes(), tu.file_stamp(path)
        self.assertEqual(tu.load_tags_and_cover(path), (values, None, before[1]))
        self.assertEqual(tu.read_tags(path), tu.TagRead(values, False, before[1]))
        self.assertEqual((Path(path).read_bytes(), tu.file_stamp(path)), before)

    def test_elision_and_legacy_encodings(self):
        for encoding, body in (
            (0, _frame(b"TIT2", b"\x00" + "เพลง".encode("cp874") + b"\x00")),
            (1, _text(b"TIT2", "เพลง", encoding=1)),
        ):
            with self.subTest(encoding=encoding):
                path = self.make_file("legacy.mp3", _tag([body]) + _AUDIO)
                self.assertEqual(tu.load_mp3_tags(path)["title"], "เพลง")
                self.assertEqual(tu.save_tags(path, {"title": "เพลง"}), tu.WRITTEN)
                before = Path(path).read_bytes(), tu.file_stamp(path)
                self.assertEqual(tu.save_tags(path, {"title": "เพลง"}), tu.UNCHANGED)
                self.assertEqual((Path(path).read_bytes(), tu.file_stamp(path)), before)
                self.assertEqual(tu.save_tags(path, {"title": "ใหม่"}), tu.WRITTEN)
                self.assertEqual(tu.load_mp3_tags(path)["title"], "ใหม่")

        path = self.make_file("empty-form.mp3")
        before = Path(path).read_bytes(), tu.file_stamp(path)
        self.assertEqual(tu.save_tags(path, {"title": ""}), tu.UNCHANGED)
        self.assertEqual((Path(path).read_bytes(), tu.file_stamp(path)), before)

    def test_duplicates_are_written_even_when_mutagen_merges_them(self):
        frame = _text(b"TIT2", "Song")
        path = self.make_file("duplicate.mp3", _tag([frame, frame]) + _AUDIO)
        self.assertEqual(tu.save_tags(path, {"title": "Song"}), tu.WRITTEN)
        self.assertEqual(tu.save_tags(path, {"title": "Song"}), tu.UNCHANGED)

    def test_written_bytes_equal_legacy_algorithm(self):
        form = {"title": "เพลงใหม่", "track": "7", "artist": ""}
        cases = [
            _AUDIO,
            _tag([_text(b"TYER", "2020", 3, encoding=0),
                  _text(b"TDAT", "0105", 3, encoding=0),
                  _text(b"TCON", "(17)", 3, encoding=0),
                  _text(b"TPE1", "Original", 3, encoding=1),
                  _frame(b"ZXCV", b"unknown", 3), b"\x00" * 67], 3) + _AUDIO,
            _tag([_text(b"TCON", "(4)Eurodisco"), _text(b"TIT2", "Original"),
                  _frame(b"APIC", b"\x03image/png\x00\x03Cover\x00image"),
                  _frame(b"ZXCV", b"unknown"), b"\x00" * 74]) + _AUDIO + _v1(),
        ]
        for index, source in enumerate(cases):
            with self.subTest(index=index):
                before = self.make_file("old.mp3", source)
                after = self.make_file("new.mp3", source)
                _write_as_before(before, form)
                self.assertEqual(tu.save_tags(after, form), tu.WRITTEN)
                self.assertEqual(Path(after).read_bytes(), Path(before).read_bytes())

    def test_cover_elision_and_bulk_validation(self):
        path = self.make_file("cover.mp3")
        self.assertEqual(tu.remove_cover_art(path), tu.UNCHANGED)

        with self.assertRaises(ValueError):
            tu.apply_cover_bulk([path], str(self.root / "invalid.gif"))
        with self.assertRaises(OSError):
            tu.apply_cover_bulk([path], str(self.root / "missing.png"))
        self.assertEqual(Path(path).read_bytes(), _AUDIO)

        image_path = self.make_file("image.png", b"\x89PNG\r\n\x1a\nimage")
        image = Path(image_path).read_bytes()
        self.assertEqual(tu.apply_cover_bulk([path], image_path).written, [path])
        before = Path(path).read_bytes(), tu.file_stamp(path)
        self.assertEqual(tu.apply_cover_bulk([path], image_path).unchanged, [path])
        self.assertEqual((Path(path).read_bytes(), tu.file_stamp(path)), before)

        tags = ID3(path)
        tags.add(APIC(encoding=3, mime="image/png", type=0, desc="Other", data=image))
        tags.save(path)
        self.assertEqual(tu.set_cover_art(path, image, "image/png"), tu.WRITTEN)
        self.assertEqual(tu.get_cover_art(path), tu.CoverArt("image/png", image))
        self.assertEqual(tu.remove_cover_bulk([path]).written, [path])
        before = Path(path).read_bytes(), tu.file_stamp(path)
        self.assertEqual(tu.remove_cover_bulk([path]).unchanged, [path])
        self.assertEqual((Path(path).read_bytes(), tu.file_stamp(path)), before)

    def test_bulk_order_duplicates_errors_and_progress(self):
        written = [self.make_file("02 - Second.mp3"), self.make_file("01 - First.mp3")]
        unchanged = [self.make_file("04 - Fourth.mp3"), self.make_file("03 - Third.mp3")]
        for path, title in zip(unchanged, ("Fourth", "Third")):
            tu.save_tags(path, {"title": title})
        missing = [str(self.root / "missing-z.mp3"), str(self.root / "missing-a.mp3")]
        paths = [written[0], missing[0], unchanged[0], written[1], unchanged[1],
                 missing[1], written[0]]
        if os.path.normcase("A") == os.path.normcase("a"):
            paths.append(os.path.join(os.path.dirname(written[1]), "01 - FIRST.MP3"))
        observed = []
        caller = threading.get_ident()

        def progress(done, total):
            observed.append((done, total, threading.get_ident()))
            raise RuntimeError("progress callback failed")

        result = tu.fill_titles_bulk(paths, progress=progress)
        self.assertEqual(result.written, written)
        self.assertEqual(result.unchanged, unchanged)
        self.assertEqual([path for path, _ in result.errors], missing)
        self.assertEqual(result.skipped, [])
        self.assertEqual([(done, total) for done, total, _ in observed],
                         [(index, 6) for index in range(1, 7)])
        self.assertTrue(all(thread_id != caller for _, _, thread_id in observed))
        self.assertEqual(list(tu.read_tags_bulk(paths)), paths[:6])
        self.assertEqual(tu.load_mp3_tags(written[0])["title"], "Second")

    def test_fast_draft_elision(self):
        path = self.make_file("normalized.mp3", _tag(_full_frames()) + _AUDIO)
        with patch.object(tu, "_save_tags", side_effect=AssertionError("unexpected save")):
            result = tu.save_drafts_bulk({path: {"title": "Song", "album": ""}}, fast=True)
        self.assertEqual(result.unchanged, [path])
        self.assertEqual(tu.save_drafts_bulk({path: {"title": "New"}}, fast=True).written, [path])
        self.assertEqual(tu.load_mp3_tags(path)["title"], "New")

    def test_cancel_before_and_during_bulk_run(self):
        paths = [self.make_file(f"{index}.mp3") for index in range(12)]
        drafts = {path: {"title": "Done"} for path in paths}
        cancel = threading.Event()
        cancel.set()
        self.assertEqual(tu.save_drafts_bulk(drafts, cancel=cancel),
                         tu.BulkResult([], [], [], paths))
        self.assertEqual(tu.read_tags_bulk(paths, cancel=cancel), {})

        cancel.clear()
        started = set()
        save = tu.save_tags
        first_workers = threading.Barrier(4)

        def controlled_save(path, draft):
            started.add(path)
            first_workers.wait(timeout=5)
            cancel.set()
            return save(path, draft)

        with patch.object(tu, "save_tags", side_effect=controlled_save):
            result = tu.save_drafts_bulk(drafts, cancel=cancel)
        self.assertEqual(len(started), 4)
        self.assertEqual(result.written, [path for path in paths if path in started])
        self.assertEqual(result.skipped, [path for path in paths if path not in started])
        self.assertEqual(result.errors, [])
        for path in result.written:
            self.assertEqual(tu.load_mp3_tags(path)["title"], "Done")
        for path in result.skipped:
            self.assertEqual(Path(path).read_bytes(), _AUDIO)

    def test_scan_order_progress_and_cancel(self):
        for directory in ("z", "A", "A/nested", "empty"):
            (self.root / directory).mkdir()
        for name in ("z/c.mp3", "A/B.MP3", "A/nested/d.mp3", "zz.mp3", "a.MP3", "ignore.wav"):
            self.make_file(name)

        counts = []
        entries = tu.list_mp3_tree(str(self.root), progress=counts.append)
        self.assertEqual(
            [(entry.kind, Path(entry.relative_path).as_posix(), entry.depth) for entry in entries],
            [("folder", "A", 0), ("folder", "A/nested", 1), ("file", "A/nested/d.mp3", 2),
             ("file", "A/B.MP3", 1), ("folder", "z", 0), ("file", "z/c.mp3", 1),
             ("file", "a.MP3", 0), ("file", "zz.mp3", 0)],
        )
        self.assertEqual(counts, sorted(counts))
        self.assertEqual(counts[-1], 5)
        self.assertLessEqual(len(counts), 5)
        cancel = threading.Event()
        self.assertEqual(tu.list_mp3_tree(
            str(self.root), cancel=cancel, progress=lambda count: cancel.set(),
        ), [])
        self.assertEqual(tu.list_mp3_tree(str(self.root), cancel=cancel), [])


if __name__ == "__main__":
    unittest.main()
