"""Generate synthetic MP3 libraries for benchmarking.

Only the ID3 tags are real; the "audio" is filler, which is all tag_utils needs.

    .venv/Scripts/python.exe bench/gen_lib.py <output_dir>

Creates (about 2.4 GB, ~25 s on an NVMe disk):
  <output_dir>/lib_many   5000 files in 50 artists x 5 albums x 20 tracks, Thai names.
                          Albums rotate through: no cover / 228 KB cover / 1.6 MB cover /
                          legacy cp874-as-Latin-1 tags. Half are ID3v2.3, half v2.4.
  <output_dir>/lib_real   40 files of 6 MB each, for write benchmarks.
  <output_dir>/cover_3000.jpg, cover_600.jpg   images for the cover-decode benchmark.

Point <output_dir> outside the repository (a temp folder) and delete it afterwards.
"""
import io
import os
import random
import sys

from mutagen.id3 import APIC, ID3, TALB, TCON, TDRC, TIT2, TPE1, TRCK
from PIL import Image

THAI_WORDS = ["รัก", "ฝน", "คิดถึง", "ดาว", "ทะเล", "เพลง", "หัวใจ", "ลม", "ฟ้า", "เธอ"]


def thai_name(words: int = 3) -> str:
    return "".join(random.choice(THAI_WORDS) for _ in range(words))


def make_jpeg(side: int) -> bytes:
    image = Image.effect_noise((side, side), 64).convert("RGB")
    buffer = io.BytesIO()
    image.save(buffer, "JPEG", quality=85)
    return buffer.getvalue()


def write_file(path, title, artist, album, track, cover, filler, legacy=False, v23=False):
    with open(path, "wb") as handle:
        handle.write(filler)
    tags = ID3()
    if legacy:
        # cp874 bytes declared as Latin-1: the mojibake case _try_fix_thai_encoding repairs.
        def mojibake(text: str) -> str:
            return text.encode("cp874").decode("latin-1")

        tags.add(TIT2(encoding=0, text=[mojibake(title)]))
        tags.add(TPE1(encoding=0, text=[mojibake(artist)]))
        tags.add(TALB(encoding=0, text=[mojibake(album)]))
    else:
        tags.add(TIT2(encoding=3, text=[title]))
        tags.add(TPE1(encoding=3, text=[artist]))
        tags.add(TALB(encoding=3, text=[album]))
    tags.add(TDRC(encoding=3, text=["2020"]))
    tags.add(TRCK(encoding=3, text=[str(track)]))
    tags.add(TCON(encoding=3, text=["Pop"]))
    if cover is not None:
        tags.add(APIC(encoding=3, mime="image/jpeg", type=3, desc="Cover", data=cover))
    tags.save(path, v2_version=3 if v23 else 4)


def gen_many(base, artists, albums, tracks, filler_size):
    cover_small = make_jpeg(600)
    cover_big = make_jpeg(1600)
    print("cover sizes (bytes):", len(cover_small), len(cover_big))
    filler = b"\xff\xfb\x90\x00" + bytes(filler_size - 4)
    count = 0
    for a in range(artists):
        artist = f"{a:02d} {thai_name(2)}"
        for b in range(albums):
            album = f"{2000 + b} {thai_name(2)}"
            folder = os.path.join(base, artist, album)
            os.makedirs(folder, exist_ok=True)
            # 0: no cover, 1: small cover, 2: big cover, 3: legacy encoding / no cover
            kind = (a * albums + b) % 4
            cover = {0: None, 1: cover_small, 2: cover_big, 3: None}[kind]
            for t in range(1, tracks + 1):
                title = thai_name(3)
                path = os.path.join(folder, f"{t:02d} - {title}.mp3")
                write_file(path, title, artist, album, t, cover, filler,
                           legacy=(kind == 3), v23=(b % 2 == 0))
                count += 1
    print("generated", count, "files in", base)


def gen_real(base, count, size_mb):
    os.makedirs(base, exist_ok=True)
    filler = b"\xff\xfb\x90\x00" + os.urandom(size_mb * 1024 * 1024 - 4)
    for i in range(count):
        path = os.path.join(base, f"{i:03d} - {thai_name(3)}.mp3")
        write_file(path, thai_name(3), "ศิลปิน", "อัลบั้ม", i + 1, None, filler)
    print("generated", count, "files of", size_mb, "MB in", base)


def main() -> None:
    if len(sys.argv) != 2:
        raise SystemExit(__doc__)
    root = sys.argv[1]
    random.seed(7)
    gen_many(os.path.join(root, "lib_many"), 50, 5, 20, 8192)
    gen_real(os.path.join(root, "lib_real"), 40, 6)
    for side in (3000, 600):
        with open(os.path.join(root, f"cover_{side}.jpg"), "wb") as handle:
            handle.write(make_jpeg(side))


if __name__ == "__main__":
    main()
