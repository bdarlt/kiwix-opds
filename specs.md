# ZIM → OPDS Index: Design Summary (v2)

## Goal

Build an OPDS 1.2 acquisition feed of **files** (not ZIMs) from a Kiwix ZIM library, so ereaders (Moon+ Reader, Librera) can find and download books. Target types: **PDF, EPUB, MOBI**. Markdown is out of scope for v1 (no mainstream OPDS client catalogs it).

ZIM = provenance. File = the publication unit.

## Key insight

ZIM metadata is designed for **random access via indices**. Directory entries (path + MIME + size) are separate from compressed clusters (the actual data). Reading paths and MIME types **never touches a cluster** — that was the source of previous slowness. Two-phase split:

1. **Phase 1 (fast, dirent-only):** vomit `zim, path, mime, size` — no decompression. Record non-target MIME types too (diagnostic + skip evidence).
2. **Phase 2 (per-match only):** read each matched blob **once**, extract metadata + cover, write both out.

## Architecture

```
┌────────────┐   /raw/               ┌───────────────┐
│ Kiwix Serve│◄──────────────────────│  OPDS server  │
│  :8080     │                       │  (Go, static) │
└────────────┘                       │   :8081       │
                                     │  /opds/*.xml  │
                                     │  /covers/*    │
                                     │  proxies /raw │
                                     └───────┬───────┘
                                             │ reads (read-only)
                                     ┌───────┴───────┐
                                     │   index.db    │
                                     │   (SQLite)    │
                                     └───────▲───────┘
                                             │ writes
                                     ┌───────┴───────┐
                                     │   Scanner     │
                                     │   (Python)    │
                                     └───────────────┘
```

**Language split, explicit:**

- **Scanner/enricher: Python.** The bottleneck is I/O, not CPU. Python's EPUB/PDF/MOBI extraction libraries are the best available. Iteration speed matters more than microbenchmarks here.
- **Server: Go.** Single static binary. Reads SQLite read-only, serves XML + covers, proxies `/raw` to Kiwix Serve. No Python runtime, no GIL, no env to manage.
- **Kiwix Serve: unchanged.** Provides `/raw/{zim}/content/{path}`. Its own `/catalog/v2` OPDS feed is ignored — that's a catalog of ZIM *containers*, wrong granularity for ereaders.

Single-origin proxy on the Go server avoids CORS on cover fetches and lets clients treat your host as the whole library.

## URL construction

```
https://{opds-host}/raw/{ZIM_NAME}/content/{PATH/IN/ZIM}
```

- `{ZIM_NAME}` = ZIM's `Name` metadata (e.g. `wikipedia_en_all_maxi_2024-01`) — **not** the filename. Get via `arch.get_metadata("Name")`.
- `{PATH/IN/ZIM}` = path exactly as stored (e.g. `A/foo.pdf`), URL-encoded per segment.
- Use **`/raw/`** (byte-for-byte). `/content/` may add processing; `/viewer#…` is for humans.
- Skip `param != empty` dirents (redirects/links have no payload).

## ZIM structure (what matters)

- **Header (80 bytes):** offsets for `mimeListPos`, `pathPtrPos`, etc.
- **MIME list:** zero-terminated strings; dirents store a 16-bit **index** into this list.
- **`pathPtrPos`:** array of 8-byte offsets to dirents, sorted by path.
- **Dirents:** MIME index (2B), param length (1B), param (`C`=redirect / `L`=link / empty), path (null-terminated).
- **Clusters:** the actual payload. **Never touch in phase 1.**

## Phase 1 — dirent vomit

**Use the `libzim` public API, per ADR-002.** The block below is kept only as a
description of the on-disk layout, in case a future need forces a closer look.
It is **superseded**: do not implement it. `Archive.iter_efficient()` returns
dirents in cluster order through a maintained parser, and the measured cost
(1.04M entries in 9.84 min, ADR-001) showed no problem worth owning a parser
for.

```python
# SUPERSEDED (ADR-002) — kept for the layout explanation, not as code to run.

```python
import mmap, struct

def scan_dirents(zim_path):
    with open(zim_path, "rb") as f:
        mm = mmap.mmap(f.fileno(), 0, access=mmap.ACCESS_READ)
        count = struct.unpack_from("<I", mm, 24)[0]
        ptr   = struct.unpack_from("<Q", mm, 32)[0]
        mpos  = struct.unpack_from("<Q", mm, 56)[0]

        mimes, p = [], mpos
        while True:
            e = mm.find(b"\0", p)
            if e == p: break
            mimes.append(mm[p:e].decode("ascii"))
            p = e + 1

        for i in range(count):
            d = struct.unpack_from("<Q", mm, ptr + i*8)[0]
            mime_idx = struct.unpack_from("<H", mm, d)[0]
            plen     = mm[d+2]
            param    = mm[d+3:d+3+plen]
            start    = d + 3 + plen
            end      = mm.find(b"\0", start)
            path     = mm[start:end].decode("utf-8", "replace")
            yield path, mimes[mime_idx], param
        mm.close()
```

**`size`** comes from `libzim`: `item.size` is populated without decompression
(confirmed on libzim 4.1.0, ADR-002 Evidence). Note `item.content` is a
read-only `memoryview`, and pulling it twice costs a second decompression.

**MIME filter + fallback:**

```python
TARGET_MIMES = {
    "application/pdf": "PDF",
    "application/epub+zip": "EPUB",
    "application/x-mobipocket-ebook": "MOBI",
    "application/x-mobi": "MOBI",
}
EXT_FALLBACK = {
    ".pdf": "application/pdf",
    ".epub": "application/epub+zip",
    ".mobi": "application/x-mobipocket-ebook",
}
```

**Normalise MIME before matching.** Stored types carry HTTP-style parameters
(`text/html; charset=utf-8`, and MediaWiki even embeds
`profile="https://www.mediawiki.org/wiki/Specs/SVG/1.0.0"`). Split on the first
`;`, strip, lowercase, and use that as the key for both classification and the
histogram; keep the raw value if the parameters ever need diagnosing. Malformed
values (`WEBP`, `undefined`) are lowercased but not repaired, so they stay
visible rather than silently becoming valid types.

**Fallback is admitted, and its origin is recorded.** A path ending in a book
extension whose MIME is not a book type is still a target: something claims it
is a book, and `application/octet-stream` is not a claim, it is an absence of
one. `target_source` records `mime` or `ext` so inferred books stay
auditable with `WHERE target_source = 'ext'` instead of a re-scan.

No size, path, or confidence heuristic is applied. If the `ext` rows turn out
to contain mischief, that is a decision to make with data from the column, not
one to pre-empt now.

**Record everything, not just targets.** Phase 1 inserts *all* dirents (targets and non-targets), with a `target` boolean column. Benefits:

- Phase 2 is an indexed query, not a re-scan.
- "Does this ZIM have any PDFs?" is answerable without touching dirents again.
- MIME-fallback hits are targets, and `target_source = 'ext'` keeps them visible as a diagnostic.

Cost is trivial — a few extra rows per ZIM.

Multiprocess **across files**, not within a file — ZIMs are independent.

## Intermediate store — SQLite

Justified by: resumable batches, in-place `UPDATE`, crash-safe mid-batch, feed = pure `SELECT`, free `ALTER TABLE` during iteration. Read-only-at-serve-time means the Go server needs no write path.

```sql
CREATE TABLE entries (
    zim          TEXT NOT NULL,
    path         TEXT NOT NULL,
    mime         TEXT NOT NULL,
    size         INTEGER,
    target       INTEGER NOT NULL DEFAULT 0,   -- 1 if a book (see target_source)
    target_source TEXT,                        -- 'mime' | 'ext' | NULL
    -- enrichment (NULL = pending)
    title        TEXT,
    creator      TEXT,
    language     TEXT,
    issued       TEXT,
    identifier   TEXT,
    cover_href   TEXT,
    thumb_href   TEXT,
    enriched_at  TIMESTAMP,
    error        TEXT,
    PRIMARY KEY (zim, path)
);
CREATE INDEX idx_pending ON entries(target, enriched_at)
    WHERE target = 1 AND enriched_at IS NULL;
CREATE INDEX idx_language ON entries(language)
    WHERE target = 1 AND enriched_at IS NOT NULL;

-- One row per ZIM, so an unchanged file is never rescanned (ADR-007).
CREATE TABLE zim_scan (
    zim_filename      TEXT PRIMARY KEY,
    filesize          INTEGER NOT NULL,
    checksum          TEXT,              -- 32 hex chars, NULL if unavailable
    uuid              TEXT,
    schema_version    INTEGER NOT NULL,  -- bump when Phase 1 output changes
    triage            TEXT,              -- off | header_small | index_hits | index_empty
    triage_hits       INTEGER,
    phase1_completed_at TIMESTAMP,
    phase1_seconds    REAL
);
```

Use WAL mode during scan; server opens read-only (`?mode=ro&immutable=1`) after scan completes.

**Skip rules (ADR-007).** Before opening a ZIM, Phase 1 consults, in order: `opdsignore` globs in the library directory (never open), then `zim_scan` matched on `zim_filename` + `filesize` + `checksum` + `schema_version` (never reopen an unchanged file). Above 40,000 entries the ZIM's title index is queried once as triage; a miss may only confirm a ZIM a previous full scan already found empty, never close a ZIM seen for the first time.

**Escape hatch:** `sqlite3 index.db .dump > index.sql` gives you a diffable artifact if you ever want human-readable intermediate state.

## Phase 2 — resumable enrichment

```python
while True:
    rows = db.execute("""
        SELECT zim, path, mime FROM entries
        WHERE target = 1 AND enriched_at IS NULL AND error IS NULL
        LIMIT 500
    """).fetchall()
    if not rows: break
    for zim, path, mime in rows:
        try:
            enrich(db, zim, path, mime)
        except Exception as e:
            db.execute(
                "UPDATE entries SET error=? WHERE zim=? AND path=?",
                (str(e)[:500], zim, path))
    db.commit()
```

**Per entry: one `item.content` read, three outputs:**

```python
def enrich(db, zim_name, path, mime):
    arch = archives[zim_name]           # cached Archive objects
    item = arch.get_entry_by_path(path).get_item()
    data = item.content                 # the one decompression

    meta, cover_bytes, cover_ext = EXTRACTORS[mime](data)
    meta.setdefault("language", arch.get_metadata("Language"))
    meta.setdefault("creator",  arch.get_metadata("Creator"))

    cover_href = thumb_href = None
    if cover_bytes:
        key = f"{zim_name}:{path}:{item.size}"
        cover_href, thumb_href = store_cover(key, cover_bytes, cover_ext)

    db.execute("""UPDATE entries SET title=?, creator=?, language=?,
        issued=?, identifier=?, cover_href=?, thumb_href=?,
        enriched_at=CURRENT_TIMESTAMP WHERE zim=? AND path=?""", (...))
```

**Per-format extractors (one `item.content` read; cost is the cover, not the read):**

Measured on 220 real books (218 Gutenberg EPUBs, 2 PDFs, ADR-001 Phase 2
Results): the ZIM read is 1.0 ms median, metadata is effectively free, and
cover extraction plus thumbnail encoding is 9.3 ms median, the dominant term.
Decompression is already too cheap to optimise, so do not contort the code to
read less of the book; spend the effort on the cover step instead.

- **EPUB:** `zipfile.ZipFile(BytesIO(data))` → `META-INF/container.xml` → OPF → `<dc:*>`, cover via `<item properties="cover-image">` or `<meta name="cover">`. Use `zipfile` + an XML parser in production, not `ebooklib` (AGPL). Do not assume `dc:creator` exists: 20 of 218 real Gutenberg EPUBs had none, so the feed must render a treeless author rather than borrow the ZIM's `Creator` (see the honesty rule below). 86 of 218 covers were PNG, which costs 2.3x a JPEG to thumbnail (19.3 ms vs 8.5 ms median) — expect a PNG-heavy ZIM to look slower with identical code.
- **PDF:** `pypdfium2` (BSD) only. `pymupdf` is AGPL and is **not** an option for a project meant to be upstreamed to Kiwix. Render page 0 at 96 DPI; ~14 ms for a 7.6 MiB, 613-page book. Metadata via `get_metadata_dict()` (legacy Info); use `pypdf` for the XMP packet when Info is blank, because `pypdfium2` does not expose XMP. Fall back to ZIM favicon if blank/corrupt.
- **MOBI:** PalmDB header + EXTH (author `100`, title `503`, cover `201`/`202`, thumb `203`). Direct parse ~60 lines, or use `mobi` with `TemporaryDirectory`. Not yet exercised.

**Memory is 2x the book, per worker.** `item.content` is a read-only
`memoryview`; PDF parsers cannot take it and it cannot be wrapped zero-copy
(`from_buffer` needs a writable buffer). Copying into a `ctypes` array costs one
copy but not `bytes`' extra intermediate. Budget 2x the largest book per worker,
cap workers at 2-4, and never assume the largest book seen so far is the largest
one that exists.

**Failure handling:** guard `Image.open`; log to `error` column; fall back to ZIM favicon; clear `error` + reset `enriched_at` to retry. Record a missing extractor as `unavailable` rather than as a book failure: a deploy without `pypdfium2` must be visibly incomplete, not visibly broken.

**Metadata source order and versions (ADR-008).** Read the PDF Info dictionary first, then the XMP packet from the same bytes with a stdlib XML parse; `pypdf` is an optional fallback, not a dependency. `libzim` requires **4.1+** (`iter_efficient` does not exist in any 3.x or in 4.0.0). Keep `pyproject.toml` bounds broad and pin the security floor (`Pillow>=13`) in the deployment lockfile. Close every `PdfDocument`/`PdfPage` in a `finally`; PDFium's native heap is invisible to the GC.

## Cover storage

Content-hash keyed, two-level fanout, full + thumbnail:

```python
def store_cover(key, data, ext):
    h = hashlib.sha256(key.encode()).hexdigest()
    d = os.path.join(COVERS, h[:2]); os.makedirs(d, exist_ok=True)
    full  = os.path.join(d, h[2:] + ext)
    thumb = os.path.join(d, h[2:] + "_t.jpg")
    if not os.path.exists(full):
        open(full, "wb").write(data)
    if not os.path.exists(thumb):
        img = Image.open(BytesIO(data)); img.thumbnail((200, 300))
        img.convert("RGB").save(thumb, "JPEG", quality=85)
    base = f"/covers/{h[:2]}/{h[2:]}"
    return f"{BASE_URL}{base}{ext}", f"{BASE_URL}{base}_t.jpg"
```

SHA256 means unchanged files across ZIM rebuilds don't re-extract.

## OPDS feed structure (v1)

**Two `kind` values, both required by Moon+ Reader and Librera:**

- Root and intermediate feeds: `kind=navigation` — entries are links to subfeeds.
- Leaf feeds: `kind=acquisition` — entries are books with `rel=acquisition` links.

**v1 structure:**

```
/opds/root.xml                              (navigation: by language, by source)
  ├── /opds/lang/en.xml                     (acquisition: all English books)
  ├── /opds/lang/es.xml                     (acquisition: all Spanish books)
  └── /opds/source/wikipedia_en_all_maxi.xml  (acquisition: one ZIM's books)
```

Language feeds are cheap (`GROUP BY language`) and are the closest thing OPDS has to a native language facet. Source feeds are optional; add if the flat language feeds get unwieldy.

**Entry skeleton:**

```xml
<?xml version="1.0" encoding="UTF-8"?>
<feed xmlns="http://www.w3.org/2005/Atom"
      xmlns:dc="http://purl.org/dc/terms/"
      xmlns:opds="http://opds-spec.org/2010/catalog">
  <id>urn:uuid:{stable-uuid-per-feed}</id>
  <title>{feed title}</title>
  <updated>{now}</updated>
  <link rel="self" href="{BASE}/opds/{path}"
        type="application/atom+xml;profile=opds-catalog;kind={navigation|acquisition}"/>

  <entry>
    <title>Some Manual</title>
    <id>urn:zim:{zim_name}:{path}</id>       <!-- or ISBN if available -->
    <updated>{zim_date}T00:00:00Z</updated>
    <language>eng</language>
    <summary>From: {zim_title}</summary>
    <category term="{mime}" label="{label}"/>
    <dc:identifier>{isbn or urn}</dc:identifier>
    <dc:creator>{author}</dc:creator>
    <dc:issued>{pub_date}</dc:issued>
    <dc:source>{zim_name}</dc:source>
    <link rel="http://opds-spec.org/image"
          type="image/jpeg" href="{full_cover}"/>
    <link rel="http://opds-spec.org/image/thumbnail"
          type="image/jpeg" href="{thumb}"/>
    <link rel="http://opds-spec.org/acquisition/open-access"
          type="{mime}" length="{size}" href="{raw_url}"/>
  </entry>
</feed>
```

**Client-critical fields** (missing any → "unknown download" bucket in Moon+ or Librera):

| Field | Why |
|---|---|
| `dc:identifier` | Dedupe, enrichment. Prefer ISBN over URN. |
| `<title>` | Display. Filenames look broken. |
| `dc:creator` | Moon+ shows "Unknown" without it. |
| `dc:language` | Sorting, fonts. |
| `dc:issued` | Sorting. **ZIM `Date` is build date, not pub date** — only use as fallback. |
| Cover links (both) | **Biggest single factor in "book feel."** |
| `length` on acquisition | Progress bars, size display. |

**Metadata honesty:** for wiki-style ZIMs, ZIM-level `Creator` is correct ("Wikipedia contributors"). For archive-style ZIMs (`gutenberg_en_all`), **do not copy ZIM metadata onto entries** — use per-file extraction or leave `dc:creator` empty. Wrong author is worse than missing.

**No `alternate` viewer link in v1.** Moon+ and Librera don't render HTML previews; it adds noise.

## Testing strategy (do this first)

Before building anything: write a **hand-crafted 50-entry OPDS feed** (a few real Gutenberg EPUBs served from `/raw`), load it in both Moon+ Reader and Librera, and note what breaks. Both clients are picky:

- **Moon+ Reader** caches aggressively and needs `self` link + feed-level `<updated>`. Bad `dc:` namespacing is ignored silently.
- **Librera** chokes on some `dc:` namespace forms and is stricter about `rel` values.

Discovering this against 50 mock entries is much cheaper than against 50,000 real ones. Lock the feed shape against real clients *before* the scanner exists.

## Key decisions log

| Decision | Choice | Why |
|---|---|---|
| Scanner language | Python | I/O-bound; best EPUB/PDF/MOBI libs; fast iteration |
| Server language | Go | Single static binary; no runtime deps; small + secure |
| Phase 1 reader | `libzim` public API, cluster-order walk | ADR-002; format changes are upstream's problem. Measured 1.04M entries in 9.84 min |
| Phase 1 records | **all** dirents, with `target` flag | Resumable, diagnostic, avoids re-scan |
| Intermediate | SQLite (WAL, read-only at serve) | Resumable, queryable, crash-safe, schema-flexible |
| Metadata read | one `item.content` per match | Decompress once, feed extractors. Measured 1.0 ms median |
| Cover storage | files on disk, SHA256-keyed | Stable URL, no per-request decompression, dedupe on rebuild. Thumbnail step costs 9.3 ms median, the bulk of enrichment |
| URL for acquisition | `/raw/` | Byte-exact, no server-side processing |
| URL host | single origin (Go proxies `/raw`) | Avoids CORS on covers |
| Parallelism | multiprocess across ZIMs | Files independent; within-file is I/O bound |
| Markdown | dropped for v1 | No mainstream OPDS client catalogs it |
| Facets, genre, fiction/non-fiction | dropped for v1 | Clients don't use them; ZIMs don't carry them |
| Feed types | navigation + acquisition | The only two kinds ereaders consume |
| Grouping v1 | by language only | Cheapest useful grouping; no ZIM-level feed required |

## Out of scope for v1

- Merging into the Kiwix repo
- Dynamic service (new ZIMs require re-scan + restart — same as Kiwix Serve)
- Write-capable OPDS
- Facets, OpenSearch, genre, fiction/non-fiction
- Markdown support
- Borrow/buy acquisition relations
- HTML viewer links

## Gotchas

- **`item.content` materializes the whole blob** — peak memory = largest file × workers. Cap workers at 2–4 or subprocess extraction.
- **Empty/corrupt covers** — a `.jpg` that's actually HTML will throw `Image.open`. Guard, log, fall back to ZIM favicon.
- **EPUBs with no OPF cover** are common in older Gutenberg builds — fallback chain: OPF cover → first manifest image → ZIM favicon.
- **Duplicate ISBNs** across ZIMs — prefer ISBN in `dc:identifier` so clients dedupe; keep `(zim, path)` PK in DB.
- **Skip `param != empty`** — redirects/links have no payload.
- **MIME fallback hits should be logged** — usually means the ZIM producer didn't set MIME types.
- **Snapshot ZIM files** before scanning — some writers rewrite pointer lists mid-read.

## Open questions

1. **`Item.size` availability** — confirm your libzim version exposes it without decompression. Some older versions only after `get_item()`.
2. **PDF library license** — `pypdfium2` (BSD) vs `pymupdf` (AGPL). Matters if you distribute the scanner.
3. **ZIM metadata reuse for archive-style ZIMs** — detect known archive packs (e.g. Gutenberg) and disable ZIM-level `creator` fallback for those? Or accept occasional mislabeling in v1?
4. **Per-ZIM subfeeds** — defer until language feeds prove unwieldy, or build now as a second navigation path? Leaning defer.
5. **Cover serving** — Go server reads directly from disk (`/covers/*` → filesystem), or pack covers into SQLite as blobs? Filesystem is simpler and already fanout-keyed; SQLite blobs would mean one file to ship. Leaning filesystem.
