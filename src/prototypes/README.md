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

`--triage off|index|hybrid` queries the ZIM's own title index before scanning
ZIMs over 40,000 entries, recording `index_hits=N` or `index_empty`. Triage is
a fishing trip: a bite proves there is a fish, no bites only proves there were
no bites. A miss never skips a ZIM, because recall is known to be incomplete
(a 49-entry ZIM with 25 PDFs scores 0). Small ZIMs are recorded as
`header_small` and fully scanned, since a dirent walk there costs less than the
query.

Deliberately not searching for the hardware limit: the threshold sits at
40,000 entries rather than at the measured crossover, so a scan never competes
with anything else the machine is doing.

`.opdsignore` in the library directory curates the pile: one file-name glob per
line, blank lines and `#` comments skipped (ADR-007). Matching ZIMs are never
opened and are listed in the pre-flight summary. `--opdsignore PATH` points at a
different file; an absent file means no curation and the pre-flight says so.
Note it does not record *why* a ZIM was excluded, only that it was.

MIME types are normalised before matching: everything after the first `;` is
dropped and the rest lowercased, so `text/html; charset=utf-8` and
`image/svg+xml; ... profile="..."` count as one type. Malformed values such as
`WEBP` or `undefined` are lowercased only, and stay visible as malformed.

## show-books.py

Lists every `.pdf`/`.epub`/`.mobi` path in one ZIM with the MIME type the ZIM
actually stores, flagging `MISLABELLED` where the two disagree, and showing
redirects that pretend to be books. This is the tool for asking "what is this
ZIM lying about?" when a fallback count appears.

```bash
uv run --with libzim python src/prototypes/show-books.py some.zim --limit 20
```

## phase2-spike.py

Spike 2 from `docs/adl/adr001.md`: Phase 2 (enrichment) cost for every book a
Phase 1 pass would find. For each target it reads the blob exactly once, then
timed separately: the read, the document open, metadata, and cover
render/thumbnail. CSV goes to `spike2-output/` next to the script.

```bash
uv run --with libzim --with pypdfium2 --with pillow --with ebooklib \
    python src/prototypes/phase2-spike.py . --limit 5   # smoke
# the real run on the iiab box (same corpus as spike 1)
uv run --with libzim --with pypdfium2 --with pillow --with ebooklib \
    python src/prototypes/phase2-spike.py /mnt/content/kiwix \
    --out ~/spike2-full > ~/spike2-full.log 2>&1
```

Expect it to be quick: 220 local books took 4.5 s. What matters is the per-stage
split and per-format coverage, not the wall clock. The curated iiab library has
almost no EPUBs (its 2,687 targets are mostly `wikiversity` PDFs), so the EPUB
numbers have to come from a Gutenberg ZIM such as `gutenberg_en_lcc-k`.

PDF uses `pypdfium2` (BSD) for open/metadata/page render, then a stdlib
`xml.etree` scan of the XMP packet when the Info dictionary is incomplete
(ADR-008), so no extra dependency. `pymupdf` is deliberately absent: AGPL is not
upstreamable to Kiwix. EPUB uses `ebooklib`; MOBI is not wired up and is recorded
as `unavailable`.

`--limit N` caps books per ZIM (default 0 = all). `--project-books N` sets the
covered-book count the per-book mean is projected to (default 2,687).
`phase2.csv` is rewritten after every ZIM, so an interrupted run keeps its data.

Missing optional packages are reported, not faked: a book with no library for its
format lands in `error = unavailable: ...` and is counted separately from a real
failure. `doc_copy` records how the blob was handed to the parser; it is `bytes`
for both formats, because that measured faster than a `ctypes` array.

## zim-slowness.py

Explains why one ZIM is slower than another: file size, dirent counts, whether
the dirent cache spills, cold vs warm cache scans, and `get_entry_by_id` vs
`get_entry_by_path` cost.

```bash
uv run --with libzim python src/prototypes/zim-slowness.py a.zim b.zim
```
