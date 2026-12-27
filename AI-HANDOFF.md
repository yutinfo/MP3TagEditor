# AI Handoff

## Where To Look First
- `CLAUDE.md` holds the commands, the architecture and the invariants to keep.
- `PERF-PLAN.md` holds the performance measurements and the reasoning behind the current
  design (virtualized canvas tree, background jobs, write elision, fast tag reader).
- This file describes intended behavior.

## What Is Implemented
- Desktop app with `customtkinter`
- Recursive MP3 loading from nested folders
- Tree view on the left with:
  - collapsible folders
  - folder checkbox to select all files in that branch
  - file checkbox per MP3
  - file count per folder branch
- Tag editing for:
  - `Title`
  - `Artist`
  - `Album`
  - `Year`
  - `Track`
  - `Genre`
- Bulk `Fill Title from Filename`
- Cover art support (`APIC`)
  - preview current embedded cover
  - choose JPG/PNG
  - apply cover to checked files
  - remove cover from checked files
- Rename support
  - `Rename` field above `Title`
  - `Rename File` button for selected file
  - `Use Rename` button to copy rename text into title
- Custom themed confirm popup using `customtkinter`
- Bulk actions (Save, Fill Title, apply/remove cover) run as one background job at a time,
  with progress in the status bar and a Cancel button

## Important Save Logic
- Save behavior was changed from "broadcast current visible form to all checked files"
- Current design now uses **per-file drafts**
- Each file keeps its own draft in memory via `self._file_drafts` in `main.py`
- When switching selected file:
  - current form is stored into that file's draft
  - next file loads from its draft if available, otherwise from disk
- When clicking `Save Selected Files`:
  - app saves each checked file using that file's own draft
  - it does **not** copy the current screen values to every checked file automatically
  - a checked file that was never opened is read in the background and saved with its own
    tags
- A file is written only when a tag frame would change
  - a file whose text frames are not UTF-8 yet is rewritten by its first Save, then skipped
  - a skipped file keeps its modification time
- Blanking a field and saving does not clear the tag on disk
- Closing the window during a save cancels the files not started yet and waits for the file
  being written to finish; if a write failed, the window stays open to show the error

## Important Rename Logic
- Rename changes only the filename, not tags automatically
- Rename keeps `.mp3` extension
- Rename blocks invalid Windows filename characters
- After rename:
  - the row moves inside the tree model; the folder is not rescanned
  - selection follows the renamed file
  - drafts of every file, checked state, collapsed folders, the filter and the scroll
    position are kept

## Important Cover Logic
- Cover art uses ID3 `APIC`
- Preview uses `Pillow`; decoding runs on a background thread and thumbnails are cached
- `requirements.txt` includes `Pillow`
- If preview-related issues happen, inspect `_decode_thumbnail()` and
  `_update_cover_preview()` in `main.py`
- Applying a cover that a file already has, or removing a cover from a file without one,
  does not write the file

## Main Files
- `main.py`
  - UI
  - tree behavior
  - per-file draft handling
  - rename flow
  - confirm dialog
- `tag_utils.py`
  - MP3 tree scanning
  - ID3 read/write
  - cover art helpers
  - rename helper
- `requirements.txt`
  - includes `customtkinter` (pinned), `mutagen`, `pyinstaller`, `Pillow`
- `tests/`
  - unit tests for `tag_utils.py` and the tree model
- `bench/`
  - synthetic library generator and speed benchmarks

## Key Methods To Know
- `main.py`
  - `_load_folder(...)`
  - `_on_file_select(...)`
  - `_show_selection(...)`
  - `_store_current_file_draft()`
  - `_build_save_drafts(...)`
  - `_save()`
  - `_start_job(...)`
  - `_rename_selected_file()`
  - `_move_file_in_model(...)`
  - `_fill_titles()`
  - `_apply_cover()`
  - `_remove_cover()`
- `tag_utils.py`
  - `list_mp3_tree(...)`
  - `load_mp3_tags(...)`
  - `load_tags_and_cover(...)`
  - `read_tags_bulk(...)`
  - `fast_read_tags(...)`
  - `save_tags(...)`
  - `save_drafts_bulk(...)`
  - `fill_titles_bulk(...)`
  - `get_cover_art(...)`
  - `apply_cover_bulk(...)`
  - `remove_cover_bulk(...)`
  - `rename_mp3_file(...)`

## Known Design Direction
- App is moving toward:
  - file-explorer-like tree
  - per-file editing
  - explicit bulk actions instead of hidden broadcast behavior

## Things To Be Careful About Next
- If adding new editable fields, update:
  - `FIELDS`
  - `FIELD_LAYOUT`
  - `FIELD_LABELS`
  - `FRAME_MAP` in `tag_utils.py`
  - `tests/test_tag_utils.py`
- If changing save logic, preserve per-file draft behavior unless intentionally redesigning it
- If changing rename behavior, check interactions with:
  - selected file
  - checked files
  - `_file_drafts`
  - `_baselines`
- If changing tree behavior, verify:
  - folder selection state
  - collapsed visibility
  - selection and scroll position after a rename
- The fast tag reader is not used by Save yet: `_FAST_READER_FOR_SAVE` in `main.py` stays
  `False` until `bench/compare_fast_reader.py` reports 0 mismatches on a real music library

## Known Issues
- Opening another folder or closing the app discards unsaved drafts without a warning
- A rename that changes only letter case reports success but the name does not change
- A power loss or a full disk while a file is being written can damage that MP3, because
  tags are written into the original file

## Suggested Next Improvement
- Add an explicit bulk-apply mode such as:
  - `Apply current field to checked files`
- Reason:
  - current save is now safe for per-file data
  - but there is no clean explicit bulk-edit path for non-title fields yet
