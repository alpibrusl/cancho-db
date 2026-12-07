# cancho-db: what Forge is told of this product

Status: draft. Started by `forge product init` (cancho-forge `docs/product-folder.md` section 6). Nothing here is
confirmed by the board, and Forge acts on no product whose status is draft.

## What it is for

- A database that speaks PostgreSQL's wire protocol, in which every write is checkable: each transaction is a signed, hash-chained commit recording who wrote, under which capability, and what the statements did (from `README.md`)
- Independent verifiers re-check the log, the authority and the rows, so that the database is one "you can let agents write to" (from `README.md`)
- Two forms write the same log: the engine, with its own storage and SQL executor and no PostgreSQL, where the work is now, and the proxy, a guard in front of a stock PostgreSQL that still stores the data (from `README.md`)

## Whom it serves first

- Agents that write to a database and must be held to what they wrote, which the README's tagline names and the sidecar serves by keeping an agent's key on the agent's own machine (from `README.md`)
- cancho-hooks and cancho-ota, which run on the engine (from `README.md`)

## What it will not do

- It is not a speed project: a commit costs about 2.1 to 2.4 ms with its log signed and recorded, and the README gives its measurements as they are (from `README.md`)
- The proxy serves loopback clients only, one commit at a time, with the same SQL subset as the engine (from `README.md`)
- Only `tools/verify.py` reads the attestations so far, and the cancho and Go verifiers are not yet made to (from `README.md`)
- The root key cannot be rotated while the server runs; the server reads one root when it starts (from `README.md`)

## Intents, in order (draft)

1. Narrow the engine's authority: main narrows `fs` and `net` before it calls a `pub run` (from #155)
2. Show a swarm of live agents on branches, with a live dashboard and a verified log (from #131, `README.md`)
3. Build the shadow run that moves an existing PostgreSQL database onto the engine, the part the README lists as not built (from `README.md`)
4. Record the values a client binds (L3b) and add snapshots, both listed as not built (from `README.md`)
5. Let asyncpg run on the engine, which needs the engine to infer the types of a statement's parameters (from `README.md`)

## Facts

Derived by the program from the repository's own files; each says where it came from.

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
