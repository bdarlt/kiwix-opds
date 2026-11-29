# SPDX-License-Identifier: BSD-3-Clause
"""Show what a ZIM actually says about its book-like entries.

For every entry whose path ends in .pdf/.epub/.mobi, print the stored MIME type
alongside the verdict. Redirects are shown too, because a .pdf path that is
really a redirect is not a book at all.

Usage:
    uv run --with libzim python src/prototypes/show-books.py file.zim [--limit N]
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

from libzim.reader import Archive, Entry, Item

BOOK_EXTS = (".pdf", ".epub", ".mobi")


def truthy(entry: Entry) -> Item | None:
    return None if entry.is_redirect else entry.get_item()


def verdict(mimetype: str, suffix: str) -> str:
    if suffix == ".pdf" and mimetype == "application/pdf":
        return "honest"
    if suffix == ".epub" and mimetype == "application/epub+zip":
        return "honest"
    if suffix == ".mobi" and mimetype in ("application/x-mobipocket-ebook", "application/x-mobi"):
        return "honest"
    return "MISLABELLED"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Show MIME types for book-like entries")
    parser.add_argument("zim", type=Path)
    parser.add_argument("--limit", type=int, default=50, help="stop after N matches")
    args = parser.parse_args(sys.argv[1:] if argv is None else argv)

    if not args.zim.is_file():
        print(f"not a file: {args.zim}", file=sys.stderr)
        return 2

    archive = Archive(args.zim)
    print(f"{args.zim.name}: {archive.entry_count:,} entries")

    shown = 0
    for entry in archive.iter_efficient():
        suffix = Path(entry.path).suffix.lower()
        if suffix not in BOOK_EXTS:
            continue
        item = truthy(entry)
        if item is None:
            print(f"  redirect       {entry.path}")
        else:
            print(
                f"  {verdict(item.mimetype, suffix):<12} {item.mimetype:<28} "
                f"{item.size:>10,}  {entry.path}"
            )
        shown += 1
        if shown >= args.limit:
            print(f"  ... stopping at {args.limit}")
            break

    if shown == 0:
        print("  no .pdf/.epub/.mobi paths in this ZIM")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
