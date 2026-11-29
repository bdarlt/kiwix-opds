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
from libzim.suggestion import SuggestionSearcher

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
    "quarter_rates",
    "triage",
    "triage_hits",
    "fallback_breakdown",
    "error_first",
]

MIME_FIELDS = ["zim_file", "mimetype", "target", "count"]

BOOK_QUERIES = (".pdf", "pdf", ".epub", "epub", ".mobi", "mobi")

TRIAGE_THRESHOLD = 40_000

SAMPLE_ITEMS = 1000
PROGRESS_REFRESH_SECONDS = 0.5


@dataclass(frozen=True)
class Classification:
    target: bool
    fallback: bool


def normalise_mime(raw: str) -> str:
    """Reduce a stored MIME to type/subtype, lowercase, parameters dropped.

    HTTP-style parameters are legal (`text/html; charset=utf-8`) and MediaWiki
    even embeds a `profile=` in SVG types, so the parameter must not become part
    of the key. Malformed values (`WEBP`, `undefined`) are lowercased but not
    otherwise repaired: they stay visible as what they are.
    """
    return raw.split(";", 1)[0].strip().lower()


def classify_path(path: str, mimetype: str) -> Classification:
    """Decide whether a dirent points at a book, from path and MIME alone."""
    mimetype = normalise_mime(mimetype)
    if mimetype in TARGET_MIMES:
        return Classification(target=True, fallback=False)
    return Classification(target=False, fallback=Path(path).suffix.lower() in EXT_FALLBACK)


class WatchdogExpired(Exception):
    """Raised when a ZIM stops making observable progress."""


# A stall means the scan itself stopped: the counter only moves inside this
# process, so a dead TCP connection to a passive reader does NOT reset it and
# the run keeps going. Set to 0 to disable.
WATCHDOG_SECONDS = 300.0


def format_duration(seconds: float) -> str:
    seconds = int(seconds)
    hours, rest = divmod(seconds, 3600)
    minutes, secs = divmod(rest, 60)
    return f"{hours}h{minutes:02d}m" if hours else f"{minutes}m{secs:02d}s"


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
    fallback_mimes: Counter[str] = field(default_factory=Counter)

    def record_item(self, path: str, mimetype: str, size: int) -> None:
        self.items += 1
        self.mimes[mimetype] += 1
        verdict = classify_path(path, mimetype)
        if verdict.target:
            self.target_matches += 1
            self.target_mimes[mimetype] += 1
        elif verdict.fallback:
            self.fallback_matches += 1
            self.fallback_mimes[mimetype] += 1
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


OPDSIGNORE_NAME = ".opdsignore"


def read_opdsignore(path: Path) -> list[str]:
    """Read a curation list: one glob per line, blank lines and # comments skipped."""
    if not path.is_file():
        return []
    patterns: list[str] = []
    for raw in path.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if line and not line.startswith("#"):
            patterns.append(line)
    return patterns


def matches(name: str, patterns: list[str]) -> bool:
    return any(fnmatch.fnmatch(name, pattern) for pattern in patterns)


def select(
    zims: list[ZimInfo],
    include: list[str],
    exclude: list[str],
    ignore: list[str],
    limit: int | None,
) -> tuple[list[ZimInfo], list[str]]:
    """Apply curation then CLI filters; return the selection and the ignored names."""
    ignored = [info.path.name for info in zims if matches(info.path.name, ignore)]
    kept = [
        info
        for info in zims
        if not matches(info.path.name, ignore)
        and (not include or matches(info.path.name, include))
        and not matches(info.path.name, exclude)
    ]
    return (kept if limit is None else kept[:limit]), ignored


def preflight(
    zims: list[ZimInfo], selected: list[ZimInfo], ignore_path: Path, ignored: list[str]
) -> list[ZimInfo]:
    total = sum(info.size_bytes for info in selected)
    print(f"Pre-flight: {len(selected)} of {len(zims)} ZIMs, {human_bytes(total)} total")
    if ignored:
        print(f"opdsignore: {ignore_path} excludes {len(ignored)} ZIMs")
        for name in ignored:
            print(f"  ignored  {name}")
    else:
        advice = "" if ignore_path.is_file() else " - create one to curate this library"
        print(f"opdsignore: {ignore_path} (absent or empty){advice}")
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
        self.begun = 0.0
        self.alive = 0.0
        self.seen: tuple[str, int, int] = ("", 0, 0)

    def draw(
        self, current: int, name: str, entries_done: int, entry_count: int, elapsed: float
    ) -> None:
        now = time.perf_counter()
        if self.begun == 0.0:
            self.begun = now
        self.alive = now
        self.seen = (name, entries_done, entry_count)
        if not self.enabled or now - self.last_draw < PROGRESS_REFRESH_SECONDS:
            return
        self.last_draw = now
        rate = entries_done / elapsed if elapsed > 0 else 0.0
        share = entries_done / entry_count if entry_count else 0.0
        remaining = max(0.0, entry_count - entries_done) / rate if rate > 0 else 0.0
        line = (
            f"\r[{current}/{self.total}] {name[:40]:<40} "
            f"{entries_done:>9,}/{entry_count:,} {share:5.1%} {rate:>10,.0f}/s "
            f"eta {format_duration(remaining)}"
        )
        sys.stdout.write(line)
        sys.stdout.flush()
        self.drawn = True

    def finish(self) -> None:
        if self.drawn:
            sys.stdout.write("\n")
            sys.stdout.flush()
            self.drawn = False
        self.begun = 0.0

    def watchdog(self) -> None:
        """Exit rather than hang, so an outer loop can restart a stuck ZIM.

        The counter only advances inside this process; a connection to a passive
        reader cannot move it, so silence here means the scan itself is stuck.
        """
        if WATCHDOG_SECONDS <= 0 or self.begun == 0.0:
            return
        stalled = time.perf_counter() - max(self.alive, self.begun)
        if stalled < WATCHDOG_SECONDS:
            return
        name, done, total = self.seen
        sys.stdout.write("\n")
        print(
            f"WATCHDOG: '{name}' made no progress for {format_duration(stalled)}, "
            f"last at {done:,} of {total:,} entries. Exiting so an outer loop can retry.",
            file=sys.stderr,
        )
        raise WatchdogExpired(stalled)


def iter_dirents_sequential(archive: Archive) -> Iterator[Entry]:
    """Cluster-order dirent iteration: sequential reads, no random cache misses."""
    return archive.iter_efficient()


class PhaseTiming:
    """Track a Phase 1 scan in quarters, so a rate change mid-scan is visible.

    A drop at the halfway point is usually the OS page cache running out and
    reads starting to come off disk; quarters show where it happens.
    """

    QUARTERS = 4

    def __init__(self, entry_count: int) -> None:
        self.total = max(1, entry_count)
        self.boundaries = [(self.total * part) // self.QUARTERS for part in range(5)]
        self.seen = 0
        self.seconds = 0.0
        self.marks: list[float] = []

    def at_boundary(self, seen: int) -> bool:
        return seen in self.boundaries[1:]

    def record(self, seen: int, elapsed: float) -> None:
        self.seen = seen
        self.seconds = elapsed
        self.marks.append(elapsed)

    def quarter_rates(self) -> list[float]:
        marks = [0.0, *self.marks]
        return [
            (self.boundaries[i + 1] - self.boundaries[i]) / max(1e-9, marks[i + 1] - marks[i])
            for i in range(min(self.QUARTERS, len(marks) - 1))
        ]

    def summary(self) -> str:
        return " ".join(f"q{i + 1}={rate:,.0f}/s" for i, rate in enumerate(self.quarter_rates()))


def iter_dirents_by_id(archive: Archive, total: int) -> Iterator[Entry]:
    """Id-order dirent iteration, the recipe ADR-001 describes."""
    for index in range(total):
        yield archive.get_entry_by_id(index)


def run_triage(
    archive: Archive,
    triage: str,
    info: ZimInfo,
    tally: Tally,
    progress: Progress,
) -> tuple[str, int]:
    """Decide whether to trust, ignore, or ask the title index before scanning.

    Returns the mode actually used and the number of candidate book paths the
    index reported. Triage only ever adds confidence, never removes a ZIM from
    the scan.
    """
    if triage == "off":
        return "off", 0
    small = tally.entry_count <= TRIAGE_THRESHOLD
    if triage == "fast" and small:
        return "skipped_small", 0
    if triage in ("index", "hybrid") and small:
        return "header_small", 0
    progress.finish()
    started = time.perf_counter()
    try:
        hits = triage_hits(archive)
        outcome = f"index_hits={hits}" if hits else "index_empty"
    except Exception as exc:
        tally.record_error(exc)
        hits = 0
        outcome = "index_error"
    spent = time.perf_counter() - started
    print(f"    triage {info.path.name}: {outcome} in {spent:.2f}s", flush=True)
    return outcome, hits


def triage_hits(archive: Archive) -> int:
    """Ask the ZIM's own title index how many candidates match a book query.

    A bite proves there is a fish; no bites only proves there were no bites.
    Recall is known to be incomplete (a 49-entry ZIM with 25 PDFs scores 0),
    so a hit may trigger work but a miss never closes a ZIM on its own.
    """
    searcher = SuggestionSearcher(archive)
    found: set[str] = set()
    for query in BOOK_QUERIES:
        suggestion = searcher.suggest(query)
        count = suggestion.get_estimated_matches()
        for path in suggestion.get_results(0, count):
            suffix = Path(path).suffix.lower()
            if suffix in EXT_FALLBACK:
                found.add(path)
    return len(found)


def scan_zim(
    info: ZimInfo,
    current: int,
    progress: Progress,
    cache_entries: int,
    iterate: str,
    triage: str,
) -> tuple[dict[str, str], Counter[str]]:
    archive = Archive(info.path)
    if cache_entries > 0:
        archive.dirent_cache_max_size = cache_entries
    tally = Tally(entry_count=archive.entry_count)
    tally.dirent_cache_max = archive.dirent_cache_max_size
    triage_mode, triage_hits = run_triage(archive, triage, info, tally, progress)
    if iterate == "iter_efficient":
        dirents: Iterator[Entry] = iter_dirents_sequential(archive)
    else:
        dirents = iter_dirents_by_id(archive, tally.entry_count)

    timing = PhaseTiming(tally.entry_count)
    started = time.perf_counter()
    for seen, entry in enumerate(dirents, start=1):
        try:
            if entry.is_redirect:
                tally.redirects += 1
            else:
                item = item_for(entry)
                if item is not None:
                    tally.record_item(entry.path, normalise_mime(item.mimetype), item.size)
        except Exception as exc:
            tally.record_error(exc)
        now = time.perf_counter() - started
        if timing.at_boundary(seen):
            timing.record(seen, now)
        progress.draw(current, info.path.name, seen, tally.entry_count, now)
        progress.watchdog()
    progress.finish()

    elapsed = time.perf_counter() - started
    row = build_row(info, archive, tally, elapsed, iterate, timing.summary())
    row["triage"] = triage_mode
    row["triage_hits"] = str(triage_hits)
    row["fallback_breakdown"] = "; ".join(
        f"{mime} x{count}" for mime, count in tally.fallback_mimes.most_common()
    )
    return row, tally.mimes


def build_row(
    info: ZimInfo,
    archive: Archive,
    tally: Tally,
    elapsed: float,
    iterate: str,
    quarter_rates: str,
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
        "quarter_rates": quarter_rates,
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
        "--opdsignore",
        type=Path,
        default=None,
        metavar="PATH",
        help=f"glob file to honour (default: {OPDSIGNORE_NAME} in the library directory)",
    )
    parser.add_argument(
        "--triage",
        choices=("off", "index", "hybrid"),
        default="off",
        help=f"query the title index first for ZIMs over {TRIAGE_THRESHOLD:,} entries: "
        "off, index (all large ZIMs), or hybrid (record small ZIMs as header-scanned)",
    )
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
    ignore_path = args.opdsignore or (args.library / OPDSIGNORE_NAME)
    selected, ignored = select(
        zims, args.include, args.exclude, read_opdsignore(ignore_path), args.limit
    )
    if not selected:
        print("no ZIMs left after opdsignore/--include/--exclude", file=sys.stderr)
        return 2
    preflight(zims, selected, ignore_path, ignored)
    args.out.mkdir(parents=True, exist_ok=True)

    print(f"libzim {libzim_version()} on {platform.platform()}")
    print(f"dirent cache: {'libzim default' if args.dirent_cache == 0 else args.dirent_cache}")
    print(f"iteration: {args.iterate}")
    print(f"triage: {args.triage} (threshold {TRIAGE_THRESHOLD:,} entries)")
    print()

    progress = Progress(args.progress, len(selected))
    global_mimes: Counter[str] = Counter()
    rows: list[dict[str, str]] = []
    started = time.perf_counter()

    interrupted = False
    try:
        for position, info in enumerate(selected, start=1):
            try:
                row, mimes = scan_zim(
                    info, position, progress, args.dirent_cache, args.iterate, args.triage
                )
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
                f"triage={row['triage']} reconciled={row['reconciled']} {row['scan_seconds']}s "
                f"[{row['quarter_rates']}]",
                flush=True,
            )
    except KeyboardInterrupt:
        interrupted = True
        progress.finish()
        print(f"Interrupted after {len(rows)} of {len(selected)} ZIMs", file=sys.stderr)
    except WatchdogExpired as expired:
        interrupted = True
        progress.finish()
        print(
            f"Stopped after {len(rows)} of {len(selected)} ZIMs: {expired}. "
            f"Finished rows are on disk.",
            file=sys.stderr,
        )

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
