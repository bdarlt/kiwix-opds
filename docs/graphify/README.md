# Graph questions and answers

Open questions raised while building and querying the knowledge graph, and the
resolutions that close them.

This folder is documentation, not tooling. It exists so that a question asked
once (by a person or an agent) is answered once, and so the answer is visible
in the graph next to the code and ADRs it constrains. Nothing here is excluded
from graphify, so questions and answers are extracted like any other doc and
cross-link to `specs.md`, `AGENTS.md`, and `docs/adl/`.

## Layout

```
docs/graphify/
  README.md        this file
  questions/       one file per open or answered question, Q1.md, Q2.md, ...
    index.md       table of every question with its status
  answers/         one file per answered question, Q1.md, Q2.md, ...
```

A question and its answer share an ID and a filename, so going from one to the
other is a path rewrite, never a search.

## Question IDs

- IDs are `Q<n>`, global to this folder, and **never reused**. A withdrawn
  question keeps its number.
- Files are one question each, so additions merge cleanly and the lifecycle is a
  file move rather than a rewrite of a shared document.
- Answered questions stay under `questions/` with `status: answered` and a link
  to their answer. Deleting them would erase the numbering history.

## Front matter

Question, in `questions/Q<n>.md`:

```yaml
---
id: Q1
status: open          # open | answered | superseded
opened: 2026-11-27
source: graphify run 2026-11-27, corpus scope check
relates_to: [specs.md, docs/adl/adr001.md]
---
```

Answer, in `answers/Q<n>.md`:

```yaml
---
question: Q1
decided: 2026-11-27
promoted_to: docs/adl/adr006.md   # optional, see Graduation
supersedes: Q0                    # optional
---
```

## Graduation

An answer that constrains the design permanently should not live only here. When
that happens, **promote** the answer into the documentation that owns the topic:

- Architecture, language, storage, schema, and license choices go to
  `docs/adl/` as a new ADR. That directory is the home of binding decisions.
- Everything else goes to the doc that owns the subject: `specs.md` for design
  detail, `AGENTS.md` for agent-facing convention, `docs/graphify/README.md` or
  this file for graphify practice, the relevant module header for a local rule.
- If no document owns the topic yet, prefer extending an existing one over
  inventing a new top-level file.

Set `promoted_to:` in the answer, replace the answer body with a one-line
summary and a link to the promoted text, and keep the question `status:
answered`. The graph then holds exactly one canonical copy of the decision, with
the question and answer pointing at it, instead of a question/ADR pair that
drifts apart.

Not every answer graduates. Process notes, one-off measurements, and answers
that are just a pointer to existing docs stay here and are never promoted.

## Adding a question

1. Take the next free `Q<n>`.
2. Write `questions/Q<n>.md` with the front matter above and enough context to
   answer it without the original conversation.
3. Add a row to `questions/index.md`.

## Closing a question

1. Write `answers/Q<n>.md` with the decision, the reasoning, and what was
   considered and rejected.
2. Promote it if it is durable (see above).
3. Set `status: answered` in the question and update `questions/index.md`.
