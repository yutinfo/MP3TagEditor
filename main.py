from __future__ import annotations

import hashlib
import io
import os
import queue
import sys
import threading
import tkinter as tk
import tkinter.font as tkfont
from bisect import bisect_left, bisect_right
from collections import OrderedDict
from itertools import compress
from tkinter import filedialog
from typing import Any, Callable, Dict, Iterable, List, NamedTuple, Optional, Sequence, Tuple

# Windows DPI awareness constant (PROCESS_SYSTEM_DPI_AWARE)
_DPI_AWARENESS_CONTEXT_SYSTEM_AWARE = 1

# Debounce delay for the file/folder filter so tree visibility is not
# recomputed on every keystroke (milliseconds)
_SEARCH_DEBOUNCE_MS = 200

# Tk scaling factor for DPI blur prevention
_TK_SCALING_FACTOR = 1.0

# Fixed height (px) of a single tree row. The folder tree is virtualized: only
# the rows in the current viewport are rendered, so a constant row height lets us
# map a scroll offset directly to a model index range. Before widget scaling.
_TREE_ROW_HEIGHT = 33
_TREE_CHECKBOX_SIZE = 16
_TREE_MIN_ROW_WIDTH = 130  # kept for checkbox, arrow and count, however deep the row

# How many model rows a single mouse-wheel notch scrolls.
_TREE_WHEEL_ROWS = 3

# How often the main thread shows a running bulk action's progress (milliseconds)
_JOB_POLL_MS = 100

# How long reading a selected file may take before the status bar says so (milliseconds)
_LOADING_HINT_MS = 150

# Cover preview: size in pixels, and how many decoded covers stay in memory
_COVER_THUMB_PX = 180
_COVER_CACHE_SIZE = 64

# Whether Save may use tag_utils.fast_read_tags instead of mutagen. Keep it False until
# bench/compare_fast_reader.py reports 0 mismatches on a real music library.
_FAST_READER_FOR_SAVE = False

# Resizable layout: folder-tree (left) panel width bounds and splitter, in pixels
_LEFT_PANEL_DEFAULT_WIDTH = 340
_LEFT_PANEL_MIN_WIDTH = 260
_EDITOR_PANEL_MIN_WIDTH = 380
_SPLITTER_WIDTH = 10

# Enable high-DPI awareness on Windows BEFORE importing customtkinter
# This prevents scaling blurriness and rendering artifacts
if sys.platform == "win32":
    import ctypes
    try:
        ctypes.windll.shcore.SetProcessDpiAwareness(_DPI_AWARENESS_CONTEXT_SYSTEM_AWARE)
    except (OSError, AttributeError):
        # DPI awareness API may not be available on older Windows versions
        pass

import customtkinter as ctk
try:
    from PIL import Image, ImageDraw, ImageOps, ImageTk
except ImportError:
    Image = None
    ImageDraw = None
    ImageOps = None
    ImageTk = None

from tag_utils import (
    BulkResult,
    MP3TreeEntry,
    TagRead,
    apply_cover_bulk,
    build_title_from_filename,
    file_stamp,
    fill_titles_bulk,
    list_mp3_tree,
    load_tags_and_cover,
    read_tags_bulk,
    remove_cover_bulk,
    rename_mp3_file,
    save_drafts_bulk,
)


ctk.set_appearance_mode("dark")
ctk.set_default_color_theme("blue")


THAI_FONT_PRIORITY = ["Leelawadee UI", "Tahoma", "Segoe UI", "Arial Unicode MS"]
FIELDS = ["title", "artist", "album", "year", "track", "genre"]
FIELD_LAYOUT = [
    [("title", "Title", 4)],
    [("artist", "Artist", 2), ("album", "Album", 2)],
    [("year", "Year", 1), ("track", "Track", 1), ("genre", "Genre", 2)],
]
FIELD_LABELS = {
    "title": "Title",
    "artist": "Artist",
    "album": "Album",
    "year": "Year",
    "track": "Track",
    "genre": "Genre",
}

C_BG = ("#f1f5f9", "#0d1117")
C_SURFACE = ("#ffffff", "#161b22")
C_SURFACE_ALT = ("#f8fafc", "#1c2230")
C_BORDER = ("#e2e8f0", "#30363d")
C_TEXT = ("#0f172a", "#e6edf3")
C_MUTED = ("#64748b", "#8b949e")
C_ACCENT = ("#2563eb", "#3b82f6")
C_ACCENT_HOVER = ("#1d4ed8", "#60a5fa")
C_ON_ACCENT = ("#ffffff", "#ffffff")
C_SUCCESS = ("#16a34a", "#22c55e")
C_SUCCESS_HOVER = ("#15803d", "#4ade80")
C_ROW_SELECTED = ("#dbeafe", "#1d3a6e")
C_ROW_SELECTED_TEXT = ("#1d4ed8", "#93c5fd")
C_ROW_HOVER = ("#eef4ff", "#1a2744")
C_DOT_OK = ("#22c55e", "#22c55e")
C_DOT_BUSY = ("#f59e0b", "#f59e0b")
C_DOT_ERROR = ("#ef4444", "#ef4444")


class _TreeIndex:
    """Positions over the scan result, so tree operations never walk paths.

    ``list_mp3_tree`` returns entries in depth-first order: a folder, then everything
    below it, then the files of its parent. A folder's descendants are therefore the
    contiguous range ``i + 1 .. subtree_end[i]``. This class holds structure only; the
    checked / expanded state stays on ``App``.
    """

    def __init__(self, entries: List[MP3TreeEntry]) -> None:
        count = len(entries)
        self.entries = entries
        self.parent = [-1] * count          # index of the folder holding the entry
        self.subtree_end = [0] * count      # one past the last descendant
        self.file_count = [0] * count       # files below a folder (0 for files)
        self.search_key = [
            e.relative_path.replace("\\", "/").lower() for e in entries
        ]
        self.is_file = bytearray(count)
        self.folder_index: Dict[str, int] = {}   # folder relative path -> index
        self.file_index: Dict[str, int] = {}     # file absolute path -> index

        open_folders: List[int] = []
        files_seen = 0
        for i, entry in enumerate(entries):
            while len(open_folders) > entry.depth:
                folder = open_folders.pop()
                self.subtree_end[folder] = i
                self.file_count[folder] += files_seen
            if open_folders:
                self.parent[i] = open_folders[-1]
            if entry.kind == "folder":
                self.folder_index[entry.relative_path] = i
                self.file_count[i] = -files_seen
                open_folders.append(i)
            else:
                self.file_index[entry.path] = i
                self.subtree_end[i] = i + 1
                self.is_file[i] = 1
                files_seen += 1
        for folder in open_folders:
            self.subtree_end[folder] = count
            self.file_count[folder] += files_seen

    def files(self) -> List[MP3TreeEntry]:
        return list(compress(self.entries, self.is_file))

    def ancestors(self, index: int) -> List[int]:
        found = []
        index = self.parent[index]
        while index >= 0:
            found.append(index)
            index = self.parent[index]
        return found

    def visible_rows(self, collapsed: Iterable[int]) -> Sequence[int]:
        """Entry indices shown when the given folders are collapsed, in order."""
        rows: List[int] = []
        position = 0
        for folder in sorted(collapsed):
            if folder < position:
                continue  # inside a range that is already hidden
            rows.extend(range(position, folder + 1))
            position = self.subtree_end[folder]
        if not rows:
            return range(len(self.entries))
        rows.extend(range(position, len(self.entries)))
        return rows

    def matching_rows(self, query: str) -> Tuple[List[int], int]:
        """Rows shown for a filter, and how many of them are files.

        An entry matches when its relative path contains the query. Descendants of a
        matching folder contain the folder's path, so they match by themselves; only
        the ancestors of a match have to be added.
        """
        shown = bytearray(query in key for key in self.search_key)
        file_total = sum(compress(self.is_file, shown))
        parent = self.parent
        for folder in set(compress(parent, shown)):
            while folder >= 0 and not shown[folder]:
                shown[folder] = 1
                folder = parent[folder]
        return list(compress(range(len(shown)), shown)), file_total

    def rename_file(self, old_path: str, new_path: str) -> int:
        """Replace a file's entry, keep its folder sorted, and return its new index."""
        index = self.file_index.pop(old_path)
        old = self.entries[index]
        name = os.path.basename(new_path)
        folder = self.parent[index]

        # A folder's own files come after its subfolders, as one contiguous run.
        first = index
        while first > 0 and self.is_file[first - 1] and self.parent[first - 1] == folder:
            first -= 1
        end = self.subtree_end[folder] if folder >= 0 else len(self.entries)

        siblings = self.entries[first:end]
        del siblings[index - first]
        position = bisect_right([e.name.lower() for e in siblings], name.lower())
        siblings.insert(
            position,
            MP3TreeEntry(
                kind=old.kind,
                path=new_path,
                relative_path=os.path.join(old.parent_relative, name),
                parent_relative=old.parent_relative,
                name=name,
                depth=old.depth,
            ),
        )
        self.entries[first:end] = siblings
        for i, entry in enumerate(siblings, first):
            self.search_key[i] = entry.relative_path.replace("\\", "/").lower()
            self.file_index[entry.path] = i
        return first + position


class _Baseline(NamedTuple):
    """What a file held on disk when it was last read."""

    tags: Dict[str, str]
    cover: Optional[Tuple[str, bytes]]       # (mime, thumbnail cache key)
    stamp: Optional[Tuple[int, int]]         # (mtime_ns, size)


class _CoverView(NamedTuple):
    """What the cover panel shows. The picture bytes themselves are not kept."""

    label: str                               # mime type, or the chosen file's name
    thumb: Optional["Image.Image"]           # None: no Pillow, or not decodable


def _decode_thumbnail(data: bytes) -> Optional["Image.Image"]:
    """Decode a cover to preview size. Slow for large pictures: background threads only."""
    if Image is None:
        return None
    try:
        image = Image.open(io.BytesIO(data))
        # Lets the JPEG decoder skip detail that the preview cannot show.
        image.draft("RGB", (_COVER_THUMB_PX * 2, _COVER_THUMB_PX * 2))
        return ImageOps.contain(
            image.convert("RGB"), (_COVER_THUMB_PX, _COVER_THUMB_PX)
        )
    except Exception:
        return None


class _ThumbCache:
    """Least-recently-used cover thumbnails, keyed by a digest of the picture bytes.

    Songs of one album usually embed the same picture, so browsing an album decodes it
    once. Safe to use from any thread.
    """

    def __init__(self, capacity: int) -> None:
        self._capacity = capacity
        self._lock = threading.Lock()
        self._items: "OrderedDict[bytes, Optional[Image.Image]]" = OrderedDict()

    def lookup(self, key: bytes) -> Tuple[bool, Optional["Image.Image"]]:
        with self._lock:
            if key not in self._items:
                return False, None
            self._items.move_to_end(key)
            return True, self._items[key]

    def add(self, data: bytes) -> Tuple[bytes, Optional["Image.Image"]]:
        key = hashlib.blake2b(data, digest_size=16).digest()
        found, thumb = self.lookup(key)
        if not found:
            thumb = _decode_thumbnail(data)
            with self._lock:
                self._items[key] = thumb
                if len(self._items) > self._capacity:
                    self._items.popitem(last=False)
        return key, thumb


class _LatestWorker:
    """One background thread that only ever runs the newest request.

    Clicking through files quickly queues several requests; those replaced before they
    start are dropped without touching the disk.
    """

    def __init__(self, run: Callable[[Any], None]) -> None:
        self._run = run
        self._requests: "queue.SimpleQueue[Any]" = queue.SimpleQueue()
        threading.Thread(target=self._loop, daemon=True).start()

    def submit(self, request: Any) -> None:
        self._requests.put(request)

    def _loop(self) -> None:
        while True:
            request = self._requests.get()
            while not self._requests.empty():
                request = self._requests.get()
            self._run(request)


class _Job:
    """Progress and cancel state of the running bulk action."""

    def __init__(self, label: str, total: int) -> None:
        self.label = label
        self.total = total
        self.done = 0
        self.cancel = threading.Event()

    def progress(self, done: int, _total: int) -> None:
        """Called from pool threads; the main thread polls ``done``."""
        if done > self.done:
            self.done = done

    def status_text(self) -> str:
        if self.cancel.is_set():
            return "Canceling..."
        if self.total == 1:
            return f"{self.label}..."
        return f"{self.label} {self.done:,}/{self.total:,}"


class _LoadingOverlay(ctk.CTkFrame):
    """Animated loading overlay for file tree."""

    _SPINNER_FRAMES = ["◐", "◓", "◑", "◒"]
    _ANIM_INTERVAL_MS = 120

    def __init__(
        self,
        parent: ctk.CTkFrame,
        font: ctk.CTkFont,
        font_small: ctk.CTkFont,
        **kwargs,
    ) -> None:
        super().__init__(
            parent,
            fg_color=C_SURFACE,
            corner_radius=0,
            **kwargs,
        )
        # Center container
        inner = ctk.CTkFrame(self, fg_color="transparent")
        inner.place(relx=0.5, rely=0.5, anchor="center")

        # Spinner label
        self._spinner_label = ctk.CTkLabel(
            inner,
            text="◐",
            font=ctk.CTkFont(family=font.cget("family"), size=32),
            text_color=C_ACCENT,
        )
        self._spinner_label.pack(pady=(0, 8))

        # Loading text
        self._text_label = ctk.CTkLabel(
            inner, text="", font=font_small, text_color=C_MUTED
        )
        self._text_label.pack()

        self._frame_idx = 0
        self._job: Optional[str] = None
        self._found: Callable[[], int] = lambda: 0

    def show(self, found: Callable[[], int]) -> None:
        """Show the overlay; ``found`` returns how many files were scanned so far."""
        self.hide()
        self._found = found
        self.grid(row=2, column=0, sticky="nsew", padx=6, pady=(0, 8))
        self.tkraise()
        self._animate()

    def hide(self) -> None:
        """Hide the loading overlay and stop animation."""
        if self._job is not None:
            self.after_cancel(self._job)
            self._job = None
        # Not grid_remove(): customtkinter would grid it again when the scaling changes.
        self.grid_forget()

    def _animate(self) -> None:
        """Advance the spinner and the file count."""
        self._frame_idx = (self._frame_idx + 1) % len(self._SPINNER_FRAMES)
        self._spinner_label.configure(text=self._SPINNER_FRAMES[self._frame_idx])
        count = self._found()
        text = "กำลังโหลดไฟล์..."
        self._text_label.configure(text=f"{text} พบ {count:,} ไฟล์" if count else text)
        self._job = self.after(self._ANIM_INTERVAL_MS, self._animate)


class App(ctk.CTk):
    def __init__(self) -> None:
        super().__init__()

        # Prevent showing uninitialized window state during widget construction
        self.withdraw()

        # Disable DPI scaling to prevent blur/flicker on high-DPI displays
        self.tk.call('tk', 'scaling', _TK_SCALING_FACTOR)

        self.title("MP3 Tag Editor")
        self.geometry("1080x700")
        self.minsize(860, 560)
        self.configure(fg_color=C_BG)

        self._font_family = self._detect_font_family()
        self._font = ctk.CTkFont(family=self._font_family, size=13)
        self._font_small = ctk.CTkFont(family=self._font_family, size=12)
        self._font_xsmall = ctk.CTkFont(family=self._font_family, size=11)
        self._font_small_bold = ctk.CTkFont(
            family=self._font_family, size=12, weight="bold"
        )
        self._font_heading = ctk.CTkFont(
            family=self._font_family, size=13, weight="bold"
        )

        self._folder_path = ""
        self._selected_file: Optional[str] = None
        # The file whose values the form shows; None while a selection is loading, so
        # that one file's values are never stored as another file's draft.
        self._form_path: Optional[str] = None
        self._selected_cover: Optional[_CoverView] = None
        self._pending_cover_path: Optional[str] = None
        self._pending_cover: Optional[_CoverView] = None
        self._pending_request: Optional[object] = None  # newest chosen image being read
        self._form_enabled = True
        self._cover_preview_photo = None
        self._rename_entry: Optional[ctk.CTkEntry] = None
        # Unsaved edits per file. A file without a draft is as it is on disk.
        self._file_drafts: Dict[str, Dict[str, str]] = {}
        self._baselines: Dict[str, _Baseline] = {}
        self._thumbs = _ThumbCache(_COVER_CACHE_SIZE)

        # Tree data model: STATE lives here, not inside widgets. The view
        # (`self._tree`) renders only what is visible. `_index` holds the structure of
        # the last scan; the rest is per-entry state. (Note: `self._entries`, set later
        # in `_build_editor_panel`, is the unrelated tag-editor form-field map.)
        self._index = _TreeIndex([])
        self._tree_entries: List[MP3TreeEntry] = []
        self._file_entries: List[MP3TreeEntry] = []
        self._checked: Dict[str, bool] = {}            # file abs path -> checked
        self._checked_counts: List[int] = []           # per entry: checked files below it
        self._checked_total = 0
        self._expanded: Dict[str, bool] = {}           # folder rel path -> expanded
        self._visible_rows: Sequence[int] = ()         # entry indices, in order
        self._matching_files: Optional[int] = None     # None when no filter is active
        self._cancel_load = threading.Event()
        self._search_job: Optional[str] = None
        self._left_width = _LEFT_PANEL_DEFAULT_WIDTH
        self._splitter_dragging = False

        self._select_worker = _LatestWorker(self._run_selection)
        self._selection_request: Optional[Tuple[str, Optional[_Baseline]]] = None
        self._job: Optional[_Job] = None
        self._closing = False
        self._status_state = "ok"

        self._build_ui()
        self.protocol("WM_DELETE_WINDOW", self._on_close)

    def _detect_font_family(self) -> str:
        # Ask Tk about these few names only; listing every installed font is slow.
        for font_name in THAI_FONT_PRIORITY:
            actual = self.tk.call("font", "actual", (font_name, 12), "-family")
            if str(actual).lower() == font_name.lower():
                return font_name
        return "TkDefaultFont"

    def _build_ui(self) -> None:
        self._build_topbar()

        content = ctk.CTkFrame(self, fg_color="transparent")
        content.pack(fill="both", expand=True, padx=12, pady=(8, 0))
        self._content = content
        # Column 0 = folder tree (fixed width, adjusted by the splitter drag),
        # column 1 = draggable splitter, column 2 = tag editor (absorbs slack).
        content.columnconfigure(0, weight=0, minsize=self._left_width)
        content.columnconfigure(1, weight=0)
        content.columnconfigure(2, weight=1, minsize=_EDITOR_PANEL_MIN_WIDTH)
        content.rowconfigure(0, weight=1)

        self._build_file_panel(content)
        self._build_splitter(content)
        self._build_editor_panel(content)
        self._build_status_bar()

    def _build_topbar(self) -> None:
        bar = ctk.CTkFrame(self, height=56, corner_radius=0, fg_color=C_SURFACE)
        bar.pack(fill="x")
        bar.pack_propagate(False)

        ctk.CTkLabel(
            bar,
            text="MP3 Tag Editor",
            font=self._font_heading,
            text_color=C_TEXT,
            anchor="w",
        ).pack(side="left", padx=(18, 0))

        ctk.CTkFrame(bar, width=1, fg_color=C_BORDER).pack(
            side="left", fill="y", padx=14, pady=10
        )

        open_button = ctk.CTkButton(
            bar,
            text="Open Folder",
            font=self._font_small,
            fg_color=C_ACCENT,
            hover_color=C_ACCENT_HOVER,
            text_color=C_ON_ACCENT,
            width=132,
            height=36,
            corner_radius=8,
            command=self._pick_folder,
        )
        open_button.pack(side="left", pady=8)
        self._job_buttons = [open_button]

        self._path_label = ctk.CTkLabel(
            bar,
            text="No folder selected",
            font=self._font_small,
            text_color=C_MUTED,
            anchor="w",
        )
        self._path_label.pack(side="left", fill="x", expand=True, padx=(12, 0))

        self._mode_button = ctk.CTkButton(
            bar,
            text="Light",
            font=self._font_small,
            fg_color="transparent",
            hover_color=C_SURFACE_ALT,
            text_color=C_MUTED,
            width=72,
            height=36,
            corner_radius=8,
            command=self._toggle_mode,
        )
        self._mode_button.pack(side="right", padx=(0, 14))

        ctk.CTkFrame(self, height=1, fg_color=C_BORDER, corner_radius=0).pack(fill="x")

    def _build_file_panel(self, parent: ctk.CTkFrame) -> None:
        self._file_panel = ctk.CTkFrame(
            parent,
            fg_color=C_SURFACE,
            corner_radius=12,
            border_width=1,
            border_color=C_BORDER,
        )
        self._file_panel.grid(row=0, column=0, sticky="nsew", padx=(0, 0), pady=(0, 8))
        self._file_panel.rowconfigure(2, weight=1)
        self._file_panel.columnconfigure(0, weight=1)

        header = ctk.CTkFrame(self._file_panel, fg_color="transparent")
        header.grid(row=0, column=0, sticky="ew", padx=14, pady=(12, 0))
        header.columnconfigure(1, weight=1)

        ctk.CTkLabel(
            header,
            text="Folder Tree",
            font=self._font_heading,
            text_color=C_TEXT,
        ).grid(row=0, column=0, sticky="w")

        self._tree_badge = ctk.CTkLabel(
            header,
            text="0 files",
            font=self._font_xsmall,
            text_color=C_MUTED,
            fg_color=C_SURFACE_ALT,
            corner_radius=8,
            width=64,
            height=22,
        )
        self._tree_badge.grid(row=0, column=1, sticky="w", padx=(8, 0))

        self._select_all_button = ctk.CTkButton(
            header,
            text="Select All",
            font=self._font_xsmall,
            fg_color="transparent",
            hover_color=C_SURFACE_ALT,
            text_color=C_MUTED,
            border_width=1,
            border_color=C_BORDER,
            width=96,
            height=28,
            corner_radius=7,
            command=self._toggle_all,
        )
        self._select_all_button.grid(row=0, column=2, sticky="e")

        self._search_var = tk.StringVar()
        self._search_var.trace_add("write", lambda *_: self._schedule_tree_filter())

        ctk.CTkEntry(
            self._file_panel,
            textvariable=self._search_var,
            placeholder_text="Filter files or folders",
            font=self._font_small,
            fg_color=C_SURFACE_ALT,
            border_color=C_BORDER,
            text_color=C_TEXT,
            placeholder_text_color=C_MUTED,
            height=36,
            corner_radius=8,
        ).grid(row=1, column=0, sticky="ew", padx=12, pady=(8, 6))

        self._tree = _VirtualTree(
            self._file_panel,
            bind_row=self._bind_tree_row,
            on_check=self._on_row_check,
            on_click=self._on_row_click,
            font=self._font_small,
            font_bold=self._font_small_bold,
        )
        self._tree.grid(row=2, column=0, sticky="nsew", padx=6, pady=(0, 8))

        # Create and set up loading overlay
        self._loading_overlay = _LoadingOverlay(
            self._file_panel,
            font=self._font,
            font_small=self._font_small,
        )

    def _build_splitter(self, parent: ctk.CTkFrame) -> None:
        """Draggable divider that resizes the folder-tree panel."""
        grip = ctk.CTkFrame(parent, width=_SPLITTER_WIDTH, fg_color="transparent")
        grip.grid(row=0, column=1, sticky="ns", pady=(0, 8))
        grip.grid_propagate(False)
        grip.configure(cursor="sb_h_double_arrow")

        # Centered handle that highlights on hover/drag.
        self._splitter_handle = ctk.CTkFrame(
            grip, width=4, fg_color=C_BORDER, corner_radius=2
        )
        self._splitter_handle.place(relx=0.5, rely=0.5, anchor="center", relheight=0.4)
        self._splitter_handle.configure(cursor="sb_h_double_arrow")

        for widget in (grip, self._splitter_handle):
            widget.bind("<Enter>", lambda _e: self._set_splitter_active(True))
            widget.bind("<Leave>", lambda _e: self._set_splitter_active(False))
            widget.bind("<ButtonPress-1>", self._start_splitter_drag)
            widget.bind("<B1-Motion>", self._on_splitter_drag)
            widget.bind("<ButtonRelease-1>", self._end_splitter_drag)

    def _set_splitter_active(self, active: bool) -> None:
        color = C_ACCENT if (active or self._splitter_dragging) else C_BORDER
        self._splitter_handle.configure(fg_color=color)

    def _start_splitter_drag(self, event) -> None:
        self._splitter_dragging = True
        self._drag_origin_x = event.x_root
        self._drag_origin_width = self._left_width
        self._set_splitter_active(True)

    def _on_splitter_drag(self, event) -> None:
        if not self._splitter_dragging:
            return
        delta = event.x_root - self._drag_origin_x
        available = self._content.winfo_width() - _SPLITTER_WIDTH - _EDITOR_PANEL_MIN_WIDTH
        max_width = max(_LEFT_PANEL_MIN_WIDTH, available)
        new_width = max(
            _LEFT_PANEL_MIN_WIDTH, min(self._drag_origin_width + delta, max_width)
        )
        if new_width != self._left_width:
            self._left_width = new_width
            self._content.columnconfigure(0, minsize=new_width)

    def _end_splitter_drag(self, _event) -> None:
        self._splitter_dragging = False
        self._set_splitter_active(False)

    def _build_editor_panel(self, parent: ctk.CTkFrame) -> None:
        panel = ctk.CTkFrame(
            parent,
            fg_color=C_SURFACE,
            corner_radius=12,
            border_width=1,
            border_color=C_BORDER,
        )
        panel.grid(row=0, column=2, sticky="nsew", padx=(0, 0), pady=(0, 8))
        panel.rowconfigure(1, weight=1)
        panel.columnconfigure(0, weight=1)

        header = ctk.CTkFrame(panel, fg_color="transparent")
        header.grid(row=0, column=0, sticky="ew", padx=16, pady=(12, 0))
        header.columnconfigure(1, weight=1)

        ctk.CTkLabel(
            header,
            text="Tag Editor",
            font=self._font_heading,
            text_color=C_TEXT,
        ).grid(row=0, column=0, sticky="w")

        self._selected_label = ctk.CTkLabel(
            header,
            text="No file selected",
            font=self._font_xsmall,
            text_color=C_MUTED,
            anchor="e",
        )
        self._selected_label.grid(row=0, column=1, sticky="e")

        editor_body = ctk.CTkFrame(panel, fg_color="transparent")
        editor_body.grid(row=1, column=0, sticky="nsew")
        editor_body.rowconfigure(0, weight=1)
        editor_body.columnconfigure(0, weight=1)

        self._entries: Dict[str, ctk.CTkEntry] = {}
        self._build_fields(editor_body)

    def _build_fields(self, parent: ctk.CTkFrame) -> None:
        content = ctk.CTkFrame(parent, fg_color="transparent")
        content.pack(fill="both", expand=True, padx=16, pady=(10, 0))
        content.rowconfigure(1, weight=1)
        content.columnconfigure(0, weight=3, uniform="editor")
        content.columnconfigure(1, weight=2, uniform="editor")

        fields_container = ctk.CTkFrame(content, fg_color="transparent")
        fields_container.grid(row=0, column=0, rowspan=2, sticky="nsew", padx=(0, 12))

        self._build_rename_row(fields_container)

        for group in FIELD_LAYOUT:
            row = ctk.CTkFrame(fields_container, fg_color="transparent")
            row.pack(fill="x", pady=(0, 8))

            for column_index, (_, _, span) in enumerate(group):
                row.columnconfigure(column_index, weight=span, uniform="fields")

            for column_index, (field_name, label, _) in enumerate(group):
                field_frame = ctk.CTkFrame(row, fg_color="transparent")
                field_frame.grid(
                    row=0,
                    column=column_index,
                    sticky="ew",
                    padx=(0, 8) if column_index < len(group) - 1 else (0, 0),
                )

                if field_name == "title":
                    self._build_title_action(field_frame)
                else:
                    ctk.CTkLabel(
                        field_frame,
                        text=label,
                        font=self._font_xsmall,
                        text_color=C_MUTED,
                        anchor="w",
                    ).pack(anchor="w", pady=(0, 4))

                entry = ctk.CTkEntry(
                    field_frame,
                    font=self._font,
                    fg_color=C_SURFACE_ALT,
                    border_color=C_BORDER,
                    text_color=C_TEXT,
                    placeholder_text_color=C_MUTED,
                    height=38,
                    corner_radius=8,
                )
                entry.pack(fill="x")
                self._entries[field_name] = entry

        self._build_cover_panel(content)

        action_bar = ctk.CTkFrame(parent, fg_color="transparent")
        action_bar.pack(fill="x", padx=16, pady=(16, 16), side="bottom")
        action_bar.columnconfigure(0, weight=3)
        action_bar.columnconfigure(1, weight=2)

        fill_button = ctk.CTkButton(
            action_bar,
            text="Fill Title from Filename",
            font=self._font_small,
            fg_color="transparent",
            hover_color=C_SURFACE_ALT,
            text_color=C_MUTED,
            border_width=1,
            border_color=C_BORDER,
            height=42,
            corner_radius=8,
            command=self._fill_titles,
        )
        fill_button.grid(row=0, column=0, sticky="ew", padx=(0, 8))

        self._save_button = ctk.CTkButton(
            action_bar,
            text="Save Selected Files",
            font=self._font_heading,
            fg_color=C_SUCCESS,
            hover_color=C_SUCCESS_HOVER,
            text_color=C_ON_ACCENT,
            height=42,
            corner_radius=8,
            command=self._save,
        )
        self._save_button.grid(row=0, column=1, sticky="ew")
        self._job_buttons += [fill_button, self._save_button]

    def _build_rename_row(self, parent: ctk.CTkFrame) -> None:
        row = ctk.CTkFrame(parent, fg_color="transparent")
        row.pack(fill="x", pady=(0, 8))
        row.columnconfigure(0, weight=1)
        row.columnconfigure(1, weight=0)

        field_frame = ctk.CTkFrame(row, fg_color="transparent")
        field_frame.grid(row=0, column=0, sticky="ew", padx=(0, 8))

        ctk.CTkLabel(
            field_frame,
            text="Rename",
            font=self._font_xsmall,
            text_color=C_MUTED,
            anchor="w",
        ).pack(anchor="w", pady=(0, 4))

        self._rename_entry = ctk.CTkEntry(
            field_frame,
            font=self._font,
            fg_color=C_SURFACE_ALT,
            border_color=C_BORDER,
            text_color=C_TEXT,
            placeholder_text="New filename without .mp3",
            placeholder_text_color=C_MUTED,
            height=38,
            corner_radius=8,
        )
        self._rename_entry.pack(fill="x")

        rename_button = ctk.CTkButton(
            row,
            text="Rename File",
            font=self._font_small,
            fg_color="transparent",
            hover_color=C_SURFACE_ALT,
            text_color=C_MUTED,
            border_width=1,
            border_color=C_BORDER,
            height=38,
            width=112,
            corner_radius=8,
            command=self._rename_selected_file,
        )
        rename_button.grid(row=0, column=1, sticky="se")
        self._job_buttons.append(rename_button)

    def _build_title_action(self, parent: ctk.CTkFrame) -> None:
        label_row = ctk.CTkFrame(parent, fg_color="transparent")
        label_row.pack(fill="x", pady=(0, 4))
        label_row.columnconfigure(0, weight=1)

        ctk.CTkLabel(
            label_row,
            text="Title",
            font=self._font_xsmall,
            text_color=C_MUTED,
            anchor="w",
        ).grid(row=0, column=0, sticky="w")

        ctk.CTkButton(
            label_row,
            text="Use Rename",
            font=self._font_xsmall,
            fg_color="transparent",
            hover_color=C_SURFACE_ALT,
            text_color=C_ACCENT,
            border_width=1,
            border_color=C_BORDER,
            height=24,
            width=92,
            corner_radius=7,
            command=self._use_rename_as_title,
        ).grid(row=0, column=1, sticky="e")

    def _build_cover_panel(self, parent: ctk.CTkFrame) -> None:
        cover_panel = ctk.CTkFrame(
            parent,
            fg_color=C_SURFACE_ALT,
            border_width=1,
            border_color=C_BORDER,
            corner_radius=12,
        )
        cover_panel.grid(row=0, column=1, sticky="nsew")
        cover_panel.grid_columnconfigure(0, weight=1)
        cover_panel.grid_rowconfigure(1, weight=1)

        ctk.CTkLabel(
            cover_panel,
            text="Cover Art",
            font=self._font_heading,
            text_color=C_TEXT,
        ).grid(row=0, column=0, sticky="w", padx=14, pady=(14, 4))

        preview_shell = ctk.CTkFrame(
            cover_panel,
            fg_color=C_SURFACE,
            corner_radius=12,
            border_width=1,
            border_color=C_BORDER,
        )
        preview_shell.grid(row=1, column=0, sticky="nsew", padx=14, pady=(0, 10))
        preview_shell.grid_columnconfigure(0, weight=1)
        preview_shell.grid_rowconfigure(0, weight=1)
        preview_shell.grid_propagate(False)
        preview_shell.configure(width=220, height=220)

        self._cover_preview = ctk.CTkLabel(
            preview_shell,
            text="No cover art",
            font=self._font_small,
            text_color=C_MUTED,
            justify="center",
        )
        self._cover_preview.grid(row=0, column=0, sticky="nsew", padx=12, pady=12)

        self._cover_state_var = tk.StringVar(value="Current file has no embedded cover")
        self._cover_hint_var = tk.StringVar(value="Choose a JPG or PNG image to apply")

        ctk.CTkLabel(
            cover_panel,
            textvariable=self._cover_state_var,
            font=self._font_small,
            text_color=C_TEXT,
            anchor="w",
            justify="left",
            wraplength=220,
        ).grid(row=2, column=0, sticky="ew", padx=14)

        ctk.CTkLabel(
            cover_panel,
            textvariable=self._cover_hint_var,
            font=self._font_xsmall,
            text_color=C_MUTED,
            anchor="w",
            justify="left",
            wraplength=220,
        ).grid(row=3, column=0, sticky="ew", padx=14, pady=(4, 10))

        button_bar = ctk.CTkFrame(cover_panel, fg_color="transparent")
        button_bar.grid(row=4, column=0, sticky="ew", padx=14, pady=(0, 14))
        button_bar.columnconfigure(0, weight=1)
        button_bar.columnconfigure(1, weight=1)

        ctk.CTkButton(
            button_bar,
            text="Choose Image",
            font=self._font_small,
            fg_color="transparent",
            hover_color=C_SURFACE,
            text_color=C_MUTED,
            border_width=1,
            border_color=C_BORDER,
            height=38,
            corner_radius=8,
            command=self._choose_cover_image,
        ).grid(row=0, column=0, sticky="ew", padx=(0, 6), pady=(0, 8))

        ctk.CTkButton(
            button_bar,
            text="Clear Pending",
            font=self._font_small,
            fg_color="transparent",
            hover_color=C_SURFACE,
            text_color=C_MUTED,
            border_width=1,
            border_color=C_BORDER,
            height=38,
            corner_radius=8,
            command=self._clear_pending_cover,
        ).grid(row=0, column=1, sticky="ew", padx=(6, 0), pady=(0, 8))

        apply_button = ctk.CTkButton(
            button_bar,
            text="Apply Cover",
            font=self._font_small,
            fg_color=C_ACCENT,
            hover_color=C_ACCENT_HOVER,
            text_color=C_ON_ACCENT,
            height=40,
            corner_radius=8,
            command=self._apply_cover,
        )
        apply_button.grid(row=1, column=0, sticky="ew", padx=(0, 6))

        remove_button = ctk.CTkButton(
            button_bar,
            text="Remove Cover",
            font=self._font_small,
            fg_color="transparent",
            hover_color=C_SURFACE,
            text_color=C_MUTED,
            border_width=1,
            border_color=C_BORDER,
            height=40,
            corner_radius=8,
            command=self._remove_cover,
        )
        remove_button.grid(row=1, column=1, sticky="ew", padx=(6, 0))
        self._job_buttons += [apply_button, remove_button]

    def _build_status_bar(self) -> None:
        ctk.CTkFrame(self, height=1, fg_color=C_BORDER, corner_radius=0).pack(
            fill="x", side="bottom"
        )

        bar = ctk.CTkFrame(self, height=34, corner_radius=0, fg_color=C_SURFACE)
        bar.pack(fill="x", side="bottom")
        bar.pack_propagate(False)

        self._status_dot = ctk.CTkFrame(
            bar, width=8, height=8, corner_radius=4, fg_color=C_DOT_OK
        )
        self._status_dot.pack(side="left", padx=(14, 8))
        self._status_dot.pack_propagate(False)

        self._status_var = tk.StringVar(value="Ready")
        ctk.CTkLabel(
            bar,
            textvariable=self._status_var,
            font=self._font_small,
            text_color=C_MUTED,
            anchor="w",
        ).pack(side="left", fill="x", expand=True)

        self._count_label = ctk.CTkLabel(
            bar,
            text="",
            font=self._font_xsmall,
            text_color=C_MUTED,
            anchor="e",
        )
        self._count_label.pack(side="right", padx=(0, 14))

        # Shown only while a bulk action runs (see _set_job_controls).
        self._cancel_button = ctk.CTkButton(
            bar,
            text="Cancel",
            font=self._font_xsmall,
            fg_color="transparent",
            hover_color=C_SURFACE_ALT,
            text_color=C_MUTED,
            border_width=1,
            border_color=C_BORDER,
            width=72,
            height=24,
            corner_radius=7,
            command=self._cancel_job,
        )

    def _pick_folder(self) -> None:
        folder = self._ask_directory()
        if not folder:
            return

        self._folder_path = folder
        self._path_label.configure(text=self._shorten_path(folder))
        self._load_folder(folder)

    def _ask_directory(self) -> str:
        """Open the folder picker, guarding against the intermittent Windows
        'Unspecified error' from the native shell directory dialog.

        Passing an explicit parent window and a valid initial directory avoids
        the most common triggers; a single retry covers transient COM/shell
        races. On repeated failure we surface a status message instead of
        crashing the app with an unhandled TclError.
        """
        initial_dir = self._folder_path or os.path.expanduser("~")
        last_error: Optional[tk.TclError] = None
        for _attempt in range(2):
            try:
                return filedialog.askdirectory(
                    parent=self,
                    title="Select folder with MP3 files",
                    initialdir=initial_dir,
                    mustexist=True,
                )
            except tk.TclError as exc:
                last_error = exc
        self._set_status(
            f"Could not open the folder dialog ({last_error}). Please try again.",
            state="error",
        )
        return ""

    def _shorten_path(self, path: str) -> str:
        if len(path) <= 72:
            return path
        return "..." + path[-69:]

    # ---- background work ---------------------------------------------------

    def _post(self, callback: Callable[[], None]) -> None:
        """Run a callback on the Tk main thread. For use from background threads."""
        try:
            self.after(0, callback)
        except (RuntimeError, tk.TclError):
            pass  # the window is already gone

    def _run_bg(
        self,
        work: Callable[[], Any],
        done: Callable[[Any], None],
        failed: Callable[[Exception], None],
    ) -> None:
        """Run ``work`` on a daemon thread, then ``done(result)`` on the main thread.

        ``work`` must not touch Tk. If it raises, ``failed(error)`` runs instead.
        """

        def runner() -> None:
            try:
                result = work()
            except Exception as exc:
                error = exc  # `exc` itself is unset when this block ends
                self._post(lambda: failed(error))
            else:
                self._post(lambda: done(result))

        threading.Thread(target=runner, daemon=True).start()

    def _start_job(
        self,
        label: str,
        total: int,
        work: Callable[[Callable[[int, int], None], threading.Event], Any],
        done: Callable[[Any, bool], None],
        *,
        error_prefix: str,
    ) -> None:
        """Run a bulk action: progress in the status bar, Cancel, one at a time.

        ``work(progress, cancel)`` runs in the background; ``done(result, canceled)``
        runs on the main thread. The buttons that start a job stay disabled meanwhile, so
        two jobs never write at the same time.
        """
        if self._job is not None:
            return
        job = _Job(label, total)
        self._job = job
        self._set_job_controls(running=True, can_cancel=total > 1)
        self._poll_job(job)

        def finish(report: Callable[[], None], *, failed: bool) -> None:
            self._job = None
            if self._closing and not failed:
                self.destroy()
                return
            self._closing = False  # stay open to show what went wrong
            self._set_job_controls(running=False)
            report()

        self._run_bg(
            lambda: work(job.progress, job.cancel),
            lambda result: finish(
                lambda: done(result, job.cancel.is_set()),
                failed=isinstance(result, BulkResult) and bool(result.errors),
            ),
            lambda error: finish(
                lambda: self._set_status(f"{error_prefix}: {error}", state="error"),
                failed=True,
            ),
        )

    def _poll_job(self, job: _Job) -> None:
        if self._job is not job or self._closing:
            return
        self._set_status(job.status_text(), state="busy")
        self.after(_JOB_POLL_MS, self._poll_job, job)

    def _set_job_controls(self, *, running: bool, can_cancel: bool = False) -> None:
        for button in self._job_buttons:
            button.configure(state="disabled" if running else "normal")
        if can_cancel:
            self._cancel_button.pack(side="right", padx=(0, 10), before=self._count_label)
        else:
            self._cancel_button.pack_forget()

    def _cancel_job(self) -> None:
        if self._job is not None:
            self._job.cancel.set()
            self._set_status(self._job.status_text(), state="busy")

    def _on_close(self) -> None:
        """Close the window, but never in the middle of writing an MP3 file.

        If a write failed, the window stays open with the error; closing again closes it.
        """
        if self._job is None:
            self.destroy()
            return
        self._closing = True
        self._job.cancel.set()
        self._set_status("Finishing the current file before closing...", state="busy")

    @staticmethod
    def _bulk_message(done_text: str, result: BulkResult, canceled: bool) -> str:
        parts = [done_text]
        if result.unchanged:
            parts[0] += f", unchanged {len(result.unchanged):,}"
        if result.errors:
            path, reason = result.errors[0]
            parts.append(
                f"{len(result.errors):,} error(s), first: {os.path.basename(path)}: {reason}"
            )
        if canceled:
            parts.append(f"canceled, {len(result.skipped):,} not started")
        return " | ".join(parts)

    def _after_write(self, result: BulkResult) -> None:
        """Forget what was cached about written files and re-read the selected one."""
        for path in result.written:
            self._baselines.pop(path, None)
        if self._selected_file in result.written:
            self._request_selection()

    # ---- loading a folder --------------------------------------------------

    def _load_folder(self, folder: str) -> None:
        # A newer load supersedes the one in progress.
        self._cancel_load.set()
        cancel_event = threading.Event()
        self._cancel_load = cancel_event

        # Clear the model immediately; the view keeps its recycled rows.
        self._set_tree(_TreeIndex([]))
        self._file_drafts.clear()
        self._baselines.clear()
        self._selected_file = None
        self._selection_request = None  # ignore a file that is still being read
        self._form_path = None
        self._drop_pending_cover()
        self._set_text(self._selected_label, "No file selected")
        self._search_var.set("")
        if self._search_job is not None:
            self.after_cancel(self._search_job)
            self._search_job = None
        self._refresh_tree(reset_scroll=True)
        self._clear_form()
        self._show_current_cover(None)

        found = [0]
        self._loading_overlay.show(lambda: found[0])
        self._set_status("กำลังโหลดไฟล์...", state="busy")

        def report(count: int) -> None:
            found[0] = count

        def work() -> _TreeIndex:
            return _TreeIndex(
                list_mp3_tree(folder, cancel=cancel_event, progress=report)
            )

        def done(index: _TreeIndex) -> None:
            if cancel_event.is_set():
                return
            self._loading_overlay.hide()
            if not index.entries:
                self._set_status("No MP3 files found in this folder", state="error")
                return
            self._set_tree(index)
            self._refresh_tree(reset_scroll=True)
            self._set_status(
                f"Loaded {len(self._file_entries)} MP3 files from subfolders",
                state="ok",
            )
            self._on_file_select(self._file_entries[0].path)

        def failed(error: Exception) -> None:
            if cancel_event.is_set():
                return
            self._loading_overlay.hide()
            self._set_status(f"Error loading folder: {error}", state="error")

        self._run_bg(work, done, failed)

    # ---- tree model --------------------------------------------------------

    def _set_tree(self, index: _TreeIndex) -> None:
        """Install a scan result. Files start checked, folders start expanded."""
        self._index = index
        self._tree_entries = index.entries
        self._file_entries = index.files()
        self._checked = dict.fromkeys(index.file_index, True)
        self._checked_counts = list(index.file_count)
        self._checked_total = len(self._file_entries)
        self._expanded = dict.fromkeys(index.folder_index, True)

    def _on_row_check(self, index: int, checked: bool) -> None:
        """A checkbox was toggled in the tree view (folder or file)."""
        entry = self._tree_entries[index]
        if entry.kind == "folder":
            before = self._checked_counts[index]
            for i in range(index, self._index.subtree_end[index]):
                if self._index.is_file[i]:
                    self._checked[self._tree_entries[i].path] = checked
                else:
                    self._checked_counts[i] = self._index.file_count[i] if checked else 0
            self._add_checked(index, self._checked_counts[index] - before)
            self._tree.refresh_visible()
            total = self._index.file_count[index]
            action = "Selected" if checked else "Deselected"
            self._set_status(f"{action} {total} files in {entry.name}", state="ok")
        elif self._checked[entry.path] != checked:
            self._checked[entry.path] = checked
            changed = self._add_checked(index, 1 if checked else -1)
            self._tree.refresh_rows([index, *changed])
        self._update_counts()

    def _add_checked(self, index: int, difference: int) -> List[int]:
        """Adjust the checked totals above an entry; returns the folders changed."""
        ancestors = self._index.ancestors(index)
        for folder in ancestors:
            self._checked_counts[folder] += difference
        self._checked_total += difference
        return ancestors

    def _on_row_click(self, index: int) -> None:
        """A row was clicked: folders expand/collapse, files get selected."""
        entry = self._tree_entries[index]
        if entry.kind == "folder":
            self._expanded[entry.relative_path] = not self._expanded[entry.relative_path]
            self._refresh_tree()
        else:
            self._on_file_select(entry.path)

    # ---- selecting a file --------------------------------------------------

    def _on_file_select(self, path: str) -> None:
        self._store_current_file_draft()

        previous, self._selected_file = self._selected_file, path
        self._form_path = None  # the form shows another file until this one is read
        index = self._index.file_index[path]
        rows = [index]
        if previous is not None:
            rows.append(self._index.file_index[previous])
        self._tree.refresh_rows(rows)
        relative_path = self._tree_entries[index].relative_path
        self._set_text(self._selected_label, relative_path.replace("\\", " / "))
        self._request_selection()
        self.after(_LOADING_HINT_MS, self._show_loading_hint, self._selection_request)
        self._tree.scroll_to(index)

    def _show_loading_hint(self, request: Tuple[str, Optional[_Baseline]]) -> None:
        if request is self._selection_request and self._form_path is None:
            self._set_form_enabled(False)  # typing now would be lost
            self._set_status("Loading tags...", state="busy")

    def _request_selection(self) -> None:
        """Read the selected file in the background, replacing any older request."""
        path = self._selected_file
        self._selection_request = (path, self._baselines.get(path))
        self._select_worker.submit(self._selection_request)

    def _run_selection(self, request: Tuple[str, Optional[_Baseline]]) -> None:
        """Select worker thread: read one file, then show it if it is still wanted."""
        path, baseline = request
        try:
            baseline, thumb = self._read_selection(path, baseline)
        except Exception as exc:
            message = f"Could not read {os.path.basename(path)}: {exc}"
            self._post(lambda: self._selection_failed(request, message))
            return
        self._post(lambda: self._show_selection(request, baseline, thumb))

    def _read_selection(
        self, path: str, known: Optional[_Baseline]
    ) -> Tuple[_Baseline, Optional["Image.Image"]]:
        """Tags and cover thumbnail of a file. An unchanged known file is not parsed."""
        if known is not None and known.stamp and file_stamp(path) == known.stamp:
            if known.cover is None:
                return known, None
            found, thumb = self._thumbs.lookup(known.cover[1])
            if found:
                return known, thumb

        tags, cover, stamp = load_tags_and_cover(path)
        if cover is None:
            return _Baseline(tags, None, stamp), None
        key, thumb = self._thumbs.add(cover.data)
        return _Baseline(tags, (cover.mime, key), stamp), thumb

    def _show_selection(
        self,
        request: Tuple[str, Optional[_Baseline]],
        baseline: _Baseline,
        thumb: Optional["Image.Image"],
    ) -> None:
        if request is not self._selection_request:
            return  # another file was selected meanwhile
        path = request[0]
        self._baselines[path] = baseline
        # After a bulk action the form is already loaded and may hold newer typing.
        if self._form_path != path:
            self._fill_form(self._file_drafts.get(path) or baseline.tags)
            self._set_rename_value(path)
            self._form_path = path
            if self._job is None:
                self._set_status(os.path.basename(path), state="ok")
        self._selected_cover = (
            _CoverView(baseline.cover[0], thumb) if baseline.cover else None
        )
        self._show_cover()

    def _selection_failed(
        self, request: Tuple[str, Optional[_Baseline]], message: str
    ) -> None:
        if request is not self._selection_request:
            return
        if self._form_path is None:
            self._clear_form()  # it still showed the previous file
            self._selected_cover = None
            self._show_cover()
            self._set_form_enabled(False)
        self._set_status(message, state="error")

    def _set_form_enabled(self, enabled: bool) -> None:
        if enabled == self._form_enabled:
            return
        self._form_enabled = enabled
        for entry in (*self._entries.values(), self._rename_entry):
            if entry is not None:
                entry.configure(state="normal" if enabled else "disabled")

    def _clear_form(self) -> None:
        self._set_form_enabled(True)  # a disabled entry ignores every change
        for entry in self._entries.values():
            entry.delete(0, "end")
        if self._rename_entry is not None:
            self._rename_entry.delete(0, "end")

    def _fill_form(self, tags: Dict[str, str]) -> None:
        self._set_form_enabled(True)
        for field_name, entry in self._entries.items():
            entry.delete(0, "end")
            value = tags.get(field_name, "")
            if value:
                entry.insert(0, value)

    def _store_current_file_draft(self) -> None:
        """Keep the form as its file's draft, if it differs from what is on disk."""
        path = self._form_path
        if path is None:
            return
        form = self._form_data()
        baseline = self._baselines.get(path)
        if baseline is None or form != baseline.tags:
            self._file_drafts[path] = form
        elif self._job is None:
            self._file_drafts.pop(path, None)
        elif path in self._file_drafts:
            # The running job may be writing the older draft, so this one still counts.
            self._file_drafts[path] = form

    def _set_rename_value(self, file_path: Optional[str]) -> None:
        if self._rename_entry is None:
            return

        self._rename_entry.delete(0, "end")
        if not file_path:
            return

        self._rename_entry.insert(0, os.path.splitext(os.path.basename(file_path))[0])

    def _use_rename_as_title(self) -> None:
        if self._rename_entry is None or self._form_path != self._selected_file:
            return

        rename_value = self._rename_entry.get().strip()
        if not rename_value:
            self._set_status("Enter a rename value first", state="error")
            return

        self._set_title(rename_value)
        self._store_current_file_draft()
        self._set_status("Copied Rename value to Title", state="ok")

    def _set_title(self, title: str) -> None:
        title_entry = self._entries["title"]
        title_entry.delete(0, "end")
        title_entry.insert(0, title)

    # ---- cover panel -------------------------------------------------------

    def _choose_cover_image(self) -> None:
        image_path = filedialog.askopenfilename(
            title="Choose cover image",
            filetypes=[
                ("Image files", "*.jpg;*.jpeg;*.png"),
                ("JPEG", "*.jpg;*.jpeg"),
                ("PNG", "*.png"),
            ],
        )
        if image_path:
            self._set_pending_cover(image_path)

    def _set_pending_cover(self, image_path: str) -> None:
        """Decode the chosen image once; the thumbnail is reused while it is pending."""
        name = os.path.basename(image_path)
        self._drop_pending_cover()  # Apply must not use the previous choice meanwhile
        request = self._pending_request = object()

        def work() -> Optional["Image.Image"]:
            with open(image_path, "rb") as image_file:
                return self._thumbs.add(image_file.read())[1]

        def done(thumb: Optional["Image.Image"]) -> None:
            if request is not self._pending_request:
                return  # cleared, or another image was chosen
            self._pending_cover_path = image_path
            self._pending_cover = _CoverView(name, thumb)
            self._show_cover()
            self._set_status(
                f"Selected cover image {name} for the checked files", state="ok"
            )

        def failed(error: Exception) -> None:
            if request is not self._pending_request:
                return
            self._show_cover()
            self._set_status(
                f"Could not read selected cover image: {error}", state="error"
            )

        self._run_bg(work, done, failed)

    def _drop_pending_cover(self) -> None:
        self._pending_request = None
        self._pending_cover_path = None
        self._pending_cover = None

    def _clear_pending_cover(self) -> None:
        self._drop_pending_cover()
        self._show_cover()
        self._set_status("Cleared pending cover image", state="ok")

    def _show_cover(self) -> None:
        """Show the image waiting to be applied, or else the selected file's cover."""
        if self._pending_cover is None:
            self._show_current_cover(self._selected_cover)
            return
        self._cover_state_var.set("Selected image ready to apply")
        self._cover_hint_var.set(self._pending_cover.label)
        self._update_cover_preview(
            self._pending_cover.thumb, fallback_text="Selected cover image"
        )

    def _show_current_cover(self, cover: Optional[_CoverView]) -> None:
        self._selected_cover = cover
        if cover is None:
            self._cover_state_var.set("Current file has no embedded cover")
            self._cover_hint_var.set("Choose a JPG or PNG image to apply")
            self._clear_cover_preview("No cover art")
            return

        self._cover_state_var.set("Embedded cover art found")
        self._cover_hint_var.set(cover.label)
        self._update_cover_preview(cover.thumb, fallback_text="Embedded cover art")

    def _clear_cover_preview(self, text: str) -> None:
        self._cover_preview_photo = None
        self._cover_preview._text = text
        self._cover_preview._image = None
        self._cover_preview._label.configure(image="", text=text)

    def _update_cover_preview(
        self, thumb: Optional["Image.Image"], fallback_text: str
    ) -> None:
        if ImageTk is None:
            self._clear_cover_preview(f"{fallback_text}\nInstall Pillow for preview")
            return
        if thumb is None:
            self._clear_cover_preview(fallback_text)
            return

        self._cover_preview_photo = ImageTk.PhotoImage(thumb)
        self._cover_preview._text = ""
        self._cover_preview._image = self._cover_preview_photo
        self._cover_preview._label.configure(image=self._cover_preview_photo, text="")

    def _form_data(self) -> Dict[str, str]:
        return {
            field_name: self._entries[field_name].get().strip() for field_name in FIELDS
        }

    def _confirm_rename(self, current_path: str, new_name: str) -> bool:
        dialog = _ConfirmDialog(
            self,
            title="Confirm Rename",
            message="Rename the selected MP3 file?",
            details=[
                f"Current: {os.path.basename(current_path)}",
                f"New name: {new_name}.mp3",
            ],
            confirm_text="Rename",
            cancel_text="Cancel",
            font=self._font_small,
            heading_font=self._font_heading,
        )
        return dialog.show()

    def _confirm_save(self, paths: List[str], drafts: Dict[str, Dict[str, str]]) -> bool:
        non_empty_fields = set()
        for draft in drafts.values():
            for key, value in draft.items():
                if value:
                    non_empty_fields.add(FIELD_LABELS[key])

        field_names = ", ".join(sorted(non_empty_fields)) if non_empty_fields else "No filled tag fields"
        lines = [
            "Mode: Save each file with its own current draft.",
            f"Fields found across selected files: {field_names}",
        ]

        if len(paths) > 1:
            lines.append("Current screen values will not be copied to every file automatically.")

        dialog = _ConfirmDialog(
            self,
            title="Confirm Save",
            message=f"Save tags to {len(paths)} selected file(s)?",
            details=lines,
            confirm_text="Save",
            cancel_text="Cancel",
            font=self._font_small,
            heading_font=self._font_heading,
        )
        return dialog.show()

    def _toggle_all(self) -> None:
        if not self._file_entries:
            self._set_status("No files available to select", state="error")
            return

        total = len(self._file_entries)
        should_check = self._checked_total != total
        self._checked = dict.fromkeys(self._checked, should_check)
        if should_check:
            self._checked_counts = list(self._index.file_count)
            self._checked_total = total
        else:
            self._checked_counts = [0] * len(self._tree_entries)
            self._checked_total = 0

        self._tree.refresh_visible()
        self._update_counts()
        action = "Selected" if should_check else "Deselected"
        self._set_status(f"{action} {total} files", state="ok")

    # ---- rename ------------------------------------------------------------

    def _rename_selected_file(self) -> None:
        self._store_current_file_draft()
        if not self._selected_file:
            self._set_status("Select a file before renaming", state="error")
            return
        if self._rename_entry is None or self._job is not None:
            return
        if self._form_path != self._selected_file:
            self._set_status("Wait until the file has loaded", state="busy")
            return  # the rename box still shows the previous file's name

        new_name = self._rename_entry.get().strip()
        if not new_name:
            self._set_status("Enter a new filename before renaming", state="error")
            return

        old_path = self._selected_file
        if new_name == os.path.splitext(os.path.basename(old_path))[0]:
            self._set_status("Filename is unchanged", state="ok")
            return

        if not self._confirm_rename(old_path, new_name):
            self._set_status("Rename canceled", state="ok")
            return

        def done(new_path: str, _canceled: bool) -> None:
            if new_path != old_path:
                self._move_file_in_model(old_path, new_path)
            self._set_status(
                f"Renamed file to {os.path.basename(new_path)}", state="ok"
            )

        self._start_job(
            "Renaming file",
            1,
            lambda _progress, _cancel: rename_mp3_file(old_path, new_name),
            done,
            error_prefix="Could not rename file",
        )

    def _move_file_in_model(self, old_path: str, new_path: str) -> None:
        """Follow a rename on disk: every per-file state moves to the new path."""
        index = self._index.rename_file(old_path, new_path)
        self._file_entries = self._index.files()
        self._checked[new_path] = self._checked.pop(old_path)
        for per_file in (self._file_drafts, self._baselines):
            if old_path in per_file:
                per_file[new_path] = per_file.pop(old_path)

        if self._selected_file == old_path:
            self._selected_file = new_path
            relative_path = self._tree_entries[index].relative_path
            self._set_text(self._selected_label, relative_path.replace("\\", " / "))
            if self._form_path == old_path:
                self._form_path = new_path
                self._set_rename_value(new_path)
            self._request_selection()
        self._refresh_tree()
        if self._selected_file == new_path:
            self._tree.scroll_to(index)

    def _checked_paths(self) -> List[str]:
        return [e.path for e in self._file_entries if self._checked[e.path]]

    # ---- tree view ---------------------------------------------------------

    def _schedule_tree_filter(self) -> None:
        """Debounce filter input so visibility recomputes once typing settles."""
        if self._search_job is not None:
            self.after_cancel(self._search_job)
        self._search_job = self.after(_SEARCH_DEBOUNCE_MS, self._run_tree_filter)

    def _run_tree_filter(self) -> None:
        self._search_job = None
        self._refresh_tree()

    def _refresh_tree(self, *, reset_scroll: bool = False) -> None:
        """Recompute the flattened visible-row list and hand it to the view.

        This is the single entry point that turns the data model (expanded /
        collapsed folders + the search filter) into the ordered list of rows the
        virtualized view renders.
        """
        self._recompute_visible()
        self._tree.set_items(self._visible_rows, reset=reset_scroll)
        self._update_counts()

    def _recompute_visible(self) -> None:
        query = self._search_var.get().strip().lower()
        if query:
            self._visible_rows, self._matching_files = self._index.matching_rows(query)
        else:
            self._matching_files = None
            self._visible_rows = self._index.visible_rows(
                self._index.folder_index[relative_path]
                for relative_path, expanded in self._expanded.items()
                if not expanded
            )

    def _bind_tree_row(self, index: int) -> _RowPaint:
        """View callback: what the row of this entry looks like right now.

        This is the only place that turns the model into something visible. The view
        keeps no state of its own, which is what lets it recycle rows during scroll.
        """
        entry = self._tree_entries[index]
        indent = 14 + entry.depth * 20
        if entry.kind == "folder":
            total = self._index.file_count[index]
            checked = self._checked_counts[index]
            if checked == 0:
                count_color = C_MUTED
            elif checked == total:
                count_color = C_TEXT
            else:
                count_color = C_ACCENT
            return _RowPaint(
                is_folder=True,
                indent=indent,
                checked=checked == total,
                arrow="▾" if self._expanded[entry.relative_path] else "▸",
                name=entry.name,
                count_text=f"{checked}/{total}",
                count_color=count_color,
                active=False,
            )
        return _RowPaint(
            is_folder=False,
            indent=indent,
            checked=self._checked[entry.path],
            arrow="",
            name=entry.name,
            count_text="",
            count_color=C_MUTED,
            active=entry.path == self._selected_file,
        )

    def _update_counts(self) -> None:
        total_files = len(self._file_entries)
        checked_files = self._checked_total

        if self._matching_files is None:
            badge_text = f"{total_files} files"
        else:
            badge_text = f"{self._matching_files}/{total_files} files"

        self._set_text(self._tree_badge, badge_text)
        self._set_text(self._count_label, f"{checked_files} selected" if total_files else "")
        self._set_text(
            self._save_button,
            f"Save Selected Files ({checked_files})"
            if checked_files
            else "Save Selected Files",
        )
        self._set_text(
            self._select_all_button,
            "Deselect All"
            if total_files and checked_files == total_files
            else "Select All",
        )

    # ---- bulk actions ------------------------------------------------------

    def _checked_paths_for_job(self) -> List[str]:
        """Paths for a bulk action; empty (with a status message) if it cannot start."""
        if self._job is not None:
            return []
        paths = self._checked_paths()
        if not paths:
            self._set_status("No files selected", state="error")
        return paths

    def _fill_titles(self) -> None:
        paths = self._checked_paths_for_job()
        if not paths:
            return

        self._store_current_file_draft()
        titles_before = {path: draft["title"] for path, draft in self._file_drafts.items()}

        def title_before(path: str) -> Optional[str]:
            baseline = self._baselines.get(path)
            return titles_before.get(path, baseline.tags["title"] if baseline else None)

        def done(result: BulkResult, canceled: bool) -> None:
            self._store_current_file_draft()
            # Files without a draft need nothing: their new title is on disk.
            for path in result.written + result.unchanged:
                title = build_title_from_filename(os.path.basename(path))
                draft = self._file_drafts.get(path)
                if draft is not None:
                    if draft["title"] != title_before(path):
                        continue  # typed after the job started
                    draft["title"] = title
                if path == self._form_path:
                    self._set_title(title)
            self._after_write(result)
            self._set_status(
                self._bulk_message(
                    f"Filled {len(result.written):,} title(s) from filename",
                    result,
                    canceled,
                ),
                state="error" if result.errors else "ok",
            )

        self._start_job(
            "Filling titles",
            len(paths),
            lambda progress, cancel: fill_titles_bulk(
                paths, progress=progress, cancel=cancel
            ),
            done,
            error_prefix="Could not fill titles",
        )

    def _apply_cover(self) -> None:
        paths = self._checked_paths_for_job()
        if not paths:
            return
        image_path = self._pending_cover_path
        if not image_path:
            self._set_status("Choose a cover image before applying", state="error")
            return

        def done(result: BulkResult, canceled: bool) -> None:
            if not canceled and self._pending_cover_path == image_path:
                self._drop_pending_cover()
            self._show_cover()
            self._after_write(result)
            self._set_status(
                self._bulk_message(
                    f"Applied cover art to {len(result.written):,} file(s)",
                    result,
                    canceled,
                ),
                state="error" if result.errors else "ok",
            )

        self._start_job(
            "Applying cover",
            len(paths),
            lambda progress, cancel: apply_cover_bulk(
                paths, image_path, progress=progress, cancel=cancel
            ),
            done,
            error_prefix="Could not apply cover image",
        )

    def _remove_cover(self) -> None:
        paths = self._checked_paths_for_job()
        if not paths:
            return

        def done(result: BulkResult, canceled: bool) -> None:
            self._drop_pending_cover()
            self._show_cover()
            self._after_write(result)
            self._set_status(
                self._bulk_message(
                    f"Removed cover art from {len(result.written):,} file(s)",
                    result,
                    canceled,
                ),
                state="error" if result.errors else "ok",
            )

        self._start_job(
            "Removing cover",
            len(paths),
            lambda progress, cancel: remove_cover_bulk(
                paths, progress=progress, cancel=cancel
            ),
            done,
            error_prefix="Could not remove cover art",
        )

    def _save(self) -> None:
        paths = self._checked_paths_for_job()
        if not paths:
            return

        self._store_current_file_draft()
        unread = [path for path in paths if path not in self._file_drafts]
        if not unread:
            self._confirm_and_save(paths, {})
            return

        def done(reads: Dict[str, TagRead], canceled: bool) -> None:
            if canceled:
                self._set_status("Save canceled", state="ok")
            else:
                # Otherwise the last "Reading tags n/total" stays up behind the dialog.
                self._set_status(f"Ready to save {len(paths):,} file(s)", state="ok")
                self._confirm_and_save(paths, reads)

        self._start_job(
            "Reading tags",
            len(unread),
            lambda progress, cancel: read_tags_bulk(
                unread, fast=_FAST_READER_FOR_SAVE, progress=progress, cancel=cancel
            ),
            done,
            error_prefix="Could not read tags",
        )

    def _build_save_drafts(
        self, paths: List[str], reads: Dict[str, TagRead]
    ) -> Dict[str, Dict[str, str]]:
        """Each file's own draft, or its tags as just read from disk. Never reads files."""
        self._store_current_file_draft()

        drafts: Dict[str, Dict[str, str]] = {}
        for path in paths:
            draft = self._file_drafts.get(path)
            if draft is None:
                # A draft undone while the others were being read equals its baseline.
                known = reads.get(path) or self._baselines[path]
                draft = known.tags
            drafts[path] = dict(draft)
        return drafts

    def _confirm_and_save(self, paths: List[str], reads: Dict[str, TagRead]) -> None:
        drafts = self._build_save_drafts(paths, reads)
        if not any(any(draft.values()) for draft in drafts.values()):
            self._set_status(
                "No tag data found to save for the selected files",
                state="error",
            )
            return

        if not self._confirm_save(paths, drafts):
            self._set_status("Save canceled", state="ok")
            return

        def done(result: BulkResult, canceled: bool) -> None:
            for path in result.written + result.unchanged:
                self._release_saved_draft(path, drafts[path])
            self._after_write(result)
            self._set_status(
                self._bulk_message(
                    f"Saved {len(result.written):,} file(s)", result, canceled
                ),
                state="error" if result.errors else "ok",
            )

        self._start_job(
            "Saving",
            len(drafts),
            lambda progress, cancel: save_drafts_bulk(
                drafts, fast=_FAST_READER_FOR_SAVE, progress=progress, cancel=cancel
            ),
            done,
            error_prefix="Could not save",
        )

    def _release_saved_draft(self, path: str, saved: Dict[str, str]) -> None:
        """Drop a draft that Save put on disk completely and that was not edited since."""
        baseline = self._baselines.get(path)
        if baseline is None or self._file_drafts.get(path) != saved:
            return
        # Save never clears a tag: a blanked field is still filled on disk.
        if all(value or not baseline.tags[field] for field, value in saved.items()):
            del self._file_drafts[path]

    def _toggle_mode(self) -> None:
        is_dark = ctk.get_appearance_mode() == "Dark"
        ctk.set_appearance_mode("light" if is_dark else "dark")
        self._mode_button.configure(text="Dark" if is_dark else "Light")

    @staticmethod
    def _set_text(widget, text: str) -> None:
        """Set a widget's text only when it differs, to avoid a needless relayout."""
        if widget.cget("text") != text:
            widget.configure(text=text)

    def _set_status(self, message: str, state: str = "ok") -> None:
        self._status_var.set(message)
        if state != self._status_state:
            self._status_state = state
            dot_color = {
                "ok": C_DOT_OK,
                "busy": C_DOT_BUSY,
                "error": C_DOT_ERROR,
            }.get(state, C_DOT_OK)
            self._status_dot.configure(fg_color=dot_color)


class _RowPaint(NamedTuple):
    """Everything needed to draw one row, computed from the model on demand."""

    is_folder: bool
    indent: int
    checked: bool
    arrow: str
    name: str
    count_text: str
    count_color: Tuple[str, str]
    active: bool


class _PooledRow:
    """Canvas items of one recycled tree row.

    Holds no entry state: ``row`` and ``paint`` only record what the items currently
    show, so that repainting can skip the parts that did not change.
    """

    __slots__ = ("tag", "check", "arrow", "name", "count", "row", "paint")

    def __init__(self, view: tk.Canvas, number: int) -> None:
        self.tag = f"slot{number}"
        self.check = view.create_image(0, 0, anchor="w", tags=self.tag)
        self.arrow = view.create_text(0, 0, tags=self.tag)
        self.name = view.create_text(0, 0, anchor="w", tags=self.tag)
        self.count = view.create_text(0, 0, anchor="e", tags=self.tag)
        self.row = -1
        self.paint: Optional[_RowPaint] = None


class _VirtualTree(ctk.CTkFrame):
    """Virtualized folder-tree view: one ``tk.Canvas`` with recycled rows.

    Only the rows in the viewport have canvas items. With a fixed row height a scroll
    offset maps directly to a range of rows, so the cost of a redraw stays flat whether
    the library has 50 files or 50,000.

    All row STATE (checked / expanded / active / counts) lives in the owner (``App``).
    This view knows the ordered list of visible entry indices and asks ``bind_row`` what
    to paint for each. Everything here is in real pixels, after widget scaling.
    """

    def __init__(
        self,
        master,
        *,
        bind_row: Callable[[int], _RowPaint],
        on_check: Callable[[int, bool], None],
        on_click: Callable[[int], None],
        font: ctk.CTkFont,
        font_bold: ctk.CTkFont,
    ) -> None:
        super().__init__(master, fg_color=C_SURFACE, corner_radius=0)
        self._bind_row = bind_row
        self._on_check_cb = on_check
        self._on_click_cb = on_click
        self._row_font = font
        self._row_font_bold = font_bold

        self._items: Sequence[int] = ()
        self._pool: List[_PooledRow] = []
        self._offset = 0
        self._width = 1
        self._height = 1
        self._active_row = -1
        self._pointer_y: Optional[int] = None
        self._region: Optional[Tuple[int, int]] = None
        self._scroll_span: Optional[Tuple[float, float]] = None
        self._fitted: Dict[Tuple[str, bool, int], str] = {}

        self.grid_rowconfigure(0, weight=1)
        self.grid_columnconfigure(0, weight=1)

        # `_canvas` is taken: CTkFrame draws its own background on it.
        self._view = tk.Canvas(
            self, width=1, height=1, highlightthickness=0, borderwidth=0
        )
        self._view.grid(row=0, column=0, sticky="nsew")
        self._scrollbar = ctk.CTkScrollbar(
            self,
            command=self._on_scrollbar,
            button_color=C_BORDER,
            button_hover_color=C_MUTED,
        )
        self._scrollbar.grid(row=0, column=1, sticky="ns", padx=(2, 0))

        # Row backgrounds: at most one row is hovered and one is active.
        self._hover_pill = self._view.create_image(0, 0, anchor="nw", state="hidden")
        self._active_pill = self._view.create_image(0, 0, anchor="nw", state="hidden")
        self._load_style()

        self._view.bind("<Configure>", self._on_configure)
        self._view.bind("<Button-1>", self._on_press)
        self._view.bind("<Motion>", self._on_motion)
        self._view.bind("<Leave>", self._on_leave)
        for widget in (self, self._view):
            widget.bind("<MouseWheel>", self._on_wheel)

    # ---- public API used by App -------------------------------------------

    def set_items(self, items: Sequence[int], *, reset: bool = False) -> None:
        """Show these entry indices (ascending), keeping the scroll offset."""
        self._items = items
        if reset:
            self._offset = 0
        self._redraw(force=True)

    def refresh_visible(self) -> None:
        """Repaint every visible row (state changed, list did not)."""
        self._redraw(force=True)

    def refresh_rows(self, indices: Iterable[int]) -> None:
        """Repaint only the rows of these entries, if they are on screen."""
        for index in indices:
            row = self._row_of(index)
            if row >= 0 and self._pool:
                slot = self._pool[row % len(self._pool)]
                if slot.row == row:
                    self._paint(slot, row)
        self._place_pills()

    def scroll_to(self, index: int) -> None:
        """Scroll as little as possible to bring the entry's row into view."""
        row = self._row_of(index)
        if row < 0:
            return
        top = row * self._row_px
        if top < self._offset:
            self._offset = top
        elif top + self._row_px > self._offset + self._height:
            self._offset = top + self._row_px - self._height
        else:
            return
        self._redraw()

    # ---- theme and scaling -------------------------------------------------

    def _set_appearance_mode(self, mode_string: str) -> None:
        super()._set_appearance_mode(mode_string)
        self._load_style()
        self._redraw(force=True)

    def _set_scaling(self, *args, **kwargs) -> None:
        super()._set_scaling(*args, **kwargs)
        self._load_style()
        self._redraw(force=True)

    def _px(self, value: float) -> int:
        return round(self._apply_widget_scaling(value))

    def _indent_px(self, paint: _RowPaint) -> int:
        """Left edge of a row. Deep rows stop here so the checkbox never meets the count."""
        limit = max(0, self._width - self._px(_TREE_MIN_ROW_WIDTH))
        return min(self._px(paint.indent), limit)

    def _load_style(self) -> None:
        """Resolve colors, fonts, images and metrics for the current theme and scale."""
        color = self._apply_appearance_mode
        self._forget_paint()
        self._row_px = max(1, self._px(_TREE_ROW_HEIGHT))
        self._fonts = tuple(
            tkfont.Font(root=self, font=self._apply_font_scaling(font))
            for font in (self._row_font, self._row_font_bold)
        )
        box = self._px(_TREE_CHECKBOX_SIZE)
        self._check_images = (
            self._box_image(box, box, self._px(5), outline=color(C_BORDER), line=self._px(2)),
            self._box_image(
                box, box, self._px(5), fill=color(C_ACCENT), tick=color(C_ON_ACCENT)
            ),
        )
        self._view.configure(bg=color(C_SURFACE))
        self._load_pills()

    def _load_pills(self) -> None:
        color = self._apply_appearance_mode
        size = (self._width, self._row_px, self._px(8))
        hover = self._box_image(*size, fill=color(C_ROW_HOVER))
        active = self._box_image(*size, fill=color(C_ROW_SELECTED))
        self._view.itemconfigure(self._hover_pill, image=hover)
        self._view.itemconfigure(self._active_pill, image=active)
        # Last, because dropping an image that an item still shows is a Tk error.
        self._pill_images = (hover, active)

    def _forget_paint(self) -> None:
        """Make the next repaint set every property again, images included."""
        self._fitted.clear()
        for slot in self._pool:
            slot.paint = None
            self._view.itemconfigure(slot.check, image="")

    def _box_image(
        self,
        width: int,
        height: int,
        radius: int,
        *,
        fill: str = "",
        outline: str = "",
        line: int = 0,
        tick: str = "",
    ) -> tk.PhotoImage:
        """A rounded box with smooth edges, which canvas shapes do not have."""
        if Image is None:
            # Square corners; only reached when Pillow is not installed.
            photo = tk.PhotoImage(master=self, width=width, height=height)
            photo.put(outline or fill, to=(0, 0, width, height))
            if outline and width > 2 * line and height > 2 * line:
                inside = self._apply_appearance_mode(C_SURFACE)
                photo.put(inside, to=(line, line, width - line, height - line))
            if tick:
                third = width // 3
                photo.put(tick, to=(third, third, width - third, height - third))
            return photo

        scale = 4
        big_w, big_h = width * scale, height * scale
        image = Image.new("RGBA", (big_w, big_h), (0, 0, 0, 0))
        draw = ImageDraw.Draw(image)
        draw.rounded_rectangle(
            (0, 0, big_w - 1, big_h - 1),
            radius * scale,
            fill=fill or None,
            outline=outline or None,
            width=line * scale,
        )
        if tick:
            points = [(0.27, 0.52), (0.44, 0.68), (0.74, 0.34)]
            draw.line(
                [(x * big_w, y * big_h) for x, y in points],
                fill=tick,
                width=round(big_w * 0.12),
                joint="curve",
            )
        smooth = image.resize((width, height), Image.Resampling.BOX)
        return ImageTk.PhotoImage(smooth, master=self)

    # ---- events ------------------------------------------------------------

    def _on_configure(self, event) -> None:
        width_changed = event.width != self._width
        self._width = event.width
        self._height = event.height
        if width_changed:
            self._load_pills()
            self._forget_paint()
        self._redraw(force=width_changed)

    def _on_wheel(self, event) -> str:
        if event.delta:
            steps = -int(event.delta / 120) or (-1 if event.delta > 0 else 1)
            self._offset += steps * self._row_px * _TREE_WHEEL_ROWS
            self._redraw()
        return "break"

    def _on_scrollbar(self, *args) -> None:
        if args[0] == "moveto":
            self._offset = int(float(args[1]) * len(self._items) * self._row_px)
        elif args[0] == "scroll":
            step = self._row_px * _TREE_WHEEL_ROWS if args[2] == "units" else self._height
            self._offset += int(args[1]) * step
        self._redraw()

    def _slot_at(self, y: int) -> Optional[_PooledRow]:
        """The slot under a viewport y position, or None below the last row."""
        row = (y + self._offset) // self._row_px
        if not self._pool or not 0 <= row < len(self._items):
            return None
        slot = self._pool[row % len(self._pool)]
        return slot if slot.row == row else None

    def _on_press(self, event) -> None:
        slot = self._slot_at(event.y)
        if slot is None or slot.paint is None:
            return
        index = self._items[slot.row]
        slack = self._px(4)
        left = self._indent_px(slot.paint) - slack
        right = left + self._px(_TREE_CHECKBOX_SIZE) + 2 * slack
        if left <= event.x < right:
            self._on_check_cb(index, not slot.paint.checked)
        else:
            self._on_click_cb(index)

    def _on_motion(self, event) -> None:
        self._pointer_y = event.y
        self._place_pills()

    def _on_leave(self, _event) -> None:
        self._pointer_y = None
        self._place_pills()

    # ---- drawing -----------------------------------------------------------

    def _row_of(self, index: int) -> int:
        """Visible row of an entry index, or -1 when it is filtered or collapsed away."""
        row = bisect_left(self._items, index)
        if row < len(self._items) and self._items[row] == index:
            return row
        return -1

    def _redraw(self, force: bool = False) -> None:
        total = len(self._items)
        content = total * self._row_px
        self._offset = max(0, min(self._offset, content - self._height))
        offset, height = self._offset, self._height

        # One row more than can be visible, so no two visible rows share a slot.
        needed = height // self._row_px + 2
        if len(self._pool) < needed:
            for slot in self._pool:
                self._hide(slot)
            while len(self._pool) < needed:
                self._pool.append(_PooledRow(self._view, len(self._pool)))
            force = True

        if force:
            self._active_row = -1
        first = offset // self._row_px
        last = min(total, -(-(offset + height) // self._row_px))
        size = len(self._pool)
        for row in range(first, last):
            slot = self._pool[row % size]
            if force or slot.row != row:
                self._paint(slot, row)
        if force:
            # Slots kept for rows just outside the viewport now show old state.
            for slot in self._pool:
                if not first <= slot.row < last:
                    self._hide(slot)

        # Rows sit at fixed content positions; scrolling only moves the viewport.
        region = (self._width, max(content, height))
        if region != self._region:
            self._region = region
            self._view.configure(scrollregion=(0, 0, *region))
        self._view.yview_moveto(offset / region[1])
        self._place_pills()

        span = (offset / region[1], (offset + height) / region[1])
        if span != self._scroll_span:
            self._scroll_span = span
            self._scrollbar.set(*span)

    def _hide(self, slot: _PooledRow) -> None:
        if slot.row >= 0:
            self._view.itemconfigure(slot.tag, state="hidden")
            slot.row = -1
        slot.paint = None

    def _paint(self, slot: _PooledRow, row: int) -> None:
        """Make the slot show a row, touching only the canvas items that differ."""
        view, color = self._view, self._apply_appearance_mode
        paint = self._bind_row(self._items[row])
        old = slot.paint
        kind_changed = old is None or old.is_folder != paint.is_folder
        moved = slot.row != row or kind_changed or old.indent != paint.indent
        indent = self._indent_px(paint)
        name_x = indent + self._px(48 if paint.is_folder else 34)
        right = self._width - self._px(8)

        if moved:
            middle = row * self._row_px + self._row_px // 2
            view.coords(slot.check, indent, middle)
            view.coords(slot.arrow, indent + self._px(32), middle)
            view.coords(slot.name, name_x, middle)
            view.coords(slot.count, right, middle)
        if slot.row < 0:
            view.itemconfigure(slot.tag, state="normal")

        if old is None or old.checked != paint.checked:
            view.itemconfigure(slot.check, image=self._check_images[paint.checked])
        if old is None or old.arrow != paint.arrow:
            view.itemconfigure(
                slot.arrow, text=paint.arrow, font=self._fonts[1], fill=color(C_MUTED)
            )
        if old is None or (old.count_text, old.count_color) != (
            paint.count_text,
            paint.count_color,
        ):
            view.itemconfigure(
                slot.count,
                text=paint.count_text,
                font=self._fonts[1],
                fill=color(paint.count_color),
            )
        if (
            moved
            or old.name != paint.name
            or old.active != paint.active
            or len(old.count_text) != len(paint.count_text)
        ):
            space = right - name_x
            if paint.count_text:
                space -= self._fonts[1].measure(paint.count_text) + self._px(8)
            view.itemconfigure(
                slot.name,
                text=self._fit(paint.name, paint.is_folder, space),
                font=self._fonts[paint.is_folder],
                fill=color(C_ROW_SELECTED_TEXT if paint.active else C_TEXT),
            )

        if paint.active:
            self._active_row = row
        elif self._active_row == row:
            self._active_row = -1
        slot.row = row
        slot.paint = paint

    def _fit(self, text: str, bold: bool, space: int) -> str:
        """Shorten text with an ellipsis so it does not run under the folder count."""
        key = (text, bold, space)
        fitted = self._fitted.get(key)
        if fitted is None:
            measure = self._fonts[bold].measure
            fitted, width = text, measure(text)
            keep = len(text)
            while width > space and keep > 0:
                keep = min(keep - 1, keep * space // width) if space > 0 else 0
                fitted = text[:keep].rstrip() + "…"
                width = measure(fitted)
            if width > space:
                fitted = ""
            if len(self._fitted) > 4096:
                self._fitted.clear()
            self._fitted[key] = fitted
        return fitted

    def _place_pills(self) -> None:
        """Move the hover and active backgrounds to their rows."""
        slot = None if self._pointer_y is None else self._slot_at(self._pointer_y)
        hover_row = -1
        if slot is not None and not slot.paint.is_folder and not slot.paint.active:
            hover_row = slot.row
        self._move_pill(self._hover_pill, hover_row)
        self._move_pill(self._active_pill, self._active_row)
        cursor = "hand2" if slot is not None else ""
        if self._view["cursor"] != cursor:
            self._view.configure(cursor=cursor)

    def _move_pill(self, pill: int, row: int) -> None:
        if row < 0:
            self._view.itemconfigure(pill, state="hidden")
        else:
            self._view.coords(pill, 0, row * self._row_px)
            self._view.itemconfigure(pill, state="normal")


class _ConfirmDialog(ctk.CTkToplevel):
    def __init__(
        self,
        master,
        *,
        title: str,
        message: str,
        details: List[str],
        confirm_text: str,
        cancel_text: str,
        font,
        heading_font,
    ) -> None:
        super().__init__(master)
        self.withdraw()
        self.overrideredirect(True)
        self.geometry("520x360")
        self.resizable(False, False)
        self.configure(fg_color=C_BG)
        self.transient(master)
        self.result = False
        self._drag_offset_x = 0
        self._drag_offset_y = 0

        shell = ctk.CTkFrame(
            self,
            fg_color=C_BG,
            corner_radius=18,
            border_width=1,
            border_color=C_BORDER,
        )
        shell.pack(fill="both", expand=True, padx=10, pady=10)
        shell.grid_columnconfigure(0, weight=1)
        shell.grid_rowconfigure(1, weight=1)

        title_bar = ctk.CTkFrame(shell, fg_color="transparent")
        title_bar.grid(row=0, column=0, sticky="ew", padx=12, pady=(12, 8))
        title_bar.grid_columnconfigure(0, weight=1)

        title_label = ctk.CTkLabel(
            title_bar,
            text=title,
            font=heading_font,
            text_color=C_TEXT,
            anchor="w",
        )
        title_label.grid(row=0, column=0, sticky="w")

        close_button = ctk.CTkButton(
            title_bar,
            text="x",
            width=30,
            height=30,
            font=font,
            fg_color="transparent",
            hover_color=C_SURFACE_ALT,
            text_color=C_MUTED,
            corner_radius=8,
            command=self._cancel,
        )
        close_button.grid(row=0, column=1, sticky="e")

        for widget in (title_bar, title_label):
            widget.bind("<ButtonPress-1>", self._start_drag)
            widget.bind("<B1-Motion>", self._drag)

        card = ctk.CTkFrame(
            shell,
            fg_color=C_SURFACE,
            corner_radius=16,
            border_width=1,
            border_color=C_BORDER,
        )
        card.grid(row=1, column=0, sticky="nsew", padx=12, pady=(0, 12))
        card.grid_columnconfigure(0, weight=1)
        card.grid_rowconfigure(2, weight=1)

        ctk.CTkLabel(
            card,
            text=title,
            font=heading_font,
            text_color=C_TEXT,
            anchor="w",
        ).grid(row=0, column=0, sticky="ew", padx=18, pady=(18, 6))

        ctk.CTkLabel(
            card,
            text=message,
            font=font,
            text_color=C_TEXT,
            anchor="w",
            justify="left",
            wraplength=430,
        ).grid(row=1, column=0, sticky="ew", padx=18)

        detail_box = ctk.CTkScrollableFrame(
            card,
            fg_color=C_SURFACE_ALT,
            corner_radius=12,
            border_width=1,
            border_color=C_BORDER,
            scrollbar_button_color=C_BORDER,
            scrollbar_button_hover_color=C_MUTED,
        )
        detail_box.grid(row=2, column=0, sticky="nsew", padx=18, pady=(12, 16))
        detail_box.grid_columnconfigure(0, weight=1)

        for index, detail in enumerate(details):
            ctk.CTkLabel(
                detail_box,
                text=detail,
                font=font,
                text_color=C_MUTED if detail.endswith(":") or detail.startswith("Tip:") else C_TEXT,
                anchor="w",
                justify="left",
                wraplength=390,
            ).grid(row=index, column=0, sticky="ew", padx=14, pady=(12 if index == 0 else 6, 0))

        action_bar = ctk.CTkFrame(card, fg_color="transparent")
        action_bar.grid(row=3, column=0, sticky="ew", padx=18, pady=(0, 18))
        action_bar.columnconfigure(0, weight=1)
        action_bar.columnconfigure(1, weight=1)

        ctk.CTkButton(
            action_bar,
            text=cancel_text,
            font=font,
            fg_color="transparent",
            hover_color=C_SURFACE_ALT,
            text_color=C_MUTED,
            border_width=1,
            border_color=C_BORDER,
            height=40,
            corner_radius=10,
            command=self._cancel,
        ).grid(row=0, column=0, sticky="ew", padx=(0, 6))

        ctk.CTkButton(
            action_bar,
            text=confirm_text,
            font=font,
            fg_color=C_ACCENT,
            hover_color=C_ACCENT_HOVER,
            text_color=C_ON_ACCENT,
            height=40,
            corner_radius=10,
            command=self._confirm,
        ).grid(row=0, column=1, sticky="ew", padx=(6, 0))

        self.protocol("WM_DELETE_WINDOW", self._cancel)
        self.bind("<Escape>", lambda _event: self._cancel())
        self.bind("<Return>", lambda _event: self._confirm())

    def _confirm(self) -> None:
        self.result = True
        self.destroy()

    def _cancel(self) -> None:
        self.result = False
        self.destroy()

    def _start_drag(self, event) -> None:
        self._drag_offset_x = event.x_root - self.winfo_x()
        self._drag_offset_y = event.y_root - self.winfo_y()

    def _drag(self, event) -> None:
        x = event.x_root - self._drag_offset_x
        y = event.y_root - self._drag_offset_y
        self.geometry(f"+{x}+{y}")

    def _center_on_parent(self) -> None:
        self.update_idletasks()
        parent = self.master
        parent.update_idletasks()

        parent_x = parent.winfo_rootx()
        parent_y = parent.winfo_rooty()
        parent_width = parent.winfo_width()
        parent_height = parent.winfo_height()

        width = self.winfo_width()
        height = self.winfo_height()

        x = parent_x + max((parent_width - width) // 2, 20)
        y = parent_y + max((parent_height - height) // 2, 20)
        self.geometry(f"{width}x{height}+{x}+{y}")

    def show(self) -> bool:
        self.deiconify()
        self._center_on_parent()
        self.lift()
        self.update_idletasks()
        self.grab_set()
        self.focus_force()
        self.wait_window()
        return self.result


if __name__ == "__main__":
    app = App()
    # The window is built hidden; show it once the first layout is done.
    app.after_idle(app.deiconify)
    app.mainloop()
