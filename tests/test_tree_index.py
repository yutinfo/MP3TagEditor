"""Tree model tests: the indexed algorithms must match plain path-walking ones.

    .venv/Scripts/python.exe -m unittest tests.test_tree_index

No window is opened; `main` is imported for `_TreeIndex` only.
"""
import os
import random
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from main import _TreeIndex  # noqa: E402
from tag_utils import MP3TreeEntry  # noqa: E402

NAMES = ["รัก", "ฝน 01", "Dao", "dao2", "Zed", "007", "ทะเล", "a", "B", "เพลง"]


def make_tree(rng, max_depth=4):
    """Random entries in the order list_mp3_tree produces."""
    entries = []

    def walk(relative, depth):
        folders = rng.sample(NAMES, rng.randint(0, 3)) if depth < max_depth else []
        for name in sorted(folders, key=str.lower):
            child = os.path.join(relative, name) if relative else name
            position = len(entries)
            walk(child, depth + 1)
            if len(entries) > position:  # folders without files are left out
                entries.insert(position, MP3TreeEntry(
                    "folder", os.path.join("X:" + os.sep, child), child, relative, name, depth))
        files = [f"{n}.mp3" for n in rng.sample(NAMES, rng.randint(0, 4))]
        for name in sorted(files, key=str.lower):
            child = os.path.join(relative, name) if relative else name
            entries.append(MP3TreeEntry(
                "file", os.path.join("X:" + os.sep, child), child, relative, name, depth))

    walk("", 0)
    return entries


def ancestors(relative_path):
    found = []
    current = os.path.dirname(relative_path)
    while current:
        found.append(current)
        current = os.path.dirname(current)
    return found


def visible_by_paths(entries, collapsed):
    return [e.path for e in entries
            if not any(a in collapsed for a in ancestors(e.relative_path))]


def filtered_by_paths(entries, query):
    shown = set()
    for folder in (e for e in entries if e.kind == "folder"):
        if query in folder.relative_path.replace("\\", "/").lower():
            shown.add(folder.relative_path)
            shown.update(ancestors(folder.relative_path))
            prefix = folder.relative_path + os.sep
            shown.update(e.relative_path for e in entries if e.relative_path.startswith(prefix))
    for file in (e for e in entries if e.kind == "file"):
        if query in file.relative_path.replace("\\", "/").lower():
            shown.add(file.relative_path)
            shown.update(ancestors(file.relative_path))
    return [e.path for e in entries if e.relative_path in shown]


class TreeIndexTest(unittest.TestCase):
    def setUp(self):
        rng = random.Random(11)
        self.rng = rng
        self.trees = [make_tree(rng) for _ in range(150)] + [[]]

    def test_structure(self):
        for entries in self.trees:
            index = _TreeIndex(entries)
            for i, entry in enumerate(entries):
                above = [entries[a].relative_path for a in index.ancestors(i)]
                self.assertEqual(above, ancestors(entry.relative_path))
                if entry.kind == "folder":
                    prefix = entry.relative_path + os.sep
                    below = [e for e in entries if e.relative_path.startswith(prefix)]
                    self.assertEqual(entries[i + 1:index.subtree_end[i]], below)
                    self.assertEqual(index.file_count[i], sum(e.kind == "file" for e in below))

    def test_collapse_matches_path_walk(self):
        for entries in self.trees:
            index = _TreeIndex(entries)
            folders = [e.relative_path for e in entries if e.kind == "folder"]
            for _ in range(6):
                collapsed = {f for f in folders if self.rng.random() < 0.4}
                rows = index.visible_rows(index.folder_index[f] for f in collapsed)
                self.assertEqual([entries[i].path for i in rows],
                                 visible_by_paths(entries, collapsed))

    def test_filter_matches_path_walk(self):
        for entries in self.trees:
            index = _TreeIndex(entries)
            for query in ("รัก", "dao", "0", ".mp3", "a/b", "ฝน 01/", "a\\b", "zzz"):
                rows, files = index.matching_rows(query)
                shown = [entries[i] for i in rows]
                self.assertEqual([e.path for e in shown], filtered_by_paths(entries, query))
                self.assertEqual(files, sum(e.kind == "file" for e in shown))

    def test_rename_equals_a_rebuilt_index(self):
        for entries in self.trees:
            files = [e for e in entries if e.kind == "file"]
            if not files:
                continue
            index = _TreeIndex(list(entries))
            old = self.rng.choice(files)
            new_path = os.path.join(os.path.dirname(old.path), self.rng.choice(["0 ใหม่", "zz", "M"]) + ".mp3")
            position = index.rename_file(old.path, new_path)
            self.assertEqual(index.entries[position].path, new_path)
            rebuilt = _TreeIndex(list(index.entries))
            for name in ("parent", "subtree_end", "file_count", "search_key",
                         "is_file", "folder_index", "file_index"):
                self.assertEqual(getattr(index, name), getattr(rebuilt, name), name)
            siblings = [e.name.lower() for e in index.entries
                        if e.kind == "file" and e.parent_relative == old.parent_relative]
            self.assertEqual(siblings, sorted(siblings))


if __name__ == "__main__":
    unittest.main()
