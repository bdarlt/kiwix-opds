# SPDX-License-Identifier: BSD-3-Clause
"""Spike 1: measure Phase 1 (dirent-only) scan throughput over a real ZIM library.

Run it on the machine that holds the ZIMs:

    uv run --with libzim python src/prototypes/phase1-spike.py /mnt/contents/kiwix

Writes CSV output next to the script (override with --out) and a summary on
stdout. See docs/adl/adr001.md for what this evidence is used for.
"""

from __future__ import annotations

import argparse
import csv
import fnmatch
import platform
import shutil
import sys
import time
import traceback
from collections import Counter
from collections.abc import Iterator
from dataclasses import dataclass, field
from pathlib import Path

from libzim.reader import Archive, Entry, Item

TARGET_MIMES: dict[str, str] = {
    "application/pdf": "PDF",
    "application/epub+zip": "EPUB",
    "application/x-mobipocket-ebook": "MOBI",
    "application/x-mobi": "MOBI",
}

EXT_FALLBACK: dict[str, str] = {
    ".pdf": "application/pdf",
    ".epub": "application/epub+zip",
    ".mobi": "application/x-mobipocket-ebook",
}

PROVENANCE_KEYS = ("Name", "Title", "Language", "Creator", "Date")

INVENTORY_FIELDS = [
    "zim_file",
    "zim_name",
    "title",
    "language",
    "creator",
    "date",
    "new_ns",
    "entry_count",
    "items",
    "redirects",
    "errors",
    "reconciled",
    "target_matches",
    "fallback_matches",
    "min_size",
    "max_size",
    "scan_seconds",
    "entries_per_sec",
    "bytes",
    "libzim_version",
    "iter_by_path",
    "get_entry_by_path_ratio",
    "dirent_cache_max",
    "iterate",
    "error_first",
]

MIME_FIELDS = ["zim_file", "mimetype", "target", "count"]

SAMPLE_ITEMS = 1000
PROGRESS_REFRESH_SECONDS = 0.5


@dataclass(frozen=True)
class Classification:
    target: bool
    fallback: bool


def classify_path(path: str, mimetype: str) -> Classification:
    """Decide whether a dirent points at a book, from path and MIME alone."""
    if mimetype in TARGET_MIMES:
        return Classification(target=True, fallback=False)
    return Classification(target=False, fallback=Path(path).suffix.lower() in EXT_FALLBACK)


@dataclass
class Tally:
    """Phase 1 counters for one ZIM."""

    entry_count: int = 0
    items: int = 0
    redirects: int = 0
    errors: int = 0
    target_matches: int = 0
    fallback_matches: int = 0
    min_size: int | None = None
    max_size: int | None = None
    dirent_cache_max: int = 0
    first_error: str = ""
    mimes: Counter[str] = field(default_factory=Counter)
    target_mimes: Counter[str] = field(default_factory=Counter)

    def record_item(self, path: str, mimetype: str, size: int) -> None:
        self.items += 1
        self.mimes[mimetype] += 1
        verdict = classify_path(path, mimetype)
        if verdict.target:
            self.target_matches += 1
            self.target_mimes[mimetype] += 1
        elif verdict.fallback:
            self.fallback_matches += 1
        self.min_size = size if self.min_size is None else min(self.min_size, size)
        self.max_size = size if self.max_size is None else max(self.max_size, size)

    def record_error(self, exc: BaseException) -> None:
        self.errors += 1
        if not self.first_error:
            self.first_error = f"{type(exc).__name__}: {exc}"
            # Hidden nowhere: the traceback is printed, the ZIM keeps going.
            traceback.print_exc()

    def reconciled(self) -> bool:
        return self.items + self.redirects + self.errors == self.entry_count


def decode(value: object) -> str:
    if isinstance(value, bytes):
        return value.decode("utf-8", errors="replace")
    return str(value)


def metadata(archive: Archive, key: str) -> str:
    try:
        return decode(archive.get_metadata(key))
    except Exception:
        return ""


def entry_digest(archive: Archive, index: int) -> tuple[str, bool]:
    entry: Entry = archive.get_entry_by_id(index)
    return entry.path, entry.is_redirect


def item_for(entry: Entry) -> Item | None:
    if entry.is_redirect:
        return None
    return entry.get_item()


def iter_by_path_available(archive: Archive) -> bool:
    return hasattr(archive, "iter_by_path")


def probe_access_methods(archive: Archive, tally: Tally, contiguous_seconds: float) -> float:
    """Compare get_entry_by_id against get_entry_by_path on a small sample.

    The sample is spread across the whole archive so the comparison sees the
    same pages the full scan saw, and the by-id pass is reported net of what
    the timed full scan took per entry.
    """
    sample = min(SAMPLE_ITEMS, tally.entry_count)
    if sample == 0:
        return 0.0
    step = max(1, tally.entry_count // sample)
    indices = [index * step for index in range(sample)]

    started = time.perf_counter()
    for index in indices:
        archive.get_entry_by_path(entry_digest(archive, index)[0])
    by_path = time.perf_counter() - started

    started = time.perf_counter()
    for index in indices:
        entry_digest(archive, index)
    by_id = time.perf_counter() - started

    by_id_per_entry = min(by_id / sample, contiguous_seconds / max(1, tally.entry_count))
    if by_id_per_entry <= 0.0:
        return 0.0
    return by_path / sample / by_id_per_entry


@dataclass(frozen=True)
class ZimInfo:
    path: Path
    size_bytes: int


def discover(argv_root: Path) -> list[ZimInfo]:
    return sorted(
        (ZimInfo(path=p, size_bytes=p.stat().st_size) for p in argv_root.glob("*.zim")),
        key=lambda info: info.path.name,
    )


def human_bytes(size: int) -> str:
    value = float(size)
    for unit in ("B", "KiB", "MiB", "GiB", "TiB"):
        if value < 1024.0 or unit == "TiB":
            return f"{value:.1f} {unit}"
        value /= 1024.0
    return f"{value:.1f} TiB"


def select(
    zims: list[ZimInfo], include: list[str], exclude: list[str], limit: int | None
) -> list[ZimInfo]:
    """Filter by fnmatch pattern on the file name, then keep the first `limit`."""
    kept = [
        info
        for info in zims
        if (not include or any(fnmatch.fnmatch(info.path.name, pat) for pat in include))
        and not any(fnmatch.fnmatch(info.path.name, pat) for pat in exclude)
    ]
    return kept if limit is None else kept[:limit]


def preflight(zims: list[ZimInfo], selected: list[ZimInfo]) -> list[ZimInfo]:
    total = sum(info.size_bytes for info in selected)
    print(f"Pre-flight: {len(selected)} of {len(zims)} ZIMs, {human_bytes(total)} total")
    print(f"Free space in output dir: {available_space_text(selected)}")
    print()
    print(f"  {'size':>10}  name")
    for info in selected:
        print(f"  {human_bytes(info.size_bytes):>10}  {info.path.name}")
    print()
    return selected


def available_space_text(selected: list[ZimInfo]) -> str:
    probe = selected[0].path.parent if selected else Path.cwd()
    try:
        return human_bytes(shutil.disk_usage(probe).free)
    except OSError:
        return "unknown"


class Progress:
    """Hand-rolled, so a long ZIM never looks hung."""

    def __init__(self, mode: str, total: int) -> None:
        if mode == "auto":
            mode = "always" if sys.stdout.isatty() else "never"
        self.enabled = mode == "always"
        self.total = total
        self.last_draw = 0.0
        self.drawn = False

    def draw(
        self, current: int, name: str, entries_done: int, entry_count: int, elapsed: float
    ) -> None:
        if not self.enabled:
            return
        now = time.perf_counter()
        if now - self.last_draw < PROGRESS_REFRESH_SECONDS:
            return
        self.last_draw = now
        rate = entries_done / elapsed if elapsed > 0 else 0.0
        share = entries_done / entry_count if entry_count else 0.0
        line = (
            f"\r[{current}/{self.total}] {name[:40]:<40} "
            f"{entries_done:>9,}/{entry_count:,} {share:5.1%} {rate:>10,.0f}/s"
        )
        sys.stdout.write(line)
        sys.stdout.flush()
        self.drawn = True

    def finish(self) -> None:
        if self.drawn:
            sys.stdout.write("\n")
            sys.stdout.flush()
            self.drawn = False


def iter_dirents_sequential(archive: Archive) -> Iterator[Entry]:
    """Cluster-order dirent iteration: sequential reads, no random cache misses."""
    return archive.iter_efficient()


def iter_dirents_by_id(archive: Archive, total: int) -> Iterator[Entry]:
    """Id-order dirent iteration, the recipe ADR-001 describes."""
    for index in range(total):
        yield archive.get_entry_by_id(index)


def scan_zim(
    info: ZimInfo,
    current: int,
    progress: Progress,
    cache_entries: int,
    iterate: str,
) -> tuple[dict[str, str], Counter[str]]:
    archive = Archive(info.path)
    if cache_entries > 0:
        archive.dirent_cache_max_size = cache_entries
    tally = Tally(entry_count=archive.entry_count)
    tally.dirent_cache_max = archive.dirent_cache_max_size
    if iterate == "iter_efficient":
        dirents: Iterator[Entry] = iter_dirents_sequential(archive)
    else:
        dirents = iter_dirents_by_id(archive, tally.entry_count)

    started = time.perf_counter()
    for seen, entry in enumerate(dirents, start=1):
        try:
            if entry.is_redirect:
                tally.redirects += 1
            else:
                item = item_for(entry)
                if item is not None:
                    tally.record_item(entry.path, item.mimetype, item.size)
        except Exception as exc:
            tally.record_error(exc)
        progress.draw(
            current, info.path.name, seen, tally.entry_count, time.perf_counter() - started
        )
    progress.finish()

    elapsed = time.perf_counter() - started
    row = build_row(info, archive, tally, elapsed, iterate)
    return row, tally.mimes


def build_row(
    info: ZimInfo, archive: Archive, tally: Tally, elapsed: float, iterate: str
) -> dict[str, str]:
    ratio = probe_access_methods(archive, tally, elapsed)
    return {
        "zim_file": info.path.name,
        "zim_name": metadata(archive, "Name"),
        "title": metadata(archive, "Title"),
        "language": metadata(archive, "Language"),
        "creator": metadata(archive, "Creator"),
        "date": metadata(archive, "Date"),
        "new_ns": str(getattr(archive, "has_new_namespace_scheme", "")),
        "entry_count": str(tally.entry_count),
        "items": str(tally.items),
        "redirects": str(tally.redirects),
        "errors": str(tally.errors),
        "reconciled": "yes" if tally.reconciled() else "no",
        "target_matches": str(tally.target_matches),
        "fallback_matches": str(tally.fallback_matches),
        "min_size": "" if tally.min_size is None else str(tally.min_size),
        "max_size": "" if tally.max_size is None else str(tally.max_size),
        "scan_seconds": f"{elapsed:.3f}",
        "entries_per_sec": f"{tally.entry_count / elapsed if elapsed > 0 else 0.0:.0f}",
        "bytes": str(info.size_bytes),
        "libzim_version": libzim_version(),
        "iter_by_path": "present" if iter_by_path_available(archive) else "absent",
        "get_entry_by_path_ratio": f"{ratio:.2f}",
        "dirent_cache_max": str(tally.dirent_cache_max),
        "iterate": iterate,
        "error_first": tally.first_error,
    }


def libzim_version() -> str:
    import importlib.metadata as md

    try:
        return md.version("libzim")
    except md.PackageNotFoundError:
        return "unknown"


def write_csv(path: Path, fields: list[str], rows: list[dict[str, str]]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", newline="", encoding="utf-8") as handle:
        writer = csv.DictWriter(handle, fieldnames=fields, extrasaction="ignore")
        writer.writeheader()
        writer.writerows(rows)


def print_summary(
    rows: list[dict[str, str]],
    global_mimes: Counter[str],
    target_gate: set[str],
    total_seconds: float,
) -> None:
    total_entries = sum(int(row["entry_count"]) for row in rows)
    total_targets = sum(int(row["target_matches"]) for row in rows)
    total_fallback = sum(int(row["fallback_matches"]) for row in rows)
    unreconciled = [row["zim_file"] for row in rows if row["reconciled"] != "yes"]

    print("=" * 72)
    print("RESULTS")
    print("=" * 72)
    print(f"ZIMs scanned:          {len(rows)}")
    print(f"Total entries:         {total_entries:,}")
    print(f"Total target matches:  {total_targets:,}")
    print(f"Fallback-recoverable:  {total_fallback:,}")
    print(f"Total scan time:       {total_seconds / 60.0:.2f} min ({total_seconds:.1f} s)")
    if total_seconds > 0:
        print(f"Aggregate rate:        {total_entries / total_seconds:,.0f} entries/sec")
        print(f"Entries in 10 min:     {total_entries / total_seconds * 600:,.0f}")
    if unreconciled:
        print(f"UNRECONCILED ZIMs:     {', '.join(unreconciled)}")
    print()

    print("GLOBAL MIME HISTOGRAM")
    print(f"  {'count':>12}  {'book?':<5}  mimetype")
    for mimetype, count in global_mimes.most_common():
        marker = "yes" if mimetype in target_gate else "no"
        print(f"  {count:>12,}  {marker:<5}  {mimetype}")
    print()

    print("TOP 10 ZIMs BY TARGET MATCHES")
    ranked = sorted(rows, key=lambda row: int(row["target_matches"]), reverse=True)
    print(f"  {'targets':>8}  {'fallback':>8}  {'sec':>8}  zim")
    for row in ranked[:10]:
        print(
            f"  {int(row['target_matches']):>8,}  {int(row['fallback_matches']):>8,}  "
            f"{float(row['scan_seconds']):>8.1f}  {row['zim_file']}"
        )
    print()


def parse_args(argv: list[str]) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Phase 1 (dirent-only) ZIM scan spike")
    parser.add_argument("library", type=Path, help="directory containing *.zim files")
    parser.add_argument(
        "--include",
        action="append",
        default=[],
        metavar="GLOB",
        help="only ZIM file names matching this glob (repeatable, e.g. --include '*gutenberg*')",
    )
    parser.add_argument(
        "--exclude",
        action="append",
        default=[],
        metavar="GLOB",
        help="skip ZIM file names matching this glob (repeatable)",
    )
    parser.add_argument("--limit", type=int, default=None, help="scan only the first N ZIMs")
    parser.add_argument(
        "--iterate",
        choices=("iter_efficient", "by_id"),
        default="iter_efficient",
        help="dirent iteration strategy: cluster order (default) or id order",
    )
    parser.add_argument(
        "--dirent-cache",
        type=int,
        default=0,
        metavar="N",
        help="libzim dirent cache size in entries (0 = libzim default, 512). "
        "Large ZIMs miss on nearly every lookup at the default.",
    )
    parser.add_argument(
        "--out",
        type=Path,
        default=Path(__file__).resolve().parent / "spike1-output",
        help="output directory for CSVs",
    )
    parser.add_argument(
        "--progress",
        choices=("auto", "always", "never"),
        default="auto",
        help="mid-scan status line (auto = only when stdout is a terminal)",
    )
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = parse_args(sys.argv[1:] if argv is None else argv)
    if not args.library.is_dir():
        print(f"not a directory: {args.library}", file=sys.stderr)
        return 2

    zims = discover(args.library)
    if not zims:
        print(f"no *.zim files in {args.library}", file=sys.stderr)
        return 2
    selected = select(zims, args.include, args.exclude, args.limit)
    if not selected:
        print("no ZIMs left after --include/--exclude", file=sys.stderr)
        return 2
    preflight(zims, selected)
    args.out.mkdir(parents=True, exist_ok=True)

    print(f"libzim {libzim_version()} on {platform.platform()}")
    print(f"dirent cache: {'libzim default' if args.dirent_cache == 0 else args.dirent_cache}")
    print(f"iteration: {args.iterate}")
    print()

    progress = Progress(args.progress, len(selected))
    global_mimes: Counter[str] = Counter()
    rows: list[dict[str, str]] = []
    started = time.perf_counter()

    interrupted = False
    try:
        for position, info in enumerate(selected, start=1):
            try:
                row, mimes = scan_zim(info, position, progress, args.dirent_cache, args.iterate)
            except Exception as exc:
                traceback.print_exc()
                row = {field_name: "" for field_name in INVENTORY_FIELDS}
                row.update(
                    {"zim_file": info.path.name, "error_first": f"{type(exc).__name__}: {exc}"}
                )
                mimes = Counter()
            rows.append(row)
            global_mimes.update(mimes)
            # Global stats are rewritten after every ZIM, so an interrupted run
            # (Ctrl-C, lost connection) still leaves a complete summary on disk.
            write_csv(args.out / "inventory.csv", INVENTORY_FIELDS, rows)
            write_csv(args.out / f"mime-{info.path.stem}.csv", MIME_FIELDS, mime_rows(info, mimes))
            write_global_mimes(args.out / "mime-global.csv", global_mimes)
            print(
                f"[{position}/{len(selected)}] {info.path.name} "
                f"entries={row['entry_count']} targets={row['target_matches']} "
                f"fallback={row['fallback_matches']} errors={row['errors']} "
                f"reconciled={row['reconciled']} {row['scan_seconds']}s",
                flush=True,
            )
    except KeyboardInterrupt:
        interrupted = True
        progress.finish()
        print(f"Interrupted after {len(rows)} of {len(selected)} ZIMs", file=sys.stderr)

    total_seconds = time.perf_counter() - started
    write_global_mimes(args.out / "mime-global.csv", global_mimes)
    print_summary(rows, global_mimes, set(TARGET_MIMES), total_seconds)
    print(f"CSV output: {args.out}")
    return 130 if interrupted else 0


def mime_rows(info: ZimInfo, mimes: Counter[str]) -> list[dict[str, str]]:
    return [
        {
            "zim_file": info.path.name,
            "mimetype": mimetype,
            "target": "yes" if mimetype in TARGET_MIMES else "no",
            "count": str(count),
        }
        for mimetype, count in mimes.most_common()
    ]


def write_global_mimes(path: Path, mimes: Counter[str]) -> None:
    rows = [
        {
            "zim_file": "",
            "mimetype": mimetype,
            "target": "yes" if mimetype in TARGET_MIMES else "no",
            "count": str(count),
        }
        for mimetype, count in mimes.most_common()
    ]
    write_csv(path, MIME_FIELDS, rows)


if __name__ == "__main__":
    raise SystemExit(main())
