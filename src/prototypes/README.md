Used to figure out things.

## How to Run

```bash
uv run --with libzim python {python_file}
```

## phase1-spike.py

Spike 1 from `docs/adl/adr001.md`: Phase 1 (dirent-only) scan of a whole ZIM
library, timed per ZIM, with a MIME histogram and the fallback-recoverable
count. CSVs go to `spike1-output/` next to the script unless `--out` says
otherwise.

```bash
# smoke run first
uv run --with libzim python src/prototypes/phase1-spike.py /mnt/contents/kiwix --limit 2
# name ZIMs explicitly: --include/--exclude are repeatable file-name globs
uv run --with libzim python src/prototypes/phase1-spike.py /mnt/contents/kiwix \
    --include '*gutenberg*' --include '*wikisource*' --exclude '*booksdash*'
# the real run; --progress auto drops the status line when piped to a file
uv run --with libzim python src/prototypes/phase1-spike.py /mnt/contents/kiwix \
    --out ~/spike1-output > ~/spike1.log 2>&1
```

Ctrl-C finishes the current ZIM and then stops, so partial rows survive.
`inventory.csv` and `mime-global.csv` are rewritten after every ZIM, so an
interrupted run still leaves aggregate stats on disk.

`--dirent-cache N` raises libzim's dirent cache (default 512, which a large ZIM
misses on nearly every entry). The `dirent_cache_max` column records what was
used, so runs with and without the tuning stay comparable.

`--iterate iter_efficient|by_id` picks the dirent walk. `iter_efficient`
(default) reads dirents in cluster order, so disk reads are sequential;
`by_id` is the id loop ADR-001 describes and suffers random lookups. The
`iterate` column records which was used. Run the same ZIMs both ways to see
whether the cache matters for the strategy you picked.

## zim-slowness.py

Explains why one ZIM is slower than another: file size, dirent counts, whether
the dirent cache spills, cold vs warm cache scans, and `get_entry_by_id` vs
`get_entry_by_path` cost.

```bash
uv run --with libzim python src/prototypes/zim-slowness.py a.zim b.zim
```
