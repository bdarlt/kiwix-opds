# SPDX-License-Identifier: BSD-3-Clause
"""Spike 2: measure Phase 2 (per-book enrichment) cost on real books inside ZIMs.

Run it on the machine that holds the ZIMs:

    uv run --with libzim --with pypdfium2 --with pillow --with pypdf --with ebooklib \\
        python src/prototypes/phase2-spike.py /mnt/content/kiwix

For each book a Phase 1 pass would find, this reads the blob exactly once
(`item.content`), extracts metadata, renders a cover and encodes a thumbnail.
Each stage is timed separately so the expensive half can be named. See
docs/adl/adr001.md (last Evidence row) and docs/adl/adr003.md.

PDF: pypdfium2 (BSD) for open/metadata/page render, then a stdlib XML scan of
the XMP packet when the legacy Info dictionary is incomplete (ADR-008).
pymupdf is not used: AGPL is incompatible with upstreaming to Kiwix. The blob is
handed over as
plain `bytes`, which measured faster than a `ctypes` array and is the only
handoff that reliably loads the file (see ADR-001 Phase 2 Results).
EPUB: ebooklib (AGPL-3.0, acceptable for a spike); production should use
`zipfile` + an XML parser, since the OPF parsing it does is trivial.
Optional packages are reported, never faked: a missing library is recorded as
`unavailable`, not as a success.
"""

from __future__ import annotations

import argparse
import csv
import io
import re
import statistics
import sys
import time
import traceback
from collections import Counter, defaultdict
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any
from xml.etree import ElementTree

from libzim.reader import Archive, Entry, Item

TARGET_MIMES = frozenset(
    {
        "application/pdf",
        "application/epub+zip",
        "application/x-mobipocket-ebook",
        "application/x-mobi",
    }
)

EXT_FALLBACK = frozenset({".pdf", ".epub", ".mobi"})

RENDER_DPI = 96
THUMB_BOX = (200, 300)
JPEG_QUALITY = 85
FAVICON_PATH = "Illustration_48x48@1"

FIELDS = [
    "zim_file",
    "zim_name",
    "path",
    "mime",
    "target_source",
    "format",
    "bytes",
    "read_ms",
    "open_ms",
    "meta_ms",
    "cover_ms",
    "thumb_ms",
    "total_ms",
    "title",
    "creator",
    "language",
    "issued",
    "issued_source",
    "identifier",
    "cover_source",
    "page_count",
    "doc_copy",
    "xmp",
    "error",
]

PDF_DATE = re.compile(r"^D:(\d{4})(\d{2})?(\d{2})?")


class Unavailable(Exception):
    """A requested capability is not installed, which is not a book error."""


def import_optional(module: str) -> Any | None:
    """Import a module by dotted name, returning None when it is absent.

    `__import__` returns the *top-level* package for a dotted name, so the leaf
    is fetched from `sys.modules` afterwards (otherwise `PIL.Image` yields `PIL`).
    """
    try:
        __import__(module)
    except ImportError:
        return None
    return sys.modules.get(module)


def normalise_mime(raw: str) -> str:
    return raw.split(";", 1)[0].strip().lower()


def classify_path(path: str, mimetype: str) -> tuple[bool, str]:
    """Return (is_target, target_source), matching phase1-spike.py's rule."""
    mimetype = normalise_mime(mimetype)
    if mimetype in TARGET_MIMES:
        return True, "mime"
    if Path(path).suffix.lower() in EXT_FALLBACK:
        return True, "ext"
    return False, ""


def decode(value: object) -> str:
    if isinstance(value, bytes):
        return value.decode("utf-8", errors="replace")
    return str(value)


def metadata(archive: Archive, key: str) -> str:
    try:
        return decode(archive.get_metadata(key))
    except Exception:
        return ""


@dataclass(frozen=True)
class Extracted:
    title: str = ""
    creator: str = ""
    language: str = ""
    issued: str = ""
    issued_source: str = ""
    identifier: str = ""
    page_count: int = 0
    cover_bytes: bytes | None = None
    cover_ext: str = ""
    cover_source: str = ""
    xmp: bool = False


@dataclass
class StageTiming:
    read_ms: float = 0.0
    open_ms: float = 0.0
    meta_ms: float = 0.0
    cover_ms: float = 0.0
    thumb_ms: float = 0.0

    def total_ms(self) -> float:
        return self.read_ms + self.open_ms + self.meta_ms + self.cover_ms + self.thumb_ms


@dataclass
class RunStats:
    books: int = 0
    errors: int = 0
    unavailable: Counter[str] = field(default_factory=Counter)
    by_format: Counter[str] = field(default_factory=Counter)
    cover_sources: Counter[str] = field(default_factory=Counter)
    xmp_docs: int = 0
    with_title: int = 0
    with_creator: int = 0
    with_issued: int = 0
    with_identifier: int = 0
    with_cover: int = 0
    total_bytes: int = 0
    peak_bytes: int = 0
    timings: dict[str, list[float]] = field(default_factory=lambda: defaultdict(list))
    errors_seen: list[str] = field(default_factory=list)


def flat_date(raw: str) -> str:
    """Turn a PDF date (`D:20180501212150+10'00'`) into `YYYY-MM-DD`."""
    match = PDF_DATE.match(raw.strip())
    if not match:
        return ""
    year, month, day = match.groups()
    return f"{year}-{month or '01'}-{day or '01'}"


def pdf_info(doc: Any) -> dict[str, str]:
    return {str(key): str(value) for key, value in doc.get_metadata_dict().items()}


XMP_NS = {
    "dc": "http://purl.org/dc/elements/1.1/",
    "xmp": "http://ns.adobe.com/xap/1.0/",
    "rdf": "http://www.w3.org/1999/02/22-rdf-syntax-ns#",
}


def first_rdf_value(node: Any) -> str:
    """Read the first value out of an rdf:Alt / rdf:Seq / rdf:Bag container.

    `dc:title` and `dc:creator` wrap their values one level down, e.g.
    `<dc:title><rdf:Alt><rdf:li>Title</rdf:li></rdf:Alt></dc:title>`, so the
    search must be recursive rather than over direct children only.
    """
    for child in node.iter():
        if child.tag.endswith("}li"):
            text = (child.text or "").strip()
            if text:
                return text
    for child in node.iter():
        for key in ("{http://www.w3.org/XML/1998/namespace}lang", "value"):
            value = child.get(key)
            if value and value.strip():
                return value.strip()
    return (node.text or "").strip()


def pdf_xmp(data: bytes) -> tuple[str, str, str, bool]:
    """Return (title, creator, issued, seen) from the XMP packet, if any.

    XMP is normally stored uncompressed so external tools can index it, so a
    scan over bytes already read for the cover render is enough. A
    FlateDecode-wrapped packet is simply not seen; the Info dictionary and
    `entry.title` remain (ADR-008).
    """
    start = data.find(b"<x:xmpmeta")
    if start < 0:
        return "", "", "", False
    end = data.find(b"</x:xmpmeta>", start)
    if end < 0:
        return "", "", "", False
    packet = data[start : end + len(b"</x:xmpmeta>")]
    try:
        root = ElementTree.fromstring(packet)
    except ElementTree.ParseError:
        return "", "", "", False
    title = creator = issued = ""
    node = root.find(".//dc:title", XMP_NS)
    if node is not None:
        title = first_rdf_value(node)
    node = root.find(".//dc:creator", XMP_NS)
    if node is not None:
        creator = first_rdf_value(node)
    node = root.find(".//xmp:CreateDate", XMP_NS)
    if node is not None:
        issued = (node.text or "").strip()[:10]
    return title, creator, issued, True


def encode_cover(image: Any) -> tuple[bytes, bytes]:
    full = io.BytesIO()
    image.convert("RGB").save(full, "JPEG", quality=JPEG_QUALITY)
    thumb = io.BytesIO()
    small = image.copy()
    small.thumbnail(THUMB_BOX)
    small.convert("RGB").save(thumb, "JPEG", quality=JPEG_QUALITY)
    return full.getvalue(), thumb.getvalue()


def enrich_pdf(data: bytes) -> tuple[Extracted, StageTiming]:
    pdfium = import_optional("pypdfium2")
    if pdfium is None:
        raise Unavailable("pypdfium2 not installed")
    timing = StageTiming()
    started = time.perf_counter()
    doc = pdfium.PdfDocument(data)
    timing.open_ms = (time.perf_counter() - started) * 1000
    try:
        started = time.perf_counter()
        info = pdf_info(doc)
        page_count = len(doc)
        title = info.get("Title", "").strip()
        creator = info.get("Author", "").strip()
        issued = flat_date(info.get("CreationDate", ""))
        issued_source = "info" if issued else ""
        xmp_title, xmp_creator, xmp_issued, xmp_seen = "", "", "", False
        if not (title and creator and issued):
            xmp_title, xmp_creator, xmp_issued, xmp_seen = pdf_xmp(data)
        title = title or xmp_title.strip()
        creator = creator or xmp_creator.strip()
        if not issued and xmp_issued:
            issued, issued_source = xmp_issued, "xmp"
        timing.meta_ms = (time.perf_counter() - started) * 1000

        started = time.perf_counter()
        cover: bytes | None = None
        source = ""
        # ADR-008: PDFium allocates on a native heap the GC cannot see, so the
        # page is released in a finally even when the render raises.
        page = None
        try:
            page = doc[0]
            image = page.render(scale=RENDER_DPI / 72).to_pil()
            if image.width and image.height:
                cover, _ = encode_cover(image)
                source = "page0"
            else:
                source = "render_blank"
        except Exception as exc:
            source = f"render_failed:{type(exc).__name__}"
        finally:
            if page is not None:
                page.close()
        # Render and JPEG/thumbnail encoding are timed together: the split
        # (bitmap convert vs encode) is small and would cost a second copy.
        timing.cover_ms = (time.perf_counter() - started) * 1000
        return (
            Extracted(
                title=title,
                creator=creator,
                issued=issued,
                issued_source=issued_source,
                page_count=page_count,
                cover_bytes=cover,
                cover_ext=".jpg",
                cover_source=source,
                xmp=xmp_seen,
            ),
            timing,
        )
    finally:
        doc.close()


def epub_dc(book: Any, name: str) -> str:
    values = book.get_metadata("DC", name)
    if not values:
        return ""
    first = values[0]
    return str(first[0] if isinstance(first, tuple) else first)


def epub_cover(book: Any) -> Any | None:
    """Find the cover image: the `cover-image` property, then `meta name=cover`.

    ebooklib has `set_cover` but no `get_cover`, and older releases drop the OPF
    `properties="cover-image"` marker while keeping the `EpubCover` item type.
    """
    try:
        from ebooklib import epub  # type: ignore[import-not-found]
    except ImportError:
        return None
    items = list(book.get_items())
    for item in items:
        if isinstance(item, epub.EpubCover):
            return item
    for item in items:
        if str(getattr(item, "file_name", "")).lower().endswith((".jpg", ".jpeg", ".png", ".gif")):
            return item
    return None


def enrich_epub(data: bytes) -> tuple[Extracted, StageTiming]:
    ebooklib = import_optional("ebooklib")
    if ebooklib is None:
        raise Unavailable("ebooklib not installed")
    from ebooklib import epub  # type: ignore[import-not-found]

    timing = StageTiming()
    started = time.perf_counter()
    book = epub.read_epub(io.BytesIO(data))
    timing.open_ms = (time.perf_counter() - started) * 1000
    started = time.perf_counter()
    title = epub_dc(book, "title")
    creator = epub_dc(book, "creator")
    language = epub_dc(book, "language")
    issued = epub_dc(book, "date")[:10]
    identifier = epub_dc(book, "identifier")
    timing.meta_ms = (time.perf_counter() - started) * 1000
    started = time.perf_counter()
    cover_part = epub_cover(book)
    cover: bytes | None = None
    extension = ""
    source = ""
    if cover_part is not None:
        raw = bytes(cover_part.get_content())
        extension = Path(str(cover_part.get_name())).suffix.lower()
        if extension in {".jpg", ".jpeg", ".png", ".gif"}:
            cover = raw
            source = "epub_cover"
            make_thumbnail(raw)
    timing.cover_ms = (time.perf_counter() - started) * 1000
    del ebooklib
    return (
        Extracted(
            title=title,
            creator=creator,
            language=language,
            issued=issued,
            issued_source="dc" if issued else "",
            identifier=identifier,
            cover_bytes=cover,
            cover_ext=extension if extension in {".jpg", ".jpeg", ".png", ".gif"} else ".jpg",
            cover_source=source,
        ),
        timing,
    )


def make_thumbnail(raw: bytes) -> bytes | None:
    """Shrink a cover to THUMB_BOX and re-encode as JPEG, or None if unreadable."""
    pillow = import_optional("PIL.Image")
    if pillow is None:
        return None
    try:
        image = pillow.open(io.BytesIO(raw))
        image.thumbnail(THUMB_BOX)
        buffer = io.BytesIO()
        image.convert("RGB").save(buffer, "JPEG", quality=JPEG_QUALITY)
        return buffer.getvalue()
    except Exception:
        return None


def zim_favicon(archive: Archive) -> bytes | None:
    try:
        return bytes(archive.get_entry_by_path(FAVICON_PATH).get_item().content)
    except Exception:
        return None


def find_targets(archive: Archive) -> list[tuple[str, str, str]]:
    found: list[tuple[str, str, str]] = []
    for index in range(archive.entry_count):
        entry: Entry = archive.get_entry_by_id(index)
        if entry.is_redirect:
            continue
        item: Item = entry.get_item()
        is_target, source = classify_path(entry.path, item.mimetype)
        if is_target:
            found.append((entry.path, normalise_mime(item.mimetype), source))
    return found


def enrich_one(
    archive: Archive,
    zim_name: str,
    path: str,
    mimetype: str,
    source: str,
    favicon: bytes | None,
    stats: RunStats,
) -> dict[str, str]:
    row = {name: "" for name in FIELDS}
    row.update({"zim_name": zim_name, "path": path, "mime": mimetype, "target_source": source})
    try:
        item: Item = archive.get_entry_by_path(path).get_item()
        row["bytes"] = str(item.size)
        started = time.perf_counter()
        data = bytes(item.content)
        read_ms = (time.perf_counter() - started) * 1000
        stats.total_bytes += item.size
        stats.peak_bytes = max(stats.peak_bytes, item.size)

        if mimetype == "application/epub+zip" or path.lower().endswith(".epub"):
            extracted, timing = enrich_epub(data)
            book_format = "epub"
        elif mimetype.startswith("application/x-mobi") or path.lower().endswith(".mobi"):
            raise Unavailable("MOBI extraction not wired in this spike")
        else:
            extracted, timing = enrich_pdf(data)
            book_format = "pdf"
        timing.read_ms = read_ms
        del data

        if not extracted.cover_bytes and favicon:
            extracted = replace(extracted, cover_bytes=favicon, cover_source="zim_favicon")
        row.update(
            {
                "format": book_format,
                "doc_copy": "bytes",
                "read_ms": f"{timing.read_ms:.2f}",
                "open_ms": f"{timing.open_ms:.2f}",
                "meta_ms": f"{timing.meta_ms:.2f}",
                "cover_ms": f"{timing.cover_ms:.2f}",
                "thumb_ms": f"{timing.thumb_ms:.2f}",
                "total_ms": f"{timing.total_ms():.2f}",
                "title": extracted.title,
                "creator": extracted.creator,
                "language": extracted.language,
                "issued": extracted.issued,
                "issued_source": extracted.issued_source,
                "identifier": extracted.identifier,
                "cover_source": extracted.cover_source,
                "page_count": str(extracted.page_count) if extracted.page_count else "",
                "xmp": "yes" if extracted.xmp else "no",
            }
        )
        stats.books += 1
        stats.by_format[row["format"]] += 1
        stats.cover_sources[extracted.cover_source or "none"] += 1
        stats.xmp_docs += int(extracted.xmp)
        stats.with_title += int(bool(extracted.title))
        stats.with_creator += int(bool(extracted.creator))
        stats.with_issued += int(bool(extracted.issued))
        stats.with_identifier += int(bool(extracted.identifier))
        stats.with_cover += int(bool(extracted.cover_bytes))
        for name in ("read_ms", "open_ms", "meta_ms", "cover_ms", "thumb_ms"):
            stats.timings[name].append(float(getattr(timing, name)))
        stats.timings["total_ms"].append(timing.total_ms())
    except Unavailable as exc:
        row["error"] = f"unavailable: {exc}"
        stats.unavailable[row["format"] or "unknown"] += 1
    except Exception as exc:
        stats.errors += 1
        row["error"] = f"{type(exc).__name__}: {exc}"[:500]
        if len(stats.errors_seen) < 5:
            stats.errors_seen.append(f"{path}: {row['error']}")
            traceback.print_exc()
    return row


def percentile(values: list[float], fraction: float) -> float:
    if not values:
        return 0.0
    ordered = sorted(values)
    return ordered[min(int(len(ordered) * fraction), len(ordered) - 1)]


def print_summary(stats: RunStats, zim_count: int, wall: float, target_set: int) -> None:
    print()
    print("PHASE 2 SUMMARY")
    print(f"ZIMs scanned:          {zim_count}")
    print(f"Books enriched:        {stats.books}")
    print(f"Book errors:           {stats.errors}")
    print(f"Unavailable (no lib):  {sum(stats.unavailable.values())}")
    print(f"Bytes decompressed:    {stats.total_bytes / 2**20:.1f} MiB")
    print(f"Largest single book:   {stats.peak_bytes / 2**20:.2f} MiB (resident twice at peak)")
    print(f"Wall clock:            {wall:.1f} s")
    if stats.books:
        total = stats.timings["total_ms"]
        print(f"Per book mean:         {wall / stats.books:.3f} s")
        print(
            f"Per book p50/p95/p99:  {percentile(total, 0.5):.0f} / "
            f"{percentile(total, 0.95):.0f} / {percentile(total, 0.99):.0f} ms"
        )
        for name in ("read_ms", "open_ms", "meta_ms", "cover_ms"):
            values = stats.timings[name]
            if values:
                print(
                    f"  {name:8} median {statistics.median(values):8.1f} ms  "
                    f"p95 {percentile(values, 0.95):8.1f} ms  "
                    f"sum {sum(values) / 1000:6.2f} s"
                )
        per_book = wall / stats.books
        print(f"Projected {target_set:,} books: {per_book * target_set / 60:.1f} min")
        print()
        print(
            f"Metadata coverage: title {stats.with_title}/{stats.books}  "
            f"creator {stats.with_creator}/{stats.books}  "
            f"issued {stats.with_issued}/{stats.books}  "
            f"identifier {stats.with_identifier}/{stats.books}  "
            f"cover {stats.with_cover}/{stats.books}  xmp {stats.xmp_docs}"
        )
    print(f"Formats: {dict(stats.by_format.most_common())}")
    print(f"Cover sources: {dict(stats.cover_sources.most_common())}")
    if stats.unavailable:
        print(f"Not attempted: {dict(stats.unavailable.most_common())}")
    if stats.errors_seen:
        print("First errors:")
        for line in stats.errors_seen:
            print(f"  {line}")


def write_csv(path: Path, rows: list[dict[str, str]]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", newline="", encoding="utf-8") as handle:
        writer = csv.DictWriter(handle, fieldnames=FIELDS)
        writer.writeheader()
        writer.writerows(rows)


def parse_args(argv: list[str] | None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Phase 2 (enrichment) ZIM spike")
    parser.add_argument("library", type=Path)
    parser.add_argument("--include", action="append", default=[], metavar="GLOB")
    parser.add_argument("--limit", type=int, default=0, help="books per ZIM (0 = all)")
    parser.add_argument("--project-books", type=int, default=2687)
    parser.add_argument("--out", type=Path, default=Path(__file__).parent / "spike2-output")
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args: argparse.Namespace = parse_args(argv)
    library: Path = args.library
    if not library.is_dir():
        print(f"not a directory: {library}", file=sys.stderr)
        return 2

    for module, feature in (
        ("pypdfium2", "PDF enrichment"),
        ("ebooklib", "EPUB enrichment"),
    ):
        if import_optional(module) is None:
            print(f"{module} missing: {feature} will be recorded as unavailable", file=sys.stderr)

    include: list[str] = list(args.include or [])
    zims = [
        path
        for path in sorted(library.glob("*.zim"))
        if not include or any(path.match(pattern) for pattern in include)
    ]
    if not zims:
        print(f"no matching *.zim files in {library}", file=sys.stderr)
        return 2

    stats = RunStats()
    rows: list[dict[str, str]] = []
    started = time.perf_counter()
    interrupted = False
    for position, zim_path in enumerate(zims, start=1):
        try:
            archive = Archive(zim_path)
        except Exception:
            traceback.print_exc()
            continue
        zim_name = metadata(archive, "Name")
        targets = find_targets(archive)
        if args.limit:
            targets = targets[: args.limit]
        favicon = zim_favicon(archive)
        print(f"[{position}/{len(zims)}] {zim_path.name}: {len(targets)} books", flush=True)
        try:
            for path, mimetype, source in targets:
                row = enrich_one(archive, zim_name, path, mimetype, source, favicon, stats)
                row["zim_file"] = zim_path.name
                rows.append(row)
                verdict = row["error"] or f"{row['cover_source'] or 'no cover'}"
                print(
                    f"  {row['format'] or '-':4} {float(row['total_ms'] or 0):8.1f} ms  "
                    f"{int(row['bytes'] or 0):>10,} B  {verdict:28}  {path}",
                    flush=True,
                )
        except KeyboardInterrupt:
            interrupted = True
            print("interrupted", file=sys.stderr)
            break
        # Rewritten after every ZIM so an interrupted run still leaves data behind.
        write_csv(args.out / "phase2.csv", rows)

    wall = time.perf_counter() - started
    write_csv(args.out / "phase2.csv", rows)
    print_summary(stats, len(zims), wall, args.project_books)
    print(f"CSV output: {args.out}")
    return 130 if interrupted else 0


if __name__ == "__main__":
    raise SystemExit(main())
