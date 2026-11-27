# AGENTS.md

Guidance for agents working in this repository.

## What this project is

An OPDS server that exposes the individual **books** (PDF, EPUB, MOBI) buried inside a local Kiwix ZIM library, so an ereader (Moon+ Reader, Librera) can browse and download them. Kiwix's own `/catalog/v2` OPDS feed lists ZIM *containers*, which is the wrong granularity; this project indexes file entries *inside* the ZIMs.

## Current state: mostly design, no product code yet

This repo is early-stage. There are **no packages, tests, or runnable product code** yet. What exists:

- `initial-specs.md` - the original problem statement and desires.
- `specs.md` - the current authoritative design (v2): architecture, SQLite schema, phase logic, OPDS feed shape, decisions log, gotchas, open questions. **Read this before designing or writing code.**
- `docs/adl/adr00{1..6}.md` - accepted decisions (note: directory is `adl`, not `adr`) with rationale and review triggers. ADR-006 adopts the knowledge graph in `graphify-out/` as repository infrastructure.
- `docs/graphify/` - open questions and their answers for graph work, one file per item (`questions/Q<n>.md`, `answers/Q<n>.md`), with `questions/index.md` as the status table. See `docs/graphify/README.md`.
- `src/prototypes/` - throwaway probes, not a package (see below).
- `opds/` - vendored OPDS specification docs and JSON/RNC schemas (reference material, do not edit).

## Architecture (decided)

Scanner and server are split by language; the contract between them is a SQLite file.

- **Scanner/enricher: Python.** Two phases (ADR-001):
  1. Phase 1: read dirents only (path, MIME, size) for *all* entries, labelled with a `target` boolean. No decompression. Fast.
  2. Phase 2: for `target = 1` rows not yet enriched, read `item.content` once and extract metadata + cover, update in place.
  Uses `python-libzim` public API only (ADR-002) - **do not parse the ZIM binary format directly** (the `mmap`/`struct` snippet in `specs.md` is the superseded alternative).
- **Server: Go**, single static binary, reads SQLite read-only (`?mode=ro&immutable=1`), serves OPDS XML + covers, proxies `/raw/` to Kiwix Serve (ADR-003). **No Go code exists yet.**
- **SQLite** is the intermediate store, WAL during scan (ADR-004). The schema is a de facto API contract between scanner and server; changing it affects both sides.
- License is **BSD-3-Clause** (ADR-005). Match SPDX headers if adding source files.

## Tooling and commands

Python is managed with **uv**; `pyproject.toml` is the only environment config (no Makefile, no CI).

```bash
uv sync                                  # install project + dev deps
uv run pytest                            # tests (testpaths = tests/, slow/integration skipped)
uv run pytest -m slow                    # include real-ZIM tests (require a ZIM on disk)
uv run ruff check src tests              # lint
uv run ruff format src tests             # format
uv run pyright                           # strict type check (src, tests)
```

- Project is **not package-installed** (`[tool.uv] package = false`), so run code via `uv run python ...` rather than installing it.
- `uv.lock` is intentionally committed (see the comment in `pyproject.toml`); treat it as reviewed build output.
- No `tests/` directory exists yet - it will be created when the first real tests are added.

### Running prototypes

Prototypes live in `src/prototypes/` and are outside the Pyright/Ruff strict scope in practice; they import `libzim` directly. Run them ad hoc, not through the project env:

```bash
uv run --with libzim python src/prototypes/zim-version-probe.py some.zim
```

`zim-version-probe.py` reports libzim versions, metadata keys, entry counts, MIME histogram, and whether `item.size` is populated without decompression. `size.py` is a one-off snippet (hardcoded `some.zim`) - not a usable tool.

## Style and conventions

Configured in `pyproject.toml`; agents should follow these exactly:

- Python **3.12+**, **line length 100**, **double quotes**, 4-space indent.
- Ruff rules include `PTH` (use `pathlib`, not `os.path`), `TID`, `ARG` (unused args are errors except in tests), `SIM`, `RUF`, `UP`, `B`.
- Pyright is **strict** for `src` and `tests`. libzim has no stubs, so `reportMissingTypeStubs` and unknown-type reports are disabled for it only; keep everything else fully typed.
- pytest has `filterwarnings = ["error"]`: any warning fails the suite, so avoid deprecated APIs and unclosed resources.
- Mark tests touching real ZIM files with `@pytest.mark.slow` / `@pytest.mark.integration`.

### Recording questions and decisions

- An open question goes in `docs/graphify/questions/Q<n>.md` (next free number, never reused) with the front matter from `docs/graphify/README.md`, and gets a row in `docs/graphify/questions/index.md`.
- An answer goes in `docs/graphify/answers/Q<n>.md` with the decision, the reasoning, and what was rejected.
- Durable answers are **promoted**: architecture, language, storage, schema, and license decisions to `docs/adl/` as an ADR; anything else to the document that owns the topic (`specs.md`, `AGENTS.md`, a module header). Set `promoted_to:` in the answer and leave a summary plus link behind.
- Never leave an answer only in `docs/graphify/` when it constrains the design. The graph should hold one canonical copy of a decision, not a question/answer pair that drifts from an ADR.
- `docs/graphify/` is documentation and is extracted into the knowledge graph; do not add it to `.graphifyignore`.
- Deliberate graph exclusions are recorded in `.graphifyignore` with a comment, not left implicit in a run.

## Gotchas that will bite you

- **`item.content` decompresses the whole file.** Peak memory ≈ largest blob × workers. Cap workers at 2-4 or use a subprocess.
- **Skip dirents with a non-empty `param`**: they are redirects/links and have no payload.
- **Use `get_metadata("Name")` for the ZIM name**, not the filename, when building `/raw/{zim}/content/{path}` URLs.
- **Do not copy ZIM-level metadata onto book entries for archive-style ZIMs** (e.g. `gutenberg_en_all`); wrong author is worse than missing. Only use ZIM `Creator` fallback for single-topic ZIMs.
- **ZIM `Date` is the build date, not the publication date** - only a fallback for `dc:issued`.
- **MIME types may be wrong** (`application/octet-stream` for a `.pdf`); record fallback hits as diagnostics, don't silently drop them.
- **Covers may be HTML or corrupt.** Guard `Image.open`, log to the `error` column, fall back to the ZIM favicon.
- **SQLite schema changes ripple to Go.** Keep migrations explicit; both sides depend on the column names.
- The ADR directory is `docs/adl/` (typo preserved in history); do not rename without reason.
