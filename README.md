# kiwix-opds

I want an OPDS server that shows all the kiwix book documents to my ereader.

## Where things are

- `specs.md` - the authoritative design (architecture, schema, OPDS shape, decisions, gotchas).
- `initial-specs.md` - the original problem statement.
- `docs/adl/` - accepted decisions (ADRs), each with rationale and review triggers.
- `docs/graphify/` - open questions and their answers for graph work, one file per item:

  ```
  docs/graphify/
    README.md        # ID scheme, front matter, promotion rules
    questions/       # Q1.md, Q2.md, ... plus index.md status table
    answers/         # Q1.md, Q2.md, ...
  ```

  Questions get a stable `Q<n>` ID that is never reused. Durable answers are promoted into `docs/adl/` or whichever document owns the topic, and the answer file keeps a link.
- `src/prototypes/` - throwaway libzim probes, not a package.
- `opds/` - vendored OPDS specs and schemas (reference material).

## Working here

`AGENTS.md` holds the full guide: architecture, tooling commands, style, the question/answer convention, and the gotchas that will bite you.

## Knowledge graph

`graphify-out/` holds a generated knowledge graph of this repo (interactive HTML, `graph.json`, `GRAPH_REPORT.md`). It is ignored by git; rebuild it with `/graphify` and refresh it with `/graphify --update` after docs change. Adoption and scope are recorded in `docs/adl/adr006.md`.
