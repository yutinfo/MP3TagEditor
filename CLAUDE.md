# CLAUDE.md

Guidance for Claude Code when working in this repository.

## Project

**MP3 Tag Editor** — a Windows desktop app for batch-editing MP3 (ID3) metadata.
GUI is built with **customtkinter**; tag I/O uses **mutagen**; cover-art preview uses **Pillow**.
The app supports Thai filenames/tags, dark/light themes, a recursive folder tree, and
per-file editing with explicit bulk actions.

UI strings and user-facing docs are mostly Thai; code, identifiers, and comments are English.

## Commands

This project uses a local virtualenv at `.venv/`. Prefer the venv interpreter.

```bash
# Run the app
.venv/Scripts/python.exe main.py

# Syntax-check after edits (fast, no GUI)
.venv/Scripts/python.exe -m py_compile main.py tag_utils.py

# Unit tests: tag_utils.py and the tree model (about 20 s, no window)
.venv/Scripts/python.exe -m unittest tests.test_tag_utils tests.test_tree_index

# Install / update deps
.venv/Scripts/pip.exe install -r requirements.txt

# Build the Windows app -> dist/MP3TagEditor/ (ship the whole folder, not only the EXE)
build.bat             # pyinstaller --noconfirm --onedir --windowed --name=MP3TagEditor main.py
build.bat onefile     # one file at dist/MP3TagEditor.exe; opens about 2 s slower
```

The tests do not cover the window. After changing UI or tag logic, run them, then launch the
app to verify behavior manually. If a previous run is stuck, kill stray interpreters with
`taskkill /F /IM python.exe` before relaunching.

`bench/` measures speed on a synthetic library made by `bench/gen_lib.py <folder outside the
repo>` (about 2.4 GB). Run one benchmark at a time; `bench_io.py` writes to that library.
`PERF-PLAN.md` holds the measurements and the reasoning behind the current design.

## Architecture

Two modules, clean separation:

- **`tag_utils.py`** — pure logic, no UI. Filesystem scanning + ID3 read/write/cover/rename
  helpers. Everything here should stay importable and side-effect-free at module load. Key
  pieces: `FRAME_MAP` (field → ID3 frame), `list_mp3_tree()` (recursive scan →
  `MP3TreeEntry` list, takes `cancel` / `progress`), `load_mp3_tags()`,
  `load_tags_and_cover()` (one parse for the selected file), `save_tags()`, cover helpers,
  `rename_mp3_file()`, and `_try_fix_thai_encoding()`.
  - The `*_bulk()` functions run one operation over many files on 4 threads and take
    `progress` and `cancel`. The writers return a `BulkResult` (`written` / `unchanged` /
    `errors` / `skipped`).
  - `fast_read_tags()` reads the text frames without mutagen and without reading cover art.
    It returns `None` whenever it is not sure of the result, and the caller then uses mutagen.
- **`main.py`** — all UI. `App(ctk.CTk)` is the root. `_TreeIndex` is the tree structure as
  index arrays, with no Tk in it; `_VirtualTree` is the tree view, one `tk.Canvas`;
  `_LoadingOverlay` and `_ConfirmDialog` are the other widgets. `App` owns window setup, the
  folder tree state, per-file drafts, and every user action (`_save`, `_rename_selected_file`,
  `_fill_titles`, `_apply_cover`, `_remove_cover`).

`AI-HANDOFF.md` and the `README.md` carry additional context on intended behavior — read them
when a change touches save/rename/tree logic.

## Conventions & invariants — keep these intact

**1. Background threading for all disk I/O and image decoding.** Nothing in `tag_utils.py`
that touches a file, and no Pillow decoding, runs on the Tk main thread. Results come back via
`self.after(0, ...)`, wrapped as `App._post()`. Pick the helper that fits:
- `_start_job()` for anything that writes tags or works through many files. One job runs at a
  time: it disables the action buttons, shows `n/total` in the status bar with a Cancel
  button. Closing the window during a job cancels the files not started yet and waits until
  the file being written is finished. If a write failed, the window stays open to show the
  error.
- `self._select_worker` for the selected file: one thread that keeps only the newest request.
  Compare the request with `self._selection_request` before showing its result.
- `_run_bg()` for the rest. A folder scan takes a cancel token (`threading.Event`) and shows
  `self._loading_overlay`.
- Any result that can arrive late must check that it is still wanted before it touches the UI.

**2. Per-file drafts — no broadcast.** Each file keeps its own in-memory draft in
`self._file_drafts`. Switching files stores the current form into its file's draft and
loads the next file's draft (or disk). `Save Selected Files` writes **each file's own draft**
via `_build_save_drafts()` — it must **not** copy the visible form onto every checked file.
Preserve this unless deliberately adding an explicit "apply to all checked" action.
- `self._form_path` is the file the form shows. It is `None` while another file is being
  read, so never store a draft or rename from the form then.
- `self._baselines` remembers what is on disk. A form equal to its baseline is not a draft,
  and a draft is dropped once Save has written it completely.
- Rename moves the draft, checked state and baseline to the new path in place
  (`_move_file_in_model()`), without a rescan.

**3. Adding a new editable tag field touches several places** — update all of them:
- `tag_utils.py`: `FRAME_MAP` (add the ID3 frame class + import it from `mutagen.id3`).
  Reading, saving and the fast reader all follow `FRAME_MAP` for ordinary text frames
  (`T***`). A frame with another layout (`COMM`, `TXXX`, `USLT`) also needs `_frame_text()`,
  `_save_tags()` and `_parse_tags()` changed.
- `main.py`: `FIELDS`, `FIELD_LAYOUT` (grid placement + colspan), `FIELD_LABELS`.
- `tests/test_tag_utils.py`: add the field, so the fast reader is checked against mutagen.

**4. Colors are theme tuples, never hardcoded hex.** Use the `C_*` tokens (e.g. `C_ACCENT`,
`C_SURFACE`, `C_TEXT`) defined at the top of `main.py`. Each is `("#light", "#dark")` so
customtkinter auto-switches with the appearance mode. New UI must use these tokens, not raw
colors. Canvas items do not switch by themselves: see invariant 7.

**5. Thai support is load-bearing.** `save_tags()` always writes `encoding=3` (UTF-8).
`_try_fix_thai_encoding()` repairs legacy cp874/TIS-620 tags mis-stored as Latin-1 — don't
strip it, and keep it in every read path, the fast reader included. Fonts are chosen from
`THAI_FONT_PRIORITY` via `_detect_font_family()`; keep using the detected `CTkFont` for any
text that may contain Thai.

**6. Reads never write.** `load_mp3_tags()` returns empty strings for a file without an ID3
header rather than creating one. Keep reads side-effect-free, the fast reader and the
baseline cache included; only explicit save/cover/rename actions touch disk.

**7. The folder tree is virtualized — state lives in the model, not in the view.**
`_VirtualTree` is one `tk.Canvas` with canvas items only for the rows in the viewport, so the
cost of a redraw stays flat for 50,000+ files. State is plain data on `App`:
`self._tree_entries` in scan order, `self._index` (`_TreeIndex`), `self._checked` keyed by
file path, `self._expanded` keyed by folder relpath, `self._checked_counts`,
`self._checked_total`.
- An entry's subtree is the index range `i .. self._index.subtree_end[i]`. Keep the entries
  in scan order: every tree operation depends on it.
- Change a checkbox through `_on_row_check()` / `_add_checked()` / `_toggle_all()`. Writing
  to `_checked` alone makes the counters wrong.
- `_bind_tree_row()` turns an entry into a `_RowPaint`; the view changes only the canvas items
  that differ. **Never store per-entry state in the view** (`_PooledRow` slots are recycled
  during scroll).
- After a model change call `self._tree.refresh_rows(indices)` (those rows only),
  `self._tree.refresh_visible()` (every visible row), or `self._refresh_tree()` when the list
  of visible rows changed (expand/collapse, search, rename).
- Row height is fixed (`_TREE_ROW_HEIGHT`, before widget scaling); the offset↔row math depends
  on it. Everything inside the view is in real pixels.
- Canvas items do not follow the theme or the scaling by themselves. `_load_style()` resolves
  the `C_*` tokens, fonts and images again when either changes. An image must stay referenced
  for as long as an item shows it.

## Gotchas

- `save_tags()` skips empty values (`if not value: continue`), so saving cannot *clear* an
  existing tag by blanking the field. If clearing is ever needed, that logic must change
  explicitly. For the same reason the app keeps the draft of a file with a blanked field
  after Save.
- Save writes a file only when a frame would change. A file whose text frames are not UTF-8
  yet (UTF-16 or Latin-1) is rewritten by its first Save even without an edit, and skipped
  from then on with its mtime untouched.
- `_FAST_READER_FOR_SAVE` (top of `main.py`) stays `False` until
  `bench/compare_fast_reader.py <music folder>` (read-only) reports 0 mismatches on a real
  library. While it is `False`, Save reads unopened files with mutagen.
- `customtkinter` is pinned in `requirements.txt` because the tree view overrides
  `_set_appearance_mode` / `_set_scaling` and the cover preview sets private attributes of
  `CTkLabel`. Re-check both before raising the version.
- `CTkScrollbar.set()` runs `update_idletasks()`, so it redraws the window: call it last.
- Layout grids rely on `columnconfigure(weight=...)`; when adding fields keep colspans in
  `FIELD_LAYOUT` consistent with the 4-column grid.
- `rename_mp3_file()` blocks the Windows-invalid characters `<>:"/\|?*` and refuses to clobber
  an existing file — preserve those guards.
- DPI awareness is set on Windows *before* importing customtkinter (top of `main.py`); don't
  move that block.
