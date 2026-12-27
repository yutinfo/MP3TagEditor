"""Benchmark the tag_utils layer (scan / read / write). No GUI.

    .venv/Scripts/python.exe bench/gen_lib.py <lib_dir>      # once
    .venv/Scripts/python.exe bench/bench_io.py <lib_dir>

The write sections modify the library (lib_many: tags become UTF-8, lib_real: covers are
embedded), so regenerate it before comparing write numbers between runs.
"""
import os
import sys
import time
from concurrent.futures import ThreadPoolExecutor

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import tag_utils as tu  # noqa: E402


def timed(label, fn, repeat=1):
    best = None
    result = None
    for _ in range(repeat):
        start = time.perf_counter()
        result = fn()
        elapsed = time.perf_counter() - start
        best = elapsed if best is None else min(best, elapsed)
    print(f"{label:<60} {best * 1000:10.1f} ms", flush=True)
    return result


def main() -> None:
    if len(sys.argv) != 2:
        raise SystemExit(__doc__)
    root = sys.argv[1]
    lib = os.path.join(root, "lib_many")
    real_dir = os.path.join(root, "lib_real")

    print("=== scan ===")
    entries = timed("list_mp3_tree", lambda: tu.list_mp3_tree(lib), 3)
    files = [e.path for e in entries if e.kind == "file"]
    print("files:", len(files), "| folders:", len(entries) - len(files))

    kinds = ["nocover", "small", "big", "legacy"]
    albums = {album: i for i, album in enumerate(sorted({os.path.dirname(p) for p in files}))}
    groups = {kind: [] for kind in kinds}
    for path in files:
        groups[kinds[albums[os.path.dirname(path)] % 4]].append(path)

    print("\n=== read, per group of", len(groups["big"]), "files ===")
    for kind, paths in groups.items():
        timed(f"load_mp3_tags                      [{kind}]",
              lambda: [tu.load_mp3_tags(p) for p in paths], 2)
    for kind, paths in groups.items():
        timed(f"file select = load_tags_and_cover  [{kind}]",
              lambda: [tu.load_tags_and_cover(p) for p in paths], 2)
    for kind, paths in groups.items():
        timed(f"fast_read_tags                     [{kind}]",
              lambda: [tu.fast_read_tags(p) for p in paths], 2)

    print("\n=== read all files, 4 threads (what Save does for unopened files) ===")
    timed("read_tags_bulk(fast=False)  mutagen", lambda: tu.read_tags_bulk(files, fast=False))
    reads = timed("read_tags_bulk(fast=True)   fast reader", lambda: tu.read_tags_bulk(files), 3)
    slow = sum(1 for p in files if tu.fast_read_tags(p) is None)
    print("files the fast reader left to mutagen:", slow, "/", len(files))

    print("\n=== save files whose tags did not change ===")
    # One real Save first: it converts legacy tags, so that the next ones find nothing to do.
    drafts = {path: read.tags for path, read in reads.items()}
    first = timed("save_drafts_bulk, first time", lambda: tu.save_drafts_bulk(drafts))
    print(f"   written {len(first.written)}, unchanged {len(first.unchanged)}")
    for fast in (False, True):
        before = [tu.file_stamp(path) for path in files]
        again = timed(f"save_drafts_bulk again, fast={fast}",
                      lambda: tu.save_drafts_bulk(drafts, fast=fast), 2)
        touched = sum(a != b for a, b in zip(before, map(tu.file_stamp, files)))
        print(f"   written {len(again.written)}, unchanged {len(again.unchanged)}, "
              f"files whose mtime or size changed: {touched}")

    print("\n=== write, 6 MB files ===")
    real = sorted(os.path.join(real_dir, name) for name in os.listdir(real_dir))
    group_a, group_b = real[:20], real[20:]

    def save_unchanged():
        for path in group_a:
            tu.save_tags(path, tu.load_mp3_tags(path))

    timed("load_mp3_tags + save_tags, unchanged values x20", save_unchanged, 2)

    with open(os.path.join(root, "cover_600.jpg"), "rb") as handle:
        cover = handle.read()
    timed("set_cover_art x20, tag must grow (whole-file rewrite)",
          lambda: [tu.set_cover_art(p, cover, "image/jpeg") for p in group_a])
    timed("set_cover_art x20 again (same picture, no write)",
          lambda: [tu.set_cover_art(p, cover, "image/jpeg") for p in group_a])

    def parallel_cover():
        with ThreadPoolExecutor(4) as pool:
            list(pool.map(lambda p: tu.set_cover_art(p, cover, "image/jpeg"), group_b))

    timed("set_cover_art x20, tag must grow, 4 threads", parallel_cover)

    print("\n=== model construction ===")
    timed("MP3TreeEntry x100k",
          lambda: [tu.MP3TreeEntry("file", "p", "r", "pr", "n", 1) for _ in range(100_000)])


if __name__ == "__main__":
    main()
