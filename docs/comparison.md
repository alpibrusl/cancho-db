# Cancho DB, Dolt and lakeFS: what is enforced, what is recorded, who can check it

*A comparison written for one question: can an agent be kept from exercising authority it was never granted, and can a
third party check, without trusting the server, what it did and under which authority? Asked for by the owner
(30 Nov 2026). Every statement about Dolt or lakeFS is **read**, from the page named beside it, on 30 Nov 2026; one that the
pages read do not settle says "not in the pages read", which is not the same as "not there". Every statement about
Cancho DB names the file of this repository it is read from, or the claim (`docs/claims.md`) that measures it. A
statement found false is corrected in place.*

**Sources.**

- Dolt: [access management](https://www.dolthub.com/docs/sql-reference/server/access-management/), [branch permissions](https://www.dolthub.com/docs/sql-reference/server/branch-permissions/),
  [commit graph](https://www.dolthub.com/docs/architecture/storage-engine/commit-graph/), [merges](https://www.dolthub.com/docs/sql-reference/version-control/merges/),
  [SQL procedures](https://www.dolthub.com/docs/sql-reference/version-control/dolt-sql-procedures/), [CLI](https://www.dolthub.com/docs/cli-reference/cli/).
- lakeFS: [internals](https://docs.lakefs.io/concepts/internals/), [RBAC](https://docs.lakefs.io/security/rbac/), [access control in Community](https://docs.lakefs.io/security/access-control-lists/),
  [hooks](https://docs.lakefs.io/guides/hooks/), [branch protection](https://docs.lakefs.io/guides/protect-branches/), [auditing](https://docs.lakefs.io/admin/auditing/), the [blog](https://lakefs.io/blog/) index.
- Cancho DB: `docs/spec/token.md`, `docs/spec/commit.md`, `docs/spec/l3a.md`, `src/login.cho`, `docs/m3-engine.md` (6dc, 6dd), `docs/claims.md`.

## 1. What each one is

- **Dolt** is a MySQL-compatible SQL database whose tables are versioned like Git: commits, branches, merges, diffs.
  "In Dolt, the content is the set of tables in the database at that point in time, identified by a content address"
  (commit graph).
- **lakeFS** versions objects in an object store, not rows: "lakeFS is an interface to manage objects in an object store.
  The actual data itself is not stored inside lakeFS directly" (internals). Tables reach it as files of a table format.
  Its blog presents branches as a guardrail for agents ("Agentic Data Sandbox: How to Run AI Agents Safely on Production
  Data"; "AI Agent Guardrails: Why Prompts Aren't Enough and What to Put on the Data"; blog index).
- **Cancho DB** is a SQL database served over PostgreSQL's wire protocol, with its own engine (or as a proxy in front of
  PostgreSQL), whose every commit is recorded in a signed log, together with the authority it ran under
  (`docs/spec/commit.md`, `docs/spec/token.md`).

Branching an agent's work is in all three. The comparison below is about what surrounds the branch.

## 2. The guarantees, side by side

| | Dolt | lakeFS | Cancho DB |
|---|---|---|---|
| **What is versioned** | SQL tables, row and cell | objects (files) | SQL rows |
| **A branch** | "a pointer to a commit" (commit graph) | "a zero-copy operation ... a pointer to the source commit" (internals) | a slot of the page file sharing the source's pages, constant time; at most 16 (6dc, C254) |
| **Who may write: where it is decided** | MySQL users and grants, "stored in the .doltcfg/privileges.db file" (access management); branch permissions `admin`, `write`, `merge` in `dolt_branch_control` (branch permissions) | RBAC policies "very much like AWS IAM", **lakeFS Enterprise** (RBAC); Community "runs with a single administrator user" (access control in Community) | a token, signed by a root key that need not be on the server, checked by the server at every statement: principal, branch pattern, effects per table, expiry (`docs/spec/token.md` §1) |
| **Where that is not enforced** | "Anything that runs outside of an authenticated SQL session bypasses branch permissions entirely. That includes the local Dolt CLI" (branch permissions) | not in the pages read | whoever holds the page file holds the data: the token binds clients of the server, and the log, not the file (§4 below) |
| **Reads** | "all users, even those without an entry at all, still have read access to all branches" (branch permissions); table grants are MySQL's (access management) | an action like any other under RBAC (RBAC) | the token's read effects, per table and column, checked at every statement (`docs/spec/token.md` §1, `tests/engine_wire.py` logins) |
| **Giving another party less, without the server** | not in the pages read (grants are made by a user with `GRANT OPTION`, access management) | not in the pages read | yes: whoever holds a token's last key appends a block, offline; a block can only narrow (`docs/spec/token.md` §1, §5) |
| **Authority that ends by itself** | not in the pages read | not in the pages read | a block's `expiry`; revocation of a token and of everything attenuated from it (`docs/spec/token.md` §1, §4) |
| **Protecting the main branch** | `merge` grants merging "with dolt_merge. Does not allow arbitrary writes" (branch permissions) | "Only merges are allowed into protected branches", with pre-merge hooks that block on failure (branch protection, hooks) | a token's branch pattern; the call `cancho_merge` granted or not; a merge needs `write` on every table of the target (6dd) |
| **A merge** | three-way, cell-level; conflicts and constraint violations leave the transaction "incomplete" to be resolved, or committed anyway with `@@dolt_allow_commit_conflicts` (merges) | three-way "by examining the presence and identity of files"; a conflict fails the merge unless `source-wins` or `dest-wins`, which "applies to all conflicting objects" (internals) | three-way by key over row images; a conflict, a unique value taken or a reference broken refuses it whole, naming the keys; nothing to resolve in place (6dd, C255) |
| **What a commit says about who** | author, date, message; `--author` is "an explicit author" given by the client; `dolt_commit()` defaults to "the authenticated SQL user" (SQL procedures) | "the committer, timestamp, and a commit message, along with arbitrary key/value pairs" (internals) | the principal's public key, the token's id, the effects, the statements' hashes, the time (`docs/spec/commit.md` §2) |
| **Proof of who** | optional: `dolt commit -S` signs with GPG; `dolt log --show-signature` (CLI) | not in the pages read | every commit signed by the server's log key (`docs/spec/commit.md`); the agent itself signs nothing (§4) *(corrected 7 Dec 2026: since 6de an agent that logs in by challenge attests each commit made in its name, through the sidecar, and `tools/verify.py --require-attest` refuses a commit it did not attest; C257)* |
| **Tamper evidence** | content addresses; "This metadata is considered when creating the content address" (commit graph) | "A commit is identified by its commit ID, a digest of all the contents of the commit"; a Merkle tree of ranges (internals) | a chain of signed records, each naming its parents; `state` chains the changes (`docs/spec/commit.md`, `docs/spec/state.md`) |
| **Whether each commit was permitted, checked by a third party without the server** | not in the pages read | not in the pages read | **yes, L2**: each commit against its token's chain of signatures, revocations, expiry, principal, branch, effects; three independent verifiers (`docs/spec/token.md` §4) |
| **The data re-derived from the record** | the commit graph holds the data itself, content-addressed (commit graph) | the commit's Merkle tree addresses the objects (internals) | **L3a**: the facts of each commit replay to the state the log commits to (`docs/spec/l3a.md`) |
| **Reads recorded** | not in the pages read | **Enterprise**: an audit log that "can be used to show what data users accessed"; "Writes are system-only" (auditing) | no: a read makes no commit (open, §5) |
| **SQL** | MySQL-compatible | none: objects, and table formats over them | PostgreSQL's wire protocol; a subset of its SQL on the engine; through the proxy, PostgreSQL itself, behind the proxy's guard (README) |

## 3. What Cancho DB has that the pages read do not show as part of the others

1. **Authority is a signed object, not a server's table.** A token is made by a root key that need not be on the server,
   is narrowed offline by whoever holds it (an agent handing a sub-agent less), and expires by itself. Dolt and lakeFS
   decide authority from users, grants and policies kept by the server (access management; RBAC).
2. **The authority is part of the evidence.** Each commit names the token it ran under and the effects it had, and a
   verifier that holds only the log, the tokens and the root's public key decides, commit by commit, whether it was
   permitted (L2). In Dolt and lakeFS the record says who committed and what changed; that the committer was allowed to is
   the server's word (pages read).
3. **The evidence is checked by more than one implementation.** The log's rules are a spec (`docs/spec/`), with three
   verifiers written apart (Python, cancho, Go) that must agree on every vector.

What is **not** a difference: branching an agent's work (all three), tamper-evident history (all three, by hashing), a
three-way merge that stops on a conflict (all three), protecting a main branch so that only merges reach it (all three),
signing a commit (Dolt, optionally, with GPG).

## 4. Where Cancho DB's guarantees stop today

These bound every claim made from §3.

1. **The server can act as the agent.** A client logs in with its token and the 32-byte seed of the token's last key, from
   which the server checks the key (`src/login.cho`: "the decoded bytes: the token, then the 32-byte seed of its last key").
   So the server learns the key, and could append blocks and make commits in the agent's name. The guarantee holds against
   the agent; against the operator of the server, it holds only for what the log was shown before. `docs/spec/token.md` §1
   asks for a proof of possession and leaves it to the connection protocol: what the server built sends the key itself.
   *(Corrected 7 Dec 2026: since 6de a client can log in by signing a challenge, so that the key never reaches the server
   (C256), a server can refuse the password that carries it (`logins=challenge`), and the agent attests each commit made in
   its name, so a commit it did not make is visible to `tools/verify.py --require-attest` (C257). That is detection, not
   prevention: the server still signs every commit, and a password login still sends the key.)*
2. **The server signs every commit, and chooses the time.** "`time` is the server's claim ... L2 does not make the clock
   honest" (`docs/spec/token.md` §4).
3. **A merge's writes are not among its effects.** A merge records `call cancho_merge`; L2 cannot tell from the log that
   the token could write the tables it changed. L3a's replay shows what was written (6dd; `docs/m2-branches.md` D38).
4. **Reads leave no record.** An agent that reads what it may read, and sends it elsewhere, is in no log.
5. **The engine serves a subset of SQL**, one statement at a time, and 16 branches.

## 5. What would make the claim true end to end

The proposition: *an agent cannot exercise authority it was never granted, and everything it did is evidence a third
party can check without trusting the server.* Each item is a design to write before code, in `docs/m3-engine.md`.

1. **The agent's key stays with the agent.** The login proves possession by signing a challenge, not by sending the seed;
   each commit carries the agent's signature over what it asked for (its statements' hashes and effects); L2 checks that
   signature under the token's last key. Then a server cannot make a commit in an agent's name, and §4.1 closes.
   *(Built since, as a login by challenge and attestations that the verifier reads: `docs/m3-engine.md` 6de, C256, C257.)*
2. **A merge records the tables it wrote** as effects of its commit, so L2 sees them (§4.3).
3. **A signed record of reads**, per token, with what was read named by commitment, not by value (§4.4).
4. **Time bounded by the client**: the agent's signature covers a time the verifier can compare with the server's (§4.2).

Of these, (1) is the one that changes what the system is: without it, the evidence is the server's; with it, the
evidence is the agent's and the server's together.

## 6. Not compared here

Neon (not read for this comparison); DoltHub and lakeFS Cloud as services;
speed; scale. Each would be its own section, read from its own sources.
