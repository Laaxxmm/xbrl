# CLAUDE.md — xbrl-cs-tool operating rules

## Hard rules (zero exceptions)
1. NEVER modify anything under taxonomy/ or legacy/ — read-only reference.
2. NEVER hardcode XBRL element names, axes, members, or ELR URIs in code or
   tests, except in tests/ where they assert against data/taxonomy.db.
   If you need an element, query taxonomy.db. If it's not there, STOP and
   report — do not guess or invent.
3. NEVER write code that lets an LLM response introduce an element name that
   was not in the candidate list sent to it.
4. NEVER weaken a validator to make a test pass. Fix the generator.
5. All numeric extraction is deterministic code. LLM assists with text only.
6. Work phase by phase per HANDOFF.md Section 8. Do not start a phase until
   the previous phase's acceptance criteria in TODO.md are checked off.
7. Update TODO.md at the end of every working session: what passed, what's
   red, exact next step.
8. Every new module gets pytest coverage in the same session it's written.
9. Before porting any legacy behaviour, read the actual legacy file first.
   Cite the legacy path in the commit message.
10. Commit after every green loop iteration. Small commits, descriptive
    messages. Never commit with failing tests without a WIP: prefix.
11. If real taxonomy parsing reveals structures the indexer misses, extend
    indexer.py + schema — never special-case downstream.
12. Secrets (ANTHROPIC_API_KEY) come from .env, never committed.

## Context
- Product spec, stack, loops, guardrails: HANDOFF.md (read fully at session start)
- taxonomy.db is built by: python taxonomy_index/indexer.py taxonomy/ data/taxonomy.db
- Golden filings in data/golden/ are MCA-accepted ground truth.
