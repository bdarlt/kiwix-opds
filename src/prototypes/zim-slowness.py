# SPDX-License-Identifier: BSD-3-Clause
"""Diagnose why one ZIM scans slower than another.

Usage:
    uv run --with libzim python src/prototypes/zim-slowness.py a.zim [b.zim ...]

Compares dirent counts, on-disk size, page-cache behaviour and access-method
cost, so a slow ZIM can be attributed to file size, entry count, cold reads,
or the access method rather than guessed at.
"""

from __future__ import annotations

import argparse
import statistics
import sys
import time
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

from libzim.reader import Archive
from libzim.reader import Entry as ZimEntry

SAMPLE = 2000
REPEATS = 3


@dataclass(frozen=True)
class Probe:
    name: str
    filesize: int
    entries: int
    all_entries: int
    articles: int
    media: int
    cache_max: int
    cache_after: int
    new_ns: str
    fulltext: bool
    by_id_us: float
    by_path_us: float
    ratio: float


def path_lookup(archive: Archive, paths: dict[int, str]) -> Callable[[int], object]:
    return lambda index: archive.get_entry_by_path(paths[index])


def pctl(values: list[float], q: float) -> float:
    if not values:
        return 0.0
    ordered = sorted(values)
    index = min(len(ordered) - 1, int(q * (len(ordered) - 1)))
    return ordered[index]


def spread_indices(total: int, sample: int) -> list[int]:
    step = max(1, total // sample)
    return [index * step for index in range(min(sample, total))]


def time_call(func: object, indices: list[int]) -> tuple[float, float, float]:
    """Return (median, p90, mean) microseconds per call."""
    runs: list[float] = []
    for _ in range(REPEATS):
        started = time.perf_counter()
        for index in indices:
            func(index)  # type: ignore[misc,operator]
        runs.append((time.perf_counter() - started) / len(indices) * 1e6)
    return statistics.median(runs), pctl(runs, 0.9), statistics.fmean(runs)


def probe_file(path: Path) -> Probe:
    archive = Archive(path)
    cache_max = archive.dirent_cache_max_size
    total = archive.entry_count
    indices = spread_indices(total, SAMPLE)

    paths: dict[int, str] = {}
    for index in indices:
        entry: ZimEntry = archive.get_entry_by_id(index)
        paths[index] = entry.path

    by_id = time_call(archive.get_entry_by_id, indices)
    by_path = time_call(path_lookup(archive, paths), indices)

    return Probe(
        name=path.name,
        filesize=path.stat().st_size,
        entries=total,
        all_entries=archive.all_entry_count,
        articles=archive.article_count,
        media=archive.media_count,
        cache_max=cache_max,
        cache_after=archive.dirent_cache_current_size,
        new_ns=str(archive.has_new_namespace_scheme),
        fulltext=archive.has_fulltext_index,
        by_id_us=by_id[2],
        by_path_us=by_path[2],
        ratio=by_path[2] / by_id[2] if by_id[2] else 0.0,
    )


def cold_read_probe(path: Path) -> float:
    """Seconds to read the whole file from disk, bypassing page-cache hits as far as possible."""
    handle = path.open("rb")
    try:
        started = time.perf_counter()
        total = 0
        while chunk := handle.read(8 * 1024 * 1024):
            total += len(chunk)
        return time.perf_counter() - started
    finally:
        handle.close()


def cold_idle_scan(path: Path, takes: int) -> tuple[float, float, int]:
    """Open a fresh archive and time it, before and after the OS has cached the file."""
    timings: list[float] = []
    reads_from_disk = 0
    for _ in range(takes):
        archive = Archive(path)
        indices = spread_indices(archive.entry_count, 200)
        started = time.perf_counter()
        for index in indices:
            archive.get_entry_by_id(index)
        timings.append(time.perf_counter() - started)
        reads_from_disk = archive.all_entry_count - archive.dirent_cache_current_size
    warm = timings[-1] if timings else 0.0
    cold = timings[0] if timings else 0.0
    return cold, warm, reads_from_disk


def mib(value: int) -> str:
    return f"{value / (1024 * 1024):,.1f} MiB"


def report(probe: Probe) -> None:
    print(f"== {probe.name}")
    print(f"   file size        {mib(probe.filesize)}")
    print(f"   entry_count      {probe.entries:>12,}")
    print(f"   all_entry_count  {probe.all_entries:>12,}")
    print(f"   article_count    {probe.articles:>12,}")
    print(f"   media_count      {probe.media:>12,}")
    print(
        f"   dirent cache     {probe.cache_after:>12,} used of {probe.cache_max:,} "
        f"({'fits' if probe.cache_after <= probe.cache_max else 'SPILLS'})"
    )
    print(f"   new namespace    {probe.new_ns}")
    print(f"   fulltext index   {probe.fulltext}")
    print(f"   get_entry_by_id  {probe.by_id_us:>12.1f} us")
    print(f"   get_entry_by_path{probe.by_path_us:>12.1f} us")
    print(f"   path/id ratio    {probe.ratio:>12.2f}x")
    print(f"   bytes per entry  {probe.filesize / max(1, probe.entries):>12,.0f}")
    print()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Why is this ZIM slow?")
    parser.add_argument("zims", nargs="+", type=Path)
    args = parser.parse_args(sys.argv[1:] if argv is None else argv)

    probes: list[Probe] = []
    for path in args.zims:
        if not path.is_file():
            print(f"not a file: {path}", file=sys.stderr)
            return 2
        cold, warm, uncached = cold_idle_scan(path, 2)
        print(f"== {path.name}")
        print(f"   first-touch scan of 200 spread entries {cold * 1e3:.1f} ms")
        print(f"   second-touch (warm cache)              {warm * 1e3:.1f} ms")
        print(f"   dirents not yet in cache at open       {uncached:,}")
        print()
        probes.append(probe_file(path))

    for probe in probes:
        report(probe)

    if len(probes) > 1:
        print("RANKED BY COST PER ENTRY (get_entry_by_id, us)")
        for probe in sorted(probes, key=lambda p: p.by_id_us, reverse=True):
            print(f"  {probe.by_id_us:>10.1f}  {probe.name}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
