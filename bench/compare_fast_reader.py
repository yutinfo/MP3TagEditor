import argparse
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import tag_utils as tu


def compare(path):
    fast = tu.fast_read_tags(path)
    expected = tu.load_mp3_tags(path)
    if fast is None:
        return False, [], []

    mismatches = [
        (field, fast.tags.get(field), expected.get(field))
        for field in tu.FRAME_MAP
        if fast.tags.get(field) != expected.get(field)
    ]
    wrong_flags = []
    if fast.normalized:
        try:
            with tu._path_lock(path):
                tags = tu._UntranslatedID3(path)
            for field, value in fast.tags.items():
                if value:
                    frame_id, frame_cls = tu.FRAME_MAP[field]
                    wanted = frame_cls(encoding=3, text=[value])
                    values = [str(text) for text in wanted.text]
                    if not tu._matches_text_frame(tags, frame_id, values):
                        frame = tags.get(frame_id)
                        wrong_flags.append(
                            (field, values, getattr(frame, "encoding", None),
                             [str(text) for text in getattr(frame, "text", [])],
                             tags.frame_counts.get(frame_id, 0))
                        )
        except Exception as exc:
            wrong_flags.append((str(exc),))
    return True, mismatches, wrong_flags


def main():
    parser = argparse.ArgumentParser(description="Compare the fast ID3 reader with Mutagen.")
    parser.add_argument("folder", type=Path)
    args = parser.parse_args()
    if not args.folder.is_dir():
        parser.error(f"not a directory: {args.folder}")

    sys.stdout.reconfigure(encoding="utf-8", errors="backslashreplace")
    paths = [entry.path for entry in tu.list_mp3_tree(str(args.folder)) if entry.kind == "file"]
    fast_count = mismatch_count = wrong_flag_count = 0
    with ThreadPoolExecutor(max_workers=4) as pool:
        for path, (used_fast, mismatches, wrong_flags) in zip(paths, pool.map(compare, paths)):
            fast_count += used_fast
            mismatch_count += len(mismatches)
            wrong_flag_count += bool(wrong_flags)
            for field, actual, expected in mismatches:
                print(f"{path} | {field} | fast={actual!r} | mutagen={expected!r}")
            for detail in wrong_flags:
                print(f"{path} | normalized=True failed elision check | {detail!r}")

    print(
        f"files={len(paths)} read_fast={fast_count} fell_back_to_mutagen={len(paths) - fast_count} "
        f"mismatches={mismatch_count} wrong_normalized_flags={wrong_flag_count}"
    )
    return int(bool(mismatch_count or wrong_flag_count))


if __name__ == "__main__":
    raise SystemExit(main())
