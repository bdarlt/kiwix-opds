## Current State


Task: Complete "Spike 1" from  docs/adl/adr001.md  — measure Phase 1 (dirent-only) scan throughput over the real ZIM
library to fill ADR-001's Evidence section. Started as a "grill me" design interview, evolved into building, debugging,
and running the spike, then recording results in ADRs.

Status: Spike 1 is COMPLETE. The user confirmed the workspace is now clean (all committed or removed), with  *.zim
gitignored for debug files. Latest commit:  42b1479 Ignore zim debug files Record more for adr007 .

What was built (all in  src/prototypes/ , strict-Pyright + Ruff clean):

•  phase1-spike.py  — the main spike: scans a ZIM library, per-ZIM timings, MIME histogram, book/fallback classification
quarter-rate tracking, ETA, watchdog, triage, opdsignore, triage/iteration/cache switches.
•  zim-slowness.py  — diagnoses why one ZIM scans slower than another.
•  show-books.py  — prints every  .pdf / .epub / .mobi  path with its stored MIME and flags  MISLABELLED .
•  README.md  — documents every script and flag.
•  gemini-version.py  /  gemini-version.md  — a rival implementation (from Gemini) with a different approach
(SuggestionSearcher hybrid + multiprocessing), kept as a counter-claim reference.

Docs written/updated:

•  docs/adl/adr001.md  — Evidence ticked, new  ## Results  section with tables and three key findings.
•  docs/adl/adr007.md  — NEW ADR: skip-unchanged ZIMs, opdsignore curation, 40k-entry triage threshold.
•  specs.md  —  zim_scan  table,  target_source  column, MIME normalisation rule, fallback admission, skip rules.
•  docs/graphify/questions/Q5.md  +  answers/Q5.md  + index row — promoted to ADR-007.

Remaining open items (explicitly deferred):

• Enrichment cost per book (spike 2/3) — the one unanswered ADR-001 question.
•  zim_scan  skip logic across two runs (ADR-007 Evidence box still unchecked).
• Committing the real 81-pattern  .opdsignore  as  docs/examples/opdsignore  — it lives only on the iiab box.

--------

## Files & Changes


###  src/prototypes/phase1-spike.py  (main deliverable)

Structure:

•  TARGET_MIMES  (application/pdf, application/epub+zip, application/x-mobipocket-ebook, application/x-mobi),
EXT_FALLBACK  (.pdf/.epub/.mobi),  BOOK_QUERIES  (same as extensions for triage).
•  TRIAGE_THRESHOLD = 40_000 ,  WATCHDOG_SECONDS = 300.0 ,  SAMPLE_ITEMS = 1000 ,  PROGRESS_REFRESH_SECONDS = 0.5 .
•  normalise_mime()  — split on first  ; , strip, lowercase. Malformed values lowercased but not repaired.
•  classify_path()  — calls  normalise_mime  internally; returns  Classification(target, fallback) .
•  Tally  dataclass — entry_count, items, redirects, errors, target_matches, fallback_matches, target_mimes,
fallback_mimes, min/max size, dirent_cache_max, first_error;  reconciled()  returns  items + redirects + errors ==
entry_count .
•  PhaseTiming  — records quarter rates so mid-scan rate collapses are visible.
•  Progress  — hand-rolled  \r  status line with ETA,  alive  timestamp,  watchdog()  raising  WatchdogExpired .
•  run_triage()  — returns mode ( off ,  header_small ,  index_hits=N ,  index_empty ,  index_error ) + hit count; never
skips a ZIM.
•  triage_hits()  —  SuggestionSearcher  over BOOK_QUERIES, filters by book extension.
•  iter_dirents_sequential()  ( archive.iter_efficient() ) vs  iter_dirents_by_id() .
•  scan_zim()  — main per-ZIM loop, catches per-entry exceptions, calls  progress.watchdog()  each iteration.
•  build_row()  — 27 CSV columns including  iterate ,  quarter_rates ,  triage ,  triage_hits ,  fallback_breakdown ,
dirent_cache_max .
•  read_opdsignore()  /  matches()  /  select()  — curation then CLI filters; returns (selected, ignored lists).
•  preflight()  — prints counts, ignored ZIM names, sizes, cache advice.
• Main loop: writes  inventory.csv , per-ZIM  mime-*.csv , and  mime-global.csv  after every ZIM; handles
KeyboardInterrupt and WatchdogExpired, returns 130.

CLI:  library  positional;  --include GLOB  /  --exclude GLOB  (repeatable),  --limit N ,  --opdsignore PATH ,  --triage
{off,index,hybrid}  (default off),  --iterate {iter_efficient,by_id}  (default iter_efficient),  --dirent-cache N
(default 0),  --out DIR  (default  src/prototypes/spike1-output ),  --progress {auto,always,never} .

###  src/prototypes/zim-slowness.py

Reports per ZIM: file size, entry_count, all_entry_count, article_count, media_count, dirent cache used/max with  fits /
SPILLS , new namespace, fulltext index,  get_entry_by_id  vs  get_entry_by_path  microseconds and ratio, bytes per
entry, first-touch vs warm-cache scan, uncached dirent count.

###  src/prototypes/show-books.py

Walks  iter_efficient() , prints every book-extension path with MIME and  honest / MISLABELLED  verdict, shows redirects
separately.  --limit N  default 50.

###  docs/adl/adr001.md

Evidence all ticked. New  ## Results  section (table + three findings):

• 43 ZIMs / 22.8 GiB / 1,036,348 entries / 590.6 s / 1,755 entries/sec.
• 2,687 targets, 2,333 (87%) in  wikiversity_en_all_maxi .
• Fallback: 24 mislabelled epubs in docs.python.org.
• Quarter-rate collapse at midpoint = page cache exhaustion; 2x cold vs warm variance.
• Iteration strategy/cache irrelevant (±1%, 12% once).
• Triage was WRONG on wikiversity ( index_empty  then 2,333 targets).
• Consequences bullet documenting fallback admission +  target_source .

###  docs/adl/adr007.md  (new)

Three mechanisms in order: (1) opdsignore globs — primary lever, 124→43; (2)  zim_scan  skip on
filename+filesize+checksum+schema_version (filesize short-circuits, checksum confirms); (3) triage above 40k entries
which may only confirm an already-empty ZIM. 40k threshold chosen deliberately below the measured crossover (~50-100k)
so the scan doesn't compete with other work. Evidence includes the wikiversity triage miss and the opdsignore run.

###  specs.md

•  target_source TEXT  column added to  entries .
• New  zim_scan  table (zim_filename, filesize, checksum, uuid, schema_version, triage, triage_hits, phase1_completed_at
phase1_seconds).
• "Normalise MIME before matching" paragraph.
• "Fallback is admitted, and its origin is recorded" paragraph — no size/path/confidence heuristic.
• Skip rules paragraph referencing ADR-007.

--------

## Technical Context


Environment: Windows dev box (no libzim installed) + Linux iiab box ( iiab-container@iiab , aarch64, libzim 4.1.0,
Python 3.12, ZIMs at  /mnt/content/kiwix/ , 856.5 GiB free). Project uses  uv ,  pyproject.toml  with Pyright strict +
Ruff (E,W,F,I,B,UP,SIM,RUF,TID,PTH,RET,ARG), line-length 100.

Run command:

  uv run --with libzim python src/prototypes/phase1-spike.py /mnt/content/kiwix \
       --triage index --out ~/spike1-full > ~/spike1-full.log 2>&1

Detached variant:  setsid ... < /dev/null &  then  tail -f .

Key libzim 4.1.0 API facts established:

•  dirent_cache_max_size  IS settable (contradicting Gemini's claim) — but changing it made no measurable difference.
•  archive.iter_efficient()  returns  Iterator[Entry] , cluster order, exists in 4.1.
•  archive.checksum ,  archive.uuid ,  archive.has_title_index ,  archive.all_entry_count ,  article_count ,
media_count  all available.
•  SuggestionSearcher(archive).suggest(q)  →  .get_estimated_matches()  then  .get_results(0, count) ; iterating results
can exceed the estimate.
•  iter_by_path()  also exists.

Measured results (iiab box):

 ZIM                                    │ entries                               │ time
────────────────────────────────────────┼───────────────────────────────────────┼───────────────────────────────────────
 fas-military-medicine                  │ 32                                    │ 0.077 s (25 targets)
 ted_mul_chemistry                      │ 2,238                                 │ 0.6-0.8 s
 stackexchange_chem (397 MiB)           │ 212,577                               │ 37.6-39.8 s
 libretexts_chem (2.0 GiB)              │ 296,994                               │ 89.1 s warm / 196.2 s cold
 ifixit (3.3 GiB)                       │ 894,821                               │ 373.4 s
 wikiversity (2.3 GiB)                  │ 217,739                               │ 101.8 s (2,333 targets)

4×2 matrix (iter_efficient/by_id × cache 0/400000) on chem trio:

• iter_efficient default: 129.5 s total; +400k: 129.6 s; by_id default: 142.7 s; by_id +400k: 146.9 s.
• Conclusion: cache irrelevant; iteration strategy ~12% on the 2 GiB file only.

Rate collapse pattern: quarter rates like  q1=16,387/s q2=15,825/s q3=3,222/s q4=3,388/s  — 5x cliff at halfway = OS
page cache exhaustion, not libzim.

Failed/tried commands:

•  find  is broken in this shell (maps to a different binary) — use  rg --files .
•  cat -A  not supported.
•  pkill -INT  against the spike worked for a watchdog test.
• Importing the spike module via  importlib  fails unless  sys.modules['spike'] = m  is set first (dataclass resolution)

--------

## Strategy & Approach


Design decisions settled through the grilling (Q1-Q23):

1. Corpus: run on the iiab box's  /mnt/content/kiwix  (124 ZIMs, 95.2 GiB), not a downloaded subset.
2. Record both wall-clock and entries/sec.
3. Spike lives in  src/prototypes/ , held to project rules (strict typing, Ruff) but not promoted to  src/  until ADR-
001 accepted.
4. Record confounding factors (new_ns, cache, iterate).
5. Redirects counted separately;  reconciled  column as a correctness tripwire.
6. Fallback counted separately from targets, never summed.
7. Output to  --out  dir (default  spike1-output  next to script).
8. Flush per line, per-ZIM CSV rows, global stats rewritten after every ZIM.
9.  uv run --with libzim , no pyproject change.
10. Definition of done = ADR Evidence ticked with numbers.

Key insights discovered:

• ADR-001's "< 10 min for the library" was met only because curation cut 124→43 ZIMs.
• The most expensive ZIM was also the most valuable ( wikiversity , 87% of all books) — inverts the "cost = waste"
assumption.
•  SuggestionSearcher  triage is unsound as a decider: 0 hits on a 49-entry ZIM with 25 PDFs AND 0 hits on  wikiversity
with 2,333 PDFs.
•  application/octet-stream  is an absence of a claim, not a false claim — hence fallback admission +  target_source
for auditability.
• The objection to docs.python.org's epubs was about content (reference not explainer), not MIME — so  opdsignore  is
the right tool, one mechanism not two.

OPDS scope finding: OPDS 1.2 and 2.0 treat audio/video as typed hyperlinks only — no duration, no multi-file grouping,
no position tracking. Audiobooks/movies are out of scope for v1. Audiobookshelf's custom RSS was ruled out as a
unification target ("position sync, per-track ordering, continue listening" are not expressible in OPDS).

--------

## Exact Next Steps



1. Spike 2 (recommended next): build the Phase 2 enrichment spike — one known PDF (e.g.  zimgit-post-disaster  entry,
108 available) and one EPUB through decompression, metadata extraction, and cover extraction, timed. This is the last
unanswered ADR-001 Evidence row and the only remaining justification for the two-phase split. Likely tools per ADR-003:
pypdfium2  on aarch64 (wheel availability is an open ADR-003 Evidence box).
2. Rerun spike 1 after MIME normalisation if you want the histogram clean:  normalise_mime()  was added after the 43-ZIM
run, so the recorded histogram still shows  image/svg+xml  twice and  WEBP / SVG  as separate keys. Target counts should
be unchanged (2,687 / 2,333) — if they move, parameterised MIME types were previously being missed.
3. Do NOT yet: implement  zim_scan  skip logic, promote the spike into  src/ , or add  pattern # reason  comments to
opdsignore — all three are recorded as real-version work.
