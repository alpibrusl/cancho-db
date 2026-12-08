# CLAUDE.md — cancho-db

- **The gate:** `scripts/check.sh checks` ends "all green" before anything is called done; CI runs it and the mutant shards
  (`mutants-a` to `mutants-p`). A surviving or stale mutant fails CI.
- **Design before code**, in `docs/`, with claims measured (the command that measures each is given).
- **Docs say what is true now; they do not grow by appending.** When something changes, rewrite the sentence, row or section
  that describes it, so that it reads as the current state; do not add "corrected", "as built", dated notes or struck-through
  text beside the old wording. The history is in git. A claim found false is replaced in the document that made it. A new
  slice's design may be written before its code, and is rewritten to what was built once it is.
- **The README and the landing page (`docs/index.html`) are kept current** with every change that alters what the project
  does or does not do. They describe the state, not the slices that led to it.
- **No source file over 2,000 lines. Every refusal has a rule tag. No input reaches a panic.**
- **Private siblings are not named.** An application measured on the engine whose repository is private is "a sibling
  project": counts and timings only, never its name, schema, statements or how it uses the database.
