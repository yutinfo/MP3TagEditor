"""Benchmark the main-thread cost of the real App (tree paint, selection, filter, ...).

    .venv/Scripts/python.exe bench/gen_lib.py <lib_dir>      # once
    PYTHONIOENCODING=utf-8 .venv/Scripts/python.exe bench/bench_ui.py <lib_dir>

The window is created off-screen and closes itself when the run ends (about a minute).
Tk still does all geometry and canvas work for an off-screen window; only the final blit
to the screen is skipped, so on-screen numbers can be slightly higher.

The steps run as a generator inside the real mainloop, because the app's worker threads
call `self.after(...)`, which only works while the main thread is in mainloop().

This script reaches into App's private attributes on purpose. When a phase of
PERF-PLAN.md renames or removes one of them, update the matching step here.
"""
import cProfile
import io
import os
import pstats
import sys
import time

_t0 = time.perf_counter()
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import main  # noqa: E402
from tag_utils import MP3TreeEntry, read_tags_bulk  # noqa: E402

_IMPORT_SECONDS = time.perf_counter() - _t0


def rec(label: str, seconds: float, note: str = "") -> None:
    print(f"{label:<62} {seconds * 1000:10.1f} ms  {note}", flush=True)


class WheelEvent:
    def __init__(self, delta: int) -> None:
        self.delta = delta


def fabricate(artists: int, albums: int, tracks: int):
    """An in-memory tree model (no disk) for scale tests."""
    sep = os.sep
    out = []
    for a in range(artists):
        artist = f"{a:03d} ศิลปิน"
        out.append(MP3TreeEntry("folder", "X:" + sep + artist, artist, "", artist, 0))
        for b in range(albums):
            album = f"{b:02d} อัลบั้ม"
            rel = artist + sep + album
            out.append(MP3TreeEntry("folder", "X:" + sep + rel, rel, artist, album, 1))
            for c in range(tracks):
                name = f"{c:02d} - เพลงรัก {a}-{b}-{c}.mp3"
                file_rel = rel + sep + name
                out.append(MP3TreeEntry("file", "X:" + sep + file_rel, file_rel, rel, name, 2))
    return out


def bench(app, root):
    lib = os.path.join(root, "lib_many")

    def timed(label, fn, repeat=5, note=""):
        best = None
        for _ in range(repeat):
            start = time.perf_counter()
            fn()
            app.update_idletasks()
            elapsed = time.perf_counter() - start
            best = elapsed if best is None else min(best, elapsed)
        rec(label, best, note)

    def search(query):
        app._search_var.set(query)
        if app._search_job is not None:
            app.after_cancel(app._search_job)
            app._search_job = None
        app._run_tree_filter()

    app.geometry("1080x700+20000+20000")
    app.deiconify()
    yield lambda: app._tree._view.winfo_height() > 1

    # ---- load the library through the real code path ----
    start = time.perf_counter()
    app._load_folder(lib)
    yield lambda: len(app._file_entries) > 0
    rec("_load_folder -> tree painted", time.perf_counter() - start)
    yield lambda: app._status_var.get().endswith(".mp3")
    print("pooled rows:", len(app._tree._pool), "| entries:", len(app._tree_entries))

    files = app._file_entries
    index_of = app._index.file_index
    top_folder = next(i for i, e in enumerate(app._tree_entries)
                      if e.kind == "folder" and e.depth == 0)

    def check_row(index):
        entry = app._tree_entries[index]
        checked = (app._checked_counts[index] == app._index.file_count[index]
                   if entry.kind == "folder" else app._checked[entry.path])
        app._on_row_check(index, not checked)

    timed("tree.refresh_visible() (all visible rows rebound)", app._tree.refresh_visible)
    timed("wheel notch (3 rows)", lambda: app._tree._on_wheel(WheelEvent(-120)), repeat=20)
    app._tree._offset = 0
    app._tree._redraw(force=True)

    # File index 3 / 23 / 43 sit in a no-cover / 228 KB / 1.6 MB album of the generated lib.
    for label, index in (("no cover", 3), ("228 KB cover", 23), ("1.6 MB cover", 43)):
        best_sync = best_total = float("inf")
        for k in range(4):
            entry = files[index + k]
            start = time.perf_counter()
            app._on_file_select(entry.path)
            app.update_idletasks()
            sync = time.perf_counter() - start
            yield lambda e=entry: app._status_var.get() == os.path.basename(e.path)
            best_sync = min(best_sync, sync)
            best_total = min(best_total, time.perf_counter() - start)
        rec(f"click file [{label}] main-thread part", best_sync)
        rec(f"click file [{label}] until form + cover shown", best_total)
    entry = files[43]
    start = time.perf_counter()
    app._on_file_select(entry.path)
    yield lambda: app._status_var.get() == os.path.basename(entry.path)
    rec("click a file seen before [1.6 MB cover] until shown", time.perf_counter() - start)

    timed("collapse/expand a top folder", lambda: app._on_row_click(top_folder))
    timed("check one file", lambda: check_row(index_of[files[0].path]))
    timed("check a top folder (100 files)", lambda: check_row(top_folder))
    timed("toggle all", app._toggle_all)
    timed("_update_counts() alone", app._update_counts)
    timed("_recompute_visible() no query", app._recompute_visible)
    timed("filter 'รัก' (many matches)", lambda: search("รัก"), repeat=3)
    timed("filter '01 -' (file names)", lambda: search("01 -"), repeat=3)
    timed("filter '00' (folders + files)", lambda: search("00"), repeat=3)
    search("")
    app.update_idletasks()

    # ---- Save: files are read by a background job, the main thread only merges ----
    if app._checked_total != len(files):
        app._toggle_all()
    paths = app._checked_paths()
    box = {}
    longest = [0.0, time.perf_counter()]

    def heartbeat():
        now = time.perf_counter()
        longest[0] = max(longest[0], now - longest[1])
        longest[1] = now
        if "reads" not in box:
            app.after(1, heartbeat)

    start = time.perf_counter()
    app._start_job("Reading tags", len(paths),
                   lambda progress, cancel: read_tags_bulk(
                       paths, fast=main._FAST_READER_FOR_SAVE, progress=progress,
                       cancel=cancel),
                   lambda reads, _canceled: box.update(reads=reads), error_prefix="read")
    longest[1] = time.perf_counter()
    heartbeat()
    yield lambda: "reads" in box
    rec("Save: background read of all checked files", time.perf_counter() - start,
        f"longest main-thread gap {longest[0] * 1000:.0f} ms")
    timed("_build_save_drafts(all checked) on the main thread",
          lambda: app._build_save_drafts(paths, box["reads"]), repeat=3)

    # ---- cover decode ----
    for side in (3000, 600):
        with open(os.path.join(root, f"cover_{side}.jpg"), "rb") as handle:
            data = handle.read()
        best = float("inf")
        for _ in range(3):
            start = time.perf_counter()
            image = main._decode_thumbnail(data)
            best = min(best, time.perf_counter() - start)
        rec(f"_decode_thumbnail {side}px JPEG (worker thread in the app)", best)
        timed(f"_update_cover_preview {side}px JPEG (main thread)",
              lambda i=image: app._update_cover_preview(i, "x"), repeat=3)

    start = time.perf_counter()
    main.ctk.set_appearance_mode("light")
    app.update_idletasks()
    rec("theme switch", time.perf_counter() - start)
    main.ctk.set_appearance_mode("dark")
    app.update_idletasks()

    # ---- where a full repaint goes ----
    profiler = cProfile.Profile()
    profiler.enable()
    for _ in range(10):
        app._tree.refresh_visible()
        app.update_idletasks()
    profiler.disable()
    buffer = io.StringIO()
    pstats.Stats(profiler, stream=buffer).sort_stats("cumulative").print_stats(20)
    print("\n--- cProfile: 10x refresh_visible ---")
    print("\n".join(buffer.getvalue().splitlines()[:40]))

    # ---- scale test: 50,000 files / 1,100 folders, in memory ----
    print("\n--- scale: 50,000 files (in-memory model) ---")
    entries = fabricate(100, 10, 50)
    app._selected_file = app._form_path = None
    start = time.perf_counter()
    index = main._TreeIndex(entries)
    rec("50k: _TreeIndex (worker thread in the app)", time.perf_counter() - start)
    start = time.perf_counter()
    app._set_tree(index)
    rec("50k: _set_tree", time.perf_counter() - start)
    start = time.perf_counter()
    app._refresh_tree(reset_scroll=True)
    app.update_idletasks()
    rec("50k: _refresh_tree (recompute + paint)", time.perf_counter() - start)

    index_of = app._index.file_index
    files = app._file_entries
    timed("50k: tree.refresh_visible()", app._tree.refresh_visible, repeat=3)
    timed("50k: wheel notch", lambda: app._tree._on_wheel(WheelEvent(-120)), repeat=10)
    app._tree._offset = 0
    timed("50k: collapse/expand a top folder", lambda: app._on_row_click(0), repeat=3)
    timed("50k: _recompute_visible() no query", app._recompute_visible, repeat=3)
    timed("50k: check one file", lambda: check_row(index_of[files[0].path]), repeat=3)
    timed("50k: check a top folder (500 files)", lambda: check_row(0), repeat=3)
    timed("50k: toggle all", app._toggle_all, repeat=3)
    timed("50k: filter 'รัก' (every file matches)", lambda: search("รัก"), repeat=2)
    timed("50k: filter '007' (some folders)", lambda: search("007"), repeat=2)
    timed("50k: filter 'zzz' (no match)", lambda: search("zzz"), repeat=2)
    timed("50k: matching_rows('รัก') alone", lambda: index.matching_rows("รัก"), repeat=3)
    search("")


def drive(app, steps, condition=None) -> None:
    """Advance the benchmark generator from inside mainloop, waiting on its conditions."""
    try:
        if condition is not None and not condition():
            app.after(4, drive, app, steps, condition)
            return
        app.after(1, drive, app, steps, next(steps))
    except StopIteration:
        app.after(50, app.destroy)
    except Exception:
        import traceback

        traceback.print_exc()
        app.after(50, app.destroy)


def run() -> None:
    if len(sys.argv) != 2:
        raise SystemExit(__doc__)
    rec("import main (customtkinter + PIL + mutagen)", _IMPORT_SECONDS)
    start = time.perf_counter()
    app = main.App()
    rec("App() construction", time.perf_counter() - start)
    app.after(200, drive, app, bench(app, sys.argv[1]))
    app.mainloop()


if __name__ == "__main__":
    run()
