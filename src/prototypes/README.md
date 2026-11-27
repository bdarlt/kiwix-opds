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
