# cancho-db: what Forge is told of this product

Status: draft. Started by `forge product init` (cancho-forge `docs/product-folder.md` section 6). Nothing here is
confirmed by the board, and Forge acts on no product whose status is draft.

## What it is for

- Lets agents and programs write to a PostgreSQL-speaking database whose every commit is signed and hash-chained with who wrote and what the statements did (from #129, `README.md`)
- Has independent verifiers re-check the log, the authority and the rows, so a write can be checked after the fact (from #129, `README.md`)
- Serves the engine over PostgreSQL's wire protocol with its own storage and SQL executor, and offers the proxy as a guard in front of a stock PostgreSQL (from #128, `README.md`)

## Whom it serves first

- Agents that write to a database and must show what they wrote, logging in with a capability token or by challenge (from #130, #133)

## What it will not do

- No PostgreSQL under the engine: its storage and executor are its own, and PostgreSQL appears only in the proxy form (from `README.md`)
- No client key on the wire: a client logs in by signing a challenge, and its key never reaches the server (from #133, `README.md`)
- No statement answered by approximation: each is answered as PostgreSQL answers it or refused with a rule tag (from `README.md`)
- Not a speed project: its timings are reported as measured, not made the goal (from `README.md`)

## Intents, in order (draft)

1. Run the shadow run that moves an existing PostgreSQL database onto the engine, and run the suites under it (from #154, #160, `README.md`)
2. Count cancho-ota's later checks again now that the temporary tables, correlated aggregates and constraint messages they needed are built (from #147, `README.md`)
3. Narrow the engine's authority so that main narrows fs and net before it calls a public run (from #155, `authority`)
4. Finish the demo of a swarm of agents on branches, with its live dashboard and verified log (from #131, #132)
5. Build a correlated subquery in `from` (`lateral`) and `with recursive`, which the README lists as not done (from #145, `README.md`)

## Facts

Derived by the program from the repository's own files; each says where it came from.

- README.md: last changed at `7b41b5f` (2026-12-07); 2 commits after it touch code, outside `docs/` and `*.md`, merges not counted
  (from the operator's `git log`, cancho-forge `spike/product-init/run.sh`).
- The effects of each program (`cancho authority`) were handed to the question; a line naming `authority` comes from
  that report, which the pull request that started this folder quotes.
- Compiler pin: `1506cec8bc353dadb62c6bc29dd1aa0bf9ab831d` (from `cancho.toml`).
- What CI runs, from `.github/workflows/ci.yml`:
    - `` sh scripts/build-standalone.sh --seed --rev "$CANCHO_REV" --out target/release ``
    - `` grep -qx "cancho = \"$CANCHO_REV\"" cancho.toml ``
    - `` pip install cryptography ``
    - `` command -v strace || (sudo apt-get update -qq && sudo apt-get install -y -qq strace) ``
    - `` sh scripts/check.sh ${{ matrix.part }} ``
- Siblings ([`siblings.tsv`](siblings.tsv)), each line and the file that gave it (a sibling's file is named within
  that sibling's repository):
    - cancho needs from cancho.toml
    - cancho-os feeds from cancho-os: .github/workflows/qemu.yml
    - cancho-forge beside from rule 4 (Forge works beside every product)
