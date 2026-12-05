# M3, the engine: design

Status: **design, nothing built.** Written before any engine code, as `docs/design.md` requires. Claims are measured where they can be (section 4) and say what they leave out. Open questions are answered at a
recommended default so the work can start; each is the owner's to overturn (section 8).

M3 in [`design.md`](design.md): *cancho storage (single writer, WAL, B-tree or LSM) and an executor for the SQL subset, behind per-feature flags. Exit: the differential suite passes on the declared subset; crash
and fsync-fault tests pass.* M1 is the demand test and the owner has said to go on.

## 1. What changes and what does not

A statement passes six layers (`design.md`). Today layer 4 (the executor) and layer 6 (storage) are **PostgreSQL**: the proxy lowers a statement to the IR, checks it against the token, and sends PostgreSQL the
guard's rendering; the capture triggers produce the row changes; the commit is two-phase (PREPARE, log, COMMIT PREPARED).

M3 replaces layers 4 and 6 with code in this repository. **Unchanged:** the protocol front, the lexer, parser and lowering, the guard and the token check, the commit builder, the log directory, all three verifiers
and the L3a replay verifier. The commit's `changes` and `state` are still defined by `state.md`; the engine is simply the *producer* instead of the triggers.

M3 does **not** remove PostgreSQL from the stack: catalog emulation for the client list (`pg_catalog`, `information_schema`, what the drivers ask at connect) is M4. Until then the engine serves a database
that PostgreSQL is not needed for **only when a client does not need the catalog**; the default stays PostgreSQL, and the engine is switched on per database (section 7).

What the engine has to run is exactly the IR (`spec/ir.md`): `Select2` (distinct, items, from, joins, where, group by, having, order by, limit, offset), `Insert`, `Update`, `Delete`, the four DDL kinds, and
expressions (operators, `Unary`, `In`, `Case`, `Cast`, calls). The lowering already refuses what is outside; the engine's *declared subset* is that, minus what a flag has not yet switched on.

## 2. What the language gives, and what it does not

Read from the compiler's own docs (`docs/file-writes.md` in the cancho repository) and builtins, not assumed:

* **Files:** `file_pwrite` and `file_pread` at an offset, `file_sync` (`fsync(2)`), `file_truncate`, `file_size`, `file_lock` (`flock`, released when the process ends), `dir_rename` (atomic `renameat` in one
  directory), `dir_sync` (so a rename is durable), `dir_open_new`, `dir_remove`. There is **no `fdatasync`**, and an append handle's `pwrite` still appends.
* **fsync failure is fatal.** After `EIO` the kernel may have dropped the dirty pages and cleared the error, so a second `fsync` can say `Ok` for data that is gone (PostgreSQL's 2018 "fsyncgate"). The engine
  treats any failed sync as the end of the process and recovers from the log on restart; it never retries.
* **Linux only for durability.** On macOS `fsync` does not flush the drive's cache; the file-writes document promises nothing there, and so does this one: *the engine's durability claims are for Linux.*
* **No ordered container.** `std.map` is a hash map; there is no sorted map, B-tree or sort in the standard library. The engine brings its own pages and tree. (Sorting for `ORDER BY` is the engine's too.)
* **Memory** is regions of 64 KiB and heap boxes (`box_slice`); a page cache is a heap box of fixed-size slots, written once at start.

## 3. Decisions

**D-M3-1. The current state of a branch is a copy-on-write B+tree.** Fixed 4 KiB pages with a CRC-32 (`std/crc`), keys and values as bytes, single writer. A write never changes a page that a root still
names: it writes new pages along the path and a new root. A **branch is a root pointer**, so `cancho_fork` is O(1) instead of the copy of 2.5 s per million rows measured for PostgreSQL (`m2-branches.md`), and two
branches share every page they have not written. The alternative, an LSM, is rejected for now: it makes a consistent branch cheap only with a manifest as complicated as the tree it saves, and the point reads
the IR is made of (`where key = ...`) are what a B+tree is good at.

**D-M3-2. History is a delta store, not old pages.** `AS OF`, replay and the verifiers need every past row version; keeping old page versions would keep every erased row inside them. So the tree holds
**only the current state** and the history is the append-only **delta segments**, one record per row change with the images and salts, exactly the shape of `cdb.delta` today (`spec/l3a.md` section 9) and the
shape `erasure` already scrubs (`m2g-erasure.md`). `AS OF c` is the branch's tip tree with the deltas after `c` applied backwards, as now (243 to 279 ms to rebuild 100,000 rows from 70,000 later deltas, `m2-branches.md` section 3.4 as corrected); signed
snapshots (M4) bound that. **A page no root names any more is overwritten with zeros** (it may hold an erased row's old image), which erasure needs and which costs one write per freed page.

**D-M3-3. The log is the commit authority; the root swap is the commit point of the data.** The order of one commit, each step synced before the next, is:
1. the delta records are appended to the delta segment and synced;
2. the new tree pages are written to unused pages and synced;
3. the commit record is appended to the log and synced (as today, `store.append`);
4. the new root is written to the **superblock** slot that is not current (two slots, alternating, each with a CRC and a sequence number) and synced.

At start the engine reads both superblocks, takes the valid one with the larger sequence, and compares its sequence with the log's tip: **a log that is ahead of the superblock is rolled forward** (steps 1 and 2
completed before step 3, so the pages are there: the superblock is written from the log record), **a superblock that is ahead of the log is a bug** and the engine refuses to start. So nothing is ever acknowledged
that the log does not hold, and nothing the log holds can be lost to a torn superblock. No separate WAL is needed: the delta segment and the log are the write-ahead record.

**D-M3-4. The executor interprets the IR.** One tree-walking interpreter over the bytes `ir.lift` and the guard already produce; no second parser. A feature (section 6) is switched on only when its differential
tests pass; a statement that needs an off feature is refused with a rule tag (`engine-feature-off`) before anything runs, so a flag can never change an answer, only whether there is one.

**D-M3-5. Types are what the IR carries.** Values are null, 64-bit integers and bytes (`ir.md`); `bigint`, `integer`, `smallint`, `boolean`, `text`, `varchar` and `bytea` map onto them. Others (`numeric`,
`timestamp`, `uuid`, `jsonb`) are not in the first subset and are refused at `create table`. **Text compares as bytes** (the `C` collation): the differential database is made with `LC_COLLATE=C`, and the page says
the engine does not claim PostgreSQL's default locale ordering. NULL follows PostgreSQL's three-valued logic and sorts last ascending.

**D-M3-6. The row image is the one the capture makes.** `to_jsonb(row)::text` of the supported types is simple enough to reproduce byte for byte, and the image is what the facts hash (`state.md`). Keeping it
means the engine's `changes` and `state` for a statement can be compared with the capture's **byte for byte** in shadow mode (section 7): the strongest oracle available, and it needs no new verifier.

**D-M3-7. Everything below the executor goes through one small file module**, `store`-style, with a numbered *crash point* before and after each write and sync of D-M3-3. A test build kills the process (or
fails the call) at point *n*; that is how the crash and fsync-fault tests of section 5 are made without a fault-injecting kernel.

## 4. What was measured

`scripts/measure_fsync.py` (kernel calls from Python on this machine, an ext4 virtual disk in the sandbox, 300 repeats; two runs agree):

| what | median |
|---|---|
| `pwrite` of 4 KiB, no sync | 0.5 µs |
| `pwrite` of 4 KiB and `fsync` | 107 to 115 µs |
| the commit of D-M3-3 (deltas, 3 pages and the superblock, three fsyncs) | **530 to 580 µs** (95th percentile 0.8 to 1.0 ms) |
| the same without the superblock (two fsyncs) | 230 to 310 µs |

An engine commit is therefore **about 0.6 ms of file writes**, against **3.77 ms for one Ed25519 signature** (`m1-commit-path.md` section 5.11, measured by the compiler's own benchmark) and the 6.2 ms a point
statement costs through the proxy today. **The signature, not storage, is the bottleneck**, so M3 is not a speed project: its gain is that a statement no longer makes PostgreSQL round trips and a two-phase
commit, and that fork and `AS OF` become cheap. Claimed: that. Not claimed: any throughput number for the engine, which does not exist yet. These timings are for **this disk**: a virtual disk may not honour a
flush, a real SSD with a volatile write cache can be slower or faster, and a spinning disk is two orders of magnitude slower. The test that matters is the crash test, not this table.

## 5. Gates (written before the code)

1. **Model test of the tree.** Random operations (put, delete, get, range, fork, drop a branch) on the B+tree against a Python model (a sorted dict per branch), with restarts, tens of thousands of cases; the
   tree after every restart equals the model; a flipped bit in any page is caught by its CRC and refused.
2. **Crash points.** For every crash point *n* of D-M3-3 and every commit of a scripted session: kill at *n*, restart, then (a) the engine starts, (b) its state equals the model after exactly the commits the log
   holds (all or none of the interrupted one, never part of it), (c) the three verifiers accept the log and L3a accepts the log with the delta segments. Torn writes are made by truncating the last page or
   superblock to every length.
3. **fsync faults.** A sync that fails at each point: the process stops (no retry, no acknowledgement of the commit), and the restart passes gate 2.
4. **Differential against PostgreSQL** (`LC_COLLATE=C`), per feature: the statements of `tests/lower_diff.py` and `tests/parse_diff.py` (and the expression differentials they share), as it applies, the `sqllogictest` corpus, answered by both, compared as sets (as ordered lists where there is an `ORDER BY`); and the **`changes` root** of every write against the capture's.
5. **Shadow run** (section 7) over the existing end-to-end suites with no divergence.
6. **A feature is on only when its row of the table in section 6 is green**; the table is the engine's declared subset, in the repository, with the test for each row.

## 6. Slices

| Slice | Delivers | Gate |
|---|---|---|
| **M3a** (built, below) | the page file, superblocks, the COW B+tree (bytes to bytes), fork (a slot made the same tree) | gates 1 and 2 on the tree alone, with the crash-point module; gate 3 and the page cache are not in it |
| **M3b** (the sweep built, 6c; the delta tree comes with the rows in M3c/M3d) | the zeroing and reuse of freed pages; the delta store as a tree; recovery from a log ahead of the superblock | gate 2 with the log; `AS OF`-style reconstruction equals the model |
| **M3c** (built, 6d and 6h) | tables, the row encoding and image (D-M3-6), the catalog of tables inside the engine, `create table` and `drop table` | the image equals `to_jsonb` for every supported type, on the corpus |
| **M3d** (built, 6f to 6h; the delta tree is not) | the executor for `insert`, `update`, `delete` and `select ... where <key> = <constant>`, and the engine's `changes` | gate 4 for these; `changes` equals the capture's |
| **M3e** (built, 6h) | predicates on any column, range scans on the key, `order by`, `limit`, `offset`, `distinct`, `in`, `case`, `cast`, `like` | gate 4 |
| **M3f** (built, 6i and 6j: `count`, `sum`, `min`, `max`) | aggregates and `group by`, `having` | gate 4 |
| **M3g** (built, 6k and 6l: nested loop; inner and left) | joins (nested loop first) | gate 4 |
| **M3h** (built, 6q and 6r: `add column`; an index is a recorded name, no tree is built) | `alter table`, `create index` (an index is a second tree) | gate 4 on the catalog after each |
| **M3i** (6n and 6o: the history, `AS OF`, a fork and an erase are built in the engine and its harness; merge and the proxy's functions are not) | native `cancho_fork`, `AS OF`, `cancho_merge`, `cancho_erase` on the engine | the existing fork, as-of, merge and erase end-to-end suites pass on it |
| **M3j** (designed as seven slices, 6s; not built) | the shadow run, then a database option to serve from the engine | gate 5, then the full gate on the engine for one database |

## 6b. M3a, built

`src/pager.cho` (4 KiB pages, a CRC-32 each, read and written by number, the crash hook), `src/btree.cho` (the copy-on-write B+tree: get, put, delete, and `next_after` for ordered scans; no recursion, a fixed scratch
buffer), `src/pstore.cho` (the superblocks, the catalog page and the commit), `proxy/btcheck.cho` (a command-line harness over all three), `tests/btree_check.py`, `tests/pstore_check.py`, 28 mutants.

**What differs from section 3, corrected in place.**
* **The superblocks are pages 1 and 2 of the page file, not a separate `super` file** (Q7 said a directory with `pages` and `super`). One file means one handle and one `fsync` target, and the superblock is
  protected the same way as every page, by its CRC, and not by a sector's atomicity: a superblock write that tears leaves a page whose CRC does not match, so the other superblock is current. The first page
  handed out is 3.
* **A page write that reaches the last non-zero byte of a superblock is a whole one**, because the rest of a superblock is zeros: a torn write of 100 bytes makes the commit visible and one of 1 byte does not; the
  test says so.
* **The catalog is 16 roots** (slots), not named branches; names come with M3i.
* **A crashed creation is refused, not repaired.** A file that is not empty and holds no valid superblock is refused (`err 102`) rather than read as an empty database, so a flipped bit in the only
  superblock cannot lose a database silently; the catalog page being written and the superblock not leaves exactly such a file, and the operator makes the engine directory again (there is no data in it).
* **The tree does not merge thin pages** and **does not reuse pages**: a delete that empties a leaf drops it, nothing else is rebalanced, and a page no root names is garbage until M3b zeroes and reuses it. The page
  cache is not built (every read is a `pread`).

**What the tests found.** The first versions of both tests passed mutants they should have killed: a tree of 5-byte keys never had an internal split (a page holds 400 of them), and deleting in random order never emptied
a subtree one page at a time. The tests now build a tree of 40,000 100-byte keys (three levels, internal splits) and delete it in key order and in reverse. One mutant is equivalent and is left out, with the reason in
`tests/mutants.py`; another (a short read accepted) is equivalent because the CRC still refuses the page.

## 6c. M3b, built: the sweep; and the delta store moves into the tree (a correction)

**Built:** `pstore.sweep` and the pager's free list. A page is *named* if it is reached from the trees as they are now (committed or not) or from the catalog of **either** superblock on disk (the one before the current is the
fallback for a damaged current one, so its pages stay). Every other page is overwritten with zeros, goes on a free list and is handed out again before the file grows; the sweep ends with an `fsync`. So **what a delete
removed is gone from the file two commits and a sweep later, not before**, which is the rule erasure on the engine (M3i) will follow. A crash in the middle of a sweep leaves pages that nothing names, zeroed or
not: nothing to repair, and the crash test of 6b now runs through sweeps. The sweep reads every page of every tree (it is a mark and sweep, not reference counts): simple, and its cost is the size of the data; it
is run when asked, not at every commit. Checked by `tests/pstore_check.py` (a deleted value's bytes before and after; five 700-byte values filling a page; a file rewritten for 60 commits stays 5 times smaller;
uncommitted work survives; the fallback superblock still works; random scripts against the model; the `fsync` seen with `strace`) and nine more mutants.

**Corrected: the delta store is a tree, not append-only segment files** (D-M3-2 and step 1 of D-M3-3 said segments, synced before the pages). A second file would need its own torn-tail repair and its own order against the
superblock, and erasure would have to rewrite it as the proxy rewrites the statement store today. Kept as one more tree in the page file (keyed by the order number), the deltas are committed by the same
superblock as the data they describe, atomically, with no extra `fsync`; erasure is a put of the scrubbed record and the sweep above. What it costs: a row image must fit a tree value (800 bytes) until overflow
pages exist, which Q9 already says; and history shares the page file with the current state, so "move old segments to cold storage" (design.md) becomes a snapshot question for M4, not a file move. The commit
order is therefore: pages (data and deltas) and catalog, `fsync`, the log record, `fsync` (as today), the superblock, `fsync`; recovery compares the superblock's sequence with the log's tip as D-M3-3 says.

## 6d. M3c, part 1, built: the row, its image and its keys

`src/row.cho`: a table definition (columns, types, key places), the stored row, and the three things made from it: the **image** (`to_jsonb(row)::text`, byte for byte: jsonb's key order of shorter names
first, its `", "` and `": "`, its string escapes, `\\x` hex for `bytea`), the **plain key** (`jsonb_build_array(<key columns>)::text`) and the **stored key** (integers big-endian with the sign bit flipped,
text with a terminator, so that stored keys sort as the key columns do). `tests/row_check.py` puts 1,051 random rows of 40 random tables into PostgreSQL and compares all three; 17 mutants.
Not built yet of M3c: the catalog of tables in a tree and `create table` (the IR's `Ddl` carries only the kind and the table's name, so the column definitions have to come from the parsed statement, not from the
IR: the executor of DDL reads the parser's tree). Stated limits: text is taken as bytes (that it is valid UTF-8 with no NUL is for the executor to check before a row is stored); a row or key that does not fit
its buffer is refused.

## 6e. A correction to D-M3-4, found before the executor is written: the IR is not enough to execute

D-M3-4 says the executor interprets the IR and nothing else. Reading the lowering (`src/lower.cho`) shows three things the IR does not carry, because it was made for effect inference and inference does not need them:

* **The kind of a literal.** `true`, `false`, a number that is not an integer (`1.5`) and a string are all written `Const bytes`: the boolean `true` and the string `'true'` are the same IR, as are `1.5` and
  `'1.5'`. PostgreSQL types them differently (`select 'true' = true` is a boolean comparison because of the other side; `select 1.5 || 'x'` and `select '1.5' || 'x'` differ in how they resolve).
* **A table's columns.** `Ddl` is a kind and a table name. The columns, types, `not null`, `primary key` and `default` of a `create table` are only in the parser's tree.
* **The names of a select's output columns**, which a client is sent before any row.

So the executor takes, beside the IR, **what the lowering knew and did not write**: for each `Const`, in order, its kind (integer, other number, string, `true`, `false`, `null`); for a `create table`, the column
definitions read from the tree; for a select, the output names. They are produced by the same walk that writes the IR (one more output array of the lowering), so the IR stays what the log commits to and the three
verifiers are untouched; the executor refuses a statement whose side information does not match its IR one for one. What this costs: L3b (replaying statements from the log) will need the same information
recorded, or a later IR version that carries literal kinds; that is noted for when bound values are recorded, not solved here.

## 6f. M3d, part 1, built: the expression evaluator, against PostgreSQL

`src/eval.cho` evaluates one IR expression over bound rows to a typed value: comparisons, `AND`/`OR`/`NOT` in three-valued logic, integer arithmetic at the width PostgreSQL uses (`smallint`, `integer`,
`bigint`, with its out-of-range and division-by-zero errors), `LIKE`/`ILIKE` and their negations, `||` on text, `IS [NOT] NULL`, `IN`, `CASE`, `CAST` between integers, booleans and text. The lowering now
notes the kind of each literal beside the IR (6e), and the row format carries the integer width.

**The rule that makes it safe to be incomplete:** the evaluator may *refuse* (`unsupported`), and when it answers, the answer is PostgreSQL's. `tests/eval_check.py` runs random expressions (most well typed, some
not) as `select <e> from t` on both, over twelve rows with nulls and the limits of each integer type, and compares `pg_typeof`, every row's value, or the SQLSTATE. Six seeds of 4,000: **no disagreement**; of the
expressions PostgreSQL answers with values the engine refuses about 9 %. Refused on purpose: numbers that are not integers, `varchar` as a cast target, `LIKE` on `bytea`, a literal beside a non-integer in
arithmetic (PostgreSQL has other operators of those names), `IN` over mixed types or with a failing member, parameters, calls, and **any error computed from constants alone**.

**What the differential found** (each was a wrong answer or a wrong error before it was fixed; none was guessed in advance):
* PostgreSQL reports the **leftmost** type error of an expression, and `CASE`, `AND` and `OR` check that a condition is a boolean before they read what follows it;
* an operator given a **constant NULL** is folded to NULL when the statement is planned, so the other side's division by zero or overflow never happens; a constant `false` decides an `AND` the same way, and a `CASE`
  whose conditions are constants is simplified before any row is read;
* **`- 2147483648` is an `integer`**: the minus sign joins the literal before the literal has a type;
* `x IN (...)` is an array of the members that name no column at one common type, plus separate comparisons of the others, so mixed types change the answer;
* `varchar` is `character varying`, a type of its own; `LIKE` exists on `bytea`; `null - text` resolves to an operator on another type.

## 6g. M3d, part 2, and M3e: the statements (design, written before the code)

**D-M3-8. A branch is one tree.** A key of the tree is a table's number (`u32`) and then the row's stored key (6d); table number 0 is the catalog of tables, whose keys are table names and whose values are a
table's number, its definition (6d), and for each column whether it is `not null` and its default. So a branch is still one root, a fork is still one copied slot, and the sweep (6c) needs to know nothing about
tables. *What this costs:* `drop table` deletes the table's rows one by one (a path of pages written for each), where a tree per table would drop a pointer; a tree per table needs the sweep to follow roots held
inside values, which is not built. A stored key is at most 196 bytes and a stored row at most 800 (the tree's limits): a longer one is refused (`engine-too-big`), never cut.

**A statement is a new root, or nothing.** A statement reads the tree it was given and writes into a copy-on-write descendant; if it fails, its root is dropped and the pages it wrote are garbage for the next
sweep. So an `update` reads the rows as they were before it began (no row is seen twice), and a failed statement changes nothing, with no undo code.

**Which error.** PostgreSQL reports the first error it meets, and what it meets first depends on the order it reads rows in and on how it orders the conditions of a `where` (by estimated cost), neither of which
the engine reproduces. So the engine does not stop at its first error: it finds **every error the statement could raise**, and
* if they all have one SQLSTATE, that is the answer (it is PostgreSQL's whatever its order);
* if they have several, the statement is refused (`engine-ambiguous-error`): PostgreSQL fails too, with one of them.

Three places where whether there is an error at all depends on the order, each refused (`engine-order-dependent`) rather than guessed:
* **a `where` whose conditions are joined by `AND`**: the engine computes every top-level condition for a row. No error: the row is kept if all are true. An error in one and every other one true: an error.
  An error in one and another false or null: PostgreSQL raises or not according to which it computed first;
* **an `update` that changes a key** to the key that another row of the same statement is moving away from (`set id = id + 1`): PostgreSQL fails or not according to which row it writes first. A new key that
  meets a row that stays, or two rows that take one new key, are a certain `23505`;
* **a `limit` or `offset`** on a statement in which some row raises an error: PostgreSQL may stop before reaching it.

An `insert` has an order of its own (its rows as written, each stored before the next is checked), so its first error is exact; errors of its constants come before any row is stored, as PostgreSQL finds them
when it plans.

**Assignment.** A value stored in a column is converted as PostgreSQL's assignment does: a string literal is read as the column's type, an integer into another integer type with a range check (`22003`),
anything into `text`; any other pair is `42804`. Text that is not valid UTF-8 or holds a zero byte is refused.

**`changes`.** Each statement lists what it changed: the table, the plain key, the image before and the image after (6d), a row whose image did not change left out, a changed key as a delete and an insert:
what the capture records for the same statement (`m1-commit-path.md`). The oracle in the tests is PostgreSQL itself, the table read before and after the statement.

**Order.** `order by` compares integers as numbers, booleans false first, text as bytes (D-M3-5), nulls last ascending and first descending unless said. Rows that compare equal come in key order, where
PostgreSQL's order for them is whatever its plan gives: the tests compare such results as sets.

Not in this slice, refused with `engine-unsupported`: aggregates, `group by`, `having`, joins, a table with no primary key or with a `unique` column, `alter table`, indexes, and types outside D-M3-5.

## 6h. M3d, part 2, and M3e, built: what the differential found, and what it costs

`src/tables.cho` (the catalog inside the tree), `src/exec.cho` (what the statements share, and SELECT with `where`, `order by`, `limit`, `offset`, `distinct`), `src/execw.cho` (INSERT, UPDATE, DELETE,
CREATE TABLE, DROP TABLE), `proxy/enginecheck.cho` (the harness: statements on standard input over a page file) and `tests/engine_check.py`.

**The test.** A random history (create and drop table, insert, update, delete, select; many statements wrong on purpose) is run by the engine in two processes with a commit and a sweep between, then by
PostgreSQL 16 statement by statement; a statement the engine refuses is rolled back in PostgreSQL so the two stay in step. Compared: the SQLSTATE of an error; the column types and rows of a select (in
order where the `order by` decides it); the row count of a write and its `changes` against the table read from PostgreSQL before and after. **20 seeds of 2,000 statements: no disagreement**; of the 28,114 statements
PostgreSQL answers the engine refuses 312 (1.1 %). Beside it: 63 fixed statements the engine must *answer* (so that a change which only refuses more cannot pass as "never wrong"), 6 statements whose outcome
in PostgreSQL does depend on its order, each refused as such (below), and the page file read as bytes after a delete and after a drop. 70 mutants of the three files and of the assignment in `src/eval.cho`
are all killed; three more were equivalent and are not listed (a sort that is not stable: equal rows have no order to keep; the assignment calling the conversion as an explicit cast: `assignable` has already
left only the pairs where the two agree; `<>` taken as a bound of a scan: it sets neither end).

**What the differential found** (not guessed in advance):
* **An output column without an alias has a name, and `order by` binds to it first.** `select cast(k as text) from t order by k` orders by the *text*: PostgreSQL names a cast after what is cast and a CASE
  after its ELSE (if that is a column or a call; else after the type, or `case`), and a bare name in `order by` is an output column before it is a table's. The lowering took only written aliases, so the
  engine ordered by the integer; with two output columns of that name PostgreSQL says the name is ambiguous. Fixed in `src/lower.cho` (which changes the IR of such a statement: it now names the expression
  that is ordered by), with 11 hand-written cases and 6 mutants.
* **`null / 0` is null**: a division's error needs both operands, which the evaluator had right and one of the fixed cases had wrong.

**The order dependence is real, and is PostgreSQL's cost model, not the text's order.** With rows stored 3, 2, 1: `where k > 2 and 10 / (k - 2) > 0` and the same conditions written the other way round both
answer without an error (the cheaper condition is computed first wherever it is written); `select 10 / (k - 2) from t order by k limit 1` answers (the limit is reached first); `update t set k = k + 1`
succeeds and `update t set k = k - 1` fails with `23505`. A sixth, `where k = 3 and 10 / (k - 2) > 0`, PostgreSQL answers by looking the key up and never reading the row that would divide by zero. The engine refuses all six, and the test holds PostgreSQL to
exactly these outcomes, so a planner that changes them is noticed.

**Measured** (one process, no `fsync` between statements, a table of an integer key, an integer and a short text; `enginecheck` on this machine):

| | |
|---|---|
| 20,000 inserts, one a statement | 4.1 s (4,900 a second) |
| the page file after them | 192 MiB: 9.8 KiB a row |
| a select with a predicate over the 20,000 rows | 0.67 s (30,000 rows a second) |
| `where k = 77`, and an update of that row, among the 20,000 | 0.2 ms each (a scan before the lookup by key was built: 0.7 s) |
| `where k >= 100 and k < 110` | 0.8 ms |
| an update of every row | 2.7 s; the file grows by 234 MiB |
| a sweep after it | 0.8 s, 108,517 pages (424 MiB) freed |

These are the costs of what is *not built*, and they are large: **every statement copies the path of pages from the root for each row it writes and nothing is reused before a sweep** (so the file is fifty
times the data until one runs); a scan goes down from the root for every row and checks the CRC of each page on the way, with no page cache. They
are M3b's page reuse within a transaction and the page cache of gate 3. Neither changes an answer.

**The lookup and the range scan by key** (`bounds` in `src/exec.cho`). When the key is one column of integers or text and a top-level condition compares it with a constant, a `select`, `update` or
`delete` reads only the keys that condition allows. *This is only done when no condition of the `where` can raise an error* (each is made of columns, constants, comparisons, `AND`, `OR`, `NOT`, `IS NULL`
and `IN`): a row that is not read is a row whose error is not found, and the rule of 6g is that every error is found. So `where k = 77 and a / b > 1` is still a full scan, and says so here rather than
answering by luck; every row that is read is still judged by the whole `where`.

*Corrected (6bo, slice 2).* "A constant" above did not include a parameter, though PostgreSQL's planner takes one for a constant and the engine had
already refused, before any row, one that cannot be read as the column's type. So `where k = $1`, which is what a driver sends, read the whole table:
76 ms a lookup on 100,000 rows where the same lookup with the number written in the statement took under 0.1 ms. A parameter the client bound is now a
constant here (one the engine binds itself for a subquery's value is not), and a string or a parameter compared with an integer key is read as that
integer: 0.11 ms. The first measure is the binary before the change and the second after, 200 lookups each, by hand.

**Not built yet, as before:** the engine's delta tree and the `AS OF` reads over it, transactions over several statements (a statement is its own), the output column names a client is sent, and
everything listed above as refused.

## 6i. M3f: aggregates, `group by`, `having` (design, written before the code)

**What is answered.** `count(*)`, `count(x)`, `sum(x)` over `smallint` and `integer` (a `bigint`), `min(x)` and `max(x)` over the integer types and `text`; `group by` expressions (an integer constant is the
place of an item, as in `order by`); `having`; and `order by`, `distinct`, `limit` over the groups. Refused (`engine-unsupported`): `sum` over `bigint` and `avg` (PostgreSQL's answer is a `numeric`, a type
the engine does not have), any other function, an aggregate inside an aggregate, in a `where` or in a `group by` (errors in PostgreSQL, with rules of their own), `distinct` inside an aggregate.

**How.** The row phase reads the rows the `where` lets through and computes, for each, the `group by` expressions and every aggregate's argument. With no `group by` the aggregates are accumulated as the rows
are read; with one, the rows' group values and arguments are kept, sorted by group, and accumulated run by run (so a grouped query is bounded by what the engine can hold: 262,144 rows, refused beyond). The
group phase then computes `having`, the items and the `order by` expressions once a group, **with no row bound at all**: the evaluator is given *slots*, a value for the expression that starts at a given
place, and each aggregate and each occurrence of a `group by` expression is one. So nothing in the group phase can read a column that is not grouped, by construction.

**The check PostgreSQL makes (`42803`).** Every column an item, the `having` or an `order by` names must be inside an aggregate or inside an expression that is one of the `group by` expressions. The engine
compares expressions as bytes of the IR. A column that is not covered is `42803`, except when the table's key is among the `group by` expressions: PostgreSQL then allows every column (they depend on the
key), and the engine refuses rather than reproduce that rule.

**Errors.** As 6g: every error is found (a row's group expression or aggregate argument is computed for every row the `where` lets through, `having` for every group, the items for every group `having`
keeps), one SQLSTATE is the answer, several are refused, and any error under a `limit` is order-dependent. A `sum` whose running total could leave the `bigint` range in some order of the rows is
order-dependent too (it cannot happen below four thousand million rows of `integer`, and is not tested).

## 6j. M3f, built: what the differential found

The grouped path is in `src/execs.cho` (SELECT moved there from `src/exec.cho`); the evaluator's slots are in `src/eval.cho`. `tests/engine_check.py` now writes grouped selects too (aggregates over
columns and expressions, wrong types, columns that are not grouped, `having`, `order by` places and aggregates, `limit`). **40 seeds of 2,000 statements: no disagreement; of the 53,982 statements PostgreSQL
answers the engine refuses 1,144 (2.1 %).** 88 fixed statements must be answered and are; 10 whose outcome depends on PostgreSQL's order and 9 the engine refuses on purpose are pinned with what PostgreSQL
16 does for each. 105 mutants of the engine, 35 of them of the grouped path and the slots.

**What the differential found** (each a wrong answer, or a claim of an error PostgreSQL does not raise, before it was fixed):
* **A `having` condition with no aggregate in it is not a condition on groups.** PostgreSQL moves it into the `where` and applies it to rows before they are grouped; a `having false` means nothing is read
  at all, not even the `where`. So `select k, sum(10 / (k - 2)) from t group by k having k > 2` never divides by zero, and `select count(*) from t where 10 / (k - 2) > 0 having false` answers no rows. The
  engine, which had computed every row first, said `22012`. It now refuses (`engine-order-dependent`) whenever a row or a group raises an error in a query that has such a condition; with no error the
  answer is the same either way.
* **`select distinct` over items that cannot differ is a `limit 1`.** `select distinct 'x' from t where 10 / (k - 2) > 0` stops at the first row and never reaches the division. An error under `distinct`
  is now order-dependent, as under `limit`.
* **A cast to the column's own type is nothing.** With `k` a `smallint`, `group by cast(k as smallint)` groups by `k`, so `select k ...` is legal (and, `k` being the key, so is every other column).
  The engine compared the bytes of the IR, found `k` outside every `group by` expression and said `42803`. A column under a cast in the `group by` now makes an ungrouped column a refusal, not an error.
* **`group by - 1` is a place** (`42P10`), like `order by - 1`: the minus joins the literal before PostgreSQL asks what it is. Refused.
* And one false alarm, which was the test's: an item can be *named* `k` by a cast or a CASE (6h), and then `order by k` is that item and does not break ties; the generator now writes the table's name
  before the key.

**Two PostgreSQL versions, found by CI.** The gate's first run of the evaluator's differential on GitHub's runner disagreed on one expression, `cast(y as integer)` with `y` a `bytea`: PostgreSQL 16.15
(this machine) has no such cast (`42846`), the runner's newer PostgreSQL has one. The tests said "PostgreSQL 16" and were being run on two versions without saying so. Now each prints the server's version;
a cast between `bytea` and an integer is refused; and what a refused statement does in PostgreSQL (the pinned outcomes above) is held to on version 16 and printed as a note on any other. **The engine
answers only where the versions it is tested on agree**, which is two, not every one.

**Limits of this slice.** A grouped query with a `group by` keeps a record for every row the `where` lets through and sorts them (262,144 rows or 16 MiB, refused beyond); without `group by` the rows are
only counted through. `sum` over `bigint`, `avg`, and every function that is not one of the four aggregates are refused. The overflow of a `sum` is not tested (it needs more rows than the test makes).

## 6k. M3g: joins (design, written before the code)

**What is answered.** `from a, b`, `a join b on ...` and `a left join b on ...`, any number of tables up to eight, each table once (a table joined to itself is refused: the IR names a column by its
table's real name, so two uses of one table cannot be told apart by the engine). Everything a one-table select has (items, `where`, `order by`, `distinct`, `limit`, aggregates, `group by`, `having`) works
over the joined rows.

**How.** A nested loop in the order the tables are written: the first table is read from the tree as before, the others are read once into memory, and each `on` is computed as soon as its table is bound; a
`left join` whose `on` is true for no row of its table binds that table to a row of nulls once. This is the simplest thing that is right; a join of two tables of *n* rows computes *n²* conditions, which
is the cost of having no hash join, and is said here rather than found by a user.

**Errors, and why conditions must be quiet.** PostgreSQL pushes a condition down to the table it speaks of, picks the join order and the join method, and so may compute a condition for a row that joins
with nothing, or never compute it for one that does. Whether a condition that *can* raise an error *does* is therefore the planner's business more than ever. So in a statement with a join **every
condition of the `where` and of every `on` must be one that cannot raise an error** (columns, constants, comparisons, `AND`, `OR`, `NOT`, `IS NULL`, `IN`: the rule of the lookup by key, 6h;
*corrected (6cs):* and a parameter, refused here until 6cs though its value is the same for every row); any other is
refused (`engine-unsupported`) before a row is read. With quiet conditions the set of joined rows is the same for every plan, and the items are computed for exactly those rows, so their errors are found as
for one table.

**Not in this slice:** `right` and `full` joins, a table joined to itself, `using` and `natural`, the lookup by key under a join, and any join method but the nested loop.

## 6l. M3g, built: what PostgreSQL showed about joins

`rows_next` and `join_load` in `src/execs.cho`, `bind_join` in `src/exec.cho`. The random history now writes selects over two and three tables (commas, `join`, `left join`, conditions between
columns of different tables, grouped and not). **30 seeds of 2,000 statements, with everything since 6h in them: no disagreement; of the 39,686 statements PostgreSQL answers the engine refuses 912
(2.3 %).** 109 fixed statements must be answered; 10 depend on PostgreSQL's order and 16 are refused on purpose, each pinned with PostgreSQL 16's outcome. 120 mutants of the engine, 13 of them of the join.

**The rule of quiet conditions is not caution, it is needed.** With `fw` holding the rows (1, 5) and (9, 0) and `fz` the keys 1 to 3:
* `select fz.k from fz, fw where fz.k = fw.wk and 10 / fw.m > 0` is a **division by zero** in PostgreSQL, and so is the same written with `join ... on ... where`: the condition on `fw` alone is pushed down
  to `fw`, and computed for (9, 0), a row that joins with nothing. A nested loop that asked the `where` of joined rows would have answered `1`;
* `select fz.k from fz join fw on fz.k = fw.wk and 10 / fw.m > fz.k` answers `1`: that condition speaks of both tables, so it is computed for rows that join only.
The engine refuses all three (`engine-unsupported`): which conditions PostgreSQL pushes where is its planner's, and the engine does not model it.

**What the differential found:**
* **An `on` sees only the tables of its own join.** `a join b on c.x = ... join c on ...` and `a, b join c on a.x = ...` are errors in PostgreSQL (`42P01`: the table is joined later, or stands before the
  comma, which binds looser than `join`). The lowering resolved the name against every table of the statement, and the engine joined on a row that was not bound yet. Fixed in `src/lower.cho`: while an
  `on` is lowered the scope is its own join's tables (4 hand-written cases, 3 mutants).
* **Minus signs fold into a constant as PostgreSQL reads it**, so `order by - - 1` is the first item and `group by - - 9` a place that does not exist. A constant under any number of minus signs is now
  refused in both.
* Grouping by the key of a joined table frees that table's columns (the rule of 6i, now for any column in a join: refused rather than decided).

**Cost, said plainly.** A join of tables of *n* and *m* rows computes *n × m* conditions; the tables after the first are held in memory (16 MiB, 262,144 rows, refused beyond); there is no hash join
and no lookup by key under a join. Not built: `right` and `full` joins, a table joined to itself, `using`, `natural`.

## 6m. Gate 2 with statements: a crash at every durable step

M3a's crash test (6b) stops the tree alone. `tests/engine_crash.py` does it to the engine with statements: a history of six commits (creates, multi-row inserts, updates that change keys, deletes, a
dropped table, three sweeps) takes 534 page writes and `fsync`s; it is run 1,068 times, stopped at each step with the write torn at 0 and at 100 bytes, and a new process then reads every table. What it
finds is **always the tables of a commit, and exactly the commit expected**: the last one whose superblock was written whole before the step (each of the seven states is found after some crash). After
every restart a table is created, committed and read back by a third process, and the other tables are unchanged: the file a crash leaves is one that takes writes.

Two things it showed that the page could have got wrong by assertion:
* **A torn write can be a whole write.** A superblock is a few bytes at the head of a page of zeros, so a write of it cut at 100 bytes leaves exactly the page a whole write would: the commit is
  there. The test first held that a torn superblock write always falls back to the commit before, which was false for this layout; it now allows either answer for that one step and no other.
* **A crash while a new file's two superblocks are first written leaves a file that is refused** (3 of the 8 cases: the file is not empty and holds no valid superblock, which must not read as an
  empty database, 6b). It holds nothing, and has to be deleted by hand. That is a rough edge of making a database, not of running one, and it is not smoothed over here.

What this is not: a power failure (a stopped process leaves what it wrote; a machine may lose what was not synced, which is what the order of D-M3-3 is for and what only gate 3's failing `fsync` and a
real power test would show), nor a test of several branches or of the delta tree, which do not exist yet.

## 6n. The history inside the tree (design, written before the code; it settles what 6c left open)

6c moved the delta store into the page file "as a tree". This says which tree, and what a record is.

**D-M3-9. The history is undo entries in the branch's own tree.** Beside the tables (table numbers from 0, D-M3-8) the tree holds, under the number `0xFFFFFFFF`:

    0xFFFFFFFF, then (2^63 - 1 - t) as 8 bytes, then a key K of the tree   ->   what K held before transaction t first wrote it: `0` (nothing), or `1` and the value

where *t* counts the branch's transactions from 1. Every write of a key outside the history (a row, a table's entry in the catalog, the counter of table numbers) first records this, unless transaction
*t* already has an entry for K (the first value is the one before the transaction). What follows from it, each a reason for the choice:

* **`AS OF t` is the tip with the entries after *t* applied**, newest first, which is the order the keys sort in (hence the inverted number): a `put` of the old value or a `del`, onto a root that is
  thrown away afterwards. It is an ordinary tree, so every statement of the engine reads it unchanged, tables that were dropped since included (the catalog is undone like any row);
* **a fork carries its history**: the entries are in the tree a fork copies the root of, shared page for page, at no cost;
* **a commit is atomic with its history**: one root holds the rows and what they were;
* **`changes` is in the tree**, not only in memory: the entries of transaction *t* name every key it wrote and the value before; the value after is the tip's (or the next entry's);
* **erasing a row is deleting its entries** and the row, then the sweep of 6c: no second store to scrub in step with the first.

*What this costs.* A write is three more descents of the tree (is there an entry, what is the old value, store the entry), which roughly doubles the work of a write that is already the slow part
(6h); the history is never trimmed (a retention rule is M4's signed snapshots); an entry's value is the old row plus a byte and its key the row's key plus twelve, so the limits of D-M3-8 fall to **184
bytes for a stored key and 780 for a stored row**; `AS OF` far back writes a page path for every entry it undoes (garbage until the next sweep), where a persistent structure would share: correct first.

**What a transaction is, for now:** each statement that writes is one (the harness numbers them); transactions of several statements, and which transaction a commit of the log is, belong to the proxy's
use of the engine (M3j). Nothing in the entries depends on that.

**Gate.** At random points of the random history of 6h the tables are read; later, `AS OF` each of those points must read the same bytes, also from a new process after a commit, after a sweep, and on
a fork. Erasure and merge are M3i and are not claimed by this.

## 6o. The history, built: AS OF, a fork, an erase; and what the test corrected

`remember`, `put_key`, `del_key`, `as_of`, `last_txn` and `mark_txn` in `src/exec.cho`; `erase` in `src/execw.cho`; `!txn`, `!asof`, `!fork`, `!branch` and `!erase` in the harness.

**AS OF.** A random history of some 300 writes (inserts, updates that move keys, deletes, tables dropped and made again under the same name) is cut at 11 points where every table is read. Later each
point is read again with `!asof`: by another process after a commit; after a sweep and more writes; on a fork that has since been written to (12 points, the fork's own included); and on the branch the
fork was made from, which is byte for byte as it was. All equal, on 16 seeds. A statement that writes while the past is being read is refused (`engine-as-of-write`).

**A fork is a copied root** (`!fork` copies a slot of the catalog): its cost is nothing and its history is the branch's, because the history is in the tree (D-M3-9).

**An erase** (`!erase delete from T where KEY = CONSTANT`) removes the row, with no entry made for its removal, and every entry of its key. Checked on the file's bytes and on what is read: a row that was
updated and a row that was deleted are both still in the file after two commits and a sweep (their past is history, and `AS OF` reads it); after their keys are erased and two commits and a sweep, no
byte of either is in the file, `AS OF` any earlier transaction they are not there, and a third row that was not erased still has its past. An erase with any other `where` is refused.

**This corrects 6h and claim C152**, which said a deleted row is gone from the file two commits and a sweep later. That was true of an engine with no history; with one, *a `delete` is not an erasure*,
which is the product's point and also what the capture does in front of PostgreSQL (`m2g-erasure.md`). The test that held the old claim failed the moment the history was switched on, and now holds the
new one.

**What the erase test found in the design:** the number of a branch's last transaction was read off its newest history entry. Erasing the newest entries made the next statement take a number that had
been used, and `AS OF` that number then read the wrong state. The number is now kept in the tree by itself (under the history's prefix alone, before every entry) and never derived.

**Measured, with the history on** (as 6h: one process, no `fsync` between statements; 6h's own numbers are from before it):

| | before (6h) | with the history |
|---|---|---|
| 20,000 inserts, one a statement | 4.1 s (4,900 a second) | 11.1 s (1,800 a second) |
| the page file after them | 192 MiB | 633 MiB: 32 KiB a row |
| an update of every row | 2.7 s | 6.7 s |
| a sweep after it | 0.8 s | 2.2 s, 281,162 pages (1.1 GiB) freed |
| the tables AS OF 10,000 transactions back, twice | | 7.4 s |

So the history costs what 6n said and more: a single-row insert now writes three paths of pages (the entry, the row, the number) where it wrote one, and none is reused before a sweep. **The engine is
correct and wasteful**; the remedy is the one 6h names (a page written by the statement in progress can be written again in place, since no root names it yet), built next (6p).

**Not built, and not claimed:** transactions of several statements (a statement is one; the rule that a transaction's first value of a key is the one kept is written and has no test, since no statement
writes a key twice); merge; erasing the past of a table that was dropped (the erase finds a table by its name: erase the keys first); a retention rule (the history only grows); the log's commit ids
in place of the harness's transaction numbers (M3j).

## 6p. A statement writes its own pages again in place (built)

6h and 6o measured the waste: every write copied the path of pages from the root, and nothing was reused before a sweep. The remedy, as designed there:

**D-M3-10. A page handed out since the statement began is no root's yet, so it may be written again where it is.** The pager marks the pages it hands out inside a *window* (`pager.begin`, which the
caller opens for each statement); when the tree replaces a page that carries the mark, it writes the new page over it instead of taking another (`new_page` in `src/btree.cho`, which now knows which page
of the path each new page replaces). A page from before the window is never touched: that is still what makes a statement a new root or nothing (6g), `AS OF` a throwaway tree, and a fork free.

*The bargain the caller keeps:* within a window, of the trees it builds from one tree it uses only the newest. The engine's statements already did (each is a chain of roots); `btcheck`, which forks and
reads old roots at will, opens no window and so runs exactly as before, with all its tests.

**Measured** (as 6o; before and after this change, the history on in both):

| | before | now |
|---|---|---|
| 20,000 inserts, one a statement: the file | 633 MiB | 324 MiB (16 KiB a row) |
| the same rows, 100 a statement: the file | | 69 MiB (3.4 KiB a row), 3,800 rows a second |
| an update of every row, one statement: the file grows by | about 470 MiB | 3.7 MiB |
| the crash test's history: page writes and syncs | 1,762 | 928 |

Time is unchanged for single-row statements (1,900 a second): it goes to walking down the tree and checking each page's CRC three times a row, which is the page cache that is still not built. What a
single-row statement still wastes is one path of pages per statement, each superseded by the next statement's: reclaiming those without a sweep means freeing a page as soon as the root that named it is
replaced *and* no committed root names it, which is bookkeeping this slice does not have.

**Beside PostgreSQL, on the same machine and the same statements** (20,000 rows of an integer key, an integer and a short text; PostgreSQL 16.15 over a socket, the engine through its harness with no
`fsync` between statements, which flatters the engine):

| | PostgreSQL | the engine | |
|---|---|---|---|
| 20,000 inserts, one a statement | 1.6 s (12,900 a second) | 9.7 s (2,100 a second) | 6 times slower |
| a select with a predicate on a column that is not the key | 3.5 ms | 645 ms | 180 times slower |
| `count(*), sum(a)` over the table | 1.4 to 20 ms | 632 ms | 30 to 450 times slower |
| an update of every row | 0.09 s | 5.4 s | 60 times slower |
| a row by its key | 0.08 ms | 0.1 to 0.2 ms | about the same |

**So no: the performance problem is not solved** (as measured here; 6t is what was then done about it). What 6p solved is the size of the file. Reading is slow because every row is found by walking down from the root and every page on the way is read
from the file and its CRC checked again: there is no page cache and no cursor that stays on a leaf. Writing is slow for the same reason three times a row (6o). Both are known work (a cache of checked
pages, a scan that moves along the leaves), neither is built, and nothing here should be served to anyone who counts milliseconds until they are.

**Tests.** Everything that ran before runs through it: the random history against PostgreSQL (12 seeds), `AS OF` and the fork (whose untouched branch is exactly the property at risk), and the crash at
every step (928 steps, 1,856 crashes). Four mutants: writing over a page a root names, and keeping the marks of an earlier statement, are each killed by a wrong answer within twenty statements; two
that write a page over the wrong one of the path are killed too. Switching the reuse off is not a wrong answer, so no differential sees it: `tests/engine_crash.py` holds the step count under 1,200 for
that (a version that forgot the leaf's number took 1,422).

## 6t. Speed: a cache of checked pages, a scan that stays on a leaf, a statement's pages written once (built)

6p's table beside PostgreSQL said the engine was 6 to 450 times slower and why. Four changes, each measured, none changing an answer:

1. **A cache of pages in the pager** (8,192 slots, a slot a page number): a page is read from the file and its CRC checked once, then served from memory; a page that is written, zeroed or (by the test
   hook) damaged is dropped from it first.
2. **A scan that stays on a leaf** (`btree.scan_step`): the next row of a scan is the next entry of the leaf already in hand, and the tree is walked from the root only when a leaf is used up.
   (`next_after` is now that function with a leaf it forgets, so there is one account of the walk.)
3. **A statement's own pages are written once.** A page of the open window (D-M3-10: no root names it) is kept in the cache and goes to the file when the window closes or at a `sync`, however many
   times the statement wrote it; if another page wants its slot it is written first. The order of a commit (D-M3-3) is unchanged: everything is in the file before the `fsync` that precedes the superblock.
4. **Nothing above a page written in place is written again**, and the walk down looks at the pages above the leaf where they are in the cache instead of copying them.

**Beside PostgreSQL 16.15 again, same machine, same statements** (the engine still with no `fsync` between statements):

| | PostgreSQL | the engine before (6p) | the engine now |
|---|---|---|---|
| 20,000 inserts, one a statement | 1.6 s | 9.7 s | 3.7 s (5,400 a second): 2.3 times slower |
| the same rows, 100 a statement | | | 1.3 s (15,000 rows a second) |
| a select with a predicate on a column that is not the key | 3.5 ms | 645 ms | 6 ms |
| `count(*), sum(a)` over the table | 1.4 to 20 ms | 632 ms | 7 ms |
| an update of every row | 0.09 s | 5.4 s | 0.97 s: 11 times slower |
| a row by its key | 0.08 ms | 0.1 to 0.2 ms | 0.03 ms |

**So: reading is where PostgreSQL is; writing is not.** A write still walks the tree four times a row (is there a history entry, what is the old value, store the entry, store the row), and each walk copies the
leaf it changes. An update of every row is the worst case of that, and PostgreSQL does it eleven times faster. The file is no smaller than in 6p (a single-row statement still leaves a path of pages
for the sweep). The comparison is also kinder to the engine than it looks: PostgreSQL was durable at every statement and spoke over a socket; the engine did neither.

**Tests.** The random history against PostgreSQL, `AS OF`, the fork, and the tree's own model and crash tests all run through the cache. `tests/engine_crash.py`: the same six commits are now 94 writes
and syncs (they were 928: most pages are written once), each still stopped at and checked. `tests/engine_big.py` is new and is the test of point 3: 30,000 rows rewritten five times after two sweeps
have scattered the free pages, so that pages of one statement compete for slots; the sums a model predicts are read back, now and from a new process and `AS OF` the first load (a cache that dropped
the unwritten page instead of writing it answers `engine-damaged` there, tried by hand). The fixed statements gained a table of several leaves, without which a scan that read one entry past a leaf's
end passed every test. 7 mutants.

## 6u. What PostgreSQL does on a write, read in its source, and what was taken from it (built)

After 6t the engine read as fast as PostgreSQL and wrote 2 to 11 times slower. Instead of guessing further, PostgreSQL's own write path was read (a shallow clone of `postgres/postgres`) and the
engine's was profiled (`valgrind --tool=callgrind`, an update of every row).

**The profile.** About 500,000 instructions a row, 90 % of them in five loops that each walk a whole page: some twelve passes over 4 KiB for every row written (the leaf copied out of the cache, built
again entry by entry, its tail zeroed, copied back; twice, for the row and for its history entry; and two lookups that copied a leaf each).

**PostgreSQL, for the same write** (files in its tree):

| PostgreSQL | the engine after 6t |
|---|---|
| changes the page where it is in the buffer pool: pin, change, `MarkBufferDirty` (`heapam.c`, `heap_insert`; `bufmgr.c`) | copied the leaf out, rebuilt it, copied it back |
| a page is slotted: an insert moves a few line pointers and appends the tuple (`bufpage.c`, `PageAddItemExtended`) | rebuilt every entry of the leaf |
| looks a key up by binary search over the line pointers (`nbtsearch.c`, `_bt_binsrch`) | walks the entries, which have no index |
| remembers the last leaf and skips the walk down when the next key belongs there (`nbtinsert.c`, `_bt_search_insert`) | walked from the root four times a row |
| the old version of a row stays on its page (`README.HOT`); nothing else is touched and nothing is looked up | looked up whether it had an entry, looked up the old value, and inserted an entry elsewhere in the tree |
| is durable by a record of the change in a log written in order; pages are written later (`xlog.c`) | writes whole pages at every commit |

**Taken from it:**
1. **A leaf that is the statement's own is changed where it is in the cache** (`put_in_place`, `del_in_place` in `src/btree.cho`; `pager.own`): the entries after the one written are moved, and nothing else.
   It is open only for a page of the open window that is already marked to be written (D-M3-10), so no page a root names is ever touched; anything else, and an entry that does not fit, takes the way
   that was there before.
2. **What is known is not looked up.** An update and a delete have the old row in hand, and an insert has just found the key absent: the history entry is written from that (`remember_known`), without
   the two walks. This rests on a transaction being one statement in which no key is written twice; a transaction of several statements takes the old way (`set_once`), which is the tested one for
   the catalog and for rows that change key.
3. **A lookup reads the leaf where it is** (`leaf_get`), copying only the value.

**Measured**, as before, PostgreSQL 16.15 beside it:

| | PostgreSQL | after 6t | now |
|---|---|---|---|
| an update of every row (20,000) | 0.09 s | 0.97 s | 0.14 s |
| a delete of half the rows | | | 0.12 s |
| 20,000 inserts, one a statement | 1.6 s | 3.7 s | 2.4 s (8,200 a second) |
| the same rows, 100 a statement | | 1.3 s | 0.73 s (27,000 rows a second) |

**So a statement that writes many rows is now within a factor of two of PostgreSQL; a statement that writes one row is not**, and its cost is no longer in the tree: each such statement copies a path of
pages once (it owns none when it starts) and writes them all at the end. That is the last row of the table above, and it is a decision of this design (D-M3-3: the tree is the durable state, there is
no log of changes), not something a faster loop removes.

**Not taken, and why.** *Slotted pages and binary search:* a change of the page format; the profile no longer points there first. *The last leaf remembered:* worth doing for loads in key order.
*A log of changes with pages written later:* the one thing that would make a single-row commit cost a hundred bytes instead of sixteen thousand, and shrink the file; it turns D-M3-3 round and
touches every crash test, so it is to be designed on this page before any code, not slipped in as a speed-up.

**Tests.** The same as 6t, all through the new paths (the random history on 10 seeds, the crash at every step, statements larger than the cache, the tree's model). 8 mutants of the three changes are
killed. Two were not and are not listed, each because the code allows less than the mutant tests: `pager.own` asks that the page is of the open window, and a page marked to be written always is;
and a first version of `own` marked a clean page itself, a branch no test reached (it needs sixteen thousand pages written by one statement), so that branch was removed rather than left untested.

## 6q. M3h: `alter table ... add column`, `create index`, `drop index` (design, written before the code)

The parser's closed DDL is `create table`, `alter table T add [column] <column>`, `drop table`, `create [unique] index N on T (columns)` and `drop index N` (`src/stmt.cho`). What the engine does with
the three it does not yet run:

**`alter table T add column C ...`.** The table's definition gains the column and **every row is written again with the column's default, or null** (a path of pages a row, less since 6p). PostgreSQL
does not rewrite (it remembers the default beside the definition); the answers are the same, the cost is not, and the cost is said. As PostgreSQL: a column that is `not null` with no default is an error
(`23502`) if the table has a row and is taken if it has none; a default is checked as for `create table`; a name the table has is `42701`; `primary key` on the new column is `42P16` for a table that
has a key, which every table of the engine does. The history keeps each row's old form and the old definition, so `AS OF` before the statement reads the table as it was, columns and all.

**`create index`.** An index that is not `unique` changes no answer: the engine records its name (so that `drop index` and a second `create index` of the same name answer as PostgreSQL does: `42P07`)
and builds nothing. That is honest only because the engine claims no speed: when it has indexes to read by, this is where they are built. **A `unique` index is refused** (`engine-unsupported`): it is a
constraint, and holding it needs the index that is not built.

**`drop index N`.** Removes the name; a name that is not an index is refused by the lowering (the snapshot it reads lists the indexes: `index N on T`), as now in front of PostgreSQL.

**Where the names go.** The catalog (table number 0) gains keys of the form `0x00000000, 0x01, <index name>` whose value is the table's name: a table's name cannot begin with the byte 1, so the two
kinds of key do not collide, and `drop table` removes its table's indexes with it (as PostgreSQL does).

**Gate.** The random history of 6h gains these statements; answers and the tables afterwards equal PostgreSQL's; `AS OF` across an `add column` reads the old shape.

## 6r. M3h, built

`alter_add`, `create_index` and `drop_index` in `src/execw.cho` (the column definitions of `create table` and of `add column` are read by one function); index names in the catalog
(`tables.index_key`), listed for the lowering as `index N on T`. The random history writes them (columns added with and without defaults, taken or refused; indexes made, made twice, dropped). **8
seeds of 3,000 statements with everything since 6h: no disagreement**; 132 fixed statements answered; `AS OF` before an `add column` reads the table in its old shape (the history test adds columns
too); 14 mutants, the engine's group now 152.

As designed in 6q, with nothing found to correct: an `add column` writes every row again; an index that is not `unique` is a name and nothing more, and a `unique` one is refused. What PostgreSQL does
and the engine now matches: a `not null` column with no default (or a default of null) is `23502` on a table with rows and taken on an empty one; a second primary key is `42P16`; an index and a table
share one space of names (`42P07` either way); `drop table` takes the table's indexes with it.

## 6s. M3j: what stands between this engine and a client (design; none of it is built)

Everything above is the engine and a harness that reads statements from a pipe. Nothing a client connects to uses it. This section is the path from one to the other, written as slices with the gate
of each, so that what is missing is a list and not an impression.

**J1. The answer as a client sees it.** A select's answer has column *names* (PostgreSQL's rules for a column without an alias, of which the lowering knows the `order by` part, 6h), type identifiers,
and values as text (`t`/`f`, digits, bytes as they are; the wire's binary format is refused). An error is a SQLSTATE *and* a message; the engine has the first. A command has a tag (`INSERT 0 3`).
*Gate:* the bytes after the proxy's framing equal PostgreSQL's for the random history, names and tags included; messages are compared by SQLSTATE only, and the page says so.
*Built of it: the names.* `lower.output_names` writes, for a select, the name of each output column: an alias, or the one PostgreSQL makes up (a column's, a function's, a cast's type as the catalog
spells it, `case`, `?column?`), a `*` giving its tables' columns. `tests/engine_check.py` now compares them with the names in PostgreSQL's row description for every select of the random history (8 seeds
of 3,000 statements, aliases included: no disagreement; 6 mutants). The values as text and the tags followed (6v); the messages are not built.

**J2. Transactions.** `begin`, `commit`, `rollback`: a transaction is a root of its own that the statements of one connection build on, published or dropped at the end. The history's rule for a key
written twice in a transaction (6n) is then exercised for the first time. One writer at a time: a second connection's write waits or is refused; which, and what a reader sees meanwhile (the last
published root: snapshot isolation for free), is decided there. *Gate:* the random history cut into transactions of random length, with rollbacks, against PostgreSQL at `read committed` run one
connection at a time; interleavings are a separate test with its own model.

**J3. Parameters and the extended protocol.** `Parse`/`Bind`/`Execute` with `$n`: the evaluator refuses a parameter today. The types PostgreSQL infers for parameters are a rule of their own.
*Gate:* `tests/ext_e2e.py`'s statements, against the engine.

**J4. The facts of a commit.** The log's `changes` and `state` are hashes over facts: the table, the key, the salted hash of the image before and after, a salted commitment to the key
(`spec/state.md`, `spec/l3a.md` section 9). The engine has the images (the history's entries and the tip); it has no salts. They go beside the values they blind: one for a key, one for each version of a
row, made when the row is written, **erased with it** (which is the point of them, `m2g-erasure.md`). The engine's `changes` for a transaction is then computed from its entries.
*Gate:* the three L3a verifiers accept a log whose facts the engine made, with `--delta` exported from the engine's history; and for the same statements the engine's facts equal the capture's but
for the salts (the images are already equal, C150).

**J5. The shadow run.** The proxy, serving from PostgreSQL as now, also gives each statement to the engine and compares: the answer (J1) and, at commit, the facts' images. A statement the engine
refuses ends the comparison for that database (PostgreSQL ran a write the engine did not), and the proxy says so and goes on. Nothing the engine does can change what a client is sent.
*Gate 5 of section 5:* a workload runs for long enough to matter with no disagreement; the measure is how much of it the engine answered.

**J6. Serving.** A database option: statements are answered by the engine, PostgreSQL is not there. Needs J1 to J4, `cancho_fork`, `cancho_merge` and `cancho_erase` as functions of SQL over the engine's
own fork, history and erase (6o), and a merge, which does not exist. *Gate:* the proxy's end-to-end suites (`proxy_e2e`, `fork_e2e`, `asof_e2e`, `merge_e2e`, `erase_e2e`, `l3a_e2e`) with the engine in
PostgreSQL's place, for the statements the engine takes.

**J7. What clients ask beside their statements** (M4's "catalog emulation"): drivers read `pg_catalog` at connect, set session parameters, and ask for the server's version. None of it is in the
subset. Until it is, only clients that send what `psql -c` sends can be served.

*An honest size:* J1 and J2 are each about what a slice above was; J3 and J4 more; J5 and J6 are integration, where the tests get slow and the surprises are in the proxy, not the engine; J7 is open-ended.
M3's exit ("the differential suite passes on the declared subset; crash and fsync-fault tests pass") is met for the engine as a library but for the failing `fsync`; it is not met for anything a client
can reach, and M4's ("one cancho product runs on it in daily use") cannot be met from inside this repository at all.

## 6v. J1 and J2, built: the answer as a client is sent it, and transactions

**J1.** `src/answer.cho`: a column's type as PostgreSQL's identifier, a value as PostgreSQL's text (`t` and `f`, digits with a sign, text as it is, `\x` and hexadecimal for `bytea`, nothing for a null), and
a command's tag (`INSERT 0 3`, `SELECT 2`, `CREATE TABLE`). The harness prints those and `tests/engine_check.py` compares them with **the bytes of PostgreSQL's own messages**: the tag with its
`CommandComplete`, the identifiers and names with its `RowDescription`, each value with its `DataRow`. The test used to turn the engine's values into PostgreSQL's text itself; that translation is now the
engine's and is what is tested. An error is still a SQLSTATE without a message.

**J2.** `begin`, `commit`, `rollback`. A transaction is a tree of its own that its statements build on, one after another; `commit` makes it the branch's and gives the whole transaction one number in
the history, `rollback` drops it. What PostgreSQL does and the engine now matches, each found or confirmed by the differential:
* a statement that fails, fails the transaction: every statement after it is `25P02` until the transaction is ended, and its `commit` answers `ROLLBACK`;
* `begin` inside a transaction is taken (PostgreSQL warns), **but in a transaction that has failed it is `25P02` like anything else** (the first version answered `BEGIN`; the differential found it);
* `commit` and `rollback` outside a transaction are taken;
* DDL is part of a transaction: a table made in one that is rolled back was never made.
After every statement the state PostgreSQL reports to a client (`I`, `T`, `E`) is compared with the engine's.

**A refusal inside a transaction fails the transaction**, as an error does. There is nothing else it could honestly do: the statement did not run, and the statements after it were written for a state
in which it had. (The test then fails PostgreSQL's transaction too, so the two stay in step.)

**The history's rule for a key written twice** (6n: what a key held *before the transaction* is its one record) was written and untested while a transaction was one statement. It is exercised now:
the history test writes transactions of several statements on the same rows, some rolled back, and `AS OF` before each reads what was there. Inside a transaction the writer no longer trusts what it
knows about a key (6u, point 2) and looks, as designed.

**20 seeds of 3,000 statements with transactions in them: no disagreement** (the engine refuses 880 of the 37,627 statements PostgreSQL answers, 2.3 %); 172 fixed statements answered, 28 of them a
script of transactions; 179 mutants of the engine, 10 of them new (the text of a value, the tags, the identifiers, the two history rules).

**Not built:** one writer at a time is all there is (two connections with transactions open at once do not exist in the harness: that is the proxy's to arrange, J5); isolation levels and savepoints
are refused by the parser; an error's message.

## 6w. The first user: `cancho-hooks`, and what it asks for

All the `cancho-*` repositories were read for what they store in PostgreSQL. Four talk to it at all; one fits. `cancho-hooks` (the webhook delivery service) keeps three tables and sixteen
queries (`sql/schema.sql`, `sql/queries.sql` there), **every column of which is a type the engine has** (`bigint`, `integer`, `smallint`, `text`, `boolean`; its times are integers), its database is optional
and is not its source of truth (its log files are), and it is a product somebody runs, which is what M4's exit asks for. The others: `cancho-ota` (seventeen migrations: `timestamptz`, regular
expressions in checks, foreign keys that cascade), `cancho-web` (an example with a `json` column), `cancho-sheets` (a browser *of* PostgreSQL).

So the order of work from here is hooks' sixteen queries, and the measure is how many of them the engine answers as PostgreSQL does. What they need that was not built when this was written:

| | queries that need it |
|---|---|
| parameters (`$1`, `$1::bigint`) | all 16 |
| `returning` | 6 |
| `coalesce`, `greatest` | 4 |
| a subquery (a scalar one, a `count(*)` guard, `ctid in (select ...)`) | 3 |
| `on conflict do nothing` | 2 |
| sequences (`nextval`, `setval`), an identity column | 2, and one table |
| a `with` whose body is a `delete ... returning` | 1 |
| a primary key of several columns; `check`; `if not exists`; a partial index | the schema |

**Parameters first (design).** A parameter is, to PostgreSQL's analysis, what a string literal is: a value of no type yet, which takes its type from what it meets (the other side of a comparison, a
cast, the column it is stored in), and whose text is then read as that type. So the evaluator gives a `Param` node the text bound to it as a literal of unknown type, or a null, and everything already
built for literals applies: `$1::bigint`, `where k = $1`, `values ($1, $2)`, `limit $1`. A parameter also makes the lookup by key (6h) possible, since `k = $1` compares the key with a constant.
*The oracle:* PostgreSQL's extended protocol (`Parse` with no types given, `Bind` with text values), which is what `cancho-pg` sends.

**Built, and where the design was wrong.** "What a string literal is" was false in three ways, each found by the differential within its first 2,500 statements and each now a refusal:

1. *A parameter has one type in a statement, a literal has one at each place it is written.* PostgreSQL gives a parameter the type of its first use and reads the later uses as that type
   (`n > $1 or s = $1` is an error where two literals would not be). The engine reads each use alone, so it answers only where that cannot differ: a parameter used once, or one whose every use
   carries the same cast (`$1::bigint`, which is how hooks writes all of its repeated ones). `$1 between a and b` is two uses (it is `$1 >= a and $1 <= b`), and so is `$1 in (...)`.
2. *A parameter that meets no type is an error (42P18), where a literal is read as text*: `$1 is null`. The evaluator marks a parameter's value until something gives it a type (a comparison
   with a typed value, a cast, the column it is stored in, `||` beside text, `limit`) and refuses a node that leaves one unmet. This refuses more than PostgreSQL does (`$1 = $2`, which
   PostgreSQL reads as two texts).
3. *The statement must name every parameter that is bound, and no other*, and a statement that is not a query takes none.

One rule of literals was wrong too and is corrected with it: in `x in (...)` a string (or a parameter) among integers of several widths is read by PostgreSQL at a width the engine did not
reproduce (out of range at one, in range at another); that is refused now.

An error in reading a parameter's text (`'abc'` bound where an integer is stored) is answered as the error it is, as for a literal.

**Measured.** 20 seeds of 3,000 statements against PostgreSQL 16.15, three in ten of the queries with some of their literals made parameters (bare or cast, now and then one used twice, a null,
text that is no number), sent by the extended protocol: no disagreement; of 13,355 statements with parameters the engine answers 7,140 (rows, changes or the error). 29 fixed statements with
parameters must be answered, 9 are pinned as refused with PostgreSQL's own outcome beside them. 13 mutants, all killed (one survived until a grouped query with text parameters was added: the
arena's start); the engine's group is 192.

**The checklist** (`tests/hooks_check.py`; `tests/hooks/` holds hooks' own `schema.sql` and `queries.sql`). The schema, then 54 calls of the sixteen queries with values, on PostgreSQL and on
the engine; after each call the answers are compared and so is every table. When this was written: **0 of 15 schema statements, 0 of 16 queries**. Six queries are refused only because their
table is not there (`attempts_of`, `endpoints_all`, `schedule_by_id`, `schedules_all`, `schedules_due`, `advance_schedule`), so the schema comes next, before `returning`: a key of several
columns, `if not exists`, `check`, an identity column, a sequence, an index with a condition, and `alter column ... type` to the type it has.

## 6x. The schema of hooks (built; the identity column is 6y, the sequence is not built)

Fifteen statements (`tests/hooks/schema.sql`), none answered when 6w was written, and six of the sixteen queries wait only for their tables. What the statements need, and what each is in the engine:

| in the schema | in the engine | refused |
|---|---|---|
| `create table if not exists`, `create index if not exists`, `add column if not exists` | if the name is there, nothing changes and the answer is the statement's own tag (PostgreSQL adds a notice, which is not an answer) | - (*corrected:* the design refused a definition that would have raised an error had the name not been there. PostgreSQL's source says when it looks: for a table and a column, never, the name is tested first; for an index, the condition and the columns are read first and their errors raised, `src/backend/commands/indexcmds.c`. The engine does the same, and the differential found the index's order before the source was read) |
| `primary key (endpoint, event, replay, attempt)` | the place of each column in the key, which the stored definition and the stored key have had since M3c (src/row.cho): only the statement was missing | - |
| `check (id between 0 and 999999)` on a column | a range: two integers kept with the column's marks in the catalog; a row written with a value outside it (a null is inside) is error 23514 | every other check: not a `between` of the column itself and two integer literals, or a column that is not an integer |
| `alter table attempts alter column endpoint type bigint` | nothing, if that is the column's type | any change of type |
| `create index schedules_due on schedules (next_fire) where enabled` | an index is a name (6l); the condition is taken if it is a boolean column of the table | any other condition |
| `bigint generated always as identity`, `create sequence` | *the next slice*: a counter that a failed statement and a rollback do not take back, which is not what the tree does with anything else | - |

**Not for the proxy.** The guard (src/guard.cho) reads statements with the same parser, and what it lets through goes to PostgreSQL with the proxy's promises about it. None of these forms was
examined for that (an identity column makes an insert's row something the statement does not say). So the parser marks a statement that uses any of them (`st[12]`), and the guard refuses it as
before (`unsupported-statement`); only the engine's harness reads past the mark. *Test:* the guard's own tests, and one case for each form.

**Errors.** 23514 joins the errors of a row (not null 23502, the key 23505): several different ones in a statement are `engine-ambiguous-error`, as everywhere.

**Tests.** The random history gets tables with a key of two or three columns, columns with a range, and the `if not exists` forms (so that the skip and the create are both met); the fixed
statements pin each form; the checklist's schema count goes from 0 to 14 (the sequence stays), and the six queries that waited for tables are answered if parameters (6w) were enough for them.

**Built.** The grammar is in src/stmt.cho, the catalog's marks carry the range (src/tables.cho), a row is tested where its nulls are (src/execw.cho). `tests/hooks_check.py`: **12 of the 15
schema statements** (what is left: the identity column of `schedules`, the sequence, and the index on the table that was not made) and **2 of the 16 queries** (`attempts_of`, `endpoints_all`;
the four others that waited for a table wait for `schedules`). The test's floors are now those numbers.

*Measured:* 20 seeds of 3,000 statements against PostgreSQL 16.15 with three tables in ten keyed by two columns (in either order, the key written for the table), ranges on integer columns,
the `if not exists` forms on names that are and are not there, indexes with a condition, changes of type: no disagreement. 61 fixed statements pin the forms, 8 are refused on purpose with
PostgreSQL's outcome beside them. The guard refuses each form (9 cases). 27 mutants (20 of the engine, 7 of the mark and the guard), all killed; 13 older mutants were moved to the code as it
is now.

*Found on the way, and not new:* `insert into t values (...)` with fewer values than the table has columns is refused as `syntax`, where PostgreSQL fills the rest with defaults. It is a
refusal, so it is safe; the tag is wrong and the statement is common. Not fixed here.

## 6y. An identity column: the one thing a rollback does not take back

`id bigint generated always as identity` is how `schedules` gets its ids, and four of hooks' queries waited for that table.

**What PostgreSQL does.** An identity column is a sequence. Each row an insert reaches draws the next value, before the row is tested: a row that fails its constraints has drawn, and so has
every row before it; the rows after it have not. A value drawn is drawn for good: the statement failing does not give it back, and neither does the transaction being rolled back. A value
cannot be given to the column, in an insert or an update (428C9).

**Why that is a problem here, and the design.** Everything else in the engine is in the tree, and a statement that fails, or a transaction that is rolled back, leaves the tree it started
from (that is the whole of their implementation). A counter kept in the tree would be given back. So:

- the counter is in the tree (the catalog: `0x00000000 0x02` and the table's number, the last value drawn), where a commit keeps it, a fork copies it and a crash leaves it as of a commit;
- every draw is *also* noted outside the tree (`exec.seq_note`), and whoever drives the statements writes the notes into the tree that stays when the tree that has them is thrown away
  (`exec.seq_replay`: after a statement that failed, at a rollback), or drops them (`seq_forget`) when it is the one that stays;
- an insert that fails before any row is stored (an error of a constant, which PostgreSQL raises when it plans) has drawn nothing; one that fails at row r has drawn r + 1 values;
- the counter is no part of the history: `AS OF` reads, and never draws.

*Refused:* a value given to the column (428C9 is not reproduced), an identity column added to a table (each row there would draw), a second one in a table, one that is not an integer.
*A limit of the fork:* a branch has its own counter from the fork on, so two branches give the same ids; a merge of such rows is M4's.

**Built and measured.** 20 seeds of 3,000 statements against PostgreSQL 16.15, three tables in ten with an identity column (whose values show what every insert drew, the failed and the
rolled-back ones too): no disagreement. 41 fixed statements (failures at the first, a middle and no row; rollbacks; a table made and rolled back and made again). In the test a statement
the engine refuses is run by PostgreSQL and taken back *with its sequences set back* (`take_back`), since PostgreSQL would otherwise have drawn where the engine did nothing. 11 mutants.
`tests/hooks_check.py`: **14 of 15 schema statements** (the sequence is left) and **6 of 16 queries**.

## 6z. `on conflict do nothing`; and a wrong answer the new values found

**`insert ... on conflict do nothing`** (no target; hooks writes it on both its inserts, so that a repeat is harmless). A row whose key is there, or was stored by an earlier row of the same
statement, is left out and is no error; its nulls and its ranges are tested first all the same, as PostgreSQL tests them before it looks for the conflict; a row that is left out has still
drawn from an identity column. The tag counts the rows stored. A conflict with a target (`on conflict (k) do ...`) and `do update` are refused by the parser, as before. One of the engine's
forms: the guard refuses it. 13 fixed statements; two in ten of the random inserts carry it; 20 seeds, no disagreement; 3 mutants. `tests/hooks_check.py`: **8 of 16 queries**.

**A wrong answer, there since M3d.** With more kinds of text in the tables (the parameters' values, 6w) the differential met `cast(b as integer)` where `b` is `'3000000000 7abc'`: the engine
said 22P02 (not a number), PostgreSQL 22003 (out of range). PostgreSQL reads the digits first and stops with "out of range" as soon as they pass what the type holds, before it sees what
follows them. The evaluator read the whole text and then judged it. *Corrected by refusing:* digits and then something else is answered (22P02) only when the digits are fewer than five, which
is in range of every integer type; for more it depends on the type and on how PostgreSQL's reader is written, and nothing is answered. Pinned both ways (3 refused with PostgreSQL's outcome
beside them, 5 fixed), 2 mutants. The claim that was false for these texts was C149 ("when the evaluator answers, its answer is PostgreSQL's"): its twelve test rows held no such text. It is true again by saying less, and says so.

## 6aa. `returning`

Six of hooks' queries end in `returning id` (or a list of columns): it is how the service learns that an update or a delete found its row.

**Design.** The items of a `returning` are a select list over the statement's table, read for each row the statement stored (insert, update: the row as it now is, whether or not the update
changed it) or removed (delete). So the parser builds, beside the statement, a `select <items> from <the table>` (the same nodes a SELECT has), and the engine runs that SELECT:

1. *before the statement, over no rows*: its types, its column names, and what is wrong with them. A wrong item is PostgreSQL's error before anything is written or drawn from a counter;
2. the statement, which keeps each row it stores or removes (`exec.ret_row`);
3. *after it, over the rows it kept* instead of over the table.

Nothing of the SELECT was written again for this: the row source is the only thing that differs (`exec.scan_next`).

*Refused:* an item that can raise an error for a row (arithmetic, a cast, `||`): PostgreSQL raises it at that row, with the rows before it written and their identity values drawn, and
here the statement has run whole by then. *(Corrected in place, 6cd: a cast to `text` raises for no value of a type the engine has, and is taken.)* The items must be "quiet" in the sense of 6k (columns, constants, comparisons, `and`/`or`/`not`, `is null`, `in`). An aggregate is refused too.
*Order:* PostgreSQL returns the rows in the order it wrote them, which for an update or a delete is the order it found them; nobody is promised that order, and the test compares the rows
as a set.

**The guard's tags.** A statement of the proxy that has a `returning` or an `on conflict` was refused with those words as its tag. The mark of 6x would have made both
`unsupported-statement`; the mark now carries the refusal the guard gives (`engine_form` in src/stmt.cho: the first form's, which is what the parser said before it could read on), so the
proxy answers these exactly as it did. `proxy/stmtcheck.cho` and `proxy/lowercheck.cho`, which test the proxy's grammar, refuse the engine's forms the same way.

**Built and measured.** 20 seeds of 3,000 statements against PostgreSQL 16.15 with `returning` on two in ten of the random inserts, updates and deletes: no disagreement on the rows returned
(as a set), their names and their types, nor on the changes. 26 fixed statements (with identity columns, `on conflict`, parameters, a key that an update moves), 4 pinned refusals; 5 mutants
of the engine and 2 of the mark (a sixth, of the refusal of an aggregate, was of a test the test before it already made: removed with the test). `tests/hooks_check.py`: **10 of 16 queries** (`patch_address`, `delete_schedule`).

**What is left of the sixteen**, and what each needs: `patch_endpoint`, `patch_schedule` (`coalesce`, `greatest`, and a `case` over parameters); `prune_attempts` (`ctid in (select ...
limit)`: a row's place has no meaning here, and this one is better rewritten in hooks by key); `create_endpoint`, `create_schedule` (`insert ... select` with a scalar subquery);
`delete_endpoint` (a `with` whose body is a `delete ... returning`); and the sequence (`nextval`, `setval`) that two of those use.

## 6ab. `coalesce`, `greatest`, `least`

Hooks' two patch queries are `set c = coalesce($n::type, c)` throughout: "change this column if a value was given". The three are reserved words that PostgreSQL's grammar reads as
expressions of their own, not as functions; the parser refused them as reserved words.

**Design.** The parser reads the three as calls when a `(` follows (a column of such a name stays refused). They are no engine-only form: they have no effect of their own, the lowering
writes them as the `Call` it writes for any function, and the proxy lets them through as it does `upper(x)`. The evaluator computes them:

- the type is the one type of the arguments, as for the branches of a `case` (integers widen, a literal or a parameter takes it, all literals are text);
- `coalesce`: the first argument that is not null, and PostgreSQL does not compute the ones after it, so an error in a later argument is no error (the evaluator computes every node and
  carries an error as a value, which is how `case` already skips what PostgreSQL skips);
- `greatest`, `least`: every argument is computed in order, nulls are left out, the answer is null only if all are;
- *refused:* a constant argument that is an error (`coalesce(c, 1 / 0)`, `coalesce(c, 'abc')` for an integer): PostgreSQL raises it when it plans, or does not reach it, depending on
  what stands before it. (Nothing was written for this: the evaluator already refuses a constant that is an error wherever it is made. Two tests written for it here tested nothing,
  as their mutants showed, and were removed; the refusals are pinned.)

In a grouped select the three are ordinary nodes over the aggregates' values (`coalesce(max(a), 0)`), not aggregates.

**Built, and what the differential corrected.** Two rules were missing from the design, and each was a wrong answer until the random history met it:

1. *`coalesce` of a constant is that constant, to the planner.* PostgreSQL drops the constant nulls and, if what is then first is a constant, takes it as the whole expression and never
   looks at the rest: `coalesce(null, 3000000000, x)` is `3000000000`, and `x = - coalesce(...)` into a smaller column is error 22003 when the statement is planned, whatever the rows
   (the engine answered `UPDATE 0`). A parameter is a constant in the same way. The evaluator now marks the result a constant by that rule.
2. *An aggregate under an operator that folds to null is never computed.* `max(1 % c) - $1` with a null parameter is null to the planner (the operator is strict), so the aggregate is
   gone and its division by zero with it; the engine computed it and answered the error. This was there since the grouped select was written (6i) and needed a null constant beside an
   aggregate to show. Refused now: a grouped expression that comes out a constant and has an aggregate in it.

*Measured:* the evaluator's differential on four seeds of 4,000 expressions with the three functions in them, no disagreement; 20 seeds of 3,000 statements, no disagreement; 22 fixed
statements, 7 pinned refusals; 7 mutants (5 of the functions, 1 of the folded aggregate, 1 of the parser). `tests/hooks_check.py`: **12 of 16 queries** (`patch_endpoint`, `patch_schedule`).

**For the proxy** the three are new statements it lets through (they were refused as reserved words): the hand-written parser cases pin them, and `nullif`, which is not built, stays refused.

## 6ac. A scalar subquery, and `insert ... select` with no table

`create_schedule` in hooks is `insert into schedules (...) select $1::text, ... where (select count(*) from schedules) < 64 returning ...`: one row, if there are fewer than 64.

**The subquery (design).** `(select ...)` where a value is expected, with nothing of the statement around it in it, is computed once by PostgreSQL and is then a value. The engine does
the same *before* the statement, and in the statement's text: the driver finds the subquery, runs it as the SELECT it is, and puts a parameter with a cast in its place
(`($3::bigint) < 64`), bound to the value's text. Nothing of the parser, the lowering or the IR changes, and the proxy refuses a subquery as before.

- The value is no constant to PostgreSQL's planner (it is known when the statement runs, not when it is planned), so the evaluator does not treat such a parameter as one: an error made
  of it is an error of a row, not of the statement.
- PostgreSQL computes the subquery only if it is reached; the engine always. So a subquery that raises an error, or is refused, or has more than one row, refuses the statement.
  *(Corrected by 6dj: one of more than one row that is a whole item of a SELECT that is the statement is PostgreSQL's `21000` when the statement gives a row, and
  its answer when it gives none; a subquery inside another, and one in a `from`, are computed too.)*
- A subquery that names a column of the statement around it is not this (it is computed for each row): its SELECT does not lower alone, and the statement is refused.
- *Corrected (6co):* what the subquery read was held to no token and was in no record of the commit, which named only the statement with the value in its place.
  Since 6co the SELECT of each subquery is held to the token and recorded with the statement.

**`insert ... select` with no `from` (design).** It is one row of expressions with a condition: the parser reads it as the `values` row it is, and keeps the condition beside the
statement as a SELECT of it (as `returning` keeps its items, 6aa); the engine computes the condition first, over nothing, and stores the row or no row. An engine form (the proxy keeps
its `insert-select` refusal). `insert ... select ... from` stays refused. *(Corrected by 6dk: `insert ... select ... from` is answered since 6dk 1, written
again as this form with the engine's parameters and made once for each row of the SELECT, computed first.)*

**Built, and what the differential corrected.**

1. *A subquery in a list of output columns gives its column its name*, and not only when it is the whole item: under a cast (`cast((select count(*) ...) as text)` is named `count`) and
   as the `else` of a `case`. The parameter in its place would name it otherwise. Refused: any subquery among the items of a SELECT that is the statement, or of a `returning`.
2. *What is wrong with the condition comes before what is wrong with the row*: PostgreSQL reads the SELECT, its `where` included, before it fits the items to the table's columns. The
   condition is computed first.
3. *"No constant" was half right.* An error made of a subquery's value in an assignment is a row's (`update ... set n = cast((select ...) as bigint) where` no row: no error; pinned).
   But a condition with no column in it is computed once before any row, so there the error is raised whatever the rows. The engine refuses that case as it refuses every error whose
   moment it does not know (`engine-order-dependent`); pinned with PostgreSQL's 22P02 beside it.

*Where the code is, and what that means:* finding the subqueries and writing the statement again is done by the program that drives the engine (`prepare` in proxy/enginecheck.cho), as
transactions are (6v). It is tested by everything below and has **no mutants of its own**: the mutant runner changes src/ only. It moves into src/ with the serving of clients (J6).
(*No longer so: it is `src/drive.cho`, with 13 mutants, 6ae.*)

*Measured:* 20 seeds of 3,000 statements with scalar subqueries among the integer operands (of this table or another, some with several rows, some of a column of the statement around
them) and a quarter of the one-row inserts written as `insert ... select` with a condition: no disagreement. 22 fixed statements, 16 pinned refusals; 6 mutants (4 of the engine, 2 of
the parser), 5 statement cases and 4 guard cases. `tests/hooks_check.py`: **13 of 16 queries** (`create_schedule`), and the four `schedules` queries that were answered over an empty
table are now answered over the rows it makes.

## 6ad. A sequence, where its value is drawn once for certain

`create_endpoint` in hooks takes its id from `greatest(nextval('endpoint_ids'), coalesce((select max(id) from endpoints), -1) + 1)`: a sequence, so that an id is never given twice,
and the largest id there is, so that one somebody inserted by hand is skipped.

**Design.** A sequence is the counter of 6y under a name of its own: `create sequence [if not exists] name [minvalue n] [start [with] n]` (a name among the tables' and the indexes';
a number from the tables' numbers; the counter holds the value given next, which is never below 0; no other option, no negative number, no `drop`). A value drawn is drawn for good,
by the same notes.

`nextval` is a function with an effect, and the evaluator computes an expression more than once (before the rows, for its types, and for each row). So it is not the evaluator that
draws. The driver puts the value the sequence gives next in the place of `nextval('name')` in the statement's text (a parameter, as for a subquery, 6ac), and the insert whose row holds
it makes the draw the sequence's at the moment an identity column's is: when the row is reached. That is right only where PostgreSQL computes the `nextval` once for certain, so it is
answered only there: **in an insert, once, in its first row, as the first thing after `select`, `values (`, `greatest(` or `least(`, with no `case` in the statement and no condition
on the row.** (*Changed in 6ae: anywhere in the first row, with nothing before it that may leave it uncomputed.*) Everywhere else it is refused, as before (`nondeterministic`).

`setval`, `currval`, `drop sequence`, and a sequence's other options are not built.

**Built, and what the differential corrected.** The first 20 seeds had six that disagreed, all one mistake: a `nextval` in a later row of a `values` was taken, and PostgreSQL never
reaches that row if an earlier one fails (the engine had drawn, PostgreSQL had not). Two rules came of it: the first row only; and an error that is raised before any row is stored,
in a statement that draws, is not answered (PostgreSQL raises it before the draw if it is a constant's, after it if it is made of the value drawn, and the engine does not tell
the two apart there). The second rule holds for an identity column beside a subquery's value too, where it had been wrong since 6ac.

*Measured:* 40 seeds of 3,000 statements with sequences made (with and without `minvalue`, `start`, `if not exists`, under names that are taken) and drawn from in the random
inserts: no disagreement; every value equals PostgreSQL's, through rows that fail and transactions that are rolled back. 32 fixed statements, 13 pinned refusals; 12 mutants (11 of
the engine, 1 of the parser's mark), 5 statement cases, 2 guard cases. As for a subquery, the part that finds `nextval` in the text is in the test's driver and has no mutants
(*until 6ae*).
`tests/hooks_check.py`: **the whole schema, 15 of 15, and 14 of 16 queries** (`create_endpoint`).

**The two that are left, and why they are not built.**

- `delete_endpoint` is `with gone as (delete ... returning id) select id, setval('endpoint_ids', greatest(nextval('endpoint_ids'), id), true) from gone`: it moves the sequence past
  the id that was deleted, so that the id is not given again. It needs a `with` over a statement that writes, and `setval`. Since `create_endpoint` already takes the larger of the
  sequence and the largest id there is, the only id this protects is the largest one, deleted. On the engine an id is never given twice if the sequence is simply never set back,
  and `delete from endpoints where id = $1 returning id` is answered today.
- `prune_attempts` is `delete from attempts where ctid in (select ctid from attempts where at_ms < $1 limit $2)`: "delete some `$2` of the old rows". Which rows is PostgreSQL's
  choice (the order they lie in its file), and `ctid` is a place in that file. The engine has no such place and will not invent one. By key it can be said without either:
  the oldest `$2` rows, `order by at_ms, endpoint, event, replay, attempt limit $2`, which needs a subquery of several columns and rows.

Both are for hooks to decide (a different statement each), not for the engine to imitate.

## 6ae. The text pass is the engine's, and tested as it is

6ac and 6ad left a part of the engine in the program that tests it: finding a subquery or a `nextval` in a statement's text and writing the statement again. It answered statements, so a
mistake in it is a wrong answer, and no mutant could reach it. It is now `src/drive.cho` (`prepare`), built into the test program as every other module is, and its rules have mutants.

Writing the mutants changed the rules, which is what they are for:

- **A rule that tested nothing.** `nextval` was taken only as the first thing after `select`, `values (`, `greatest(` or `least(`. Its mutant lived: the other rules already refuse
  every case it was written for. It is gone, and a `nextval` anywhere in the first row is answered (an error raised before the row is stored is refused, 6ad, so its place among the
  row's items cannot matter).
- **A rule that was missing.** `coalesce(56, greatest(nextval('s'), 1))` passed the rule above and PostgreSQL never computes that `nextval`; the engine would have drawn. No test met
  it. Now: nothing before the `nextval` that may leave what follows uncomputed (`case`, `coalesce`, `and`, `or`, `in`).
- **A rule that was double.** A subquery that is a whole item after a comma was refused twice; once is kept (a subquery among output columns, 6ac).

13 mutants: of a subquery with several rows, with several columns, one that fails, one after `in`, one among output columns, one of no row; of a `nextval` in a later row, under a
`case`, after a `coalesce`, a second one, one outside an insert, the value drawn; and of the parameters a statement must name. 40 seeds of 3,000 statements, no disagreement; 8 more
pinned refusals.

*What is still the test program's:* transactions (which tree a statement runs on, 6v) and the writing back of counters after a failure (6y). They are a dozen lines each and go to
src/ with the session that will hold them (J6).

## 6af. J4, first part: the facts of a commit, from the engine

A commit in the log says what it changed as `changes`, a hash over its **facts** (`docs/spec/state.md`): for each row the commit changed, net, the table, the key, and the hash of
the row's image before and after, in the order of `(table, key)`. Behind PostgreSQL a trigger collects them. The engine has to make them itself, and this is the first of it.

**Design.** A statement already keeps, for each row it writes, the table, the plain key and the two images (they are what `tests/engine_check.py` compares with PostgreSQL's
rows, C150). At the end of a statement that succeeded the driver folds them into the facts of the transaction (`exec.facts_take`): a tree of its own in the page file, keyed by the
table, a zero byte and the plain key, which is the order the facts are in, holding for each row the hash of its image *when the transaction first touched it* and *as it is now*. A row
touched again keeps the first and takes the new second; one that ends as it began (inserted and deleted; updated back) is no fact. At commit `exec.facts_changes` walks the tree and
computes `changes` exactly as the specification says, with src/state.cho, the code the proxy and the verifiers use.

**This is version 1 of the facts**: the key as it is, and the row's hash without a salt. The log's second version (salted hashes and a commitment to the key, so that a row can be
erased and the log still verify, `docs/spec/l3a.md` section 9) needs a salt kept beside each version of a row and destroyed with it. That is a change to what the tree stores and is
the second part; nothing here decides it.

**Test.** `tools/state.py` and `tools/l3a.py` are the project's own second implementation of facts, their netting and `changes`, written for the verifiers. The differential feeds them
what **PostgreSQL's** tables show each statement changed (the key and the images before and after, read from PostgreSQL), netted over each transaction, and holds the hash against the
one the engine prints at each commit. So the engine's `changes` is checked against rows it did not produce and code it does not share.

*Not in this part:* a commit (its parents, its `state`, its signature; 6ah), the store the verifiers read, DDL in a transaction with writes (the test skips those commits), a key over
183 bytes with its table's name (the facts are then refused, and the commit says so: `F -`).

**Built.** `exec.facts_take` and `exec.facts_changes` (src/exec.cho); the test program prints `F <count> <changes>` for each commit that changed rows. 20 seeds of 3,000 statements:
the engine's `changes` equals the reference's for every commit compared, statements of their own and transactions of several. 30 fixed statements for the netting (a row inserted
and updated, updated and put back, inserted and deleted, deleted and inserted again, a key of two columns, two tables in one transaction, a rollback). 7 mutants.

*What the test program still did itself:* it decided when a transaction's facts begin and end (as it decided which tree a transaction runs on, 6v). Those lines had no mutants *(they are `src/session.cho` since 6aj, with mutants)*.

## 6ag. J4, second part: salts, so that what is erased cannot be guessed back

The facts of 6af commit to a row by the hash of its image and to its key in clear. A row that is erased leaves those in every commit it was part of, and an image that can be
guessed (a name from a list, a PIN) is then found by hashing guesses (`docs/m2g-erasure.md`, C135). The log's second version blinds both: a row's hash is over a 16-byte **salt**
and the image, the fact's key is a **commitment** over the key's own salt and the key, and erasing destroys the salts with the row (`docs/spec/l3a.md` section 9).

**Design.** The salts live where the row lives, so that whatever removes the row removes them:

- a row's value in its table's tree is `key salt (16) || row salt (16) || row`. The key's salt is made when the row is inserted and stays while the row is there; the row's salt is
  made anew by every write that changes the row. A row put back under a key that was deleted is a new row with a new key salt, as in the capture (`sql/capture.sql`);
- the history keeps the value a key held, salts included, so `AS OF` and a fork carry them, and `erase` (6o), which removes the row and every entry of its history, removes every
  salt it ever had. Nothing else holds one;
- an update that leaves the row as it was writes nothing and makes no salt (it is no fact); one that moves a row to another key is a delete and an insert;
- the facts of a transaction (6af) are keyed by the table and the **commitment**, and hash each image with its salt.

*Where salts come from.* cancho has no source of randomness, and a salt that could be computed again would not be destroyed by erasing it. The driver reads 32 bytes from the
system (`/dev/urandom`) when it starts and gives them to the engine, which makes each salt as the first 16 bytes of `SHA-256(seed || counter)`. The seed is never stored; it is gone
with the process. A statement that writes with no seed given is refused (`engine-no-entropy`).

*The cost.* 32 bytes a row, so the longest row is 748 bytes where it was 780. **A page file written before this change is not readable after it** (a row's first 32 bytes would be
taken for salts): nothing was promised about page files, and none exists outside a test.

*Not decided here (decided in 6ai, which corrects this: the rewrite did leave the log unable to verify, and a column added now gives each row a new salt and a fact):* `alter table ... add column` rewrites every row with its salts as they were and no fact, which is what PostgreSQL's capture does too (no trigger fires), and
leaves the next fact of each row starting from an image the log never committed to. That is a question for the log (what a change of definition is, there), not for the salts.

**Test.** For every change the engine reports the three salts beside the key and the images. The differential (a) already holds the key and the images against PostgreSQL's; (b) now
computes the commitment and the two hashes from those and the salts **in Python, from the formulas of the specification**, nets them by commitment and holds the engine's `changes`
against `tools/state.py`'s; (c) follows every row through the whole history: the salt a write says the row had must be the one the write before it gave, a key's salt must stay
while the row is there, and no salt is ever given twice. (c) runs across the two processes of the test, so it is the stored salts that are followed.

**Built.** src/exec.cho (`row_put`, `row_del`, the salts read in `scan_next`), src/facts.cho (the commitment and the salted hashes), the joins' own reading of rows (src/execs.cho,
which the first run of the test found: every join was `engine-damaged`). 20 seeds of 3,000 statements: (a), (b) and (c) hold for every change and every commit compared. The
erasure test now follows the salts into the page file: after a key is erased, two commits and a sweep, **none of the salts it ever had (its key's, each version's) is in the file**,
and those of the row beside it are. With no seed a statement that writes a row is refused, and one that reads, deletes or leaves a row as it is is not. 12 mutants.

*A rule of 6af that salts made empty:* "a row that ends as it began is no fact". Every change gives the row a new salt, so within a transaction its two hashes never agree; the
test for it could not be made to fail and is gone with its mutant. (A row inserted and deleted in one transaction is still no fact.) The reference nets the same way, by commitment.

*Version 1 of the facts (6af) is replaced, not kept beside:* the engine makes the salted form only.

## 6ah. J4, third part: a commit from the engine, read by the verifiers

6af and 6ag give a commit's facts. A commit is more: its parent, its number, its `state`, its effects, a signature (`docs/spec/commit.md`). This part makes the record, so that the
verifiers that were written for the proxy's log read one the engine made.

**Design.**

- *The head of the log lives in the branch's tree.* The catalog key `0x00000000 0x04` holds the number of the branch's last commit, its id and its `state`. `facts.seal` reads it,
  makes the next commit and writes the new head into the same tree the transaction's rows are in, so the page file's commit (`pstore.commit`) makes both durable or neither, and a
  process that starts later goes on from where the file is. No commit yet: the first has number 0 and no parent.
- *The commit is made of what the engine already has, with the code the proxy uses* (`build.encode`, `build.id`, `build.sign`, `state.state`): `changes` from the facts (6af),
  `state` from the parent's `state` and `changes`, one **write** effect for each table the transaction wrote. A transaction whose changes net to nothing (a row inserted and
  deleted) still wrote: `facts.take` notes each table it sees under the key of the table alone, and the effects are made of those notes, not of the facts. *(Changed in 6au: a commit's
  effects are those of its statements, and the notes are gone.)*
- *What the record does not say yet is said as nothing*, not invented: the schema hash, the token and the principal are zeros, there are no statement ids, the time is 0, the
  branch is always `main`. Each is a field the proxy fills from things the engine's driver does not have yet (a login, the lowered statements kept, a clock).
- *The signing key* is given to the test program on a line (`!log` and the seed in hex). Where a server keeps its key is not decided here.

**Test** (`tests/engine_log.py`; no PostgreSQL). The engine runs fixed statements and a random history in two processes over one page file and prints a record for each commit
that changed rows, and for each statement what it changed (as since 6af). The test only moves bytes: the records into a log; each change into a line of the version-2 delta store
under the commit whose record came next (the commitment and the two hashes of a line computed in Python from the specification's formulas; the engine prints none of them); every
row of every table at the end, with its salts, into a live dump. Then `tools/verify.py` must accept the log (chain, numbers, signatures) and **the three L3a verifiers**
(`tools/l3a.py`, `build/l3averify`, `tests/third/l3a_third.py`) must each say `ok ... final`: every commit's `changes` is the hash of the facts of its lines, every `state`
follows, and replaying the facts from nothing gives exactly the rows the engine holds. And what must not pass: a line of the store removed (`changes-mismatch`), an image changed
(`facts-image`), a row missing from the dump or changed in it (`replay-final`), a record cut out of the log.

*Not in this part, and pinned by the test as the refusals they are:*

- *(corrected in 6ai)* as first built, **a column added** rewrote every row's image with no fact, so the next change of such a row was `replay-precondition`, and **a table
  dropped** took its rows with no fact, so the end was `replay-final`; the test pinned both refusals. 6ai makes each a change of rows, and the pins are gone;
- commits on a fork (no record is made off the first branch), the erasure of a row from the store (the store here is the test's, made of what the engine printed), statements
  that change no row (DDL, a sequence's value) which are in no commit;
- **the log is not written by the engine.** The test program prints records and the test keeps them. A crash after a record was given out and before the page file's commit
  leaves a record the file does not know; a server has to write the log and the page file in an order, and recover to the file's head. Not designed here.

**Built.** `facts.seal`, the table notes in `facts.take`, `tables.head_key`; `!log` and `!rows` in the test program. Measured: 12 seeds of 2,000 random statements (885 to 1,039
commits and 3,018 to 4,332 changes each) and the fixed history: the log and all three verifiers `ok ... final`, every tampered file refused with its rule. 12 mutants, each
killed by a verifier's own rule (`seq-gap`, `parent-count`, `bad-signature`, `state-mismatch`, `store-foreign-row`) or by a record the engine could no longer make.

*Found after this was pushed, and corrected:* `tests/engine_crash.py` failed in about half its runs (6 of 12 here). It learns from one whole run at which durable step each commit
ends and then stops other runs at every step; with the table notes in the facts' tree, a commit's facts no longer fit one page for its larger statements, and the tree, keyed
by commitments, takes its pages in an order the salts decide. Two runs with different seeds wrote different pages at the same step number. The property the test checks (the
tables after a crash are those of the last commit) was never violated; its bookkeeping was. The test program takes a seed on a line (`!seed`) and the crash test gives every run
the same one: 12 of 12 runs pass.

## 6ai. A column added and a table dropped are changes of rows

6ah found that a log of the engine did not verify once a table had a column added (every row's image changes, and no fact said so) or was dropped (its rows are gone, and no
fact said so). PostgreSQL's capture has the same hole: no row trigger fires for either. The engine does not need to inherit it.

**Design.** Both are what they do to rows:

- `alter table ... add column` writes every row of the table again with the new column's value. That is an update of each row: its key salt stays, **its row salt is new**,
  and the statement reports the change from the image under the old definition to the image under the new one (`exec.change_def`), which is a fact of the commit. (6ag kept the
  salts as they were; that is corrected there.) A consequence: with no seed to make salts of, a column added to a table that has rows is refused (`engine-no-entropy`);
- `drop table` reports each row it removes as a row deleted.

A table made again under a dropped one's name has other rows: new key salts, so other commitments. Nothing changes for a table with no rows, for `add column if not exists` of
a column that is there, or for an index.

*The cost* is the one an update of every row has: a fact a row, the 16 MiB a statement's changes may take (beyond it the statement is refused, as an update is).

*Not in this part:* the definition itself. The log now tells every change of every row, so a replay ends at the rows there are; it does not say that a column was added or what
its type is (a commit's schema hash is still zeros, 6ah).

**Test.** The differential (`tests/engine_check.py`) treats both statements as writes: PostgreSQL's table is read before and after (`to_jsonb` of each row; after a drop, no
rows), and the engine's reported changes must be exactly the difference, with the salts following each row's history and the commit's `changes` equal to the reference's over
them, inside transactions too (a transaction with DDL in it was skipped by the facts' comparison before; it is not any more). `tests/engine_log.py` has both in its fixed
history and its random one (a column added to the random table, the table dropped and made again), and the three verifiers must still say `ok ... final`.

## 6aj. The session is the engine's, and tested as it is

Since 6v the test program decided which tree a statement runs on and when a transaction's tree becomes the branch's; since 6af when the facts of a commit begin and end; since
6ah when a commit is sealed. Each of those sections ended with the same sentence: *those lines have no mutants*. They were about 130 lines of the test program, and a server
would have had to write them again.

**Design.** `src/session.cho` holds a session's state (idle, in a transaction, in one that has failed; the transaction's tree; its facts) and two functions the driver calls
around every statement:

- `open`: the tree the statement runs on (the branch's, or the open transaction's), the number its writes take, whether a key written twice keeps its first record (6n);
- `close`: given what running the statement gave (a tree, or that it was `begin`, `commit` or `rollback`) and whether it failed. Outside a transaction a statement that wrote
  is a commit: its facts are taken, its number marked, the commit sealed. Inside one the statement's tree becomes the transaction's and its facts are folded into the
  transaction's; `commit` marks, seals and hands the tree to the branch; `rollback`, or the `commit` of a transaction that failed, gives back what was drawn from counters (6y)
  and nothing else. It leaves what the driver answers with: the command, the facts to show, the record.

The driver keeps what is its own: reading a statement, running it (`run_sql`), writing answers. The test program is that driver, and is 102 lines shorter.

*Not moved:* a branch other than the first, `AS OF` a point, and erasing are still chosen by the test program's own commands; the seed of the salts and the signing key are
still handed over by it. A server will have to decide where each comes from.

**Test.** Nothing new is claimed: every test that ran through the test program's lines runs through `session` (the differential's transactions, C165; the facts, C175; the
log, C177). What is new is that a fault in those decisions is now caught: 20 mutants in `src/session.cho` judged by the differential and 1 by the log's verifiers.

## 6ak. Running a statement is the engine's too

After 6ae (the text pass) and 6aj (the session), what the test program still did itself was the middle: read a statement, lower it, decide which of the engine's functions runs
it (a SELECT, a write, a write with RETURNING and its two reads, a table made or dropped, a sequence, an erase), and turn what came back into "answered", "an error with this
code" or "refused with this tag". 250 lines, none with a mutant, and all of it what a server does for every message.

**Design.** `drive.run` (`src/drive.cho`) does that for one statement over one tree and leaves how it went in a `Run`: the outcome (answered; refused where it was read, where
it was lowered, or by the engine, each with its tag; an error with its SQLSTATE; or `begin`, `commit`, `rollback`, which are the session's to answer), the statement's kind,
whether the answer has rows, and the names of its columns. The rows and the changes stay where they were (`exec`). The driver's part is what is left: the bytes in and the
bytes out. The test program writes the answer as lines for a test to read; a server will write PostgreSQL's messages from the same `Run` (`src/answer.cho`, C164).

*One check was found dead and removed.* The test program refused a statement that is not a query if it had parameters bound. With the check gone, every such statement is
still refused: a parameter in a default or in a sequence's start is refused where the statement is lowered or read (`unknown-construct`, `syntax`), one in an index's
condition by the index (`engine-unsupported`), one bound and not named by `params_fit`. The test now pins those tags, so the day a form of DDL takes a parameter it is seen.

**Test.** As for 6aj, nothing new is claimed and every test runs through the moved code. 13 mutants in `drive.run`; they needed two new cases: a sequence made on a tree
read `AS OF` (refused), and the exact tag of a refusal at each stage (the lexer's, the parser's, the lowering's, the engine's).

*The test program is now 874 lines where it was 1,155 before 6aj.* What it still decides: which branch, which point `AS OF`, when to commit the page file, and the lines
of its own protocol.

## 6al. A server: PostgreSQL's protocol in front of the engine, first part

Until here the engine was reached by a test program that reads lines. This is the first program a PostgreSQL client can connect to with no PostgreSQL behind it.

**Scope of this part, deliberately small:** one connection at a time, the simple query protocol, no authentication, no log written. Each of the four is its own later part and
is listed below as what it is.

**Design.** `build/engine PAGEFILE PORT` (`proxy/engine.cho`) listens on a port and serves one connection to its end, then the next.

- *Who may connect.* A client from this machine (the loopback addresses), as for the proxy; any other is closed unread. **There is no login**: a startup message is answered
  `AuthenticationOk` whatever user it names. The proxy's token login (`src/login.cho`) is the next part; until then the server is for a test and a developer's own machine.
- *Startup.* An `SSLRequest` or `GSSENCRequest` is answered `N` (no TLS: loopback only; *since 6bq* a server given a certificate answers `S`). A startup of protocol 3.0 is answered `AuthenticationOk`, the parameters a client
  reads (`server_version`, `server_encoding` and `client_encoding` `UTF8`, `DateStyle`, `integer_datetimes`, `standard_conforming_strings`), `BackendKeyData` and
  `ReadyForQuery`. A cancel request is closed: nothing runs long enough to cancel.
- *A query* (`Q`) is one statement (*corrected:* several since 6cm, each run as one is here, in an implicit transaction). The server does what the test program does and nothing else: `session.open`, `drive.prepare`, `drive.run`, `session.close` (6ae, 6aj,
  6ak). The answer is written from the `Run` and the rows where they are: `RowDescription` (each column's name and type; no table or column number, the engine has none to
  give that a client could use), a `DataRow` per row in text, `CommandComplete` with the tag (C164); or `ErrorResponse` with the SQLSTATE the engine gave; then
  `ReadyForQuery` with the session's state (`I`, `T`, `E`). An empty query is `EmptyQueryResponse`.
- *A refusal is an error a client can tell from PostgreSQL's:* SQLSTATE `0A000` (feature not supported) and the message `cancho-db: refused <tag>`, the tag being the rule
  that refused. In a transaction it fails the transaction, as any error does (6v).
- *Durable before acknowledged.* When a statement left a commit (a statement of its own that wrote, or `commit`), the page file is committed (`pstore.commit`: the write and
  the `fsync` of the superblock) **before** `CommandComplete` is sent. If that fails the client is told `58030` and the server stops; it does not go on over a file it could
  not write.
- *A connection that ends inside a transaction* rolls it back.
- *The extended protocol* (`Parse`, `Bind`, ...) is refused, properly: one `ErrorResponse` (`0A000`, `extended-protocol`), everything up to `Sync` skipped, `ReadyForQuery`
  at `Sync`. `Terminate` ends the connection. Any other message type, a length under 4 or over 16 MiB ends the connection with an error: there is no way to find the next
  message after it. *(Corrected in 6aq: a message is at most 1 MiB, and a longer one is refused and read past; only a length under 4 and an unknown type end the connection.)*

`src/wire.cho` holds the messages (pure: bytes into a buffer), so that they have mutants; the program holds the socket.

*Not in this part:* **the extended protocol**, which is what `cancho-pg` and so `cancho-hooks` speak for every statement with a parameter (the engine already runs those,
6w; the server cannot be sent them yet). **The log**: the server commits the page file and writes no log, so nothing it does can be verified yet (6ah made the records; where
they are written, and in what order with the page file, is not designed). **Authentication. More than one connection** (a second client waits until the first is gone).
`AS OF`, forks and erasure, which the test program reaches by its own commands and SQL has no form for yet.

**Test** (`tests/engine_wire.py`; no PostgreSQL). The oracle is the test program, whose answers are held against PostgreSQL's for the same statements (C150, C164): a history
from the differential's own generator is run through the test program and, over a socket, through the server; for every statement the two must agree on the outcome (the
tag and count, or the SQLSTATE, or the refusal's tag), the column names and type oids, every row's text, and the transaction's state. Then the server is stopped and the
test program opens **the server's page file**: every table must hold what the test program's own file holds. And: the server is killed (`SIGKILL`) after an acknowledged
commit and the rows are there on restart; a connection dropped inside a transaction leaves nothing of it; `psql` (a client this project did not write) runs a script
against it and against PostgreSQL and must print the same (skipped, and said so, where no PostgreSQL is at hand; the gate has one); the extended protocol is refused and
the connection goes on; garbage (random bytes, a huge length, a half message and a close) never stops the server.

**Built.** `src/wire.cho` (the messages), `src/serve.cho` (one connection: startup, a statement at a time, the commit before the answer, the rollback at the end),
`proxy/engine.cho` (the listener and the page file; 192 lines). Measured, 3 seeds: 2,031 statements each (570 fixed, 1,461 random) answered by the server as by the test
program (for seed 1: 722 commands, 555 answers with rows, 449 errors, 305 refusals), and the server's page file read by the test program as its own, 20 tables. A run takes
17 to 22 s here, every write committed to the disk before its answer (500 single-row inserts: about 0.5 s on this machine's disk, which is a sandbox's). `psql` 16 prints the same 54 lines for a script of 15 statements against the server and against
PostgreSQL 16.15. 54 kinds of garbage; the server answers the next connection after each.

*Found while testing, and corrected:*

- the design said a client that sends more than its startup before it is answered is closed. It was closed without a word, and nothing is wrong with such a client: what
  follows the startup is now kept and read as the messages it is;
- a connection that ended inside a transaction was rolled back twice over (the session was also reset when the next connection began), and the reset hid that the rollback
  could fail unseen. The reset is gone; a rollback that cannot be done stops the server rather than hand one client's transaction to the next;
- **a select of one row took 44 ms.** The first version wrote the row's description to the socket, then the row, then the end: three small writes, and the second waits
  for the client to acknowledge the first (500 selects: 22 s; 500 inserts, whose answer is one message: 0.5 s). The differential did not see it, because it asks nothing
  about time. An answer is now written in as few writes as the buffer allows (500 selects: 0.07 s; an answer of 30,000 rows and 2.4 MB, larger than the buffer, arrives whole
  in 0.05 s), and the test has both the large answer and a floor for the speed. Turning off the socket's delay as well changed nothing measurable, so it is not done;
- what the test did not see until a mutant survived: a message arriving in two pieces, a value drawn from a counter in a transaction the connection took with it (it stays
  drawn), the server closing its side at `Terminate`, a second refused batch of the extended protocol, and that the server says why (`08P01`) before it closes on a message
  it cannot read past.

31 mutants (16 of the messages, 15 of the connection), each built into a server of its own and judged by this test.

*What the test cannot reach:* the page file failing under the server (`58030` and the stop): there is no way to make it fail from outside. The crash test (C156) covers the
page file's own behaviour at every step; the server's two lines around it are read, not run.

## 6am. The server, second part: the extended protocol, as `cancho-pg` speaks it

`cancho-pg` (`src/pg.cho`, read at its commit of this date) sends four shapes, and `cancho-hooks` reaches the database through three of them:

| | what is sent | what PostgreSQL answers |
|---|---|---|
| a statement with values (`execute`) | `Parse` (unnamed, no types), `Bind` (text), `Describe` the portal, `Execute`, `Sync` | `1 2 T D.. C Z`, or `1 2 n C Z` with no rows |
| prepare under a name (`parse_named`) | `Parse` (named), `Sync` | `1 Z` |
| run a prepared one (`bind_named`) | `Bind` (text), `Execute`, `Sync` | `2 D.. C Z` |
| ask what a statement takes and gives (`describe`) | `Parse`, `Describe` the statement, `Sync` | `1 t T Z` |

The engine already runs a statement with values bound as text and no types given (6w, C166): that is exactly what the first and third send. So this part is the protocol
around it, not the engine.

**Design.**

- *`Parse`* keeps the statement's text under its name (the unnamed one is replaced by the next; a name twice is `42P05`) and reads none of it: **what PostgreSQL finds at
  `Parse`** (a syntax error, a table that is not there, a type that does not fit) **the engine finds when it runs the statement, and says then.** A client that prepares
  its statements when it connects, to learn early that one is wrong, learns it at the first use instead. (The text pass of 6ae rewrites some statements before they are
  read, with the values in hand; reading the text at `Parse` would refuse statements the engine runs.) Parameter types given by the client are refused unless they are all
  0 ("infer"), which is what `cancho-pg` sends.
- *`Bind`* keeps the values (text only: a binary format is refused; at most 64 values and 64 KiB, the engine's limit of 6w) for the unnamed portal (a named portal is
  refused). A statement that was never prepared is `26000`.
- *`Describe` of the portal* sends nothing yet: the columns are known when the statement has run. *`Execute`* runs it, through the same code a simple query goes through
  (`session`, `drive`), and then sends the description if one was asked for (`RowDescription`, or `NoData` for a command with no rows), the rows, and `CommandComplete`.
  **For a statement that succeeds the bytes are in PostgreSQL's order** (the description and the rows are next to each other either way). For one that fails at run
  time, PostgreSQL has already sent the description and the engine has not; a client that reads to `ReadyForQuery`, as `cancho-pg` does, sees the error either way. A client
  that asks for the description and waits for it before `Execute` (a `Flush` between them) would wait for ever, so that `Flush` is refused (`describe-before-execute`).
- *One `Execute` to a `Sync` outside a transaction.* PostgreSQL runs everything up to a `Sync` as one transaction; the engine commits each statement. So a second
  `Execute` before the `Sync` is refused (`pipeline`) unless a transaction is open, rather than answered with a different meaning.
- *`Execute` with a row limit* is refused (`row-limit`: a portal is not kept half read). *`Describe` of a statement* is refused (`describe-statement`): the types of the
  parameters are not known before values are bound (6w). That is the fourth shape, which `cancho-pg`'s generator of typed code uses at build time; it needs a PostgreSQL.
- *`Close`* forgets a statement or the portal. *`Sync`* answers `ReadyForQuery` and ends what an error started: after any error everything up to the `Sync` is skipped, as
  the protocol says.
- A simple query drops the unnamed statement and the portal, as in PostgreSQL.
- *Answers leave when the server next waits for the client*, not message by message: the five answers to a batch are one write (6al found what three writes cost).

A connection holds at most 64 named statements and 1 MiB of their text *(3 MiB as first built; 6aq gives each of 16 connections its own)*, and a statement prepared is at
most 1 MiB; more is refused (`53200`, `54000`), not truncated.

**Test** (`tests/engine_wire.py`). The differential now sends the generator's statements with parameters (about a third of the writes and reads) by the first shape, and
holds the answer against the test program's for the same statement and values, and the order of the messages against the table above. Then: statements prepared by name
and run by name several times with other values, against the test program; a name twice, a name never prepared, a statement closed and prepared again; each refusal above
with its tag; an error in a batch skips to the `Sync` and the next batch is answered; a transaction opened by a simple `begin` and written to by prepared statements.
And **`cancho-pg` itself**: a program written with it (its own example, built from its repository beside this one) logs in to the server, creates a table, writes and reads
with parameters, and prints what it prints against PostgreSQL. That step needs the repository and is skipped, and says so, where it is not there.

**Built.** The handlers in `src/serve.cho` (`parse_message`, `bind_message`, `describe_message`, `execute_message`, `close_message`; `answer` is the one path a simple query
and an `Execute` both take), four readers in `src/wire.cho`. Measured, 3 seeds: 2,070 statements each, 360 to 369 of them with parameters by the extended protocol, answered
by the server as by the test program, the messages in the order of the table above. `cancho-pg`'s example client (`examples/psql.cho` at its commit `2068e4e`, built here)
prints the same 34 lines for 13 statements (inserts, selects, an update and a delete with values bound, `returning`, a null, a value with a quote and a semicolon in it, a
duplicate key) against the server and against PostgreSQL 16.15, an error compared by its SQLSTATE. **The gate does not have `cancho-pg`'s repository, so that step is
measured here and skipped there.**

29 mutants added to the group `wire` (60 now: 18 of the messages, 42 of the connection), all killed; they needed five more cases (an error at an `Execute` followed by
another, the unnamed statement and the portal closed, a portal whose statement was replaced, a closed statement's place taken again).

*Found while building:* a closed statement's place was not used again, so a client that prepares and closes would have been refused at its 65th statement whatever it had
closed; places are reused now (the text is not: 1 MiB of statements ever prepared on a connection, 3 MiB before 6aq, then `53200`).

*Not in this part:* `Describe` of a statement (so `cancho-pg`'s code generator cannot be pointed at the engine); binary values; named portals and row limits; more than one
`Execute` to a `Sync` outside a transaction. Each is refused with a tag, and the test pins each. **`cancho-hooks` itself has not been run against the server**: its queries
are answered by the engine (14 of 16, C167) and its driver's messages are served, but a program is more than its queries (what it does at connect, in what order, under
what timeouts), and that is the next thing to measure, not to assume.

## 6an. `cancho-hooks`, the program, on the engine: a first measurement

6w made `cancho-hooks` the first user and counted how many of its statements the engine answers. 6am ended on the sentence that a program is more than its queries. This
section is the measurement, made as soon as there was a server to make it against, and nothing is built in it.

**What was run** (`tests/hooks_server.py`). `cancho-hooks` at its commit `40b2ce0`, built from its repository with its own script (`scripts/build.sh --pure`, with this
compiler rather than the one it pins), started with `--pg-host` at `build/engine` and nothing else changed. Its schema applied with `psql`, one endpoint in its table, a
receiver for it to deliver to, 12 events posted.

**What happened.** The service read its endpoint from the engine and said it was ready; delivered the 12 events; wrote 12 rows of its attempt history through the engine
(`hooks_history_rows_total{result="written"} 12`, none failed, none dropped); answered `GET /events/:id/attempts` for each from the engine; and after it was stopped the 12
rows were read from the engine with `psql`. **No PostgreSQL was running.**

**What it also showed, which is the point of measuring:**

- **"1 of 2 connections live."** The service opens two connections; the server takes one at a time (6al), so the second waited for the whole run. The service went on
  with one, as it is built to. Anything that needs the second (a request while the first is busy) was not exercised;
- **hooks' own test of this feature does not run.** `tests/history_test.py` of its repository, pointed at the engine, stops at its first step: it empties its table with
  `truncate attempts`, which the engine refuses (`unsupported-statement`). Past that it reads the tables with `psql` *while the service is connected*, which one
  connection at a time cannot serve. So: `truncate`, then more than one connection, then whatever the 11 scenarios of that test find. Its scenarios (a database that goes
  away, that never answers, that answers with an error) are about the service, but each needs the server to behave as PostgreSQL does when cut off or slow, and none of
  that has been tried;
- the two queries the engine does not answer (C167: deleting an endpoint, pruning old attempts) were not reached by 12 deliveries. The service prepares them when it
  connects, and the server says nothing at `Parse` (6am); it will refuse them the first time they are run.

*So the honest state is:* a `cancho-hooks` that only delivers and records runs on the engine today, on one connection, with nothing it does verifiable (no log, 6al) and
no login. It is a demonstration, not a deployment. The order of work this measurement gives: more than one connection, `truncate`, hooks' own tests as the gate for
"hooks runs on the engine", then the log and the login.

*The gate skips this test:* it needs a `cancho-hooks` binary (`HOOKS_BIN`), and the gate does not build one. It is measured on a developer's machine, as C180's step
with `cancho-pg`'s client is.

## 6ao. `truncate`

The first thing `cancho-hooks`' own test asks of its database (6an). Small, and the engine had everything for it.

**Design.** `truncate [table] NAME`, one table, none of the options (several tables, `restart identity`, `cascade`: refused, `unsupported-statement`). Every row of the
table is removed and is a row deleted: a change the statement reports and a fact of the commit, as for a table dropped (6ai). The table stays, with its indexes and its
definition, and **its counter goes on from where it was**, which is PostgreSQL's default (`continue identity`). In a transaction it is taken back by a rollback like any
write. Behind PostgreSQL's capture a `truncate` fires no row trigger and tells the log nothing; here it does.

It is one of the engine's own forms (no IR; the guard refuses it behind PostgreSQL, as it refuses `create sequence`), refused on a tree read `AS OF` and with parameters.

**Test.** The differential's generator truncates a table now and then, and the fixed statements have it alone, with `table`, on a table that is not there (`42P01`), in a
transaction rolled back and in one committed, and before an insert that must draw the next value of the counter, not the first. As for a table dropped, the rows the
engine reports are held against PostgreSQL's table read before and after, and the commit's `changes` against the reference's. The three options are pinned as refused.
`tests/engine_log.py` has it in both histories. 20 seeds of 3,000 statements; 6 mutants; 6 cases of the statement test.

## 6ap. An insert with fewer values than the table has columns

The second thing `cancho-hooks`' own test asks (6an): `insert into endpoints values (0, '127.0.0.1', 9100, '...')` into a table of more columns. The lowering refused it
(`syntax`): with no columns listed it wanted a value for every column. That was a limit of the lowering since M2, written down and never lifted, and it held for the proxy
too: a statement PostgreSQL accepts was refused before it reached PostgreSQL.

**Design.** With no columns listed, the values of a row are for the table's first columns, as many as the row has; the others take their defaults, exactly as if those
first columns had been listed (the IR says so: it lists them). More values than the table has columns, and rows of different lengths, stay refused (`syntax`; PostgreSQL:
`42601`). Nothing else changes: a column with no value and no default that takes no null is `23502`, as it is when columns are listed.

**Test.** The differential's fixed statements have it with one value fewer, with only the key, with every value, with `returning` and with `on conflict`, and the two
refusals pinned against PostgreSQL's `42601`. The lowering's hand-written cases have the IR of two such statements byte for byte (one was the pinned refusal). 2 mutants.

## 6aq. The server, third part: more than one connection

6an measured it: `cancho-hooks` opens two connections and got one, and its own test reads the tables with `psql` while the service is connected. One connection at a time
(6al) was the scope of a first part, not a design.

**Design.** Still one process and one thread: the engine runs one statement at a time, and nothing here changes that. What changes is that the server no longer waits on one
client. It waits on all of them (a poller over the listener and every connection), reads what each has sent as it comes, and runs a statement when its message is whole.

- *Up to 16 connections*, each with its own buffer for what it sends (1 MiB), its own session (6aj) and its own prepared statements (6am). The 17th is told `53300` and
  closed. A message longer than the buffer is not the end of a connection any more: it is read past and refused (`54000`, `statement-too-long`), which is what the first
  part could not do. *(The first part took a message of 16 MiB. The engine never ran a statement near that: the longest row is 748 bytes and a statement's values 64 KiB
  with parameters. 1 MiB a connection is what 16 connections can be given without the server holding a quarter of a gigabyte for buffers nobody fills.)*
- *Statements outside a transaction* run in the order their last byte arrives, each its own commit, each on the disk before its answer (6al). Two clients never see half
  of one.
- **A transaction has the database to itself.** A transaction's statements build on a tree of their own that becomes the branch's at `commit` (6v). Two of them open at
  once would each start from the same tree, and the second to commit would undo the first: a lost update, silently. The engine has no row locks and no way to merge two
  trees, so the server does the one thing that is certainly right: while a connection is in a transaction, **what the other connections send waits** (unread past its
  buffer, unanswered) until that transaction ends. Every history the server produces is then one a single client could have produced, which is also one PostgreSQL could
  have produced; what PostgreSQL would have run side by side runs one after the other.
  - The cost is the obvious one, and it is stated as a limit: a client that says `begin` and goes quiet stops everyone. So a transaction that has been idle for 30 s while
    another connection waits is ended by the server: its connection is told `25P03` (PostgreSQL's code for exactly this, `idle_in_transaction_session_timeout`) and
    closed, its transaction rolled back. With nobody waiting, a transaction may idle as long as it likes.
  - Reads by the others wait too (*no longer: 6bs answers them*). They could be answered from the branch's tree as it stands (it is what is committed), and are not, yet: one rule first.
- *Fairness:* each pass over the connections runs at most one statement of each, in turn, starting after the one that was first the pass before.
- *Writing an answer* is the one place the server still waits on a single client: an answer is written to its connection before the next statement of anyone runs, and a
  client that does not take it stops the others while it does not. After 10 s of a client taking nothing, its connection is closed. An answer of any size to a client
  that reads costs the others only the time it takes to send.
- A connection that ends, however it ends, gives back what it held: its transaction is rolled back (6al), the wait of the others ends, its place is free.

*Not in this part:* more than one statement at a time (there is one engine, one page file, one thread; this part is about not making clients queue for a connection, not
about speed); reads beside a transaction; a limit on what one address may open; the log, the login.

**Test** (`tests/engine_wire.py`). Everything the first two parts test, unchanged, on the new loop. Then, with several clients: statements of two connections interleaved,
each answered and all of it there at the end; a second client served while the first sits idle (the thing 6al could not do); a client in a transaction and another that
writes: the second's answer comes only after the first commits, and both writes are there, in that order; the same with a rollback; the same when the first disconnects
instead; a transaction idle for the limit while another waits is ended with `25P03` and the waiter is served, and one idle with nobody waiting is not; a 17th connection
is told `53300` and the 16 go on; a message over 1 MiB is refused and the connection goes on; a client that sends a query and never reads is dropped after the limit and
the others are served; many clients at once, each with its own table, against the test program's answers for the same statements. And `cancho-hooks` again (6an): both of
its connections live.

**Built.** `serve.run` (the loop), `step` (a connection's next unit of work), `accept_all`, `receive`, `finish`, `push` (`src/serve.cho`); the program allocates what 16
connections hold (about 52 MiB) and takes the two limits as arguments, so that a test does not wait 30 s. The handlers of 6al and 6am are unchanged but for where their
bytes go. Measured: the differential of 6al and 6am (3 seeds, 2,070 statements each) unchanged on the new loop; the cases above, with limits of 1.5 s: a waiting statement
is answered 1.5 s after the transaction it waits for went idle and the idle connection reads `25P03`; a client that reads none of a 10 MB answer is dropped after 1.5 s
having been sent 2.8 MB, and the other client is answered then; 8 clients at once, 161 statements each, answered as the test program answers each alone.

**And `cancho-hooks` (6an), which is why this was built.** The service now says `2 of 2 connections live`. Its own test of the feature, `tests/history_test.py` of its
repository, run against the engine unchanged (with `truncate`, 6ao, and the short insert, 6ap): **scenarios 1 to 7 pass, 22 checks** (every attempt a row; the reasons
that are not a status; a replay's rows; a database not there at start; one that never answers; one cut in the middle; none named). It stops at scenario 8, which renames
the table away (`alter table attempts rename to ...`) to see what the service does when its table is gone; the engine has no rename. *(6ar adds it, and measures the
rest.)*

*What changed from the first part and is corrected there:* a message of 16 MiB was read and one longer ended the connection; a message is now at most 1 MiB and a longer
one is refused and read past. The named statements of a connection may hold 1 MiB of text, not 3.

13 mutants added to the group `wire` (72 now: 16 of the messages, 56 of the connection); all killed. Three that survived at first were of code the new loop had
made dead (the old function that found a message's end; a length check the smaller buffer made impossible to fail), which is removed.

*Not tested, and said:* that a connection whose buffer is full is not read from (so that the loop sleeps rather than spins while it waits) is in the code and no test can
see it, since a loop that spins gives the same answers. Fairness between connections is by construction (the pass starts one place later each time) and is not measured.

## 6ar. A table renamed, and `cancho-hooks`' own test of its history, in full

Scenario 8 of hooks' test (6aq) takes the service's table away by renaming it and brings it back. The engine had no rename.

**Design.** `alter table NAME rename to NEW`. The table keeps its number, so its rows stay where they are in the tree; its entry in the catalog moves to the new name (the
old name is free, and stays in the history as a dropped table's does), and its indexes become indexes of the table under its new name. The new name must be free of
tables, indexes and sequences (`42P07`), the old one a table (`42P01`).

*For the log a row is a row of the table named.* A fact is (table, key, before, after), so the same rows under another name are other facts. Each row **leaves the table of
the old name and enters the table of the new one**, with new salts (it is another row to the log, and no salt is given twice, 6ag): two facts a row, and a replay of the
log ends at the rows there are, under the names they have. PostgreSQL's capture tells its log nothing of a rename. The cost is a write of every row, as for a column added
(6ai). Renaming a column or a constraint is not this and is refused.

**Test.** Fixed statements against PostgreSQL: the rename, onto a table's name, an index's name, of a table that is not there; reads and writes under the new name; the
counter going on; an index that goes with the table when it is dropped under its new name; in a transaction rolled back and in one committed. The rows the engine reports
are held against PostgreSQL's two tables (the old name gone, the new one read). In the log's test a table is renamed, written to and renamed back, and the three verifiers
say `ok ... final`. 9 mutants; one survived until the test dropped a table under its new name.

**`cancho-hooks`' own test, measured** (`tests/hooks_server.py` with `HOOKS_REPO`; hooks at its commit `40b2ce0`, its test `tests/history_test.py`, 11 scenarios):

- **unchanged, it passes 24 checks and stops at scenario 9**, which makes a PostgreSQL role (`create role hooks login`, grants) and looks for the service's connections in
  `pg_stat_activity`. That is the administration of a PostgreSQL. The engine has no roles and no login at all yet (6al); when it has one, it will be its own.
- **with those lines cut from a copy** (seven statements and one check; nothing else touched) **it passes all it has left: 43 checks, scenarios 1 to 11.** A database that
  is not there at start, that never answers, that is cut in the middle, that answers with an error, a table renamed away and back, the history read back through the
  service's API while the database is slow, gone or wrong.

*Run three times.* Twice all 43 passed. Once, while this machine was also running two mutant groups and the gate, one check of scenario 11 failed (a request that should
have waited and timed out was refused at once: `503`). The scenario is about the service's own waiting slots while a proxy in front of the database stalls; whether the
service, its test or the engine's server under load was late is **not known**. It is written here so that it is not forgotten, not because it is understood.

*What this is and is not.* It is the first time a program this project did not write for the purpose has had its own test of a database feature pass against the engine.
It is one test of one feature of one service, on one machine; the gate cannot run it (no hooks binary there). The two queries of C167 the engine refuses are not in this
test. Nothing the server does is logged or verifiable yet, and anyone on the machine may connect.

## 6as. The log is in the page file

6ah made a commit's record and gave it to the test program to print; 6al's server commits and writes no log. 6ah left open where a server writes the log and in what
order with the page file, across a crash. This part answers it by not having the question.

**Design.** The record of a commit, and the facts it commits to, are written **into the branch's tree**, in the same tree and the same page-file commit as the rows the
transaction wrote and the head of the log (6ah):

- `0xFFFFFFFE 0x05`, the commit's number, a part number: the record as the log holds it (`build.log_record`), in parts of at most 700 bytes (a value of the tree is at most
  800);
- `0xFFFFFFFE 0x06`, the commit's number, then the table, a zero byte and the key's commitment: for each fact of the commit, the two hashes (was, is), each after a byte
  that says whether it is there. This is what `facts.seal` already walks to compute `changes`; it is copied, not recomputed.

So a commit, its record and its facts are durable together or not at all: a crash cannot leave a record without its rows or rows without their record, and the crash test
of the page file (C156) covers the log with nothing added. The log file a verifier reads is an **export**: the header and the records in order, read back from the tree.

*The store has no images.* The delta store a verifier reads (`docs/spec/l3a.md` section 9) has for each change the hashes and, where they have not been erased, the key,
the images and the salts. What is kept here is the hashes only, which is the form of a line that has been erased, for every line. The verifiers check exactly what they
check for an erased line: that the facts hash to the commit's `changes`, that each `state` follows, that a replay of the facts ends at the rows there are (whose keys,
images and salts the live dump gives). They do not check that an image hashes to its fact, since no image is given; the engine's history holds the old rows with their
salts for as long as they are not erased (6n), and showing them is a matter of reading the history, not of a second copy. **Erasure therefore has nothing to do in the
store:** what it destroys (rows, salts) was never there, and what is there (salted hashes, commitments) says nothing once the salts are gone (6ag).

*The cost:* a write to the tree for each fact, beside the row's own. Measured below.

*The server* takes the seed of its signing key from a file named on its command line and logs every commit of the first branch that changed rows. With no key file it
logs nothing, as before, and says so when it starts. How a key is kept, rotated or put in hardware is not this part.

*Not in this part:* the log as a file the server appends to and ships (it is read out of the page file on request, by the test program's commands; a tool of its own for
an operator is not written); commits that change no row (a table made, a sequence drawn) are in no record, as before; the schema hash, token, principal, statements and
time of a record are still zeros (6ah); branches other than the first.

**Test.** `tests/engine_log.py`: after the history, **a process that did not write it** reads the records and the facts out of the page file, and those are what goes to
`tools/verify.py` and the three L3a verifiers, with the live dump; they must be byte for byte what the writing process printed at each commit. Then a row is erased
(`!erase`), the file swept, and the export verified again: the same log, the same store, the row gone from the dump and its facts still accounted for.
`tests/engine_wire.py`: the server is started with a key; after the differential's history (2,070 statements over a socket, a third by the extended protocol) it is
stopped, the log is read out of its page file and verified. That is the first log of a client's session through the server that a verifier has read.

**Built.** `facts.seal` writes the record and the facts with the head; `facts.header`, `facts.record`, `facts.next_fact` read them back; `!records` and `!store` in the
test program; the server's key file. Measured:

- `tests/engine_log.py`, 3 seeds of 2,000 statements (933 to 1,025 commits): the log and the facts read out of the page file by another process are the ones printed,
  record for record; `tools/verify.py` and the three L3a verifiers say `ok ... final` on them (every line of the store counted as erased, since none has an image); a fact
  removed and a hash changed are each `changes-mismatch`; after a delete, an erase and a sweep, one commit more and still `ok ... final`; a record of 40 tables is kept in
  two parts and read back whole.
- `tests/engine_wire.py`: **the log of a session of 929 statements over a socket** (the differential's fixed statements and 300 random ones, a third of the parametrised
  by the extended protocol; 225 commits, 1,859 facts), read out of the server's page file after it stopped, verifies with `tools/verify.py` and the three L3a verifiers,
  the replay ending at the 69 rows the file holds; at the gate's size, 2,129 statements, 328 and 333 commits for seeds 1 and 2. The same for the server that 8 clients wrote to at once, with transactions that waited, one that was ended and
  connections that were dropped.
- **One key signs a log:** a commit signed with another key is refused, and (which was not so as the session was first written in 6ah and 6aj: a commit whose
  record failed was made without one) **a commit that cannot be recorded is not made**: the statement is an error and its rows are not there. The server stops on it rather than go on unrecorded.

*The cost, measured on this machine while it was busy with other work, the two servers side by side:* 300 commits of one row take 1.57 s with no key and 4.46 s with
one, 2.8 times as long (9.6 ms a commit more); one update of 1,200 rows 0.028 s and 0.044 s; the page file after both, 22 MB and 45 MB. What of the 9.6 ms is the
signature and what the writes is not measured. C162's numbers are without a log.

*Found while building, and corrected:*

- the log was first put in the catalog (`0x00000000 0x05`, `0x06`). **Every statement reads the catalog from end to end** to know the tables, so every statement read
  the whole log: after 30,000 facts a select of one row took 200 ms. The floor of 6al's test (500 selects under 5 s) failed, which is what it is for. The log is under a
  number of its own, and the 500 selects take 0.04 s again;
- a test that fails did not stop its server. Two servers built with a mutant that loops had been running for 38 minutes on every processor of this machine when that
  was noticed, during which a check of hooks' test failed once (6ar) and several timings in this document were taken. The test now kills what it started however it
  ends. **The timings of 6al and 6am were taken before those servers existed; those of 6aq and the cost above were not, and are marked so.** The hooks failure of 6ar may
  have been this load; it has not been seen since, in 2 runs, which proves nothing.

*Still not there:* the log covers the rows and nothing else. A commit says no schema, no principal, no statement, no time; a table made or dropped leaves no record
unless it had rows; nobody is authenticated, so "who" is not a question the log could answer yet. It is the L3a half of what the proxy's log says.

## 6at. A login, what a token allows, and who and when in the log

After 6as the server records what changed. It does not know who asked: any client on the machine is served as anyone (6al), every commit's token and principal are
zeros and its time is 0 (6ah). The proxy has had all of this since M1: a capability token as the password, checked against a root key; each statement's effects held
against the token; the token's id, its principal and the time in every commit, so that a verifier with the root key can ask of a log *was each commit allowed* (L2,
`docs/spec/token.md`). This part gives the engine's server the same, with the proxy's code.

**Design.**

- *Login.* The server is started with the root's public key in a file. A startup is then answered with a request for a password, and the password is what it is for the
  proxy: `base64url(token || seed of the token's last key)`. `login.check` (the proxy's) decides: the chain of signatures from the root, the proof that the client holds
  the last key, the expiry against the server's clock, the branch (the database named must be `main`, the one branch the server has), one principal at most. A refusal
  is `FATAL` with the proxy's SQLSTATE and rule, and the connection is closed; nothing is served before. The token stays with the connection.
  **With no root key file the server has no login, as before, and says so when it starts.**
- *What a statement may do.* Before a statement runs, its effects are inferred from its IR by the verifier's own function (`ir.infer`: the tables and columns it reads,
  the tables it writes, what it defines) and each is held against every block of the token (`token.effect_denied`). One that is not allowed is refused
  (`42501`, `effect-denied`) and nothing of the statement runs; in a transaction that fails the transaction, as any error does. The engine's forms that have no IR are
  given their effects here: `create sequence` defines its name, `truncate` writes its table, a rename defines both names. A statement with `returning` is held to the
  effects of its hidden select as well. This is what the proxy's guard does, on the same two functions; the guard itself is not used because it refuses the engine's
  own forms outright (6x), which behind PostgreSQL is right and here would refuse half of what the engine does.
- *Who and when.* A commit's record carries the id of the connection's token, its principal (zeros if the token names none) and the server's clock in milliseconds.
  The token itself is kept in the page file under its id, in the commit that first uses it, so that a verifier can be given the tokens with the log.
- *What a verifier can then ask:* `tools/verify.py LOG --root KEY --tokens FILE`, L2: every commit names a token in the file, the token's chain verifies under the
  root, it was not expired at the commit's time, its principal and branch fit, and **every effect the commit records is one the token allows**. The commit's effects
  are still the writes only (a write for each table written, 6ah): L2 over this log says nobody wrote where they were not allowed to. That nobody *read* what they were
  not allowed to is enforced by the server when the statement arrives, and is not in the log.

*Not in this part:* **the statements** (a commit names none, so a verifier cannot recompute its effects from what was run: `--stmts` has nothing to read, and "what" is
still the rows, not the SQL); revocation (the server reads no list of revoked tokens; a verifier can be given one); the schema hash; a commit for a statement that
changes no row; TLS (the password travels in clear, on the loopback only; *built since, 6bq*).

**Built.** `password_step` and the token's place with a connection (`src/serve.cho`); `permitted`, `permitted_name` and the outcome `o_denied` (`src/drive.cho`); `who`
in `facts.seal`, the token kept under `0xFFFFFFFE 0x07`, `facts.next_token`; the root's key file as the server's fourth argument; `!tokens` in the test program.
Measured (`tests/engine_wire.py`, `logins`):

- **not let in**, each asked for a password, told why with the proxy's SQLSTATE and rule, and closed with nothing served: a query in place of the password (`08P01`); a
  password that is no token, a token another root signed, one without the seed of its last key, one that has expired (`28P01`); a token for another branch, a database
  that is not `main` (`3D000`);
- **a token that may only read** reads, and an insert, an update, a delete, a truncate, a table made, dropped, renamed or given a column, a sequence and an index are
  each `42501 effect-denied`; **a token for one table** writes and reads it, with `returning` too, and no other; **one that may write a table and not read it** inserts,
  and is refused what the insert would return and an update that must read to find its rows;
- a statement not allowed fails its transaction and nothing of it stays; by the extended protocol it is the same refusal;
- **every record names its token and its time**: the commits of that session are under three tokens (the read-only one made none), each kept in the file once, each
  time within the test's own clock and none before the one before;
- **L2:** `tools/verify.py --root --tokens` says `ok ... level=2` on the log and the tokens read out of the server's page file; under another root's key
  `token-bad-signature`, and without the tokens a rejection. The three L3a verifiers still say `ok ... final`;
- 600 random statements under a login with a token that allows everything are answered as the test program answers them (it is asked nothing about who), and that
  log verifies at L2 too.

**`cancho-hooks` with a login**, tried by hand and not yet a test: started with `--pg-database main --pg-password <token>` it logs in (its driver answers a request
for a cleartext password as it does PostgreSQL's), has both connections live, and the attempt it records is a commit under its own token, kept in the file beside the
administrator's. One thing found: **hooks takes a password of at most 255 characters**, and a token is long: one with three grants (`r:*,w:*,c:*`) is exactly 255 as
`mint.py` makes it, one with five is 266 and hooks refuses the setting. A token attenuated by a second block would not fit. That is a limit in hooks to raise, or a
reason for a shorter presentation of a token; nothing is changed here.

*What this does not give, said again where it is measured:* the token is a bearer's (whoever has the password is the principal, and it crosses the loopback in clear);
a commit's effects are its writes, so L2 over the log is about writes; and a statement that changes no row (a table made by a token that may define it, a read) is
in no record at all. "Who read what" is enforced and not recorded.

**`cancho-log`, looked at for this** (its commit `43c492c`). It is a durable append-only log with a crash-swept recovery of a torn tail, and a "trail" mode that
hash-chains events and checks a file against an anchor held elsewhere. It is not what this part needs: who may connect and what a record says are the token's and the
commit format's, both already this project's. Nor would it replace 6as: the engine's log is in the page file precisely so that a commit and its record cannot come
apart, and a second file would bring back the order-of-two-writes question 6as removed. **Where it would earn its place is the copy of the log that leaves the machine**
(the next item after this one: a log an operator can rewrite proves nothing until a copy is somewhere they cannot reach). That copy is an append-only file with a
recovery story, which is exactly `log.append`, `log.flush` and `log.recover`; and its anchor (`count`, head id) is the shape of what a third party would hold. Two
things to settle then, not now: it writes one segment and does not roll yet, and its trail ids are lex-trail's hash of an event, where this log's records already carry
their own chain and a signature, so trail mode would be a second chain over the first rather than a replacement.

## 6au. What ran: the statements in the log

After 6at a commit says who and when and which rows. It names no statement, so a verifier cannot ask the last question L2 has: *were the commit's effects what its
statements do, and was each allowed?* The proxy answers it since M1 with a statement store beside the log (`docs/spec/ir.md` sections 4 and 8).

**Design.**

- *What is recorded.* Every statement that ran to an answer in a transaction that commits, in the order they ran, reads among them: a commit's `statements` are their
  ids. A statement outside a transaction that changes no row is still no commit and in no record.
- *As what.* As the IR the engine lowered it to, in the store's third form: the **shape** (the statement with each constant replaced by a hole of its type) and a salted
  hash of the constants. A statement with `returning` is two statements, the write and the select of what it returns. The engine's forms that have no IR are told as
  the IR that says what they did: a `truncate` is a `Delete` with no condition, a renaming is a definition (`Ddl`, alter) of each of the two names, `create sequence` a
  definition of its name. `on conflict do nothing` is the `Insert` it is; the IR has no word for the clause.
- **The constants are never written.** The third form allows a record whose constants have been erased: the shape, the hash, and nothing else. Every record is
  written in that form from the start. So the log says *what kind of thing was done to which tables and columns*, the verifier can infer the effects of every statement,
  and a value a client sent is in no byte of the page file because of the log. An erasure (6o) has nothing to find here, as it has nothing to find in the store of
  facts (6as). What is given up is said plainly: **the log cannot show the values a statement carried**, erased or not; the rows' history can, while it is not erased.
- *A commit's effects are its statements'.* Until now a commit recorded one write for each table written (6ah), noted table by table as the transaction went. Now its
  effects are **exactly** the union of what `ir.infer` gives for its statements: reads of tables and columns, writes, definitions, calls. That is what the
  specification asks (equality, not containment), it is what the server already held against the token (6at), and the table notes of 6ah are gone.
- *Where.* A statement's record is kept in the page file under its id (`0xFFFFFFFE 0x08`), written by the commit that names it, in the same page-file commit as
  everything else.
- *A limit that is a refusal:* a commit names at most 500 statements and 8 KiB of effects. A transaction of more is refused **when it commits**
  (`54000`, `commit-too-large`) and rolled back; it is not committed with a record that says less than it did.

*Not in this part:* the values bound to parameters (the IR has `Param`, the store has no place for what was bound); the SQL text (the IR is what the verifier reads,
and what the engine ran); the schema hash; statements that commit nothing.

**Test.** `tests/engine_log.py` runs its histories under a token and gives the log, the tokens and the statements, all read out of the page file by another process, to
`tools/verify.py --root --tokens --stmts` and to the two other verifiers of L2 the gate builds (`build/verify`, in cancho, and `build/verify-go`): each must say
`level=2+ir`, and refuse a store with one statement taken out (`stmt-missing`) or a table's name changed in one. A row whose values came in three statements (an
insert, a condition, an update) is deleted and erased: no byte of the page file holds the value, and the log still verifies with the statements. A transaction of 501
statements is refused at its commit. `tests/engine_wire.py`: the same check on the log of a session over a socket, under a login.

**Built.** `exec.stmt_add` (the IR of each statement that ran, kept while the transaction is open), `drive.run` and `keep_named` (the forms with no IR), `facts.say` (at the
commit: `ir.lift`, a salt, `build.stmt3` with the constants left out, `ir.infer`), `facts.seal` (the ids and the effects in the record, the statements' records under
`0xFFFFFFFE 0x08`), `session.close` (`commit-too-large`); `!stmts` in the test program. Measured:

- 3 seeds of 2,000 random statements after the fixed history, in two processes on one page file: 1,268 statements in 1,029 commits, 1,191 in 937, 1,235 in 972; the
  count of each commit is exactly the statements that ran in its transaction (a `returning` counted twice, a renaming twice). The log, the tokens and the statements
  read out by another process verify at `level=2+ir` with `tools/verify.py`, `build/verify` and `build/verify-go`, before and after an erase; each refuses a store
  with a statement taken out (`stmt-missing`) and one with a table's name changed. The three L3a verifiers still say `ok ... final`.
- A renaming's commit has for effects the definition of both names and nothing else; a truncate's, the write of its table.
- The value of the erased row, which came in an insert, in a condition and in an update, is in no byte of the page file; the log verifies after.
- A transaction of 501 statements: `commit-too-large` at its commit, nothing of it there, the next commit made.
- Over a socket, under a login (`tests/engine_wire.py`, 3 seeds): the log of a session verifies at `level=2+ir` with the tokens and the statements the file kept.
- 20 seeds of 3,000 statements against PostgreSQL, the crash test, the big-table test and hooks' tests: as before.
- Cost, 300 one-row commits by the test program with a key and a token: 1.75 s with the statements, 1.78 s at the commit before (no difference measured); the page
  file is 9.57 MB against 8.33 MB, 15% more (a record of a statement is a page of the tree written again at each commit).
- 18 mutants (`stmts:`), all killed. Four survived the first run and each said something true: the cap on statements was checked twice (`facts.say` and `facts.seal`;
  the first is removed); the test counted a commit's statements between `n` and `2n` (now exactly); and no test looked at what a truncate's or a renaming's commit
  says its effects are (now one does).

*Limits.* The constants of a statement are in no record, by design: the log shows a statement's shape, not its values. What was bound to a parameter is not kept. A
statement outside a transaction that changes no row leaves no record, so **reads outside a writing transaction are still enforced and not recorded**. The schema hash
is still zeros. The 500-statement limit is a refusal at the commit, after the work was done.

## 6av. The log out of the page file, for someone else to keep

The log is in the page file (6as), and the page file is the operator's. A log its keeper can rewrite proves nothing to anyone else until a copy, or at least the id
of its head, is somewhere the keeper cannot reach. Until now the only way out of the page file was the test program's commands (C186's limit: *no tool for an
operator*). This part is the tool; what carries its output off the machine stays the operator's (a copy command, a mail), and is not built.

**What was already there (a read, `docs/spec/commit.md` section 6, `tools/verify.py` line 157).** The check that a log still holds a commit someone was given
earlier exists in all three verifiers since M1: `--expect ID`, verdict `expected-missing`. So an *anchor* needs no new rule: it is a commit's number and id, and
whoever holds one runs any verifier with `--expect` on a later copy of the log.

**Design.**

- *A program that can only read.* `build/logexport PAGEFILE WHAT [UPTO]` writes one thing to its standard output and nothing anywhere else. `WHAT` is `anchor`,
  `log`, `facts`, `tokens`, `stmts` or `live`. Its authority is a fact to check: it opens one file to read, and has no word for writing a file, the network or the
  clock (`cancho authority`).
- *The files are the ones the verifiers read*, byte for byte what `tests/engine_log.py` assembled until now from the test program's output: `log` is `CHODBLG1`, the
  key, and each record; `facts` a version-2 delta store with the hashes only (6as); `tokens` `CHODBTK1`; `stmts` `CHODBST3`; `live` a version-2 dump of every row of
  every table, the tables found in the catalog and not named by the caller.
- *`anchor`* prints `anchor N ID`: the number of commits and the id of the last (`anchor 0 -` for a log with none).
- *One log, several runs.* The five things are five runs, and commits may be made between them. `UPTO` (a count of commits, from `anchor`) makes `log` and `facts`
  stop there, so the two agree with each other and with the anchor. `tokens` and `stmts` are stores looked into by id: more than the log names does no harm. `live`
  is the rows now: it can be compared (L3a's `final`) only with a log taken at the same head, so with `UPTO` it refuses if the head is not there.
- *Beside a server that is running.* The tool does not stop the server or lock the file. A page it reads may have been freed and written again by commits made
  while it read. So at its end it reads the file's superblock again, and if a commit was made since it began, its output is not to be believed: it says
  `refused export-raced` and ends with status 1. The caller runs it again. Every other way of failing is a refusal with a tag too: `export-usage` (2),
  `export-no-file`, `export-no-database`, `export-no-log` (a page file with no log has nothing to export but `live`), `export-damaged`, `export-behind` (`UPTO` is
  more commits than there are, or `live` asked at a head that is gone).

*Not in this part:* carrying the output anywhere; an export that picks up where the last one ended (each run writes the whole log; measured below); the server
giving an anchor to a client (`cancho_last_commit()` is the proxy's) *(corrected in 6ax: it is not; the specification names it and nothing had built it. 6ax does, in the engine)*; `cancho-log` (6at saw it as the file a copy could be appended to: with whole exports there is
no file to append to yet, so it has no place in this part).

**Test.** `tests/engine_log.py`: after its history, the tool's five outputs are byte for byte what the test assembles from the test program's commands; the
verifiers are given the tool's files. An anchor taken in the middle of the history: `--expect` of its id on the log at the end is `ok`, and on the log of another
history made with the same key `expected-missing`; `log N` is exactly the first `N` records and verifies. `tests/engine_wire.py`: the tool run again and again
beside a server that 4 clients write to; every run either ends 0 with a log that verifies or says `export-raced`, and at least one of each happens. Every refusal
is reached. `tests/authority.sh`: the tool's authority.

**Built.** `proxy/logexport.cho` (one file; it uses `facts.header`, `record`, `next_fact` and `next_kept` as the test program does, and writes no page). Measured:

- 3 seeds of 2,000 statements (944 to 1,036 commits, 2,325 to 2,821 facts, 1,200 to 1,277 statements): the tool's log, facts, tokens and statements are byte for
  byte what the test assembles; its live dump has the same lines (the tables in the catalog's order, not the caller's); the three L3a verifiers say `ok ... final`
  on its files.
- An anchor taken when the first process ended: all three L2 verifiers say `ok ... level=2+ir` with `--expect` of its id on the log at the end and on the log cut at
  the anchor (`log N`), and `expected-missing` on the cut log asked for the last commit and on the log of another history made with the same key and token.
- Beside a server 4 clients write 480 rows to (3 runs): 55 to 57 runs of the tool whole, each log verifying and each log with its facts (16 to 19 pairs) having every
  commit's changes; 46 to 73 runs `export-raced`; no other outcome. With the writers done, everything taken at one anchor (481 commits) verifies to `final`.
- Every refusal reached, 20 cases: `export-behind`, `export-damaged` (a file of noise; a record's length changed where it lies in the page file),
  `export-no-database`, `export-no-file`, `export-no-log`, `export-usage`.
- Authority (`tests/authority.sh`): `args err_write file_read fs_read("") heap io_write`; never the network, signals, other programs, foreign code. No `file_write`.
- Cost, a log of 1,000 commits (a page file of 37.5 MB): `anchor` 9 ms, `log` 14 ms (344 KB), `facts` 20 ms, `stmts` 17 ms, `live` 26 ms. A whole export each time
  is not yet a cost worth an incremental one.
- 17 mutants (group `export`), all killed. One survived the first run: a record that cannot be read ended the log quietly at the commit before, status 0, and what
  was written verified. No test had a damaged record; now one does.

*Found while testing.* `create table` changes no row, so it makes no commit (6ah): a server that has only made tables has no log, and the tool says `export-no-log`
of it. That is the rule of 6ah showing, not a fault of the tool; it is one more reason the schema hash matters (still zeros).

*(Corrected in 6az: the rule below, any commit, made the tool useless beside a busy server; what disturbs a reader is a sweep, and the server now says when one
is coming. And each run no longer reads the whole log.)*

*Limits.* Nothing here takes the output off the machine or gives the anchor to a third party: until someone else holds an anchor, the log is as rewritable as before.
`export-raced` is detected by the superblock's number at the two ends of a run, on the argument that a page of the tree read is written again only by a commit after
the next; the argument is tested by the runs beside a server, not proved. Under writers that never pause, a run long enough may never be whole (not met: 14 ms
against a commit's 7). The tool reads the first branch only. A reader of the page file can read every row: the tool's authority bounds what it can *do*, not what it
can see.

## 6aw. The server takes back the pages its commits leave behind

**Found (measured while timing 6av).** Every commit writes new pages and leaves the old ones (the tree is copied on write), and the pages nothing names any more are
found and made free only by `pstore.sweep` (D-M3-2), which until now nothing but the test program's `!sweep` called. The server never called it. A table of two
columns, 2,000 inserts and 1,000 updates, each its own commit, through `build/engine`: the page file is **147 MB** with the log on and 57.6 MB without; a sweep of
that file frees 97% of its pages. A server under steady writes filled its disk.

**Design.**

- *When.* After a commit is durable, and only then: the connection is in no transaction, so no tree exists that the page file's roots do not name (a transaction
  has the database to itself, 6aq). The sweep runs if the pages the last sweep freed are used up **and** the file has reached a size set by that sweep: twice the
  pages then in use, and 8 MiB (2,048 pages), or the size the file had if that is more. So the file is held near twice what is in use, and a sweep, whose cost is
  the size of the file, is paid for by at least as many pages written since the last.
- *At a start.* The free pages are not kept in the file (a sweep finds them again), so a server that starts knows none: the first commit after a start sweeps. *(Corrected in 6ay: the server sweeps before it serves; a first commit on a full disk could not be made to get to its sweep.)*
  *(Corrected while building: as first written a start set the mark at the file's size and 8 MiB, like a first sweep. Measured with a server killed and restarted
  5 times in 3,000 commits: 46.4 MiB against 14.5, each start having cost its 8 MiB again.)*
- *What stays.* What a tree names: the rows, the indexes, the history of the rows (6n) until it is erased, the log with its facts, tokens and statements. And
  the trees of the superblock before the current one, which `pstore.sweep` keeps for a damaged current one to fall back to. So the reader of 6av that loaded one
  state still reads whole pages until the commit after the next, and its check at the end (any commit: `export-raced`) covers it as before.
- *A sweep that fails* is the page file not readable or writable: the server stops, as for a commit that fails (`58030`).
- *Erasure.* A page freed is zeroed (D-M3-2). With the server sweeping, what an erase removed is gone from the file without anyone asking, at the latest when the
  file has doubled; when exactly is not promised.

*Not in this part:* giving the file's space back to the system (freed pages are reused, the file does not shrink); a sweep that does not stop the server while it
runs; the free pages kept across a start.

**Test.** `tests/engine_wire.py` (`reclaiming`): the 3,000 commits above through the server, killed with `SIGKILL` and restarted at 5 points of the run; the file
stays under 20 MiB at every 500th commit, every acknowledged row is there at the end, and the log out of the file verifies with the L3a verifiers (a page zeroed
that a tree named would fail one of the three). The differential, the 8 clients and the export beside a writing server (6av) all now run with sweeps among their
commits.

**Built.** `serve.reclaim`, called where the commit is made durable. Measured:

- The 3,000 commits and 5 kills: the file ends at 14.4 to 14.5 MiB and is never larger (140.7 MiB with the sweep taken out, by the mutant); 2,000 rows, the 50
  updated ones with their last value; the log's 3,000 commits verify to `final`. The slowest answer of the run 0.04 to 0.09 s.
- Without a log the same history ends at 9.3 MB (57.6 before).
- What a sweep costs: a file of 159 MiB (60,000 rows, 36,294 of its 40,676 pages free) is swept in 0.33 s, 0.23 s when the free pages are zeros already.
- `tests/engine_wire.py` on 3 seeds, the crash test and the 500-insert floor: as before (3.6 to 3.8 s for 500 commits; 3.6 to 4.5 before).
- 2 mutants (`reclaim:`, group `wire`), both killed: never sweeping (140.7 MiB), and sweeping once a start (32.7 MiB).

*Limits.* **The server answers nobody while it sweeps**: about 0.3 s for 160 MiB here, so seconds for gigabytes, at a moment the clients do not choose. The file
never shrinks. What is "in use" includes every old version of every row (the history is kept until erased) and the whole log: 14.5 MiB for 2,000 small rows after
3,000 commits is mostly those, and they grow with every commit; nothing here bounds them. A failed sweep was not provoked (no test makes the disk fail). The free
list holds 65,536 pages (256 MiB); more than that freed at once waits for the next sweep.

## 6ax. The head of the log, given to a client

6av ends on its limit: no one but the operator holds an anchor. `docs/spec/commit.md` section 5 has said since M1 how a reader would hold one: *a reader that holds a
commit id it was given earlier (`cancho_last_commit()`) can pass it as the expected id*. **A read, and a correction:** nothing answers that call. Not the proxy
(`grep cancho_last_commit src proxy`: no line), not the engine, where it lowers to the IR's `Call` and is refused `engine-unsupported`. 6av said it was "the
proxy's"; that was written without looking.

**Design.**

- `select cancho_last_commit()` is answered by the engine with one row of two columns: `commits`, an integer, the number of commits in the log, and `id`, text,
  the id of the last in 64 hex digits; `0` and null when there is no commit. It is what `logexport ... anchor` prints, from the same key of the tree.
- *It is the head of the log, not "my last commit".* Any commit a client's own commit comes before will do as its anchor: a log that holds the head holds all
  before it. Asked right after its commit is acknowledged, the head is that commit or a later one.
- *In a transaction* it is the head the transaction began on (its own commit is not made yet), and it is a statement of that transaction like another: the commit
  names it, and its effect, `call cancho_last_commit`, is among the commit's.
- *Authority.* The IR is the statement `Call`, whose effect is `call cancho_last_commit` (`docs/spec/ir.md` section 3); the server holds it against the token as
  any effect (6at). A token must allow that call by name or all calls; one that may only read tables may not ask. That is a choice, and a strict one: the head's id
  says nothing of any row, but an effect the token does not list is not run.
- Only that name, in lower case as the lexer makes an unquoted name, with no argument. Everything else that is a call stays `engine-unsupported`.

*Not in this part:* the same call in the proxy; a head per branch; the id of the commit a statement made, returned with its answer.

**Test.** `tests/engine_log.py`: the call three times in the history (alone, in a transaction that commits, after it); each answer is the number of records made
so far and the id of the last; the commit of the transaction names it and the log still verifies at L2. With no log: `0`, null. Another name of the same length,
an argument, the name quoted: refused. `tests/engine_wire.py`: a client takes the head after the first commit of a run of 481; the log the export tool writes at the
end is accepted with `--expect` of it and refused with an id never given; the server's answer at the end is the tool's anchor. Under a login: a token for
`c:cancho_last_commit` is answered by both protocols and may read no table; a token for `r:*` is `42501`.

**Built.** `facts.last`, `drive.is_last_commit`. Measured: all of the test above, on 3 seeds of each; the 63 steps of the gate before the mutants; 5 mutants
(group `engine`, `log:`), all killed.

*Limits.* A client that never asks holds nothing: the anchor is taken, not pushed. The id is given over the same clear connection as everything else. It is the
engine's server only; a deployment still behind the proxy has no such call. Whoever holds an anchor still needs a copy of the log to check, which 6av writes and
nothing carries.

## 6ay. A disk that fills under the server

What the server does when the page file cannot be written was designed (section 2: a failed write or sync ends the process; 6al: `58030`) and never met: no test
made a write fail under `build/engine`. The crash tests stop the process at every durable step, which is the disk's state after a failure, not the server's conduct
during one.

**How a write is made to fail, without a hook in the server.** The test starts the server with the kernel's limit on the size of a file it may write
(`RLIMIT_FSIZE`), the signal that comes with it ignored. A write that would take the page file past the limit is cut short or refused (`EFBIG`), which is what a
full disk does: writes inside the file still succeed, the file cannot grow, and the last page may be written in part. It is a real failure of a real `write`, at a
size the test chooses. What it does not make is a failing `fsync`, or a write that fails inside the file.

**What must hold.** The commit that meets the limit is not acknowledged: the client is answered `58030` and the server stops (status 7). Every commit acknowledged
before is in the file. Started again, the server has exactly those rows, and the log verifies.

**Found.** All of that held as built. What did not: **started again on the same full disk, the server never served a write again.** The file was mostly pages
nothing named, and 6aw's sweep would have freed them, but it came after the first commit, which needed new pages first. Measured at a limit of 9 MiB: 660 commits,
stop; then 0 commits in each of three further lives.

**Changed.** The server sweeps before it serves: `serve.reclaim` at the start, in place of 6aw's "the first commit after a start sweeps" *(6aw corrected by this)*.
A start costs a pass over the file (0.3 s for 160 MiB, 6aw).

**Test.** `tests/engine_wire.py` (`disk_full`), at four limits (two on a page's edge, two inside a page): a client inserts until it is refused; three lives under
the same limit, then one with room.

**Measured.** At 3 MiB, 3 MiB and 1,500 bytes, 5 MiB and 7 pages and 100 bytes, 9 MiB: every life ends with `58030` on the commit that met the limit and status 7,
the file never over the limit; commits in the three lives 95+80+77, 97+80+76, 153+134+128, 665+186+180 (0 in the second and third before the change); with room,
the rows are exactly the acknowledged ones, the next insert is made, `cancho_last_commit()` counts them, and the log verifies to `final` with the L3a verifiers.
2 mutants (`disk:`, group `wire`), both killed: a refused commit acknowledged, and a server that goes on. The sweep at the start has no mutant (it is in
`proxy/engine.cho`, which the group does not mutate); it is held by the test's "each life serves", which failed before the change.

*Limits.* **A full disk still stops the server**; someone has to start it again, and it then has only what its own file can give back. A server whose disk is
smaller than twice its data and 8 MiB (6aw's mark) stops at intervals rather than sweeping when it is short: the sweep is tied to the file's size, not to the room
left, which the server does not ask about. A failing `fsync` and a write failing inside the file were not provoked. The clients connected when it stops are cut
off; only the one whose commit failed is told why.

## 6az. The server under load for a while, and what it found

Nothing had run for longer than a test. `tests/engine_soak.py` holds the server to what must be true in any order of several clients: money moved between 200
accounts in transactions is never made or lost (two readers ask for the sum throughout); a journal has one row for every transfer acknowledged and no other; the
export tool keeps a copy of the log beside the running server; a client takes the head of the log (6ax) and the copy must come to hold it; the server is killed
every 20 to 40 seconds and started again; at the end everything exported at one anchor verifies to `final`.

**Found in the first minute: the export tool was of no use beside a busy server.** 6av's rule was that any commit made while the tool read made its output
unbelievable. Measured with 4 writers (a commit every 10 to 15 ms): 8 runs whole against 110 `export-raced` in 45 seconds, and fewer as the log grew, because a
run read the whole log again (9 ms for 1,000 commits, 6av) and so took longer than the time between two commits. 6av's own measure, "55 to 57 runs whole, 46 to
73 raced", was of a log of 481 commits; its limit said a run "may never be whole" under writers that never pause, "not met". It is met at once.
*(C189 and 6av corrected in place.)*

**Changed, three things.**

- *The anchor is one key.* `anchor` reads the head of the log (`tables.head_key`, as `cancho_last_commit()` does) and no record.
- *A copy is kept up in parts.* `log UPTO FROM` and `facts UPTO FROM` write what a copy that has `FROM` commits lacks, with no header. For the parts of the
  store to be numbered as the whole, a line's number is now its commit's number times 10,000,000 and its place in the commit (the specification asks only that
  it be unique in the file and order a commit's lines).
- *What disturbs a reader is a sweep, not a commit.* **A read (`src/pager.cho`, `src/pstore.cho`):** a page is written again only if it is on the pager's free
  list, and only `pstore.sweep` puts pages there. A commit writes new pages and leaves the old; so a reader that loaded one state reads that state's pages whole
  however many commits follow, until a sweep frees some of them. *(Amended in 6be: a statement that reads the past also gives back the pages it built its view of. Those were made in its own window and no root
  named them, so a reader of a committed state never had them to read.)* So the server now **says in the tree that a sweep is coming**: a number under the log's space
  (`tables.sweeps_key`) that the commit before a sweep raises, and the first commit of every run (for the sweep made at the start, 6ay, which has no commit of its
  own). The tool reads the number when it begins and, from the state the file is in when it ends, again: if it is not the same, `export-raced`. `logexport
  PAGEFILE sweeps` prints it.

*What that argument leaves.* (1) A reader that began before the server was stopped, where the server has started again (its sweep zeroing pages) and made no
commit yet: the number is the same, and the reader may meet a zeroed page. A zeroed page does not pass its checksum, so the reader says `export-damaged` of a file
that is not damaged; it does not believe a wrong page. (2) The second reading of the number is itself a read of the file, three pages; two sweeps would have to
fall inside it for it to be wrong. Neither was provoked.

**Test.** `tests/engine_wire.py` (`raced`), made certain and not left to chance: the tool is held in the middle of a log of 1,500 commits by its output not
being taken (a pipe holds 64 KiB; the log is 500). While it is held: 20 commits and no sweep, and its log must be whole and verify; then commits until `sweeps`
changes and 300 more to write over the freed pages, and it must say `export-raced`. `tests/engine_log.py`: the log and the store written in 5 parts are the
whole, byte for byte. `tests/engine_soak.py` for 60 seconds is a step of the gate; the long runs are by hand, below.

**Built.** `tests/engine_soak.py`; `tables.sweeps_key`, `sweeps`, `sweeps_raise`; `serve.sweep_due`, `announce`; in `proxy/logexport.cho` `count` (the head),
`FROM`, `sweeps`, the check at the end. Measured:

- **Ten minutes** (4 writers, 2 readers, the exporter, a kill every 20 to 40 s; seed 2): 52,292 commits through 18 kills. The sum read 26,490 times, always
  200,000. The journal has the 52,287 transfers acknowledged and 1 of the 15 whose commit was sent and never answered, and no other; 290 transfers would have
  overdrawn and were rolled back by their client. The exporter: 413 runs whole, 1 raced (before the change, 8 against 110 in 45 seconds); 206 parts appended,
  206 times the copy came to hold a head a client had taken; the copy (51,595 commits) is the beginning of what is exported whole at the end, byte for byte. At
  the end the log, the facts and the rows verify to `final` (5 s).
- *Throughput did not fall:* 2,870 commits in the first 30 seconds, 2,758 in the last 34.
- **The page file grows without bound, as 6aw's limit said, and this is its measure:** 23 MiB at 30 s, 143 at 282 s, 283 at the end; 5.5 KiB a commit, a straight
  line. Nearly all of it is in use by 6aw's count: the old versions of 200 rows changed 100,000 times, and the log. At this load that is 1.7 GB an hour. Nothing
  takes it back; what may be dropped, and when, is the next part.
- The race made certain (`raced`): held through 20 commits, whole and verifying; held through a sweep, `export-raced`; held through a kill, a start and 5
  commits, `export-raced`, the number one more.
- The parts: 5 parts of the log and of the store are the whole, byte for byte; a part of nothing is empty.
- Mutants: the export tool's 23 (6 new, 7 rewritten for the new code), 1 new of the server (`sweep:`), and those of 6aw and 6ay again: all killed. One written
  and taken out: *a sweep made though the commit before it did not say so* survived, because the only way to it is the page of the catalog that the commit itself
  writes crossing the mark, which no test reaches; the code asks the question once, before the commit, so that it cannot happen, and nothing holds that but
  reading it.

*Limits.* Ten minutes is not days. One machine, one disk, a loopback socket. The load is one shape (short transactions on two tables). The exporter and the
server are on one machine: nothing was carried anywhere. What the argument about readers leaves is said above and was not provoked. The growth is unbounded.

## 6ba. What the page file grows by, and the log's oldest part taken out of it

6az measured the growth (5.5 KiB a commit, without bound) and guessed at its parts. This measures them and takes out the largest.

**Measured first** (`logexport PAGEFILE usage`, new: the entries and the bytes of keys and values under each kind of key; 5,000 transfers of 6az's load in one
process, swept):

| what | bytes a commit | share |
|---|---|---|
| the log's records | 497 | 31% |
| the statements' records (6au) | 500 | 31% |
| the facts (6as) | 355 | 22% |
| the history of the rows (6n) | 176 | 11% |
| the rows (the journal's, which is data) | 82 | 5% |

1,610 bytes of keys and values a commit, 2,849 of pages in use; between two sweeps up to twice that is on the disk. **The log is 84% of it; the history of the
rows, which is what I had proposed to trim, 11%.** That proposal was made before measuring and would have done little.

**Design. The log's place is the copy, not the page file.** The page file holds the log so that a commit and its record cannot come apart (6as). Once a part of
it has been written out by the export tool and is kept elsewhere, the page file's copy of that part is a second copy. So:

- `select cancho_log_archive(N)` takes out of the tree the record, the facts and the statements' records of every commit before `N` that it still has, and
  writes under the log's space the number of the first commit it still has (the **floor**). It answers `floor` and `commits`. The head of the log stays: the next
  commit chains to it as before, and `cancho_last_commit()` answers as before.
- *It is the caller's word that the copy exists.* The engine cannot know. So it is a call a token must name (`call cancho_log_archive`), nothing does it
  unasked, and what it takes out is gone from this file. **Nothing is dropped automatically.**
- *At most 128 commits a call* (`facts.archive_step`): the others wait while a statement runs; the caller calls again until the floor is where it asked.
- *More commits than the log has* is refused, `archive-ahead`. Less than the floor changes nothing.
- *The tool knows the floor.* `logexport PAGEFILE floor`; `log`, `facts` and `stmts` from before it are refused `export-archived`. And since the statements'
  store was written whole or not at all, `stmts UPTO FROM` now writes those the commits `FROM` to `UPTO` name, so that the copy has them before they are taken
  out.
- *It makes no commit of the log* (it changes no row, as a table made does not, 6ah): the log does not say that it was archived, or by whom. The floor in the
  tree says where; who, nothing.

*Not in this part:* the history of the rows (11%, and no statement of the server reads it: `AS OF` is the test program's alone); a verifier that reads a log
that begins after its first commit (the copy is whole, so none is needed); a floor per branch.

**Found while building, by hand before any test:** the call was sealed as a commit of the log carrying the facts of the statement *before* it. A commit is made
when a statement "changed rows", read from a count the statement leaves in the work area, and the new call left the last statement's count there. It now clears
it, the test runs a row-changing statement first in the same process, and a mutant puts the fault back.

**Test.** `tests/engine_log.py` (`archiving`): a copy of the first five sixths of the log is taken; the call is refused for one commit too many and for what is
not a number; the commits go out 128 a call; `usage` after shows the facts and the statements of the commits left and of no other, and every row; the tool
writes the rest from the floor and is refused from before it; the copy and the rest are the log, the facts and the statements as they were; a commit made after
continues the copy, which verifies at `level=2+ir` with the three L2 verifiers and to `final` with the L3a ones against the rows the file holds.
`tests/engine_wire.py`: through the server, who may call it, both protocols, and the floor after a kill. `tests/engine_soak.py ... archive`: the exporter has the
server take out what the copy has, through the load.

**Built.** `facts.archive`, `forget`, `floor`; `tables.floor_key`; `drive.archive_upto`; in the tool `usage`, `floor`, `put_stmts`, `export-archived`.
Measured:

- 3 seeds of 2,000 statements (944 to 1,036 commits): all of the test above.
- **Ten minutes of 6az's load with the exporter archiving** (seed 2, 18 kills): 65,542 commits (52,292 without: the tree is smaller and the server a quarter
  faster). The page file **79.4 MiB against 283**, 1.2 KiB a commit against 5.5. The floor at the end is 64,587, where the copy ended. Money, the journal, the
  copy's 188 parts and the replay to `final`: as in 6az.
- What that file holds at the end: rows 5.3 MB (the journal: data), history 11.5 MB, and of the log what the copy had not yet taken, 1.3 MB. So what still grows
  without bound is **the history of the rows, 175 bytes a commit, two thirds of what is left**, and the data itself.
- 12 mutants (8 of the engine, 4 of the tool), all killed. One written and taken out: *a count below zero is archived to* is the same program, the number being
  refused as negative a line later.

*Limits.* **Whoever calls it without a copy has lost that part of the log**, and the engine cannot tell. The call leaves no record of itself in the log. The
history of the rows still grows without bound and nothing reads it in the server. The file does not shrink (6aw): the space is used again, not given back. A
copy is now the only place the old log is: how it is kept, and that it is, is not this repository's.

## 6bb. What the rows were before, taken out of the page file

After 6ba what still grew without bound was the history of the rows (6n): for every key a transaction writes, what it held before, 176 bytes a commit of 6az's
load and two thirds of what was left in the file. **A read (`src/serve.cho`, `src/drive.cho`):** nothing the server runs reads it. `AS OF` is a command of the test
program; the server has no statement for it. A commit's facts are made from the entries of the transaction that is committing, and from no older one
(`facts.take`); an erase deletes a row's entries and needs none to be there.

**Design.**

- `select cancho_history_trim()` takes out of the tree every entry of the history up to the tree's last transaction, at most 256 a call (`facts.trim_step`),
  and answers `removed` (0: there are no more) and `transaction`. A token must name the call. **Nothing does it unasked.**
- *The entries of a transaction that is open stay.* They are of the next number, which the call does not reach: the transaction's commit finds them and makes
  its facts as before.
- *What is trimmed cannot be read again, and says so.* The tree keeps the number of the last transaction trimmed (`tables.trim_key`); `exec.as_of` for a
  transaction before it is refused, `history-trimmed`, where it would otherwise have answered with the rows as they are now and called them the past.
- It makes no commit of the log (6ba), and it is a transaction of the tree: the number goes on by one.

*Not in this part:* a trim up to a chosen transaction (nothing gives a client a transaction's number; when `AS OF` is a statement of the server, this is where it
gets its bound); a trim per branch.

**Test.** `tests/engine_log.py` (`trimming`): the tree is read as of its first transaction; then, inside a transaction that has written a row, the call until it
finds nothing; the transaction writes again and commits. Every entry of the transactions ended is gone and the open one's are there; as of the first transaction
is now `history-trimmed`; the commit continues the copy of 6ba at `level=2+ir` and the replay ends at the rows the file holds. `tests/engine_wire.py`: who may
call it. `tests/engine_soak.py ... archive`: the exporter trims after it archives.

**Built.** `facts.trim`, `tables.trim_key`, the refusal in `exec.as_of`. Measured:

- 3 seeds of 2,000 statements: 2,489 to 2,962 entries (the tree's count of its transactions among them) out in 11 to 13 calls, 3 left (the open transaction's), all of the test.
- **Ten minutes of 6az's load, the exporter archiving and trimming** (seed 2, 16 kills): 67,652 commits; the page file **48.1 MiB** (79.4 with the archive alone,
  283 with neither), 0.7 KiB a commit. 200,175 entries of the history taken out, 2,974 there at the end. Money, the journal and the replay to `final` as before.
- What that file holds: the rows 5.4 MB (67,848 of them: the journal, which is the data), the log not yet copied 2.5 MB, the history 0.2 MB. **What grows now is
  what was put in.**
- 6 mutants, all killed. One survived the first run: the bound of a call was 1,024 entries and the test's small history had 551, so a call with no bound did the
  same. The bound is 256 and the test asks that some call meets it.

*Limits.* What a row was before is gone for good, for anyone: an operator who wants `AS OF` later must not call this. The server still has no `AS OF`, so today
the history it keeps until trimmed is of use to nobody; whether to write it at all when nothing will read it is a question this does not answer. The call leaves
no record in the log. The file does not shrink.

## 6bc. The schema a commit began with, definitions as commits, and what an erase had left behind

**What was missing.** A commit's `schema` field was zeros (6ah), and a statement that made, changed or dropped a table, an index or a sequence was no commit
unless it also changed rows: the log could not say that the schema had changed, and a server that had only made tables had no log (6av found that).

**Design.**

- *`schema` is what the proxy's is* (`docs/m1-proxy.md`: "the hash of the snapshot read before the transaction's first statement"): SHA-256 of the text the
  lowering reads (`exec.schema`), taken of the tree the transaction began on. It is computed when the commit is made, from that tree, which the transaction did
  not change.
- *A definition is a commit.* A statement whose IR is a `Ddl` (and the engine's forms told as one: a renaming, a sequence made, 6au) makes a commit though it
  changes no row: its statements, its effects (`define`), who and when, and no fact. In a transaction, a definition makes the transaction one that commits to the
  log. A definition rolled back, a select, a transaction that only reads: none, as before. With no key there is no log and nothing changes.
- So two commits one after the other with different `schema` say that a definition lies between them, and the commit between says which names and who.

*What the hash is of, said plainly.* The snapshot is the names: each table with its columns, and each index with its table. **A column's type is not in it**, nor
a default, nor a key. That is the proxy's snapshot (it is what the lowering needs), not a description of the schema. A sequence is not in it at all: making one
is a commit that changes no `schema`.

**Test.** `tests/engine_log.py`: the schema is asked for (`!schema`, new in the test program) before every statement outside a transaction and before every
`begin`; each commit's `schema` is the hash of the last one asked before it. `definitions`: a table made, a transaction of two definitions, a sequence, a
renaming and a table dropped are five commits with exactly their definitions for effects; a reading transaction, a select and a definition rolled back are none;
the log of the five verifies.

**Found by this, and nothing to do with schemas: an erase left the key of the row in the file.** The new commits moved where pages of the tree were split, and
the test that erases one row and searches the file for it (6au's needle) failed: the row's key was in the file, in an internal page of the tree. **A read
(`src/btree.cho`, the header):** an internal page's key is "the least key that can be in" a child. It is copied from a leaf when a page is split, and when that
entry is deleted the copy stays, a bound as good as before. So the key of a row that was deleted and erased, and the keys of its history entries (which hold the
row's key), could remain. The older tests erased one row or three, and passed by where the splits fell. C158 said "no byte" of them is in the file; that was
measured for its three rows and is false in general.

- *Measured first, with a test that does not leave it to chance* (`tests/engine_erase.py`: 600 rows with text keys in each of two tables, one with an index on a
  text column, a third updated, half erased, some after an ordinary delete; two commits and a sweep; the whole file searched for each erased row's key, value,
  later value and indexed value, whole and their first 12 bytes): **26 to 32 of 300 erased keys were still in the file**, every one in an internal page, on each
  of 3 seeds.
- *Fixed* (`btree.scrub`, called by `execw.erase` for the row's key and for each history entry's): on the path to where the key was, an internal page's key
  equal to it is replaced by the first bytes (as many, or fewer) of the least key the child now holds. That is a bound as good, and no longer, so the page needs
  no room. If the least key there begins with the erased one, it stays: the file has those bytes in a row that is there. After the fix: none found, on 5 seeds,
  and the rows not erased are read whole by key and by the index.

**Built.** `session.schema_hash`, `exec.stmts_define`, the `schema` given to `facts.seal`; `btree.scrub`, `least`; `!schema`. Measured: 3 seeds of 2,000
statements, every commit's `schema` the one before its transaction (dozens of different schemas a history); `definitions`; the erase test on 3 seeds in the gate;
the server's tests with every table made now a commit (a load of 480 rows in 4 tables is 485 commits). 9 mutants (5 of the log, 4 of the scrub), all killed.

*Limits.* The hash is of names, not of types. **An erase is still the test program's command**: the server has no statement for it, so no client could have been
told a row was erased that was not; what was false was the claim. The scrub covers the path to the key in the tree as it is when the erase runs: a tree of
another branch that shares the page (a fork) keeps the page until it is swept, as it keeps the row. An ordinary delete still leaves its key in an internal page,
as it leaves the row in the history: only an erase promises otherwise. A key cut short may still show the first bytes of a neighbour's key, which is a row
that is there.

## 6bd. The root's list of revoked tokens, read by the server

A token is a bearer's: whoever has it is let in until it expires (6at), and the server read no list of the ones the root has taken back. The list exists since M1
(`docs/spec/token.md` section 3: `CHODBRV1`, then entries of a token's id, a time `since`, and the root's signature over both) and the verifiers read it; only
the server did not. So a commit the server made under a revoked token was one a verifier would refuse afterwards, and nothing stopped it being made.

**Design.**

- *The server is given the file* (`engine ... IDLE_MS WRITE_MS REVOKEDFILE`, with a root key). It reads it when it starts and again whenever the file's size is
  not what it was, looked at on every turn of its loop, which is at least once a second. The specification's list is added to and never rewritten, so its size
  says whether it changed.
- *Every entry is checked under the root's key.* **A list that does not check is no list to go by**: a file cut short, another magic, an entry the root did
  not sign, more than 256 entries. Until it checks again nobody is let in (`login-revocations-unreadable`) and who is in runs nothing more
  (`revocations-unreadable`). The other choice, to go on with the last list that checked, lets whoever can damage the file undo a revocation.
- *A token is revoked if it, or any token it was made from, is on the list* with a `since` that has come (each prefix of its blocks: the specification's rule,
  and the verifier's).
- *At the login:* refused, `28P01 login-revoked`. *After it:* the next message of a connection whose token has been revoked since is answered
  `28P01 token-revoked` and the connection is ended; a transaction it had open is rolled back, as for any connection that ends.
- The list is kept among the server's own numbers (ten for an entry), so every place that judges a statement has it without being handed it.

*Not in this part:* TLS (the token still travels in clear: it is to be ended in front of the server (*corrected, 6bq: the server ends it itself*), and until it is, a token read off the wire can be revoked
but not kept secret); a way to tell the server to look now (it looks within a second); a list larger than 256; the proxy, which still reads none.

**Test.** `tests/engine_wire.py` (`revocations`), with `tools/mint.py revoke` (new) making entries. An empty list lets everyone in. A token made from one that
is then revoked runs nothing more and is not let in again, and the others go on. A revocation from a time not yet come changes nothing. A token revoked while its
transaction is open: the commit is refused, the connection ended, the row not there. `tools/verify.py --revoked` with the same list accepts the server's log.
An entry signed by another root: nobody is let in, and who is in runs nothing more.

**Built.** `src/revoke.cho` (`load`, `hit`), `serve.revocations`, `standing`; the eighth word of the server's command line. Measured: all of the test; the
revocation takes effect at the token's next message, within the 1.3 s the test waits. 7 mutants (`revoke:`, group `wire`), all killed.

*Found while testing.* A revocation dated before commits the token had already made makes the verifier refuse those commits, which is the specification's
meaning of `since` and not a fault: the root can say "from then on this token was not to be trusted". The server cannot undo what it let through before it was
told; the test dates its revocations at the moment they are written.

*Limits.* The token is still sent in clear. Between a revocation being written and the server's next turn (a second at most) a statement can still run. A
damaged list stops everyone, by design: whoever can write the file can stop the server's clients, as they could by deleting the page file. 256 entries. The
clock is the server's.

## 6be. A table read as it was at a commit, through the server

The engine has kept what every row was before each transaction since 6n, and could put a tree back to any of them (`exec.as_of`, by the tree's own count of its
transactions). Only the test program could ask. The server had no statement for it, so the history it wrote was read by nobody (6bb said so). The statement has
existed since M2: `select ... from t as of '<commit id>'`, the proxy's (`docs/m2-branches.md` D8), which the lexer, the parser and the lowering accept and the
engine refused when it came to run it.

**Design.**

- *The commit is the client's handle.* A client has a commit's id from `cancho_last_commit()` (6ax). The tree counts transactions, not commits (a statement
  that fails, a trim, an archive are transactions and no commits), so each commit now writes, under its id, which transaction it was (`tables.asof_key`), and
  `AS OF` a commit is `exec.as_of` that transaction.
- *One tree a statement.* The engine runs a statement over one tree. So every table of the statement is read as of the same commit: one table as it was beside
  one as it is, or two commits, is refused `engine-unsupported`. The proxy can do those, table by table; the engine cannot yet.
- *The names are found in the tree as it was.* The schema the statement is lowered against is the one of that commit: a table since dropped is there, a column
  since added is not.
- *Two lowerings.* The IR that is kept (for the token, for the log if the statement is in a transaction that commits) names each table `t@<commit>`, as the
  specification asks (`docs/spec/ir.md` section 6.1); the one that is run names it `t`, over the tree as it was. The lowering writes either, by a flag.
- *What a token needs is the specification's:* a pattern matches the name as written, so `r:t` does not reach the past and `r:t@*` does not reach the present.
- *Nothing of it is the branch's.* The tree read is forgotten when the statement ends and the branch is as it was; in a transaction the past is the past,
  whatever the transaction has done.
- *What is refused and how:* a commit the tree has no record of, `asof-unknown-commit` (nobody made it, or its record was archived, 6ba: the archive takes the
  handle with it); a past that was trimmed, `history-trimmed` (6bb); a write `AS OF`, by the lowering as before.

**Found while building: reading the past made the file grow.** Putting a tree back writes pages (the tree is copied on write), and they were given back only by
a sweep, which runs after a commit. Measured: 300 reads of a table as it was 2,000 transactions ago, with no write, grew the page file from 13.4 MB to 24.4 MB.
Now the pages a statement built its view of are given back when it ends (`pager.recycle`): after, the same 300 reads leave the file at 13.4 MB. This is a second
way for a page to be written again besides a sweep (6az's argument for the export tool said there was one): the pages given back were made in the statement's own
window and no root ever named them, so no reader of a committed state had them to read. 6az's argument stands for that reason and is amended there.

*Not in this part:* one statement over two times; a self-join (refused by the engine with or without `AS OF`); `AS OF` a time rather than a commit; branches.

**Test.** `tests/engine_log.py` (`as_of`): four commits' ids taken as a history goes; a table read as of each is the table as it was (rows since changed or
deleted, a column not yet added, a table since dropped, two tables joined as of one commit); refused: two commits, one table as it was beside one as it is, a
commit nobody made, a write; in a transaction the past is not what the transaction did, and its commit, which names the read, verifies at `level=2+ir` with the
three L2 verifiers; after a trim `history-trimmed`, after the archive `asof-unknown-commit`. `tests/engine_wire.py` (`history`): through the server by both
protocols; a token for the past and one for the present, each refused the other; 300 reads and the file not a page larger.

**Built.** `drive.as_of_view`, `select_as_of`; `facts.txn_of` and the key written by `facts.seal`; `lower`'s flag for plain names; `pager.recycle`. Measured:
all of the test, on 3 seeds of the log's test; a read of 200 rows as they were 2,000 transactions ago takes 10.6 ms through the server (the cost is the
transactions since: each one's entries are applied to get back); 800 such reads leave the page file exactly the size it was. 9 mutants (8 of the engine, 1 of the
server), all killed. Two written and taken out as the same program: an archive that throws away the tree its deletion answered (the tree deletes in place within
a statement), and a page given back that keeps its mark.

*Limits.* **A read of the past costs the whole of what happened since**, and holds the server while it runs: far back in a long history is slow, and nothing
bounds it. One commit a statement, every table of it. No self-join. The handle is the commit's id, which a client must have kept: there is no way to ask for
"an hour ago". A commit's handle goes with its record when the log is archived, though the rows' past may still be there. The past of a row that was erased is
not there, which is what an erase is for.

## 6bf. A row erased, through the server

The engine has been able to erase a row and its past since 6n, and only the test program could ask (`!erase`). The proxy's clients have had a statement for it
since M2g: `select cancho_erase('<table>', '<key>')` (`docs/m2g-erasure.md` 6d). This is that statement, answered by the engine.

**Design.**

- *The statement.* `select cancho_erase('<table>', '<key>')` and nothing else: the key a JSON array of one value, a whole number or a string, for a table whose
  key is one column of that kind. Anything else that is the call is refused, `erase-malformed`: a key of the other kind, of two values, a table that is not
  there, a table keyed by two columns (the engine erases by one, 6n). A statement of its own, outside a transaction (`25001 erase-in-transaction`), with no
  parameters.
- *What a token needs:* the call `cancho_erase`, and what the DELETE of that row needs (to write the table and read its key). Either missing is `42501`.
- *The row is deleted first, as a DELETE deletes it.* The test program's erase removes a row that is there with no fact for the log, which is what it was made
  for (a row already deleted) and would leave a log whose replay still has the row. So the server runs the DELETE, with its fact, and then the erase of the key:
  the row's history entries, and its key wherever the tree kept it (6bc).
- *The log.* The commit names one statement, the call, its two constants left out like every statement's (6au), and its effect is `call cancho_erase`: the
  specification does not open a call into what it did, and the fact says a row left the table. So the log says **that** an erase was done, by whom and when, and
  that a row left that table; not which key. An erase that removed only a past (the row deleted before) is a commit too. One that found nothing changes nothing
  and is none.
- *Gone when the client is answered.* Erased pages are zeroed by a sweep, and a sweep keeps what either of the file's two last states names. Left to 6aw's rule
  the row would stay in the file until the file had next grown enough. So an erase commits, **commits again**, so that both states are the one without the row,
  and sweeps, before it answers.
- *The answer:* `row` (1 if the row was there) and `past` (how many entries of its history went).

*Not in this part:* erase by a key of several columns; by a condition; of a table that was dropped; of the statements that named the subject (the engine's
records never held their constants, 6au, so there is nothing of the subject in them to erase); a branch.

**Test.** `tests/engine_wire.py` (`erasing`): 40 people in two tables (a text key, one with a quote in it; a number key; an index on a text column), each
updated; five erased from each, one of them deleted first. When the last erase is answered, with the server running, the file is searched for each erased key,
value, earlier value and indexed value, whole and their first 10 bytes. The rows not erased are whole; the table as of a commit before the erases has the
others and not the erased. The refusals. After a kill the file still has nothing of them; each erase that removed something is a commit whose only effect is the
call; the log verifies with the tokens and the statements, and the replay ends at the rows the file holds.

**Built.** `drive.erase_text` (the statement read, the DELETE written, the call as the log is told it), `may_erase`, `keep_erase`; the server's mode of an
erase in `drive.run` (the DELETE, then `execw.erase`); in `serve.answer` the refusals, the second commit and the sweep; `exec.stmts_define` takes the call for
a statement that commits. Measured: all of the test. 10 mutants (`erasing:`, group `wire`), all killed; one survived the first run, a table keyed by two columns
erased by one of them, which no test had: with it the DELETE written names one column and would have deleted every row with that value.

*Found while building.* Erased through the server, the row was first still in the file after the answer: zeroed only by a sweep, and a sweep was not due. The
second commit and the sweep at once are for that. And a token whose effects are listed out of order is no token (`login-bad-token`): the specification's order,
which the test's first token did not have; nothing of the server's.

*Limits.* **An erase costs a pass over the whole file** (the sweep: 0.3 s for 160 MiB, 6aw) and the server answers nobody meanwhile: it is for the request of
a person, not for a batch. One column of key. The log does not say which key was erased; whoever must show that a given person's row was erased has the
commit, its time and its token, and the absence of the row. What is erased is erased in this file: a copy of the page file made before, a backup, the disk
under the file system, are not this program's. The log's copy elsewhere (6ba) holds the row's facts as hashes, with salts that are gone.

## 6bg. What was built one at a time, held together under load

Since the soak of 6az the server has learnt to take the oldest of its log out of the file (6ba), to trim the rows' past (6bb), to make definitions commits
(6bc), to read a table as of a commit (6be) and to erase a row (6bf). Each has a test of its own, with one client and nothing beside it. What this month's
faults had in common is that they were between two things: a sweep and the export tool, a read of the past and the file's size, an erase and the page a
sweep had not reached. So the soak gets the new things as clients of their own, beside the transfers, the readers, the export tool and the kills it had.

**Design.** `tests/engine_soak.py ... SECONDS SEED mixed` (and `archive,mixed`). Nothing in the engine changes for it: it is a test. Three clients more:

- *A definer.* Over and over: a table made, 40 rows, a column added, an index made, 8 rows updated by the indexed column, read back by it (count and sum),
  the table dropped. Every statement's answer is what it must be, or the connection was lost to a kill. Seven commits a round, six of them definitions, so
  the transfers' transactions begin under a schema hash that keeps moving.
- *People.* A person inserted with a secret (their number and 80 random bits), the secret changed, and one person in three erased. The client keeps what
  was acknowledged. At the end, with the server stopped: **the file has no byte of either secret of any person whose erase was answered** (whole, or the
  first 14 bytes, which hold the person's number and so are no one else's), and every person not erased is there with the secret last acknowledged. A
  person under a statement when the server was killed is set aside: nothing is claimed of them. After every fifth erase the file is searched at once, the
  server running: 6bf says gone when the answer comes, and the end of the run cannot tell (see below).
- *The past.* A mark only this client writes is set to the next number and the head of the log taken (`cancho_last_commit()`): as of that head the mark is
  that number, whatever was committed between, and as of a head taken earlier (one of the last 40, at random) it is still the number written then. Then
  `sum(cents), count(*)` of the accounts as of the head: **the first sum, at every commit**, since no commit makes or loses money. The journal as of it read twice, 0.3 s apart: the same both times, and no more rows than the journal has now. Without
  `archive` no reading may be refused. With it a reading may be refused `history-trimmed` or `asof-unknown-commit`, and for no other reason.

What stays held from 6az: the sum at every reading of the present, the journal against the acknowledgements, the copy kept up by the export tool and
verified, and at the end the replay of the whole log ending at the rows the file holds, now through definitions, deletes and erases.

**The checks were made to fail, and two of the first could not.** Each was run against an engine built with one of the mutants of `tests/mutants.py`
(40 s, `mixed`):

- *An erase that does not sweep the file* (`erasing: the file is not swept when a row is erased`) **passed the soak as first written.** The file was
  searched only at the end, after the server had been started once more, and a server sweeps when it starts. The search after an answer is what was added;
  with it this engine and the one that commits an erase once fail on the first erase looked at. An erase that keeps the row's past fails by its answer.
- *A past that is the present* (`history: a known old value is recorded as nothing`) **passed too**: every commit has the same sum, and the journal read
  twice as of a commit is the same wrong thing twice. The mark is what was added; with it this engine fails. Two engines whose past is damaged were refused
  by the first checks already (`engine-damaged` is not an answer the soak allows).
- *A past one commit too early* (`history: AS OF t undoes t as well`) **still passes, and that is a limit of this test**: it shows only as of the mark's
  own commit, and under this load the head a client takes is never its own commit (0 of 135 tries with the statements sent together: the server takes its
  clients in turn). One client alone sees it at the first read, and `tests/engine_wire.py` fails on that engine.

*What it does not hold.* That an erased person is out of the *copy*: the copy is the export tool's, outside the file, and has the facts of the insert (6bf's
limit, unchanged). That two definers at once agree: there is one. How long a client waits while an erase sweeps: not measured here.

**Measured** (by hand; the gate runs `60 1 archive,mixed`).

| run | commits | kills | people erased (searched at once) | tables made and dropped | the past read (mark) | page file at the end | commits a second, first and last minute |
|---|---|---|---|---|---|---|---|
| 30 min, `mixed`, the first checks | 53,647 | 54 | 803 (none) | 1,273 | 985 (none) | 193.0 MiB | 110, 20 |
| 60 min, `archive,mixed`, the checks as they are | 291,097 | 81 | 4,364 (873) | 6,918 | 2,161 (3,577) | 71.5 MiB | 100, 55 |

In both every check passed: the sum at every reading (20,071 and 108,781), the journal against the acknowledgements (40,032 and 214,527 transfers), the
copy verifying beside the load, and at the end the whole log replayed to the rows the file holds, through the definitions, the deletes and the erases (7 s
and 28 s). In the hour 1,965 readings of the past were refused, all as trimmed or archived; 1,590,919 history entries were trimmed and 288,152 commits
archived as the load went. No fault of the engine was found by either run.

*What the runs did show.*

- **An erase costs the whole file, and under load that is the server's throughput.** Without the archive the file grew to 193 MiB and commits fell from
  110 a second to 20: an erase about every second, each sweeping every page while every client waits (6bf's limit, with its number under load). With the
  archive the file stayed under 72 MiB and the fall was to 55. *(Corrected by 6bh: the sweep was a third of it. An erase also reads every history entry
  the file has to find the row's own, and in this run, with nothing trimmed, that was the larger part Corrected again by 6bj: commits a second in the soak measure the soak's load, whose own questions grow with what it has written; they are not the engine's throughput.)*
- **The test's own search was slower than its load.** One search of the file for each secret took 12 minutes after the hour, with 4,364 people erased. It is
  one pass now: every secret begins with its person's number, so whatever in the file begins as a secret does is looked up once.
- The 30 minutes were run before the search at once and the mark were added; the hour has both.


## 6bh. An erase that costs what was written since the last one, not the file

6bf's limit, with 6bg's number: an erase sweeps the whole file while every client waits, and under load that was the server's throughput (110 commits a
second to 20 at 193 MiB). The sweep is the engine's only way to find the pages nothing names: it walks every tree from its root and zeroes the rest.

**What does not work** (and was first proposed): to zero only the pages the erase itself replaced. A page is copied when it is changed, and the copy before
stays in the file until a sweep. A row erased today is in the copies that last week's commits left behind, and nothing says where those are.

**Design.** The pager remembers which pages it has handed out since a point where the file was known clean (the *base*: a tree, and nothing else in the file
but zeroed pages). At an erase the garbage is then worked out from two trees and that list, with no walk of what did not change:

- *Born.* Every page handed out since the base, a mark for each and a list of them (`pager.alloc`). A page that was not born since the base and is in the
  tree now was in the tree at the base: pages are never changed in place once a root names them, so the whole of what is under such a page is as it was.
- *Live and new.* From the root as it is now, down through born pages only. A page reached that was not born is *kept*: it and all under it are the base's
  and still in use, and it is not read.
- *Dead and old.* From the base's root down, stopping at kept pages. Whatever else is reached was in the base's tree and is in no kept part of it: no
  root names it now. A tree has one way to each page, so a page under a kept page is never reached another way.
- *Garbage* is the dead and old, and the born that are not live and new: pages of statements that failed or were rolled back, pages one statement of a
  transaction wrote and the next replaced, the catalog pages of commits since. Except the two catalog pages the two superblocks name now.
- The garbage is zeroed and made free, the file synced, and the tree as it is now is the new base. A crash in the middle leaves pages zeroed that nothing
  names, as for a sweep.

*Why not a list of pages as they are replaced* (the second proposal): what a statement replaced is still in use if the statement fails, if the transaction
is rolled back, or if the tree was built only to be read (6be). Each such path would have to take its entries back, and one path missed zeroes a page in
use. This design asks nothing of those paths: it reads what the trees are, not how they came to be.

*When it may be used* (otherwise the erase sweeps as it does today, and that sweep makes a base):

- There is a base. A sweep makes one if, when it ran, both superblocks named the tree it was given: otherwise the state before the last commit is in the
  file and in neither tree. An erase's own sweep qualifies (the commit is made twice, 6bf); the sweep at start and the sweeps for size usually do not, so
  the first erase after one of those sweeps the file.
- Both superblocks name the tree as it is now, and it is the only tree (the test program's branches share pages between trees; the server has one).
- The list of born pages did not overflow (262,144 pages, 1 GiB written since the base).

*Pages given back by a read of the past* (`pager.recycle`, 6be) were free and not zeroed: nothing needed them zeroed before the next sweep. Now an erase
may come before it. They are marked, stay free, and are zeroed by the next erase. A page of them that was handed out again in between is an ordinary
born page.

*The test program checks every use.* `!purge` in the test program runs the same code and then the old one beside it: every tree walked from its root as
the sweep does, and (a) **no page the erase would zero is one the walk reaches** (else `purge-unsafe`: it would have destroyed a page in use), (b) **every
page the walk does not reach, and the erase would not zero, is zeros already** (else `purge-incomplete`: something erased could be left). Both are refusals
before a byte is written. The server does not run the walk: that is the cost this section removes.

**Test** (written first; `tests/engine_erase.py`, a second part). A workload of the seed: rows inserted, updated and deleted in two tables, alone and in
transactions, some rolled back, some statements that fail half-way (a duplicate key in the last row of an insert of many), reads as of an earlier
transaction, erases; and after every few statements two commits and `!purge`. Every `!purge` after the first sweep must use the list (not fall back),
and pass both checks; at the end no erased key or value is in the file and every other row is read whole. Then the cases that must fall back, each
shown to: no sweep yet, one commit only, a second branch, a sweep that did not leave a base. Through the server: `tests/engine_wire.py` (`erasing`) and
the soak (6bg) as they are, which hold an erase to "gone when answered" and the file to "every row readable", whichever way the garbage was found.

**Built.** `pager.alloc` marks and lists what it hands out; `pager.rebase` starts a base; `pager.recycle` marks what it gives back. `pstore.purge` is the
design above; `pstore.sweep` leaves a base when both superblocks named the one tree it was given (the walk it shares with the check is `mark_all`). The
server (`serve.answer`) tries `purge` after an erase's two commits and sweeps if it answers `no_base()` or a sweep for size is due anyway. The test program
has `!purge`, always checked; the server checks when its command line ends with `check-purge`, which every test's server does.

**Measured.**

- *The check* (`tests/engine_erase.py`, three seeds): 126 purges each, after 92 to 109 erases, 34 to 36 transactions, 29 to 51 rollbacks, 53 to 62 statements
  that failed half-way and 40 to 52 reads of the past; about 6,200 pages zeroed a run; never unsafe, never incomplete, never a fall back after the first
  sweep. No erased key or value in the file, every other row read whole. The five cases that must fall back do.
- *Through the server*: `tests/engine_wire.py` passes with every erase checked. A part of it is new (`erasing_after_the_past`): 1,500 rows; three times 150 of
  them are updated, the table is read as it was before (most of its leaves are written again into pages that are then given back) and 5 of the rows are
  erased, the file searched after each; then 1,200 updates and every row read back. The first form of it, with 60 rows, **could not fail**: the erase took
  the few pages the read had given back off the free list and wrote over them. With 1,500 an engine that does not zero those pages leaves the secret in
  the file, and one that makes them free twice hands a page out twice and the log's replay no longer ends at the rows.
- *Mutants*: 10 of the purge (`scrub: purge:`, judged by `tests/engine_erase.py`), 2 of the pages a read of the past gives back (`erasing:`, by
  `tests/engine_wire.py`), all killed; the 6 older mutants of the sweep's walk moved with the code and are killed as before (the page store's 40 of 40).
- *The time of an erase* (one client, a file of 110 MiB, 40 erases, each after an update; the server without the check):

  | | before | after |
  |---|---|---|
  | the first erase after a start | 368 ms | 424 ms (it sweeps: the base) |
  | the next 39, median | 323 ms | **15 ms** |
  | the next 39, the slowest | 400 ms | 17 ms |

**Found by measuring, and not what this section set out to fix.** Those numbers are with the history trimmed (6bb). With the history of the 400,000
rows that filled the file still in it, an erase took 1,373 ms before and 1,104 ms after: **an erase reads every history entry in the file.** The history
is kept by transaction and then by key, so the entries of one row are found by reading all of them (`execw.erase`, since 6n). In the test program, on
that file: the erase itself 1.05 s, a sweep 0.43 s. 6bg put the whole fall in throughput down to the sweep; it was a third of it (corrected there and in
C200, C201). What this section built removes the sweep's part. The scan's part is as it was, and is the next thing: it needs the history findable by key.

*What it will not do.* A sweep for size still walks the file and holds the server (6aw): this is for erases. The first erase after a start or after a
sweep for size still sweeps. Nothing a client sees says which way an erase went; the measure is the time.

## 6bi. The history of one row, found without reading everyone's

6bh's finding: an erase reads every history entry in the file to find one row's (1.05 s for 400,000). The history is kept under the transaction's number
and then the key, newest first, because that is the order a read of the past undoes it in (6n). Nothing finds an entry by its key.

**Design.**

- *A second entry, by key.* Wherever a history entry is written (`exec.remember`, `exec.remember_known`) one more key is: the log space, kind 13, the tree
  key, and the transaction's number as the history has it (so newest first). One byte for a value. The entries of one key are next to each other.
- *An erase* reads the entries that begin as the row's key does and are exactly that much longer, and for each removes the history entry of that transaction and key, and the entry itself; the keys are scrubbed from the internal pages as before (6bc), the
  new entries' too, since they hold the row's key.
- *A trim* (6bb) removes the by-key entry with each history entry it removes.
- *A read of the past* does not use them and does not see them: it undoes the history, which is where it was.

*Files written before this.* Their history has no such entries, and an erase that trusted the new ones would leave a row's past in the file. So the
tree says whether its history is all findable by key: a mark (kind 14) written with the first transaction of a new tree, or by a trim that finds no
history left to take (from then every entry is one written since). **Without the mark an erase reads all of the history, as it did.** An old file is
brought over by trimming its history.

*The cost*, measured on a prototype before this was designed (the soak of 6az, 60 s, twice each): 4,920 and 4,716 commits without, 4,860 and 4,535
with; 7.1 and 7.2 KiB a commit without, 7.3 and 7.5 with. A few percent at most of either, inside what two runs of the same binary differ by.

**Test** (first). `tests/engine_erase.py`: the search of the whole file after the erases already holds an erase to every value a row ever had, so an
entry the new way misses is found there; it gains (a) the count each erase answers, held to the number of times the row was written, (b) a file with no
mark (the test program removes the mark and the by-key entries: `!unindex`), where erases must do as much, and after a trim to the end must have the mark
again (`!indexed`), (c) a row whose key begins another's. `tests/engine_log.py` (`trimming`): after a trim to the end no by-key entry is left (the tool's
`usage` counts them). The time: the 110 MiB file of 6bh with its history not trimmed.

**Built.** `tables.past_key`, `past_prefix`, `indexed_key`; `exec.by_key` (called where `remember` and `remember_known` write an entry) and the mark in
`exec.mark_txn` at a tree's first transaction; `execw.erase` goes by the entries when the tree has its mark and reads all of the history when it has
not (and there removes an entry by key that it meets, since a file being brought over has some); `facts.trim` removes each with the entry it found, and
gives the mark when it finds no history left. The test program: `!indexed`, `!unindex`. The export tool's `usage` counts them (`by-key`).

**Measured.**

- *The time of an erase*, the 104 MiB file of 6bh with the history of its 400,000 rows not trimmed, 40 erases, one client, the server without the check:

  | | before 6bh | with 6bh | with this |
  |---|---|---|---|
  | the first erase after a start (it sweeps) | 1.3 s | 1.3 s | 343 ms |
  | the next 39, median | 1,373 ms | 1,104 ms | **9.5 ms** |
  | the next 39, the slowest | 1,838 ms | 1,526 ms | 15 ms |

- *Under load* (the soak of 6bg, `1800 3 mixed`, the same seed and length as its first run; the server without the check): 86,571 commits through 51
  kills where there were 53,647, 1,527 people erased where there were 803, every check passing. The file ended at 332 MiB (193 then: more was
  written). Commits a second in the last minute: 35, at 332 MiB, where there were 20 at 193. *It still falls as the file grows*, and an erase is no
  longer why: what is left that costs the whole file is the sweep when the server starts (51 kills in this run), the sweeps for size, and a read of the
  past that undoes more the more there is. Not taken apart here. *(Taken apart in 6bj: most of the fall is the soak's own questions, which grow with what
  it has written.)*
- *What an erase answers* (`tests/engine_erase.py`, three seeds): each of about 100 erases among transactions, rollbacks and statements that fail answers
  the row and one entry for every transaction that wrote it, no more and no fewer; and the search of the file finds nothing of them.
- *A file from before* (the same test, `by_key`): with the mark and the entries taken out, 30 rows written by 4 transactions each answer 5, all of their
  history; `!indexed` says no; one trim that takes 256 entries and leaves others does not give the mark; a trim to the end does, and 30 rows updated and
  erased after it answer 2.
- *A trim* (`tests/engine_log.py`): before and after it there is one entry by key for each history entry.
- *Mutants*: 9 (`scrub: by key:`, and one of the trim under `log:`), all killed. Two were wrong first and are worth the note. One was a mutant of
  nothing: "an erase takes the entries of a key that only begins as the row's" cannot be killed because no key begins another (a text ends with a
  terminator, a number is 8 bytes, `row.cho`); the check of the length stays, and the test's rows with a key one letter longer are there for a
  format that might change. The other, "a trim leaves the entries", survived by ignoring what `btree.del` answered: a page the statement itself wrote is
  changed in place, so the entry went anyway. The mutant now does not call it.

**Found by CI, and then by the test it asked for.** Three older mutants survived the first push: they change the reading of all the history, which
the tests now reached only for a file from before. So the erase test of 6bc runs that way on its even seeds (`!unindex` first), and the mutants of that
way are judged by it. Making `!unindex` right (it left the keys it removed as bounds in internal pages, which a file from before never had) raised the
question of what else removes such keys without looking there. **A trim does** (6bb, since it was built): it removes history entries, whose keys hold
rows' keys, and an internal page may keep one as the bound of a child. A row erased afterwards has no entry left for the erase to know that key by.
Measured before the fix (600 rows with text keys, a trim of 256 or 768 entries that leaves the rest, 300 rows erased, three seeds): **1 to 9 of the 300
erased keys still in the file** with this section's entries, and 1 of 300 on one seed of three with the engine as it was before them. A trim to the
end left none, which is why the soak and 6bb's test did not see it: with no history left there are no internal pages of it. `facts.trim` now takes
each key it removes out of the internal pages (`btree.scrub`), the history's and the by-key entry's. `tests/engine_erase.py` (`after_a_trim`) is that
measurement, held to none; two mutants, one for each scrub. C195 and C197 said more than was so and are corrected.

**And a second one, which is 6bc's own.** The second push failed in CI on a check that passed here: a key one letter longer than an erased one, erased
after it, was in the file. It failed here too once in nine runs of the same seed. *(What differed between the runs, found since: the salts of the facts are the
system's unless a test seeds them; a commit's id is made of them; and since 6be the tree keeps a key under each commit's id. So two runs of one input
wrote different trees, 25.3 and 25.1 MiB for the same 600 statements. With `!seed` three runs are the same file byte for byte, and
`tests/engine_erase.py` now seeds every run it makes: a failure of it comes again.)* The bytes were in an internal page, and were **the beginning of the key and not all of it**. When `btree.scrub` takes a key out of an internal
page it puts in its place the beginning of the least key the child now holds, cut to the length of the key that went. That is a piece of a
*neighbour's* key, and shorter than it when the neighbour's key is longer. The erase of the neighbour looked for a bound that was all of its key, and
left the piece. The test of 6bc could not see it: every key in it is of one length, so a piece was never shorter than its key.

- *Measured, with the engine as it was before this section* (`tests/engine_erase.py`, `lengths`: 500 rows with keys of 14 to 65 bytes, 450 erased in an
  order of the seed, the file searched for the first 14 bytes of each): **12, 14 and 15 of the 450 erased keys in the file**, on each of three seeds.
- *The fix*: `btree.scrub` takes out every bound on the path that the key *begins with*, not only one that is all of it (it stays if the child's least
  key begins with it too: those bytes are in a row that is there). The page that holds such a piece is on the path of the key it was cut from, because
  a bound and the child it bounds stay side by side whatever is split above them. With it: none, on the three seeds.
- Two mutants of it (a bound that is all of the key only; after the first bound of a page the others not looked at). C197 is corrected a second time.

**What else removes keys, looked at after the two.** `tests/engine_erase.py` (`beside_an_index`): 500 rows with an index on a column, names and
values of 14 to 65 bytes, half updated in the indexed column, a third deleted by an ordinary statement before the erase, 450 erased; the file searched
for the first 14 bytes of every name, value and earlier value. None, on three seeds (the engine as it was before this section leaves 14 names in the
same test: it can see what it looks for). What the look found about each way:

- *An index* holds nothing: `CREATE INDEX` records a name and builds no entries (6q), so there is no indexed value in the tree to be left. That is also
  why the indexed values of 6bc's test were never found, by an engine with the fault or without.
- *An ordinary DELETE, and an UPDATE*, leave the key as a bound; the erase that follows takes it out, as 6bc says, and now the pieces of it too.
- *The archive of the log* (6ba) removes records, facts and statements: their keys are numbers and commit ids, and hold nothing of a row.
- *DROP TABLE and TRUNCATE* remove a table's rows and take nothing out of the internal pages, and no erase can follow: the rows are not there to name.
  **A dropped table's keys may be in the file until those pages are written again.** Nothing has claimed otherwise; it is said here so that it is.

*What it will not do.* A file written by this engine and then by an older one has history the mark does not know of: an older engine is not to be run on
it (nothing in the file stops it). An erase is still by one key column (6bf).

## 6bj. Why the soak slows as it runs, each thing measured by itself

6bi left the soak at 35 commits a second after 30 minutes where it began near 100, and said what might be left without measuring it. This is the
measurement: one client, nothing beside it (`tests/engine_grow.py`, run by hand; nothing in the engine changes).

| the file | transfers a second | 200 rows as of about 250 commits back | the start after a kill |
|---|---|---|---|
| 48 MiB | 87 | 12.5 ms | 142 ms |
| 137 MiB | 77 | 8.0 ms | 416 ms |
| 286 MiB | 80 | 8.7 ms | 927 ms |
| 469 MiB | 68 | 11.8 ms | 1,413 ms |

| one row as of | 0 commits back | 100 | 500 | 2,000 | 7,900 |
|---|---|---|---|---|---|
| | 0.2 ms | 1.7 ms | 6.8 ms | 13.4 ms | 51.6 ms |

| a count and a sum over | 5,000 rows | 20,000 | 60,000 |
|---|---|---|---|
| now | 3.3 ms | 12.6 ms | 45.0 ms |
| as of the head | 3.3 ms | 12.6 ms | 47.2 ms |

**What it says.**

- *Commits by themselves fall little*: 87 to 68 transfers a second over a file ten times the size. The tree is deeper and less of it is in the server's
  memory (32 MiB of pages).
- *A read of the past costs what it undoes*, about 7 microseconds an entry, whatever the size of the file: 52 ms for 7,900 commits back.
- *A scan costs its rows*: 45 ms for 60,000.
- *The start after a kill costs the file*: 3 ms a MiB, the sweep before the server serves (6ay). At 10 GiB that would be about half a minute. This is
  the one cost here that is the engine's and grows with the file whatever the clients ask.

**The soak, then.** Its client of the past (6bg) asks, each round: the journal counted and summed as of the head, twice, and once now; and a mark as of
one of its last 40 heads. After 30 minutes the journal has 60,000 rows and 40 rounds are some thousands of commits: about 130 ms of scans and up to
50 ms of undoing in a round of about a second, on a server that answers one statement at a time. With a second of sweep at each of its kills (one in
30 s) and the fall of the commits themselves, that is the soak's fall. **Most of it is the test's own questions growing with what the test has
written**, not a cost the engine puts on every client. 6bg and 6bi read the soak's commits a second as the engine's throughput; they are a measure of
that load, and are corrected to say so where they said more.

*Not done.* The soak is not changed: its questions are the checks, and a soak that asked less would hold less. A bound on them (the journal of the last
minute, say) would make its numbers comparable from run to run; it is left for when a number of it is next needed. The start after a kill is not
changed either: whether a server may serve before it has swept is a question of what a full disk then does (6ay), and wants its own design.

## 6bk. Who took the log's oldest part out, and who trimmed the history: commits of the log

An erase is a commit of the log: who asked and when (6bf). The two other calls that take something out of the page file are not. `cancho_log_archive(n)`
removes records, facts and statements (6ba) and `cancho_history_trim()` removes what the rows were before (6bb); each changes the tree, the page file's
commit makes that durable, and the log has no record that it was done. A reader of the log sees that it starts at a floor and cannot see who put it
there.

**Design.** A call of either that changed the tree is a commit of the log, as an erase is and by the same rule (`exec.stmts_define`: the statement is one
that makes a commit though it changes no row). Its record has no changes; its one statement is the call, with its constant left out as every statement's
is; its effect is the call's name, which is what a token needs to make it (6at). A call that changed nothing (an archive that is already there, a trim
with nothing to take and the tree's mark already set) is no commit, as a statement that wrote nothing is none.

*What follows from it, and is meant.*

- The log grows by a record for each call that did something: an archive of 128 commits a call adds one record for 128 taken, a trim one for 256 entries.
- An archive's own record is after what it took, so it is not taken by that call; a later archive takes it like any record.
- *How much* a call took is not in its record (the constant is left out, and a trim has none): the floor is in the tree, and a copy of the log that was
  kept up has the records before it. What the record adds is who and when.

**Test** (first). `tests/engine_log.py`: after the archive and after the trim the log has, for each call that removed something, a record whose only
effect is that call, by the token that made it, and the verifiers accept the log with them; the call that found nothing left none. `tests/engine_wire.py`
and the soak count commits around these calls and are brought to the new count where they did.

**Built.** `exec.stmts_define` names the two calls beside the erase. Nothing else: a statement that changed the tree and is one of these was already a
commit by `session.close`, with the effects of its statements.

**Measured.**

- `tests/engine_log.py`: 187 commits archived by two calls that took something: the log's next two records have the call `cancho_log_archive` for
  their only effect, the second call answers one commit more than the first, and a third call with nothing to take adds none. A trim by itself that
  takes something: a record whose only effect is `cancho_history_trim`; the one after it, which finds nothing, none. A trim made in a transaction: the
  call is among that commit's effects. The verifiers accept the log with these records (`level=2+ir`, and the replay ends at the rows).
- `tests/engine_wire.py`: through the server, two archive calls by a token that names the call move the head two commits on.
- The soak (`60 1 archive,mixed`): 5,761 commits, 4,321 of them archived and 27,175 history entries trimmed as the load went, every check passing.
- Two mutants (the archive is no commit; the trim is none), both killed.

*What changed for a reader of the log.* The head is no longer what it was after an archive or a trim: a client that took the head before one and
holds a later log to it still can (the head it took is in that log), but "the head stays" is not so, and one test said it.

## 6bl. The schema a commit began with: the types and the keys too

A commit says the hash of the schema its transaction began with (6bc). The schema hashed was the snapshot the lowering reads: the names of the tables,
of their columns and of the indexes. So a table dropped and made again with the same names and other types, or another key, was the same schema to
the log: two commits that wrote to tables a reader would not call the same said the same `schema`.

**Design.** What is hashed is the snapshot with, after each column's name, its type and its place in the key (`/T/K`: the type's number in the tree's
definition, 0 for a column that is not of the key, else which column of the key it is). `tables.schema_text` writes either form; the lowering still
reads the one of names, which is all it needs and is what the proxy's lowering reads. The specification puts no rule on the field (`docs/spec/commit.md`),
so no verifier changes; the engine's hash and the proxy's for the same tables were not the same bytes before either, and are not meant to be.

*What it still does not say.* ~~Whether a column may be null, and its default: the tree's definition of a table keeps them as the statement that made it,
not as fields.~~ **That was false, and was written without looking**: the table's entry marks each column (it may not be null; it has a default, kept
as a stored value; a range; an identity: `tables.not_null`, `tables.default_at`). Found while reading the catalog for the indexes. The text hashed now
has the marks and the default too, `/T/K/M` and `=` with the default's bytes: `v/3/0/3=03000178` is a text column, not of the key, not null, with the
default `x`. A sequence is in no snapshot (6bc).

**Test** (first). `tests/engine_log.py`: the schema the test program prints before each statement (`!schema`) is the text hashed, and the test of 6bc
holds every commit's field to the hash of it, so the record and the text cannot differ without that test failing. Added (`definitions`): a table dropped
and made again with a column of another type, and again with another key, is a different schema each time, and the names alone are the same.

**Built.** `tables.schema_text` takes `typed`; `session.schema_hash` and the test program's `!schema` ask for it, `exec.schema` (the lowering's) does not.

**Measured.** `tests/engine_log.py`: every commit of the history says the hash of the typed text printed before its statement (the check of 6bc, now of
this text); a table made with `v text`, then `v integer`, then keyed by `v`: three schemas, and the third made again is the third. Three mutants (the
commit hashes the names alone; the type left out; the key left out), all killed. `t: k/5/1 v/3/0` is a line of it.

## 6bm. A sync that fails, provoked

Section 1 says a failed `fsync` is the end of the process and is never tried again: after `EIO` the kernel may have dropped the pages and cleared the
error, and a second `fsync` can say all is well for data that is gone. The test program's crash hook makes the pager stop at a step (6b); nothing made
the kernel's own call fail under the server. This does.

**Design** (a test; nothing in the engine changes unless it finds something). `tests/shim/fsync_fail.c`, loaded into the server with `LD_PRELOAD`:
the n-th `fsync` of the process answers -1 with `EIO`, and **every call after it succeeds**, so a server that tried again would be told all is well. It
writes how many calls were made to a file the test reads. `tests/engine_wire.py` (`sync_failing`) runs a server for each n from 1 until a run is not
reached by the failure, with a client that makes a table, inserts five rows, erases one and inserts another, and holds:

- *No sync after the one that failed*: the count of calls is n, exactly.
- *The statement under which it failed is refused* (`58030`), the connection ended, the server gone with status 7; if it failed before the server
  served, the server did not start (status 5).
- *After a start without the fault*: every row acknowledged is there, and no row but those and the one in flight; the log verifies and its replay ends
  at the rows.

**Measured** (first, by hand, before the test was written; n from 1 to 13):

- The server made no call after the failing one, at every n, and stopped as designed.
- A commit syncs twice (the pages and the catalog, then the superblock). **When the second failed, the client was told the commit failed and the row
  was there after the start**: the superblock was written, and whether it reached the disk is what the failed call did not say. This is the rule of
  a kill (a commit not acknowledged may be there or not), but here the client has an error in hand and not silence: `58030` does not mean "not done".
- **A new file whose first sync failed is not a database afterwards**: the catalog page is in it and no superblock, and the server refuses it at every
  start (status 5) rather than take it for an empty one (the rule of `pstore.load`: a file that is not empty and has no valid superblock is refused). It
  never held a commit; it has to be removed by hand. A failure at the second or third sync of a new file leaves one that starts.

**The test, as it runs in the gate.** 22 places: the syncs of a new file, of the start, of each of the commits, of the erase (its two commits and
what it zeroes) and of the insert after it. At each: no call after the failing one; `58030` and status 7 (or no start, status 5); the rows after a
start are those acknowledged, or those and the one in flight (10 of the 22: the second sync of a commit, which the client was told had failed); the
verifiers accept the log and its replay ends at the rows wherever there are commits enough for them. One mutant (a failed sync is taken for done):
killed, the server going on to sync again.

*Not done.* The shim fails a call; it does not lose the pages, so "the data is gone and a retry would not know" is the kernel's behaviour as documented,
not something this test shows. A failing `pwrite` is 6ay's. A new file left unusable by its first sync is not repaired here.

## 6bn. A copy of the page file that can be started from, taken while the server runs

Nothing so far says how this database is backed up. Two things were assumed and neither holds.

- *The log is not a backup.* What `logexport` writes proves what was committed and by whom; its facts are salted hashes of the rows (6ag), so that what
  was erased cannot be guessed back. Nothing can be rebuilt from it, by design. **A backup is a copy of the page file.**
- *A copy made with `cp` while the server runs is not one either.* Measured first (three writers and an erase every 50 ms, a copy every half second,
  each copy opened and its tables counted): of 116 copies of an 18 MiB file, 115 were whole and **1 was refused as damaged** when opened. A commit writes
  pages and then the superblock that names them; a copy that read the superblock late and the pages early has a superblock naming pages the copy does
  not have, and after a sweep or an erase a page the copy's superblock names may have been zeroed or written again.

**Design.** `logexport PAGEFILE pages` writes the whole page file to its output, in an order that makes the copy one state of the database, and says if
it could not:

- *The two superblocks are read first*, before anything else, and are what the copy has for its pages 1 and 2. Every page a superblock names was
  written and synced before the superblock was (6b), so every page those two name is in the file from that moment on.
- *Then the program loads the database as it does for any export, and reads the two superblocks again.* If they are not byte for byte what it read
  first, a commit came between: it stops, `export-raced`, and the caller runs it again. Otherwise the state it loaded is the state it will write.
- *Then every other page, to the end of the file as it is by then.* Pages the two superblocks do not name may be in it, whole or half written: the
  server that starts on the copy sweeps them before it serves (6ay).
- *At the end, the count of sweeps the tree says were announced* (6az) is read again from the file as it is then, as for every export. If it is not
  what the loaded state said, a page the copy has may have been zeroed or written again since: `export-raced`, and the output is not to be kept.

It writes to its output and nowhere else, and opens the page file to read: its authority is what it was (C189).

*To restore* is to put the copy where a page file is wanted and start the server on it. There is no other step, and so nothing else to get wrong.

**Test** (first). `tests/engine_wire.py` (`copying`): under writers, a client that erases and one that reads the past, the tool is run over and over.
Every copy it says is whole is started as a server of its own: every table is counted and summed against what must hold whatever the moment (the sum of
the accounts; each writer's journal without a gap), every transfer acknowledged before the copy was begun is in it, the log exports and verifies and
its replay ends at the rows. No copy it says is whole may fail any of that. How many it refuses as raced is counted and reported: an erase announces a
sweep, so under erases a copy of a large file may seldom get through, and that is a number this section owes.

**Built.** `pager.raw` (a page as the file has it, unchecked); `pages` in `proxy/logexport.cho`, with the two superblocks read in `main` before the load.

**Measured.**

- *`cp`, to know what is being replaced* (a 202 MiB file, three writers that also rewrite rows all over it, an erase every 50 ms, a copy every half
  second, each opened and counted): **32 of 82 copies were not a database** (39%). The engine refused 28 of them as damaged when it opened or read
  them; the other 4 answered the first question and failed a later one.
- *The tool, the same load*: 55 of 55 runs refused `export-raced`; a run took 1.1 s, and a sweep was announced twenty times a second. **Nothing wrong
  was handed out, and nothing was handed out.**
- *The tool, an erase every 3 s* (274 MiB by the end): 37 of 49 runs gave a copy, 12 were raced; **every one of the 37 was whole** by every count.
- *In the gate* (`copying`, a 24 MiB file): under an erase every 20 ms, 7 of 8 runs raced and the one copy was whole; under an erase a second, 4 of 6
  gave a copy. Each copy was started as a server and had the accounts' sum, the untouched table's rows, each writer's journal without a gap and every
  transfer acknowledged before the copy began; the log of one verified and its replay ended at its rows.
- Three mutants (the superblocks are not those of the moment it began; the copy stops before the end of the file; a copy is given though a sweep was
  announced), all killed.

*What this does not do, and it matters.*

- **Under steady erases no copy gets through.** A copy is refused whenever a sweep was announced while it was read, and every erase announces one. The
  caller runs it again; how long that takes depends on the load, and under an erase every 50 ms it is never. A way for a copy to hold the sweeps off, or
  to survive one, is not designed.
- A copy takes 1.1 s for 200 MiB: the tool writes its output a byte at a time.
- Two refusals are designed and not shown to refuse: a commit landing between the first read of the superblocks and the load (no test makes one land
  there), and a superblock torn while it is read.
- A restore is a start: the copy's server sweeps before it serves (6ay), which costs the file (6bj).
- What the copy is *of* is the commit the superblocks named when the tool began; later commits are not in it, and the tool does not say which commit
  that was (`logexport COPY anchor` does, from the copy).

**Corrected: a copy the tool called whole that no server would start on.** Found by the gate, once, on seed 3 of the server's test, weeks of runs
after this section was written: of 8 copies under an erase every 20 ms, one was said to be whole and the server stopped on it at start (status 5).
Kept from a later run (1 in about 150 attempts) and looked at: its tables read, the sums were right, and the start's sweep failed in it.

- *Why.* The copy had both superblocks as they were when it began: the state it copied and the state before. An erase commits twice, one after
  the other, and then zeroes the pages that only the state before the erase named (6bh). A copy begun *between those two commits* has the erase's
  first commit as its state and, as its older superblock, the state before the erase, whose pages are zeroed and used again while the copy is read.
  The number of sweeps was already raised by the first commit, so the tool saw nothing change. The state copied was whole. The superblock beside it
  named pages that were another state's by then, and a server's start sweeps what *either* superblock names.
- *What this section said that was not so*: "every page the two name was in the file before they were", taken to mean that both states were
  kept. Only the one loaded is.
- *The repair.* A copy has one superblock, the loaded state's, and zeros where the other is: a file as it is after one commit, which a server
  starts on. The tool run on the copy that was kept gives a copy a server starts on. The test now holds every copy to that shape (one superblock, one
  page of zeros), since the moment itself is a few milliseconds wide and is not provoked; a mutant that writes both is killed by it.
- *What it means for a copy taken before this*: it is its state, and a server refuses it at start if it was begun in that moment. Copying it again
  with this tool repairs it.

## 6bo. Indexes that are built: the plan, and its first slice

`create index` records a name and builds nothing (6q): "honest only because the engine claims no speed". Every read that is not by the key reads the
whole table, 45 ms for 60,000 rows (6bj), and a `unique` index is refused because there is nothing to hold it with. This is the plan for building
them, in slices that each leave the gate green, and the design of the first.

**What an index is, in the tree.**

- *Its entry in the catalog* has been the index's name and the table's name. It gains: a number of its own (from the counter tables take theirs
  from, so no table has it), the columns it is on, in order, and the boolean column of its condition if it is a partial one (6x). An entry without
  those is an index from before: a name, as now, and it stays one (it is not built behind anyone's back; it can be dropped and made again).
- *Its entries* are keys under its number: for each of its columns one byte (0: null; 1: a value) and the value as a key stores it (the encoding of
  `row.cho`: it sorts as the values do), then the row's own key. One byte for a value (since slice 2 that byte says where in the entry the row's key begins). An entry leads to its row by the key at its end.
- *They are written with the row*, in the same statement and the same tree: an insert writes them, a delete removes them, an update that changes an
  indexed column or the condition's removes the old and writes the new. `truncate` and `drop table` remove them with the rows, `drop index` removes
  them alone, and `create index` on a table that has rows writes one for each.

**Two decisions, with their reasons.**

- *An index entry has no history.* A row's past is kept so that the table can be read as it was (6n). An index is not read as it was: **a statement
  that reads the past reads no index**, it reads the table, as every statement does today. So the entries are written and removed plainly, a rollback
  drops the tree they were in as it drops the rows, and nothing of them is in the history or its by-key entries. A read of the past builds its tree
  by undoing the rows' history, which leaves the index entries of the present in that tree; nothing reads them there.
- *An erase has to know them.* An entry holds the indexed values of a row. The erase removes the entries the row has now and takes their keys out of
  the internal pages (6bc), and for each earlier form of the row that its history holds, works out the entries that form had and takes those keys out
  too: an update removed those entries plainly, and a key removed plainly may still bound a child. That is the one place the two decisions meet, and
  the test of it is the erase test with an index on a column of many lengths, searched for every value the row ever had (which holds today only because
  an index holds nothing).

**The slices.**

1. *Built and kept, and read by nothing* (this one). Answers cannot change: no statement reads an index. What it has to show is that the entries are
   exactly what the rows say, through every statement, a crash, a rollback and an erase.
2. *A read by an indexed column's value* (`where c = constant`) goes by the index. The differential against PostgreSQL holds the answers; the time is
   the claim.
3. *`unique`*: the constraint held by looking the value up before a row is written.
4. *Ranges and order* (`where c > x`, `order by c`), if the first three say they are worth it.

**Slice 1: the test, written first.** The test program gets `!indexes`: for every built index of the tree, the entries it has and the entries its
table's rows say it should have, and whether they are the same set (`indexes N ok`, or the first difference). It is asked:

- at the end of every seed of the random history against PostgreSQL (`tests/engine_check.py`), whose statements gain `create index` on tables with
  rows, partial ones, and `drop index` (they have them already, building nothing);
- after every crash point of the crash test (6m), on the state the file comes back to;
- after rollbacks and failed statements (the erase test's workload of 6bh, with an index);
- and in the erase test with an indexed column of 14 to 65 bytes: after the erases no value an erased row ever had is in the file.

*What slice 1 will cost* is a number it owes: every write to an indexed table writes more pages. It is measured before slice 2 is begun, with the
soak's transfers on a table with one index and with three. (*What was measured is not that*: single-row statements through the test program, below. The
soak has no table with three indexes and its time is mostly its syncs.)

**Slice 1, built.** `src/index.cho` (what an index is in the catalog, the entry of a row, `apply`, `clear`, `load`); `row.index_part` (a value as an entry has
it). `exec.bind_table` loads the bound table's indexes and `exec.row_put` and `exec.row_del`, the two places a row is written or removed, keep their
entries: that covers insert, update, delete, `truncate`, `drop table` and a table renamed. `execw.create_index` gives the index a number, writes its
catalog entry with its columns and builds an entry for each row; `drop_index` removes them (`index.clear`). `execw.erase` (`unindexed`). To make room,
`as_of` and `mark_txn` moved from `exec.cho` to `facts.cho` unchanged (nothing in `exec.cho` called them and the file was at 1,985 lines).

*Two things about the entries that the plan did not say.*

- *A text is in an entry by its first 24 bytes.* A key of the tree is at most 200 bytes, and an entry ends with the row's own key. So two rows whose
  texts begin the same have entries that differ only in that key, and a reader by value (slice 2) has to look at the row. An entry that would still be
  too long refuses the statement that writes the row.
- *An index from before stays a name.* Its catalog value has no number; nothing is built behind it.

**What the test found, the first time it ran.**

- **An update that changes the key did not keep the indexes.** On two of the first three seeds of the random history an index had the right number of
  entries and some of the wrong ones. `update ta set k = k + 30` moves every row to another key through a path of its own (the rows leave their keys,
  then take the new ones, so that no row meets another's old key), and that path writes with `exec.put_key`, not `row_put`. It keeps the entries now.
  Found by `!indexes` asked after every statement (`INDEX_EVERY=1`), which named the statement.
- **The erase test failed with indexes, as this section said it would**: the indexed values of an erased row were in the file, in the entries the erase
  had not been told of. It passes with `unindexed`.
- **The check itself had a hole.** It held each index the catalog names to its table, and so could not see the entries of an index that had been
  dropped and not cleared: nobody's, and an erase would never find them. `!indexes` now also holds every number that has keys in the tree to the tables
  and indexes there are (`indexes bad nobody N`).

**Measured.** What keeping them costs a write, by hand with the test program (no server, no sync): a table of four columns, 4,000 inserts, 4,000
updates of one indexed column by key, 2,000 deletes by key, each its own commit, twice.

| indexes | ms a statement | page file written |
|---|---|---|
| 0 | 0.22, 0.23 | 257 MiB |
| 1 | 0.30, 0.29 | 312 MiB |
| 3 | 0.40, 0.42 | 396 MiB |

About a third more time for the first index and a quarter of that again for each further one; the pages are those a commit copies and a sweep takes
back (the test program does not sweep). `!indexes` said `ok` after each run.

**Slice 2: a read by an indexed column's value.** A `select` of one table whose `where` has, among its top-level conditions, `column = constant`
with the column the first of a built index, reads that index's entries for the value and each entry's row, not the table (`src/via.cho`: `choose`
before the rows, `start`, `next`).

- *Every row read is still judged by the whole `where`.* So the index may give rows the condition is not true for (a text is in an entry by its first
  24 bytes) and what matters is that it gives every row it is true for. The rows come in the order of their keys, as a read of the table gives them.
- *When it is not done.* When a condition of the `where` can raise an error (the rule of the lookup by key, 6b: a row not read is a row whose error
  is not found); when a condition already bounds the scan by the key; under a join (there the engine does not ask whether the `where` can raise); for a read of the past (**the entries in the tree a past read is
  given are the present's**: an index has no history); for a partial index (it has not every row); when the constant is a null (`= null` is true of
  nothing, and the table says so); when the column is a boolean or a bytea; and when the constant has a minus sign, which is not counted as a
  constant because it can overflow. That last one is a limit worth removing: `where a = -5` reads the table. (*Removed since*, for a minus sign
  over an integer written in the statement: see below.)
- *The constant.* A number for an integer column; a string for a text column; a parameter or a string for an integer column is read as the integer
  the column's type makes of it (one that is no integer was refused before any row).
- *An entry says where its row's key begins* (its one byte of value), so that the reader need not know the columns' lengths. This changed the entries
  slice 1 wrote, before any file but a test's had one.
- *`update` and `delete` do not read an index yet.* They read the table, or the key's bounds.

*The test, written with it.* `tests/engine_check.py` runs 64 selects on a table with five indexes (one partial, one of two columns), a table with a
key of two columns and one with 400 rows of a value, each marked with whether it has to be read by an index, between writes, a rollback, a key moved, an index dropped and made again, a
table renamed and a `truncate`. PostgreSQL holds every answer, and the test program counts the statements it read by an index (`!via`): the count has
to be exactly the 45 marked. So an index read where it may not be fails, and one not read where it is there fails too. A read of the past by value is
held to what the table had then, with a count of 0 (`past_by_value`), and through the server's `as of` in `tests/engine_log.py`.

**Measured** (by hand, the test program, 600 selects by value, half on an integer column with 10 rows a value and half on a text column):

| rows | no index | by the index |
|---|---|---|
| 10,000 | 5.8 ms a select | 0.09 ms |
| 100,000 | 68 ms | 0.16 ms |

The same 3,341 rows answered either way on the larger table. The two indexes made the file 14 % larger (60.0 MiB for 52.4) and the load 40 % longer.

**A number with a minus sign is a constant (after slice 2).** `where a = -5` read the table: a minus is not counted among what cannot raise (it
overflows on the least bigint), and so neither the key's bounds (6b) nor an index was used for the commonest way of writing a negative number. A minus
over an integer written in the statement cannot overflow: the integer is not negative, and its negation is a bigint. So that one form, a minus sign
directly over an integer literal, is now a condition that cannot raise and a constant a key or an indexed column may be compared with. A minus over
anything else (a column, a parameter, a string, another minus) is as before: the table is read.
*Tested* in the list of slice 2, which is now 69 selects of which 49 have to be read by an index: four with a negative number, and three with a minus
over something else that may not be. 3 mutants. That the key's bounds take a negative number too is, like the parameter there, not counted by a test.

**Slice 3: `create unique index`, the design.** A unique index is an index (slices 1 and 2: built, kept, read) whose catalog entry says so, and a
row may not be written while another row has the same values in its columns. As in PostgreSQL a null is equal to nothing, so a row with a null in one
of the columns conflicts with none, and a partial unique index holds only the rows its condition is true for.

- *Looking a value up.* The entries of the value (slice 2's read), and for each the row it leads to, compared with the new row column by column:
  an entry has only the first 24 bytes of a text, so two entries that begin alike are not yet two equal values.
- *`insert`.* Each row, after its own key is found free, is looked up in every unique index against the tree as the statement has made it so far (so
  two rows of one statement conflict as they do in PostgreSQL). A conflict is `23505`, or with `on conflict do nothing` the row is left out.
- *`create unique index` on a table with rows* builds the entries and is `23505` if two rows have the same values; nothing is made then.
- *`update`* is where the order matters. PostgreSQL checks each row as it writes it, in the order it happens to visit them, against rows of which
  some are already changed and some not. The engine does not know that order, so it answers only what does not depend on it:
  - the new value of a row is held by a row the statement does not change, or by one it changes that keeps or takes the same value: `23505`,
    whatever the order;
  - the new value of a row is the *old* value of another row the statement changes to something else (`set u = u + 1`): PostgreSQL fails or not by
    the order it visits them. **Refused, `engine-order-dependent`**, as the same thing is for the key (6g);
  - no row's new value is any other row's old or new value: the update is made.

  How it is decided while reading the table once: a row's new value is looked up in the tree as the statement has made it so far. A row that holds
  it there is remembered. If that row is read later and gives the value up, the statement is order-dependent; if it is still remembered when the
  statement ends, it kept the value or took it in this statement, which is the error. If no row holds it there, it is looked up in the tree as it
  was before the statement: a row that held it then has given it up since, and the statement is order-dependent.
  (*As first written* this told a holder already read from one not yet read, by the order of the keys, and one that had the value before the
  statement from one that took it. Neither changes an answer: a holder that will not be read again stays remembered, and that is the error either
  way. The mutants of those two tests could not be killed, and the tests are gone.)
- *An update that changes the key* of a table with a unique index is refused (`engine-unsupported`) in this slice: it goes by another path (the rows
  leave their keys and then take the new ones) and the reasoning above is not made for it.
  *Since:* **a row that takes another key and keeps its values in every unique index is moved**, and only one whose values there change too is
  refused. A row's values are not another's because its key is, so nothing has to be looked up: PostgreSQL finds, for the new entry, only the row's
  own old version. The entries follow the row to its new key (slice 1). `update t set k = k + 10` on a table with a unique column is answered.
  *Tested*: 8 more statements in the list (120), two among those refused on purpose (the key and the indexed value both changed: one PostgreSQL
  answers, one it fails), 3 mutants.
- *A column or table `unique` constraint* in `create table` stays refused: it needs the index's name to be the constraint's, and `drop index` on it
  to be an error. `create unique index` is the whole of this slice.
- *The schema.* Whether an index is unique is part of what the schema hash is made of (6bl): it is a constraint, not a way of reading.

*The test, first.* A list of statements in `tests/engine_check.py` (72), each held to PostgreSQL's answer and none refused: inserts
that conflict (one row, two rows of one statement, with nulls, on a text longer than an entry keeps, under a partial index, on two columns), `on
conflict do nothing`, `create unique index` over duplicates, updates of the kinds above that have an answer, a delete that frees a value, a rollback,
and `!indexes` at the end. The updates whose outcome depends on the order are in the list of those (`DEP`), each with what PostgreSQL 16 does: one
that fails there, one that succeeds there, and two rows that change places, which fails in either order and is refused all the same. The random
history against PostgreSQL makes a unique index now and then, as it did when they were refused.

**Slice 3, built.** `index.holder` (a row that has a row's values in a unique index: the entries of the value, and each one's row compared),
`src/uniq.cho` (`taken` for an insert, `changed` for an update), `execd.create_index` (the flag, and the check as the entries are made). The schema
text a commit's hash is of says `unique` after such an index.

*What writing the mutants found.* **An update from one long text to another that begins with the same 24 bytes was not checked.** The update asked
whether the row's entry changed, and the two entries are the same bytes. So `update t set s = '<24 bytes>-2' where k = 4` took a value another row
held, with a unique index on `s`, and the list of statements above had not caught it because an earlier statement of the list had changed that other
row. It now asks whether the values changed (`index.stays`), and the list has the case, both ways.

**Slice 4, first part: a read by a range of an indexed column.** `where c > x`, `c >= x`, `c < x`, `c <= x`, alone or two of them (which is
what `between` is), on the first column of a built index, reads the entries from the lower bound to the upper and each one's row. Slice 2's rules
hold: when it is done (no condition that can raise, no bound by the key, one table, not the past, no partial index), what a constant is, and that
every row read is still judged by the whole `where`.

- *The bounds are wide, never narrow.* `>` is read as `>=` and `<` as `<=`, and a text bound is cut to the 24 bytes an entry keeps: an entry's value
  is not after its text's, so cutting a bound can only let more in. The `where` takes out what is over.
- *A null is in no range*: its entries come before every value's, and the read begins after them.
- *An equality is preferred* to a range when the `where` has both for indexed columns.
- *The rows come in the order of the indexed values*, not of their keys as slice 2's do. No answer depends on it: a `select` without `order by`
  has no order to PostgreSQL either, and the test holds such answers as sets.
- *What it costs when the range is most of the table* is the number to measure before this is kept as it is: a read by the index takes a lookup by
  key for every row, which a read of the table does not.

**Measured, and what it changed.** 100,000 rows, an integer column of as many values, `select count(*) ... where a >= x and a < y`, by hand with
the test program:

| the range is | reading the table | every range by the index | as built |
|---|---|---|---|
| 0.1 % of the table | 83 ms | 1.3 ms | 1.5 ms |
| 1 % | 84 ms | 3.9 ms | 5.2 ms |
| 10 % | 88 ms | 32 ms | 35 ms |
| 50 % | 86 ms | 151 ms | 101 ms (the table) |
| all of it (`a >= 0`) | 65 ms | 253 ms | 75 ms (the table) |

Read by the index whatever its size, a range of half the table took nearly twice the table's time and one of all of it four times: the two reads
cost the same at about 28 % of the table. The engine keeps no statistics, so **it counts** (`via.worth`): at the first row, the entries of the range
(an entry is a few bytes of a leaf already in hand, where a row is a lookup), then the index's other entries until there are three times as many.
If there are, the range is a quarter of the index or less and is read by it; if not, the table is read, as before. The count is the third column's
price: up to a third more on a small range that is read by the index all the same, 15 % on a wide one that is not.

- *Which index is asked.* The first, by name, that has a bound on its first column. If its range is too wide the table is read, though another
  index might have had a narrow one: `where b > 'v01' and b < 'v02' and a < 300` reads the table when `a`'s index is met first.
- *An equality is not counted.* A value that half the rows have is read by its index, slower than the table would be. Slice 2's, unchanged.
- *A text bound cut to 24 bytes can make the range all of the index* (every text beginning alike): counted as that, and the table is read.

*Tested.* A table of 410 rows with three indexes in the list of slice 2: 26 ranges that have to be read by an index (each bound, both, `between`,
a parameter, a negative number, the constant first, an empty range, one of exactly a quarter) and 12 that may not be (one row more than a quarter,
one-sided and wide, texts beginning alike, the key bounding the scan, an `or`, what can raise), PostgreSQL holding every answer and the count of
reads by an index exact. 14 mutants.

**Slice 4, second part: `order by` an indexed column with a `limit`, the design.** `select ... from t order by c limit n` reads the whole table and
sorts it to give `n` rows. With an index on `c` the first `n` entries are the answer.

- *The tree is read backwards for `desc`.* `btree.prev_before`: the last entry before a key, as `next_after` is the first after one. It walks from
  the root each time (no leaf is kept): a read of this kind is a few rows. Held, like `next_after`, to a model in `tests/btree_check.py`.
- *When.* A `select` of one table, not grouped, not `distinct`, with no `where`, ordered by one item that is a column, the first of a built index
  that is not partial, of an integer type, `asc` or `desc` with the nulls where PostgreSQL puts them by default (last for `asc`, first for `desc`),
  and a `limit` (an `offset` may come with it). Then the rows are read by the index in that order, and the read ends when `offset + limit` rows are
  had. They are sorted like any answer afterwards, which changes nothing: they come sorted.
- *Not a text column*: an entry has only a text's first 24 bytes, and texts that begin alike are in the order of their keys, not their own.
- *Not when an item of the select list can raise an error.* A row that is not read is a row whose error is not found (6g); PostgreSQL may compute
  the list before it sorts, and the engine already refuses `select 10 / (k - 2) ... order by k limit 1` as depending on that order. So the list has
  to be columns, constants and what cannot raise.
- *Not with a `where`*, in this part: the rows that pass may be few and far along the index, and reading most of a table by an index costs four
  times what reading the table does (the first part's measure). Without a count of what passes there is nothing to decide by.
- *Rows that tie.* Where rows have the same value in `c`, which of them are within the limit is not said by the statement; PostgreSQL gives
  whichever its plan meets. For `asc` the index gives those with the least keys, as the sort of the whole table did. **For `desc` it gives those with
  the greatest keys, where the sort gave the least**: an answer PostgreSQL may give as well, and another than this engine gave before. The test
  holds such answers by their number of rows, as it always has.
- *At most 1,024 rows* (`offset + limit`). A row by the index is a lookup, and a `limit` as large as the table would read all of it that way, at
  four times the table's cost. A thousand lookups are a few milliseconds whatever the table.

**Built.** `btree.prev_before`; in `src/via.cho`, `ordered` (called by the plain `select` once it knows its `limit` and `offset`), and `step`, the
one place the read moves, forwards or backwards. The read has two parts, the values and the nulls, in the order the direction asks.

*What the mutants of `prev_before` showed*: it was written with a second way of walking, "the last leaf under the page to the left", for when a
leaf has nothing before the key. Both mutants of it lived, and rightly: everything under that page is before the key, so the walk as it already was
ends at the last entry there. The second way is gone.

**Measured** (100,000 rows, by hand with the test program, each of 20 runs):

| | sorting the table | by the index |
|---|---|---|
| `order by a limit 10` | 115 ms | 0.06 ms |
| `order by a desc limit 10` | 114 ms | 0.12 ms |
| `order by a desc limit 100 offset 900` | 91 ms | 9.1 ms |
| `order by a limit 1025` (over the bound) | 99 ms | 98 ms (the table, as before) |

Backwards costs about twice forwards a row: each step walks from the root.

*Tested.* In the list of slice 2: 17 ordered reads that have to go by an index (both directions, an offset, past the values into the nulls and
the other way, a limit of 0 and of 1,024, parameters, after writes and inside a transaction that is rolled back) and 11 that may not (1,025 rows, no
limit, a text column, two items, an expression, `distinct`, a `where`, a partial index, an item that can raise). PostgreSQL holds the answers: in
order where the order is total, by their number where rows tie at the edge. `first_rows` holds the number of rows the index gave to the number
asked for, which no answer shows. The past is read without it (`past_by_value`). 19 mutants, and 5 of `prev_before` with the tree's model.

**`update` and `delete` by an index (after slice 4).** They read the table, or the key's bounds, and so `delete from t where a = 5` cost what a
read of every row costs. They now find their rows as a `select` does: `via.choose` after the `where` is read, and the rows by the index's entries
of the value, or of the range if it is a quarter of the index or less (the first part's count). Nothing else about them changes.

- *The rows are read in the tree as it was before the statement*, as they always were, and written into the tree it is making: an `update` that
  changes the indexed column does not meet its own rows again.
- *The order they are read in is the index's*, not the key's. What an `update` decides about a unique index (slice 3) and about keys that move
  does not depend on the order rows are read in: that was why the mutants of the order tests could not be killed.
- *The same rules for when* as a `select`: no condition of the `where` that can raise, no bound by the key, not a partial index.

*Measured* (100,000 rows, 10 rows a value, by hand with the test program, 30 statements each with its commit): `update ... where a = N` 53 ms
with no index and 2.2 ms with one; `delete ... where a = N` 54 ms and 1.7 ms.

*Tested.* In the list of slice 2: 17 updates and deletes that have to be read by an index (a value, a small range, a parameter, a key moved, with
`returning`, inside a transaction rolled back) and 5 that may not be, the tables held to PostgreSQL's after each. `first_rows` holds the rows an
`update` and a `delete` are given by the index to the rows of the value or range. 4 mutants.

**`unique` on a column of `create table` (after slice 3).** PostgreSQL makes of it a constraint named `<table>_<column>_key`, held by a unique index
of that name. Here it is that index and a mark on it:

- `create table t (k integer primary key, u integer unique)` makes the table and, in the same statement, a unique index `t_u_key` on `u`, marked in
  the catalog as a constraint's. Everything slice 3 does for a unique index it does for this one. The name is taken as any index's is.
- *`drop index t_u_key` is refused* (`engine-unsupported`): PostgreSQL's answer is an error of its own (`2BP01`, the constraint needs it), and the
  way to drop it there is `alter table ... drop constraint`, which the engine has not.
- *Refused, and said:* when the name `<table>_<column>_key` is already a table's, an index's or a sequence's (PostgreSQL then tries the name with a
  number after it), or is longer than 63 bytes (PostgreSQL cuts it); `alter table ... add column ... unique`; and a `unique (a, b)` written as a
  constraint of the table, which the parser does not read. More than eight unique columns in one table.

*`unique (a, b)` as a constraint of the table (after that).* Read by the parser as the table's `primary key (...)` is, and made as the column's
is: a unique index on those columns, named `<table>_<a>_<b>_key`, marked as a constraint's. A column of the list that the table has not is
PostgreSQL's error (`42703`). Refused: such a constraint written before a column definition (the engine reads the columns first, and they are then
not where it looks for them), a column named twice in one list, and `constraint <name> unique (...)`, whose name is the user's.
*Tested*: 17 more statements in the list (112) and three more among those refused on purpose; 7 more mutants. *Corrected*: the paragraph above says
a `unique (a, b)` of the table is refused because the parser does not read it. It reads it now.

*Built and tested.* `uniq.constraints`, called by `create table` once the table is made; the mark is a bit of the index's flags, which `drop index`
reads. The list of slice 3 has 23 more statements (95): a table with three unique columns, the conflicts of each, a default that conflicts, the
constraint's name taken by an index, a table and a sequence, the table dropped and made again, and renamed. Five statements are in the list of those
refused on purpose, each beside what PostgreSQL 16 does. 11 mutants.

*A limit of the check, said plainly (slice 1's; slice 2 narrows it).* Since slice 2 a fault in `index.entry` that loses a row from a read is seen by
PostgreSQL's answer. One that only makes entries longer than they need be is still on both sides.

*As it was written with slice 1:* `!indexes` works out what entry a row should have with the function the engine writes it with (`index.entry`). A
fault in that function is on both sides and is not seen. It will be seen in slice 2, where a read by an index is held to PostgreSQL's answer.

*Not in the plan.* An index on an expression; `include`; any index but the tree's own order; a planner that chooses between two indexes by anything
but "the first that fits"; statistics.

## 6bp. Times: `timestamp` and `timestamptz`

The engine has integers, text and booleans. A table of anything that happens has a time in it, and today that column has to be a number or a text,
which sorts and compares as the application means only if the application is careful. This is the plan for the two types, in slices as 6bo was.

**What a time is here.**

- *Two types*, as in PostgreSQL: `timestamp` (a date and a time of day, of no zone) and `timestamptz` (a moment). Both are the number of
  microseconds since 2000-01-01 00:00:00, PostgreSQL's own measure, stored as an integer is stored. So a time is a key, an indexed value and an
  ordered value with nothing new: it sorts as its number does.
- *The zone of the session is UTC, and cannot be set.* PostgreSQL writes a `timestamptz` in the session's zone and reads one without an offset
  in it; a client that sets the zone gets other text for the same moment. Here `set time zone` stays refused, a `timestamptz` is written with
  `+00`, and one read without an offset is UTC. The differential runs PostgreSQL with `TimeZone = UTC` and `DateStyle = ISO`.
- *What is read.* ISO 8601 as PostgreSQL writes it and as drivers send it: `YYYY-MM-DD`, then optionally a space or `T` and `HH:MM`, `:SS`, a
  fraction of up to six digits, and an offset (`Z`, `+HH`, `+HH:MM`, `+HHMM`). For a `timestamp` an offset is read and dropped, as PostgreSQL
  does. A year from 0001 to 9999. **Anything else PostgreSQL would read (`Nov 27 2026`, `infinity`, `now`, a time of `24:00`, a second of `60`,
  `BC`, a named zone) is refused, `engine-unsupported`: not an error, because PostgreSQL has an answer.** A text of the form with a field out of
  range (month 13, 30 February, hour 25) is PostgreSQL's error, `22008`; a text that is no date at all is `22007`.
- *What is written.* `2026-11-27 10:00:00`, a fraction if there is one with its trailing zeros dropped, and `+00` for a `timestamptz`. In the row
  image the log's facts are made of (`to_jsonb`): `"2026-11-27T10:00:00"` and `"2026-11-27T10:00:00+00:00"`. To a client the types are
  PostgreSQL's (1114 and 1184), in text.

**What can be done with one, in the first slice.** A column of either type, also in the key and in an index; a literal or a parameter where a
time is expected; `=`, `<>`, `<`, `<=`, `>`, `>=`, `between`, `in`, `is null`, between two times or a time and such a text; `order by`,
`distinct`, `group by`, `min`, `max`, `count`; `cast` between the two types, from text and to text. A `timestamp` beside a `timestamptz` is read
as that moment in UTC, which is what PostgreSQL does in a session whose zone is UTC.

**Refused in the first slice, and said:** `now()` and `current_timestamp` (the second slice: the time is the transaction's, which the log
already records, so a statement that asks for it is still one the log can hold); arithmetic (`+ interval`, a difference); `extract`,
`date_trunc`, `to_char`; `date`, `time` and `interval` as types; a precision (`timestamp(3)`); `at time zone`. *(Corrected by 6di: a time plus or minus an interval, a
difference of times, `to_char` with a format and `at time zone` naming UTC are answered now; `interval` is a value of the evaluator, not yet a column type.)*

**Slice 2: `now()`, the design.**

- *What it is.* The time the transaction began, a `timestamptz`, as in PostgreSQL: the same for every statement of a transaction, and for a
  statement outside one the time it began. From the server's clock, which counts milliseconds: a `now()` has no finer part.
- *Where the clock is.* The server sets it before a statement when no transaction is open (`exec.clock`), so `begin` takes it and the statements
  after it keep it. The test program has no clock of its own: `!clock MICROSECONDS` sets one, and without it `now()` is refused as before.
- *`default now()`* on a column of either type of time: a mark of the column, and the time is taken when a row is inserted that gives the column
  no value. Not a value kept in the entry: that would be the time the table was made.
- *What it is not.* A constant for a key's bounds or an index (a `where` with `now()` reads the table); `current_timestamp`, which the parser
  does not read as an expression; `clock_timestamp()` and `statement_timestamp()`, which differ within a transaction; a default of a column added
  to a table that has rows.
- *The log.* The statement's IR already says `nondet now` (docs/spec/ir.md): the log holds the statement, and the rows it wrote hold the time.
  Nothing replays a statement to find its values.
- *The test cannot be the differential alone*: PostgreSQL's clock is not the engine's. With the test program's clock set, the answers are held
  to what that clock says; the statements whose answers no clock changes (`now() = now()`, a row inserted by default equal to `now()` within one
  transaction, the type a client is told) are held to PostgreSQL's too; and through the server, to the test's own clock within a few seconds.

**Slice 2, built.** `exec.clock` and a place for it beside the evaluator's parameters; `eval`'s answer to the IR's `nondet now`; a mark of the
column (16) in the table's entry for `default now()`, read by the insert; the server reads its clock before a statement when no transaction is
open; `!clock` in the test program.

*Tested.* `clocked` in `tests/engine_check.py`: with the clock set, 22 answers held to what the clock says (no clock: refused; the same time
through a transaction; another after the clock moves; `update` and `delete` by it; a default on a column that is no time, on a column added
later, and a call that is not `now()`, each refused), and 13 statements whose answers no clock changes held to PostgreSQL's. `clock` in
`tests/engine_wire.py`: through the server, the test's own time within 5 s, one time for statements of a transaction 1.1 s apart and for the rows
they insert, a later one after it. `clocked` in `tests/engine_log.py`: the log of such commits verifies with each verifier. 8 mutants and 3 of
the server.

*Found on the way*: `select now()` with no table is refused, as every `select` without a `from` is. A client that asks the time that way gets
no answer; `select now() from <a table of one row>` does.

**The slices.**

1. *The types, stored and compared* (this one), with the test first: a list of statements over a table of both types, each held to PostgreSQL's
   answer, the texts read and refused among them; the random history's tables get columns of the two types.
2. *`now()`*, as the transaction's time.
3. *Arithmetic with intervals*, if the first two say an application needs it here rather than in its own code. *(Built: 6di.)*

**Slice 1, built.** `src/time.cho` (a text read as a time, a time written: held to Python's `datetime` by `tests/time_check.py`, on their own);
types 7 and 8 in `src/row.cho`, stored with the integers' tag, and the row image writing them as `to_jsonb` does; `src/eval.cho`: a text or a
parameter beside a time is read as one, the two types compare as one number, the casts, and a refusal wherever a time meets arithmetic or a
choice between the two types; `execw.column_defs`; `src/answer.cho` (what a client is told and sent, which now takes the column's type: a stored
time does not say it is one); the constant of a key's bounds and of an index. `exec.bounds` moved to `via.cho` unchanged to make room.

*Nothing else had to learn the types.* The three verifiers of the log read a row's image as bytes; the log of a run with times in it verifies
with all three (`tests/engine_log.py`), and the server's test passes with them (`tests/engine_wire.py`).

*What the first run by hand showed*: a time was stored as an empty text. The one place a value is written into a row (`exec.enc`) knew the
integers by their three types and took everything else but a boolean for text. The row then failed its own check, and every read of the table was
refused `engine-damaged`: nothing wrong was answered, and nothing was readable.

*Tested.* 78 statements on three tables (`TIMEFIXED`), none refused, each answer PostgreSQL's in UTC: every way a time is written, the fields no
date has (`22008`), a time where another type is wanted and the other way (`42804`, `42883`), each comparison, a parameter, `order by`, `group
by`, `distinct`, `min` and `max`, the casts, `coalesce`, `case`, `greatest`, a time as a key and as half of one, an index and a unique index on
one. 18 statements PostgreSQL answers and the engine refuses on purpose, each beside what PostgreSQL 16 does. 10 more in the list of reads by an
index. **The random history's tables have columns of both types** (2 in 9), in keys too, with texts of times among their values and conditions:
3 seeds of 3,000 statements agree. 21 mutants of `time.cho` judged by `time_check.py`, 17 of the rest judged by the differential.

**What the first slice had to change**, as it was read from the code before (kept: it was right but for `exec.enc`): the closed list of types in `src/row.cho` and what
a stored value of each is; `src/eval.cho` (a text read as a time, a time written, the comparison, the casts, what unifies with what);
`execw.column_defs` (the parser already knows the two names: the proxy passes them to PostgreSQL); `src/answer.cho` (the type a client is told and
the text it is sent); the row image in `src/row.cho`; the key's bounds and the index's constant (`exec.bounds`, `via.part`), which take an
integer constant and now have to take a time's; the schema text a commit's hash is of. The IR does not change: a `cast` carries its type's name
already, and a column's type is not in it.

## 6bq. TLS: the server ends it itself

*Design, written before the code, then corrected by building it (the corrections are marked). Each statement here is a choice, a read (with
the file), or measured with its command.*

**What is missing.** The server answers `SSLRequest` with `N` (6al), so a password, a token and every row travel in clear, and the server
serves this machine only for that reason (`from_here`). 6bd said TLS "is to be ended in front of the server". *Choice, overturning that:* the
server ends TLS itself. A proxy in front would see the token and every row in clear, and it would be a second program to run and to trust.

**What there is to build on (read: `packages/tls` of the compiler's repository, at the revision `cancho.toml` names).** A TLS 1.3 server
written in cancho: `tls.open_server`, `tls.add_identity(chain_pem, key_pem, names, now)`, `tls.serve(slot, now)`, and then bytes in and out
(`feed`, `take`, `send`, `recv`, `finish`, `drop`). It holds no socket and no capability: the program moves the bytes. Its own documents
(`docs/tls-server.md` there) say what it is checked against (OpenSSL, Go, wolfSSL, browsers; a lying client; a fuzzer; its mutants), and say
**it has not been reviewed by anyone outside** (its issue 209). This server inherits that: TLS here is not a claim that the cryptography was
reviewed. TLS 1.3 only; the key is ECDSA P-256 only (`tls-server-key-type` for any other).

**The command line (choice).** One more word, `tls=<directory>`, last or before `check-purge`: the directory holds `chain.pem` (the
certificates, the server's first) and `key.pem` (PKCS#8 or SEC 1, not encrypted). A directory named whose files cannot be read, or that the
package refuses (a key that is not the certificate's, an expired certificate, an RSA key), is a refusal to start (status 2, and the package's
tag on the error stream), not a server without TLS. The files are read once, at start: a renewed certificate needs a restart (*not in this
part:* a reload; *built since, 6bu*).

**The protocol (read: PostgreSQL's `protocol-flow`, "SSL Session Encryption").** A client sends `SSLRequest` in clear; the server answers one
byte, `S` or `N`; after `S` the client begins the TLS handshake, and the startup message comes inside.

- With no `tls=`, `N`, as before. With it, `S`, and the connection is TLS from the next byte.
- **Bytes that came with the `SSLRequest` are a refusal** (the connection is ended): what a client sent before the handshake is not to be
  read as if it had come inside it (PostgreSQL's CVE-2021-23214 is this).
- An `SSLRequest` inside TLS ends the connection. `GSSENCRequest` is answered `N` as before.
- A handshake that fails ends the connection; the package's alert is sent first when it has one.
- *Choice:* a connection may still begin in clear when `tls=` is given. The server serves this machine only, as before, and a client on it
  chooses (`sslmode`). **Clients from other machines are the next part**, and there a startup in clear will be ended.
- *Not in this part:* client certificates; ALPN (`postgresql`, which PostgreSQL 17's direct TLS needs); direct TLS without `SSLRequest`;
  channel binding (there is no SCRAM here: the login is a token, 6at).

**How the bytes move.** The server reads a connection in one place (`receive`) and writes in one (`push`). Both go through a new module,
`src/tlsio.cho`:

- *Reading.* What the socket gives is kept in the connection's own room for ciphertext (17 KiB: one record and its header fit) and fed to
  the package; what the package then has in clear is moved into the connection's buffer, where a message is parsed as it always was. The
  package takes nothing when its own room is full, so what it has not taken stays in the connection's room, and the socket is not read until
  it is taken. Whatever the package wants sent (its flight, an alert, a key update) is written at once.
- *Writing.* `push` gives the answer to the package a piece at a time and writes what it makes, waiting for the socket as it does in clear,
  and for no longer (`g_write_ms`).
- *Ending.* `close_notify` is queued and written if the socket takes it at once; then the slot is dropped, which overwrites its keys.
- *As built:* the two pure pieces are `src/tlsio.cho` (`absorb`: the connection's ciphertext into the package, its clear bytes into the
  buffer); what touches the socket stayed in `src/serve.cho` (`receive_tls`, `flush`, `push`), beside the code in clear it stands for. A
  peer's `close_notify` is not a failure: what it sent before is still answered, as for a socket that ends. Each pass over the connections
  moves what the package and the connection's room still hold, since a socket with nothing more to read would never say so.
- A connection has the same slot in the package as in the server's table, so there is nothing to look up.

**The random bytes** the package needs (its DRBG's seed, 32) are read from `/dev/urandom` at start, beside the salts' seed (6ag), and are
not the same bytes.

**Cost, measured** (`python3 scripts/measure_tls.py build/engine build/enginecheck 2000`, medians, one server, the client on the same
machine; two runs):

| | in clear | through TLS |
|---|---|---|
| connect and startup, to `ReadyForQuery` | 0.05 to 0.06 ms | 1.07 to 1.10 ms |
| a select by key | 71 to 86 µs | 78 to 88 µs |
| an update, committed and synced | 540 to 624 µs | 571 to 660 µs |
| 1,000 rows | 3.1 ms | 2.0 ms |

A statement costs the same within the noise of the two runs; a connection costs a millisecond more. The server's binary is 1,267,200 bytes
(739,080 before the package was in it), and its resident memory 14.5 MB with a certificate loaded.

*Found by measuring:* the first run said 44 ms a connection. It was the test's client, not the server: Python's socket holds a small write
for the acknowledgement of the one before it (Nagle), and the server has nothing to send after a client's Finished, so its acknowledgement
waits 40 ms. libpq sets `TCP_NODELAY`, and now the test's client does. `TCP_NODELAY` on the server's side was tried and changed nothing
(0.95 against 0.85 ms), so it is not set.

*The build:* the package is 17 files of the compiler's repository, named on the command line of the one build that has the server in it
(`scripts/check.sh`, `tests/mutants.py`); that build takes 24 s where it took 12. The verifier's build of "all of `src`" leaves the server
out, and the test program never had it.

**Test.** `tests/engine_tls.py`, with a P-256 certificate made by `openssl` for the run:

- `psql "sslmode=verify-full sslrootcert=..."` runs statements and reports `TLSv1.3`; `sslmode=disable` still works; with no `tls=`,
  `sslmode=require` is refused by psql and `sslmode=prefer` goes on in clear.
- Python's `ssl` over the same socket: the differential of 6al (random statements against PostgreSQL) run through TLS, answers of more than
  one record (a large select), and many small messages in one record.
- Bytes after `SSLRequest` in the same packet: ended, nothing answered after `S`.
- A handshake that is garbage, one that stops half way, a client that closes without `close_notify`, a second `SSLRequest` inside TLS.
  *Corrected:* this said "the idle rules still end" a handshake that stops half way. There is no such rule: a client that connects and
  sends nothing holds one of the sixteen places until it goes, in clear as through TLS. What is tested is a client that stops and closes.
  **A time limit for a startup is not built.**
- A login by token through TLS (6at). *Not done:* a revoked token's connection ended through TLS (6bd is tested in clear; the code that
  ends it is the same `finish`).
- The start refused: no `key.pem`, a key that is another certificate's, an RSA key, an expired certificate.
- Mutants of `src/tlsio.cho` and of the server's new lines, each killed.

*As built, the test (three seeds in the gate):* the differential of 6al through TLS (929 statements at seed 1, the page file and the log
as in clear); psql 16 with `verify-full`, and refusing a server it does not trust; a row of 24,000 bytes; sixty queries in one record; a
query a byte a record; 26,964 writes sent while another connection's transaction makes them wait (a little more than the connection's
buffer; *corrected twice, below*); `close_notify` sent, answered, and after a query in
the same packet; a record that is no handshake; 24 handshakes of random bytes, cut short or with a byte changed; six certificates and keys
that stop the server from starting. **19 mutants, all killed** (`MUTANT_ONLY=tls python3 tests/mutants.py wire`). One line has none: a
failure the package would say only when read from, which no test reaches (it says it when fed). Nor has the rule that stops the socket
being asked while the connection's room is full: without it the server would spin, and answer the same.

*Found by CI:* the test read psql 16's sentence for `\conninfo` ("protocol: TLSv1.3"); CI's psql is newer and prints a table ("SSL
Protocol | TLSv1.3"), so the first run there failed on a connection that was TLS 1.3. The test reads either.

*Found by CI, a PR later, and then by slowing the client down:* the mutant "what waits in the package is read only when the socket has
more" was killed here and in one run of CI, and survived in the next two. Its tests, in order, and why each was a matter of speed:

1. 45,000 queries sent at once: it relied on the buffer filling, which depends on how fast the server empties it.
2. The statements made to wait (writes, beside another connection's transaction), half as much again as the buffer holds: with that
   much left over the socket has more to give, and reading it moves what waits, so the pass is not needed.
3. 3,020 bytes more than the buffer holds: killed here, but run with the client slowed by hand (16 KiB every half millisecond) the
   mutant answered everything. A slow client's last bytes arrive after the buffer is full, stay **in the socket**, and are read when the
   buffer empties.

What the pass is for is bytes left **in the package** with the socket empty. The test now sends the bytes that cross the buffer's end
as one record: the package opens it whole, the buffer takes 2,000 bytes of it, and 3,020 are left where only the pass reaches them. Run
by hand at five speeds of the client (all at once; 16 KiB, 4 KiB and 64 KiB at a time with pauses; 1,000 bytes at a time), the mutant
stops at statement 26,886 of 26,964 every time, and the server as it is answers all of them.

*Found by the gate:* the seventeenth connection, which is told `53300` before it has a place, went through the new `push`, which asks
whether its place is inside TLS: a place past the last, so the server stopped on an index out of range. `tests/engine_wire.py` (`several`)
failed on it. That one answer is written in clear, with `put`, and never asks.

**What this does not show.** That the package's cryptography is right: that is its own tests' claim and nobody outside has reviewed it.
That a server is safe to put on a network: it still serves this machine only. Certificates other than ECDSA P-256; a certificate renewed
without a restart; client certificates.

## 6br. Clients from other machines

*Design, written before the code. Choices are marked; what is measured has its command.*

**What there is.** The server takes a client from this machine and closes any other unread (`from_here`, 6al), because everything travelled
in clear. Since 6bq it can end TLS. A database only this machine can reach is not what TLS was built for.

**The rule (choice).** A client from another machine is given a place only by a server that has **both** a certificate (`tls=`, 6bq) and
a login (the root's key, 6at). With either missing it is closed unread, as before: a server with no login would serve anyone who can reach
its port, and one with no certificate would be handed tokens in clear.

- Its first packet must be the `SSLRequest`. A startup in clear is answered `28000`, `cancho-db: refused tls-required`, and the connection
  is ended **before a password is asked for**, so a client set to fall back to clear never sends its token.
- After the handshake it is a connection like any other: it logs in with its token and is held to it.
- A client from this machine is as before: it may come in clear.
- *Read (`src/login.cho`):* the listener binds every address (cancho's `tcp_listen` has no other form at this revision), so there is no
  "listen on this address only"; who is served is decided by the peer's address at `accept`.

**A time limit for the startup.** 6bq found that a client that connects and says nothing holds one of the sixteen places for as long as
it likes. From this machine that was a nuisance; from anywhere it is an attack one socket wide. *Choice:* a connection that has not
finished its startup (the TLS handshake, the startup packet and, with a login, the password) within `WRITE_MS` of being accepted is ended
unanswered. `WRITE_MS` is already "how long a client may keep the server waiting" (default 10 s); a second number was not worth a seventh
word on the command line. The server looks once a turn, which is at least once a second, so the limit is kept to within a second.

**What this does not do, said plainly.**

- **Sixteen places are still sixteen.** A client that cannot log in holds a place for at most the limit, but nothing stops it coming back,
  and there is no bound per address. Someone who can reach the port can keep others out. *Not built:* more places, or a bound per address.
- The certificate proves the server to the client; the token proves the client to the server. There are no client certificates.
- The TLS package is unreviewed by anyone outside (6bq). Putting the server on a network rests on it.

**Test** (`tests/engine_tls.py`, from this host's own address that is not loopback; skipped, and saying so, on a host that has none):
a client from there is closed unread by a server with no certificate, and by one with a certificate and no login; with both, a startup in
clear is answered `28000` and no password is asked for, a token through TLS is let in and held to what it allows, a wrong one refused. The
limit: a socket that says nothing, one that stops after the `SSLRequest`, and one that stops before its password are each ended at the
limit and not before; a connection that has logged in and then idles is not. Mutants, each killed.

*As built:* the place's mark is one int of the connection's (`st[18]`), set at `accept`; the limit is looked for once a turn, before the
idle transaction's. The test runs from 192.0.2.2 in the sandbox it was written in. **10 mutants, all killed**
(`MUTANT_ONLY="tls: far"` and `"tls: limit"`, `python3 tests/mutants.py wire`), and the older mutant that serves a client from anywhere is
still killed by `tests/engine_wire.py`. *Found while testing, and not a fault:* a token of `r:*` is refused `select count(*)`; a call
is an effect of its own (kind 3, `c:` in `tools/mint.py`; `docs/spec/ir.md`), so the token needs `c:count` too.

## 6bs. Reads beside a transaction

*Design, written before the code. The first part of more than one session at work at a time; the second (two transactions that write) is
sketched at the end and is not built here.*

**What there is (6aq).** While a connection is in a transaction, everything the others send waits, reads too. 6aq said why reads could be
answered and were not: "one rule first". A dashboard that reads while a batch job holds a transaction for a minute waits a minute.

**Why a read can be answered.** The tree is copy-on-write (D-M3-1): a transaction builds a tree of its own and the branch's root does not
move until its `commit`. So the branch's tree, read while a transaction is open, is exactly what is committed: a read on it sees none of
the transaction's writes, never half of them, and is the read PostgreSQL would give at `read committed` for a statement that began before
the commit.

**The rule.** While another connection is in a transaction, a connection that is in none has its statement run on the branch's tree if
the statement **only reads**; any other statement waits, as before. A statement only reads when all of this holds, decided from its tokens
before it runs (`drive.reads_only`):

- its first word is `select`, and it is one statement (no `;` before its end);
- it has none of the words `nextval`, `setval`, `into`, and no word that begins `cancho_` (the engine's own functions: an erase, a trim
  of the history). A sequence is drawn from, and written, by a `select`; so those wait.

Everything else waits: `insert`, `update`, `delete`, any definition, `begin` (a second transaction beside the first is the second part).
The rule errs on the side of waiting: a `select` over a column named `into_x` reads, one with a string `'nextval'` reads (a string is not
a word), and a `select` with the word `into` waits though PostgreSQL's `select ... into` is refused by the engine anyway.

**A net under the rule.** If a statement that the rule let through turns out to have written (the tree it leaves is not the tree it was
given), it is not committed: what it did is discarded as a failed statement's is, and the client is told `0A000`,
`cancho-db: refused read-beside-wrote`. No statement is known to reach it; it is there so that a hole in the rule is a refusal and not a
lost update.

**What the transaction must not notice** (read: `src/serve.cho`, `src/session.cho`, `src/exec.cho`). One thread still runs one statement
at a time; a read beside a transaction runs *between* two of the transaction's statements, and uses the same working memory.

- *The clock.* `now()` is the time a transaction began (6bp), kept in the working memory and set whenever a statement runs with no
  transaction open. A read beside would set it, and the transaction's next `now()` would move. So the clock becomes each connection's own
  (one more int of its state), set when it is in no transaction and given to the working memory before every statement.
- *The numbers a statement writes with* (`set_txn`, `set_once`, the draws) are set by `session.open` before every statement already.
- *The pages.* A statement's window (6p) is flushed when the next begins; a read hands back the pages it took (6be). The transaction's
  tree is in the file, named by its session.
- Whatever else there is, the test below is what finds it: a transaction interleaved with reads must answer and commit exactly as alone.

**What a reader sees, said plainly.** The committed state, statement by statement: two reads beside one transaction see the same rows; a
read after its commit sees all of it. A reader that needs two statements to agree with each other across someone else's commit has
`begin`, which waits.

*Not in this part:* a statement of the extended protocol that reads (it waits as before: the rule is applied to a simple query's text
first, and the Execute path has its own skipping rules; next. *Built since, below*); two transactions at once.

**Test** (`tests/engine_wire.py`, `beside_reads`). A history from the differential's generator is run by one connection in transactions
of a few statements each, some rolled back, while a second connection reads between every two statements. (1) The first connection's
answers, the page file at the end and the log are what the test program gives for the same history alone. (2) Every read of the second
connection inside a transaction's span equals the read it made just before the `begin`, and after a `commit` equals what the first
connection reads. (3) `now()` in a transaction is the same before and after a read beside it that comes a second later. (4) Beside a
transaction, each of these waits until it ends: an `insert`, a `select nextval(...)`, a `select cancho_...`, a `begin`, two statements in
one query. (5) The 30-second rule of 6aq is unchanged for those that wait. Mutants of the rule and of the clock, each killed.

**As built, and what building it found.** `drive.reads_only` (the rule), `reads` and the one condition in `step`, the connection's
clock (`st[20]`), `exec.seq_hold` (`src/serve.cho`, `src/drive.cho`, `src/exec.cho`).

- *Found by the test, on its first run:* the transaction did notice. Statement 416 of the history, a `rollback`, answered
  `engine-damaged`, and everything after it. The draws a transaction has made from counters are noted in the working memory until it ends
  (6y), and a statement that runs with no transaction open forgets them when it ends, or, **if it failed, writes them into the branch's
  tree**: a read of a table that is not there, beside a transaction that had drawn from a sequence, committed a tree beside the
  transaction's. The design's list had "the draws" as set before every statement; that was false. A statement beside a transaction now
  leaves the draws alone (`seq_hold`), and the net was widened: whatever its ending would write is not committed either.
- *The rule's `;`:* the lexer gives no token for a `;` that ends the text, so "no `;` before its end" is "no `;` token"; the mutant
  written for the difference survived, and the condition it stood on was removed.
- *Three older tests said reads wait* (`tests/engine_wire.py`, `several`): they used a `select` as the statement that waits. They use a
  write that changes nothing, and one now says a read is answered at once with what is committed.
- *The test, as run* (three seeds in the gate; at seed 1): 107 times the second connection read three tables inside a transaction of the
  first, each answered at once and equal to its read before the `begin`; 929 statements of the first answered as the test program, the
  page file and the log the same. Nine statements that wait, four that read. **12 mutants, all killed**
  (`MUTANT_ONLY=beside python3 tests/mutants.py wire`).
- *Not tested:* the net (`read-beside-wrote`): no statement is known to reach it, which is what it is for. That a read beside a
  transaction costs the transaction nothing in time is not measured.

**An Execute that reads** (*added after the first part; a driver that prepares its statements sends nothing else*). The rule is applied
to the text of the statement the portal was bound to (`reads_portal`): the unnamed statement's, or the named one's. The messages before
the Execute (Parse, Bind, Describe) never waited. An Execute with no portal is refused whenever it is let through (nothing runs); a
rule that made it wait first had a mutant that survived, and was removed. *Test:* the second connection of the interleaved history reads every other time by Parse, Bind, Describe,
Execute, Sync; a read with a parameter and one prepared under a name are answered beside a transaction; a write, a `select` that draws
from a sequence, and a write prepared under a name while the unnamed statement is a read, each sent by the extended protocol, wait.
Three more mutants.

**The second part, sketched: two transactions that write.** Each on a tree of its own from the root it began with. At `commit`, if the
branch has not moved, as now. If it has: the transaction's facts (6as: every row it wrote, with what the row held before) are held
against the facts committed since it began; if no row is in both, they are applied to the branch's tree as it is now, and if one is,
the commit is refused `40001` (PostgreSQL's serialization failure, which clients already retry). That is snapshot isolation with the
first committer winning. Open, and the owner's to decide before it is built: whether a unique index or a sequence makes two
transactions conflict, and whether `read committed` is to be claimed (it cannot be, as designed: a statement would see its own
transaction's snapshot, not each statement's).

## 6bt. More places, and a bound for an address

*Design, written before the code.*

**What there is.** Sixteen places (6aq), fixed in the source; and since 6br a client from anywhere may take one. 6br said it plainly:
"who can reach the port can keep others out by coming back". Two things are missing: a server that many clients use needs more than
sixteen, and one address should not be able to hold them all.

**Places (choice).** One more word on the command line, `places=N`, beside `tls=` and before `check-purge` (the three in any order after
the words that have a place): 1 to 128, 16 without it. A place costs what a connection may hold, allocated when the server starts:
its buffer (1 MiB), what the extended protocol keeps (2.07 MiB), its room for ciphertext (17 KiB), and the TLS package's slot. *To be
measured:* the server's memory at 16, 64 and 128 places. A number that is none of 1 to 128 is a refusal to start (status 2).

*Why not places that grow:* everything a connection holds is one allocation made at start, sliced by its number; the server never
allocates while it serves, which is why a client cannot make it run out of memory. That is kept.

**A bound for an address (choice).** A client that is not of this machine is given a place only while its address holds fewer than a
quarter of the places (at least one): with 16 places four, with 64 sixteen. One more is told `53300`,
`cancho-db: too many connections from this address`, in clear, and closed; nothing of it is read. The address is the peer's IPv4
address (*read, the compiler's `docs/conn-peer.md`: every cancho socket is IPv4 at this revision*; an IPv6 peer, when there is one, is
counted by its /64).

- Clients of this machine are not bounded: an application beside the server pools as many connections as it likes, as before.
- A place counts for its address from `accept` until the connection ends, whether or not it has logged in: a client that never logs in
  holds at most its quarter, each for at most the startup's limit (6br).

**What this does not do.** Someone with many addresses still fills the places a quarter at a time; clients behind one address (a NAT,
a proxy) share its quarter. A bound that an operator sets, and a list of addresses, are not built.

**Test** (`tests/engine_tls.py`): a server with `places=8` and both a certificate and a login: from this host's other address two
connections are given places and the third is told `53300 ... from this address` and closed, while six clients of this machine are
served; when one of the two ends, another from there is let in. A server with `places=40`: forty clients served at once, each
answering, and the forty-first told `53300`; without the word, the seventeenth (6aq's test, unchanged). `places=0`, `places=129` and
`places=x` do not start. Mutants, each killed.

*As built, and measured.* `places=N` and `tls=` are read in any order after the words that have a place (`proxy/engine.cho`); the bound
is at `accept` (`src/serve.cho`), with the address in two ints of the connection's state. The server's memory when it starts
(`/proc/<pid>/status`, one run each): 166 MB of address space and 3.6 MB resident at 16 places; 331 MB and 3.7 MB at 64; 550 MB and
3.4 MB at 128. So a place is 3.4 MB of address space, and of memory only what its connection comes to use: the buffers are allocated
zeroed and the kernel gives a page when it is first written. *The design said "allocated when the server starts"; that is the address
space, not the memory.* **5 mutants, all killed** (`MUTANT_ONLY="tls: places"`). *Not tested:* that two addresses are counted apart (the
host the test runs on has one address that is not loopback); the parsing of `places=` has a test and no mutant, since the mutants are
of `src/` and it is in `proxy/engine.cho`.

## 6bu. A certificate renewed while the server runs

*Written with the code, not before it: the design was three decisions, each said here with what was built and measured.*

**What was missing (6bq).** The certificate was read once, at start. A certificate lasts ninety days or less; a restart for each renewal
ends every connection.

**How the server learns of a renewal (choice): it looks.** Every two seconds it reads `chain.pem` and `key.pem` again, hashes each, and
if either differs from what it last took, gives the pair to the package in place of the one it has (`tls.replace_identity`). Considered
and not chosen: a signal (the server has no signals, and its authority report says so: `tests/authority.sh`); the files' times (a
renewal replaces two files, and one can be seen changed before the other).

**Half a renewal is not a problem, because the package refuses it.** A new key beside the old certificate is a key that is not the
certificate's: `tls-server-key-mismatch`, and the identity there is stays (*read: `packages/tls/tls.cho`, `replace_identity`: "refused
as `add_identity` is, and then the identity is as it was"*). Two seconds later the certificate is there too and the pair is taken. The
same for anything else the package refuses (an RSA key, an expired certificate): the old one is served, and the server says why on
standard error, **once** for each reason and not every two seconds. When a pair is taken it says so.

**The server holds no path for it.** The directory is opened once, at start (`open_dir`), and everything after is read beneath the
handle (`src/tlsid.cho`: `dir_read`, `file_read`): the loop that faces the network can read that directory and name no other file. The
cost, as the compiler's own TLS example found: **a symbolic link in the directory is refused.** certbot's `live/` is links into
`archive/`; a deployment copies the two files in (a deploy hook does). With no `tls=` the handle is the directory the server was started
in, never read: a handle has to be passed, and a server with no certificate has no other directory.

- Connections made before a renewal go on with the keys they have; the next handshake uses the new certificate.
- The key is read into memory every two seconds and overwritten after, as at start.

**Measured.** A renewed pair is served 1.5 s after the second file is moved into place (one run; at most the two seconds and a turn).
The files are some 800 bytes together; reading and hashing them every two seconds is not measured against anything, and is not claimed
to cost nothing.

**Test** (`tests/engine_tls.py`, `renewed`): three certificates, each trusted by a client that trusts no other. The first is served and
the second is not; the second's key alone is moved in, and after 4.5 s the first is still served; its certificate is moved in, and the
second is served within eight seconds and the first no longer, while a connection made at the start still writes; an RSA pair is moved
in and the second goes on being served; the third is moved in and served. The server's standard error has "not taken:
tls-server-key-type" once, "not taken: tls-server-key-mismatch" at least once, and "read again" twice. A directory that cannot be
opened, and one with no `chain.pem`, do not start. **6 mutants, all killed** (`MUTANT_ONLY="tls: renew"`).

*Not built:* a chain that changes its names (the identity keeps the one name it was given); more than one certificate (SNI).

## 6bv. Transactions side by side: the first part

*Design, written before the code. The owner chose "concurrent" over one writer at a time (27 Nov 2026) and left the particulars; each
is marked a choice here, and is the owner's to overturn.*

**What there is.** A transaction has the database to itself (6aq): what the others send waits, but for reads (6bs). A job that holds a
transaction for a minute stops every writer for a minute.

**Who asks for it (choice): a transaction that names its isolation level.** `begin isolation level serializable` (or `repeatable read`;
`start transaction ...` and `begin transaction ...` too) begins a transaction **beside** the others. A plain `begin` is as before:
it has the database to itself, waits for nobody's permission to commit, and is never refused for what another connection did. So a
client that was written for the server as it is sees nothing change, and a client that asks for one of these levels is one PostgreSQL
already tells to be ready for `40001` and to run its transaction again. (`read committed` and `read uncommitted` named in a `begin` are
refused as every option was: a plain `begin` is the server's default, and is stronger than both.)

**What a transaction beside the others is.** It runs on the tree that was the branch's when it began (its *snapshot*), and builds a
tree of its own from it, as every transaction does (6v). It sees its own writes and nothing anyone commits after it began. Nobody waits
for it, and it waits for nobody, until it ends.

**The rule at its end (choice): first committer wins, the whole database being one thing.**

- A transaction that **wrote nothing** commits, whatever happened meanwhile: its reads were all of one committed state.
- A transaction that wrote commits **if the branch has not moved since it began**: its tree becomes the branch's, exactly as a
  transaction's does today.
- If the branch has moved, it is refused: `40001`, `cancho-db: refused serialization-failure`, and what it did is rolled back.

That is serializable, not only snapshot isolation: a transaction that commits having written saw the state its commit is made on, so it
is as if it ran whole at that moment; one that only read is as if it ran whole when it began. No two transactions' reads and writes
can cross (write skew), because of two that wrote and overlapped only one commits. The price is plain: **of two transactions that
write at the same time one is refused even if they touch different rows.** Applying the second's rows to the first's tree when no row
is in both (snapshot isolation, for `repeatable read`) is the second part, and is not built here.

**How it lives with the others.**

- A plain transaction still has the database to itself: while one is open, a transaction beside it goes on reading and writing its own
  tree (it touches nothing of the branch), but its `commit` or `rollback` waits for the plain one to end, like any write.
- A statement outside a transaction beside an open one runs and commits at once, as if the open one were not there; if that one has
  written, it has then lost.
- A read beside is as 6bs.

**What they must not notice of each other** (6bs found one such thing by testing; this part has more of them at once).

- *The draws from counters* (6y) are noted in the working memory until a transaction ends. With two transactions open they are two
  lists. They become each connection's own, put into the working memory before its statement and taken out after; 6bs's `seq_hold` goes.
  A counter drawn from in a transaction stays drawn if it is rolled back or refused (6y), written to the branch as it then is.
  *Corrected by the test (below): that is not enough. A draw has to count as a write.*
- *The clock* is each connection's already (6bs).
- *The numbers a statement writes with* come from the transaction's snapshot, not from the branch as it is now. *Corrected: they need not.
  The code that gave a statement its transaction's first tree for this had a mutant that changed nothing, and was removed: a statement
  takes the numbers after the branch's last, and those are the right ones whenever its transaction commits at all, since it commits only
  if the branch has not moved.*
- *The pages.* **A sweep frees the pages no committed tree names (6aw), and an open transaction's tree is such pages.** Today no commit
  happens while a transaction is open, so no sweep does. Now one can. So: no sweep, and no purge after an erase, while a transaction
  beside the others is open; an erase asked for then is refused, `25001`, `cancho-db: refused erase-beside-transaction`. A transaction
  that stays open keeps the file from being swept; one that has been idle for the idle limit (30 s) while a sweep is due is ended,
  `25P03`, as an idle plain transaction is when someone waits for it.
- Whatever else there is, the test finds or it is not known.

**The log** is unchanged: a transaction that commits beside the others commits on the tree it began with, so its commit is the one a
plain transaction would have made.

*Not in this part:* the second part above; a transaction that is `read only` or `deferrable`; savepoints; `set transaction`;
PostgreSQL's own rule for `serializable` (it refuses fewer transactions than this does: it looks at what each read).

**Test** (`tests/engine_sidebyside.py`). The oracle is the server itself, one client at a time: *every history must be one a single
client could have produced.*

1. Several connections each run random transactions beside the others (statements from the differential's generator over shared
   tables, with counters), with plain statements and plain transactions among them, interleaved by a seeded schedule. Then the
   transactions that committed, in the order they committed (those that wrote nothing where they began), are run again by one
   connection on a fresh server: every statement must get the answer it got, and the tables at the end must be the same. Of two that
   wrote and overlapped at most one committed; every refusal is `40001`.
2. Fixed cases: two that write different rows (one is refused: the price above, asserted so that the second part must change the
   test); one that only reads commits after others wrote, and read one state throughout; a plain transaction is never refused and makes
   one beside it wait at its `commit`; a counter drawn from in a refused transaction stays drawn; `now()` is each one's own.
3. A sweep that is due while one is open does not happen until it ends (the file is read afterwards by the test program, whole); an
   erase then is refused; one idle past the limit while a sweep is due is ended.
4. The log of the whole run verifies (L1 to L3a).

**As built, and what building it found.** `drive.side_begin` and `drive.ends_txn` (what a statement is, from its words), the rule in
`answer` (`lost`, `nothing`), `aside` in `step` (who waits), a count of the open ones (`g_sides`), the connection's own draws
(`exec.seq_give`, `seq_take`) and the tree it began on (`st[23]`) (`src/serve.cho`, `src/drive.cho`, `src/exec.cho`,
`src/session.cho`). The parser is not touched: a `begin` with a level is read by the server and run as `begin`, so the proxy and the
test program refuse it as they did.

- **Counters are not PostgreSQL's.** A transaction beside the others draws from the counter as it was when the transaction began, so
  two of them can draw the same number (101 and 101, in the test). No number ends with two holders, because **a draw is a write**: the
  counter is in the tree, a transaction that drew has a tree of its own, and it commits only if nobody committed since it began; the
  other is refused and its number is void, as everything a refused transaction was told is. In PostgreSQL a counter is outside every
  transaction and two never draw the same number, even if both are rolled back. *Corrected twice here.* The design said "stays drawn"
  and no more. Then a rule was added that counted a connection's noted draws as a write, on the argument that one that only drew
  "wrote nothing"; its mutant survived, because it never wrote nothing: the draw had changed its tree. The rule was removed, and so was
  half of `session.wrote` (a transaction with facts and its first tree does not exist). *Read (`src/drive.cho`): `select nextval(...)`
  is refused by the engine (`nondeterministic`), so a draw is in a statement that writes or would have (`insert ... on conflict do
  nothing`).*
- *What a rolled-back one drew stays drawn* (6y), with other connections' statements in between: tested, since two mutants of the
  connection's own draws (`seq_give`, `seq_take`) survived until it was.
- *The test, as run* (`python3 tests/engine_sidebyside.py build/engine build/enginecheck 300 1`; three seeds in the gate): 300
  transactions and statements of four connections; 26 committed having written, 36 having only read, 42 refused, 18 rolled back, 73
  failed (a statement of theirs met an error), 105 statements outside any; run again by one client, each of the 683 statements got the
  answer it had got and the tables ended the same; the log verified with 72 commits. The fixed cases are in the test's own words.
- *The pages:* with a transaction beside the others holding a thousand rows of its own while another connection rewrote 2,000 rows
  twelve times, its rows were whole; the mutant that lets the sweep run then is among those below.
- **Mutants: 15** (`MUTANT_ONLY="side: " python3 tests/mutants.py wire`, which runs the 15 of `beside` with them), and eleven older ones
  whose lines these changes moved. Three written at first were of code that was then removed (above).

**What this does not show.** That it is fast: nothing here is measured for speed, and the rule refuses one of every two that overlap
and write. That four connections and 300 transactions meet every interleaving: the schedule is random and seeded, not exhaustive.
Transactions beside the others with definitions in them (`create table` inside one) are not in the random history. A connection that
ends inside one while a plain transaction is open loses what it drew from counters (said in the code; not tested).

## 6bw. Transactions side by side: the second part, rows

*Design, written before the code. The owner chose it (27 Nov 2026: "go with row level"), with `serializable` keeping the first part's rule
and `repeatable read` taking this one. Who uses what was read first, at the owner's asking: neither sibling that speaks to a database
names an isolation level (`cancho-hooks` at 40b2ce0, `src/roster.cho`: `begin`, `commit`; `cancho-ota` at feb14de, `src/store.cho`:
`begin`, `commit`, and `select nextval('design_ids')` on its own), and neither handles `40001`. So nothing here changes what they see,
and counters stay as 6bv left them.*

**What is missing (6bv).** Of two transactions beside each other that write, one is refused, even if they touch different rows: the
whole database is one thing. A transaction is refused for what it could not have been harmed by.

**The rule, for `begin isolation level repeatable read`.** At its commit, if the branch has moved since it began:

1. **A row it wrote that someone else wrote since** is a conflict: for each key the transaction wrote (stored, changed or removed), what
   the branch holds at that key now must be exactly what it held when the transaction began. If not: `40001`, as before.
2. **A counter it drew from that someone else drew from since** is a conflict (the same test, on the counter). Otherwise two
   transactions that both commit could hold one number.
3. **A definition** made by the transaction, or by anyone since it began (the schema's text differs, 6bc), is a conflict: tables are not
   merged.
4. Otherwise **its rows are put on the branch as it is now**, and that tree is what it commits. A row whose values are already in a
   unique index of the branch (someone took them since) is a conflict too: `40001`, and when the transaction is run again the
   statement itself says `23505`.

That is snapshot isolation with the first writer of a row winning, which is what PostgreSQL calls `repeatable read`. It is **not**
serializable: two transactions that each read what the other writes, and write different rows, both commit (write skew).
`begin isolation level serializable` keeps the first part's rule, which refuses one of them.

**How the rows are put.** Not by running the statements again: they were answered from the snapshot, and run now they might write
other rows. And not from the facts (6af): those are hashes. So:

- *Which rows.* While a transaction beside the others runs, every key a statement stores or removes is noted in a tree of the
  transaction's own (the table's name and the key; `exec.row_put` and `exec.row_del` are the two places a row is written).
  *Corrected: they are not the only two.* An `update` that moves rows to other keys writes them with `put_key` and `del_key`
  (`execw.settle`). What every write of a key with a history goes through is `exec.remember`, and that is where a key is noted. The
  transaction's tree holds what each of those keys holds at its end.
- *The same bytes.* A stored row is its two salts and the row (6ag). The bytes are copied from the transaction's tree to the branch's,
  salts and all. So the transaction's facts stay true without being made again: for each key, "what it held when the transaction first
  touched it" is what the branch holds now (rule 1 says they are the same bytes), and "what it holds at the end" is the bytes copied.
- *What a write does besides.* Each copy does what `row_put` does around the bytes: the record of what the key held before (6n), and
  the entries of the table's indexes (6bo), taken out for the old row and put in for the new.
- *The order* is the keys' order. A unique value handed from one row to another inside the transaction may be seen taken while the
  rows are put, and the transaction refused though it need not be. Said, not solved.
- *The counters* it drew from are written to the new tree (6y's replay), which rule 2 has shown nobody else moved.
- Then the commit is an ordinary one: the tree made this way is the transaction's tree, and `session.close` does the rest (its number,
  its record in the log with the schema it began with, its facts).

**What the log says.** One commit, with the facts of the rows the transaction changed and the statements it ran. A verifier that
replays the changes (L3a) reaches the state the file holds; nothing in a record says the transaction began on an older state, and
nothing needs to: a commit's facts are against the commit before it, and they are.

**The cost,** to be measured: a commit that finds the branch moved reads each key it wrote in two trees and writes it in one. A
transaction that wrote ten thousand rows pays for ten thousand at its commit; one that finds the branch as it left it pays nothing new.

*Not in this part:* a transaction that writes a table with an identity column and finds the branch moved is refused as in the first
part, unless the test shows its counter is covered by rule 2; `serializable` by anything finer than the first part's rule
(PostgreSQL's looks at what each transaction read); savepoints; `select ... for update`.

**Test** (`tests/engine_sidebyside.py`, extended). The first part's oracle was "one client, in the right order". Snapshot isolation is
not that: a transaction's reads are of when it began and its writes land when it commits. So the single client is made to do exactly
that, on a fresh server kept in step with the first:

1. In the order things happened: where a transaction **began**, the client begins one, runs its statements and checks each answer
   against the answer it got, then reads the tables whole, **rolls back**, and keeps what changed (the transaction's effects: rows
   stored, changed, removed). Where it **committed**, the client applies those effects with plain statements. Statements outside any
   transaction are run where they ran.
2. The tables at the end must be the same. So must the rule: a transaction of `repeatable read` that committed having written is one
   whose keys nobody else changed while it was open, and one that was refused is one for which somebody did; for `serializable`, as
   in the first part. Both are computed from the single client's own record, not asked of the server under test.
3. Fixed cases: two that write different rows both commit, and both rows are there (the line 6bv said this part must change); the
   same row, one is refused; write skew commits at `repeatable read` and is refused at `serializable`; a unique value taken meanwhile;
   a counter both drew from; a definition on either side; indexes after a merge answer as a scan does; the history of a merged row
   (`AS OF`) is what it was (*not done: nothing reads the past of a merged row in the test; the log's replay, L3a, is what holds the
   records of the rows to what they were*); a large transaction merged whole.
4. The log of the run verifies (L1 to L3a), with merged commits in it.

**As built.** `src/merge.cho` (`onto`: the counters, then every key held to the rule, then every key put), `exec.track` and the note
in `exec.remember`, `session.schema_same` and `retree`, and in `answer` the one place a `repeatable read` that has "lost" is tried
(`src/serve.cho`); a connection's state has the tree of its keys and its level. The rule for the level is read with the `begin`
(`drive.side_begin` answers 1 or 2).

- *It ran the first time,* and the oracle agreed on three seeds (`python3 tests/engine_sidebyside.py build/engine build/enginecheck
  300 <seed>`). At seed 1: 300 transactions and statements; at `repeatable read` 29 committed having written and 5 were refused; at
  `serializable` 16 and 22; 683 answers the same, the tables the same, and nobody refused or let through against the rule of its
  level. The log verified with 82 commits, the merged ones among them.
- *Identity columns* needed nothing of their own (*read, `src/execw.cho`, `insert`: a table's counter is noted with `exec.seq_note`
  under the table's number, as a sequence's draw is*), so rule 2 holds it. *Not tested by name: the fixed cases use a sequence.*
- *Measured:* a transaction of 3,000 rows (with an index) put on a branch that had moved commits in 136 ms (one run, the server
  with a key file, so the commit is signed and synced as any is).
- **17 mutants, all killed** (`MUTANT_ONLY="side: rows" python3 tests/mutants.py wire`).

**What this does not show.** Write skew is allowed at `repeatable read`, and the test shows it happening. A transaction refused for a
unique value that it handed from one of its own rows to another (the order the rows are put in) is said and not tested. A row
rewritten by someone else with the values it had is a conflict (its bytes differ); the oracle allows that and does not require it.
Nothing is measured against the first part's rule for how many transactions it saves under a real load: the random history has 24
keys on purpose, so that they meet.

## 6bx. What a sibling's own SQL asks of the engine: the measure, and the order

*A plan, measured before anything is built. The owner asked for "what ota needs" (27 Nov 2026). `cancho-ota` is the one sibling that
uses PostgreSQL broadly; its repository is private, so nothing of its SQL is quoted here: only counts, by the engine's own refusal.*

**The measure** (`python3 scripts/measure_client.py build/engine build/enginecheck <its migrations> <its store's source>`, at its commit
feb14de, the engine at a92ea11 with 6bw): its 17 migration files are 49 statements, and its store sends 134 distinct statements.

| | run | refused |
|---|---|---|
| migrations, as they are | **2 of 49** | 17 for a table an earlier refusal did not make, 13 `syntax`, 6 `unsupported-operator`, 5 `unknown-type`, 3 `reserved-word`, 2 `engine-unsupported`, 1 `unsupported-statement` |
| queries, on that schema | 2 of 134 | 71 for a table that is not there |
| migrations, with CHECK and REFERENCES taken out and `bigserial` written as an identity column | **45 of 49** | 2 `reserved-word`, 1 `syntax`, 1 `unsupported-statement` |
| queries, on that schema | **64 of 134** | 30 `engine-unsupported`, 12 `syntax`, 10 `subquery`, 7 `reserved-word`, 4 for the one table still missing, 2 `on-conflict`, 2 `unsupported-statement`, and one each of `cannot-lower`, `nondeterministic`, `insert-select` |

Taking the three out one at a time (the same script's `soften`, each alone and in pairs): none alone gets past 13 of 49, any two
at most 34, all three 45. **They are needed together.** What they are, counted in the migrations:

- **50 `check` constraints.** The engine has a range on an integer column (6x) and no other check. 17 of the 50 use `~` with a
  pattern, of ten distinct patterns: every one has a character class, seven are anchored at both ends, seven have `{m,n}`, three have
  `+` or `*`, one has an escape; none has a group or an alternation. 12 use `length(...)`, 6 `in (...)`.
- **19 `references`**, two kinds of `on delete` among them (`cascade`, `set null`).
- **5 `bigserial` columns.**

**The order (choice).**

1. *The schema applies.* `bigserial`; then `check` as an expression held to every row stored (with the pattern operator, of the subset
   above, and `length`, `in`); then `references`, with the two `on delete` forms. Then the four that remain: a generated column, a
   constraint added and dropped by `alter table`, and two words the parser keeps for itself.
2. *The queries.* Measured again on the real schema, since the 64 of 134 is on a softened one. By the count now: what
   `engine-unsupported` hides (30: to be split by reading), a subquery where a table or a value stands (10), `on conflict ... do
   update`, a statement with `with` that writes, `select` with no table (three of the single ones are that), `insert ... select`.
3. *Then it is run:* its own tests against the engine's server, which is the measure that counts. Until then "N of 134 run" says a
   statement was answered, not that the answer is PostgreSQL's; each feature is held to PostgreSQL by the differential as it is built.

**Built so far.**

- *`bigserial`, `serial`, `smallserial`* (`src/stmt.cho`, `coldef`): an integer of that size with the table's counter, which is the
  engine's identity column (6x). Held to PostgreSQL by the differential (`tests/engine_check.py`: three tables, a rollback between
  draws). **Where it departs, by refusing:** PostgreSQL takes a value given to a serial column and a table may have several; the engine
  refuses both (`engine-unsupported`), and the test says so (`UNSUP`). Three mutants of the parser. *Measured after it:* still 2 of
  49, as the table above said it would be: the tables it unlocks have checks and references too.

- *The pattern operators and the lengths* (6by) and *a check that is an expression* (6bz). *Measured after them:* **18 of 49** as the
  migrations are written (from 2), and none of the 50 checks is refused; what is left is 15 `syntax` (the references), 13 for a table one
  of those did not make, 2 `reserved-word`, 1 `unsupported-statement`. 25 of the 134 queries run on that schema.

- *A column that references another table's key* (6ca, the first piece). *Measured after it:* **45 of 49** as the migrations are
  written: the softened measure's number, on the real schema. 55 of the 134 queries run and 9 more are answered with an error of a
  check or a reference (the measure sends `1` for every parameter); the refusals are the list above, to be read next.

- *A check added to a table, and one dropped by its name* (6cb). *Measured after it:* **47 of 49**.

- *A generated column, and the functions of its expression* (6cc). *Measured after it:* **48 of 49**; 58 of 134 queries.

- *A cast to `text` is quiet* (6cd). *Measured after it:* 63 of 134 queries.

*What is not planned:* its advisory lock is one statement; the engine has no lock to give, and a plain transaction already has the
database to itself, so what it is for is to be read before anything is built.

## 6by. The pattern operators and the lengths of a text

*The first piece of the checks of 6bx: 17 of the sibling's 50 use `~` and 12 a length, so a check cannot be an expression until an
expression can say these.*

**What is added.** `a ~ b` and `a !~ b` (text and a pattern: whether the text has a match, and not), and `length(t)`,
`char_length(t)` (characters) and `octet_length(t)` (bytes) of a text. A null on either side is null.

**The pattern is a subset of PostgreSQL's, and what is outside it is refused, never read some other way (choice).**

| in | out (`engine-unsupported`) |
|---|---|
| a character; `.`; `\` before a character that is no letter or digit | `\` before a letter or a digit (`\d`, `\w`, `\m`, a back reference) |
| a bracket expression: characters, ranges, `^` for all but, `\` as outside | `[.x.]`, `[=x=]`, a class by a name not on the list |
| the classes `alpha digit alnum upper lower space punct xdigit cntrl blank` | `print`, `graph` |
| `*`, `+`, `?`, `{m}`, `{m,}`, `{m,n}` (to 255, as PostgreSQL) after one of the above | a quantifier after a quantifier (`a+?` is PostgreSQL's non-greedy), a group, an alternation *(since 6dt 7, an alternation at the top is read: branches of this subset, any of them)* |
| `^` first, `$` last | an anchor anywhere else; `(?i)` and the other openings |

Why this and no more: it is what the sibling's patterns are (measured below), and with no group and no alternation a pattern is a
row of atoms, each a set of characters and how many times it may come. That has a match without any search. The classes are
ASCII's because the engine's collation is C (D-M3-5), and a database of PostgreSQL made with `lc_ctype 'C'` agrees; `cntrl` is the one
class PostgreSQL does not ask the locale for (it is U+0000 to U+001F and U+007F to U+009F), and it is the same here.

**How a match is found (`src/regex.cho`).** `compile` reads the pattern once into at most 64 atoms (more: refused) and is also
what says a pattern is outside the subset. `matches` keeps, for the atoms read so far, the places of the text (in characters) where
a match of them may end. An atom that may come `lo` to `hi` times moves a place on to every place from `lo` characters further to
`hi`, or to as far as the characters it takes run: a stretch, so all the places are moved in one pass over the text. The cost is
atoms by characters whatever the pattern; there is no step limit to run out and no pattern that is slow. *(Corrected in place: the
first matcher written for this section tried and gave back, with a memo; a text of 500 `a` and `^a*a*a*a*b$` ran out of its four
million steps and was refused. It was replaced before it was merged; the measure that found it is the one below.)* *(Corrected
when large values were built, 6dh: it kept four arrays of integers a character, in a region of the program, which holds 64 KiB; a text of
more than about 2,000 characters stopped the program. It keeps two bytes a character now, each array in a region of its own, and refuses
a text of more than 65,535 characters, `engine-unsupported`; the moving on is the same, in one pass for an atom. The cost measured again
the same way, on another day: 66 and 61 microseconds a statement.)*

**Where it is in the pipeline.** The parser has two operators more, at the level of `||` (PostgreSQL's "any other operator"); the
IR's operator codes are a closed list (0 to 17, which the verifiers hold it to), so the lowering writes them as calls,
`textregexeq(a, b)` and `textregexne(a, b)`, which are PostgreSQL's own names for them, and the evaluator computes those two and the
three lengths. A pattern that is a constant and outside the subset refuses the statement whatever the rows; one from a column
refuses it at the first row whose pattern is.

**Measured.**

- *Against PostgreSQL 16* (`tests/regex_check.py`, a database with `lc_collate 'C' lc_ctype 'C'`): 56 fixed patterns and 400 random
  ones of the subset, each with `~` and `!~` over 53 texts (ASCII of every kind, control characters, letters beyond ASCII, the empty
  text, a null): the rows chosen are PostgreSQL's, for seeds 1 to 5 (4,479 to 5,875 rows chosen by `~`, by seed). The three lengths
  of every text are PostgreSQL's. 32 patterns outside the subset, of every kind in the table above: each refused.
- *The sibling's patterns:* 14 distinct, 14 read (13 before `cntrl` was a class: the measure is what added it).
- *The cost:* a text of 500 characters against `a*a*a*a*a*a*a*a*b`, which fails only after every way of sharing the text among eight
  atoms is ruled out: 51 microseconds a statement, the statement's own cost included (200 in a row through `build/enginecheck`); 39 for
  `^[a-z0-9_-]{1,40}$`.

**What is not here.** `~*`, `!~*`, `similar to`, `regexp_replace` and the rest of the family: refused, as before. The lengths of a
`bytea`. And a pattern with a group or an alternation, which is most patterns written anywhere: when a client has one, it is a
different matcher, and this section says so now.

## 6bz. A check that is an expression

*The largest of the three that 6bx found: 50 checks in the sibling's schema, 48 written on a column and 2 on the table, one of them
named; 9 of the 48 name other columns than their own. Their operators are the comparisons, `and or not`, `in`, `between`, `is null`,
`%`, the pattern operators and the lengths (6by). A range of an integer column (6x) is all the engine had.*

**What PostgreSQL does** (read from `src/backend/catalog/heap.c`, `AddRelationNewConstraints`, and `executor/execMain.c`,
`ExecRelCheck`, version 16; each line below is held to it by the differential).

- A check written on a column and one written on the table are the same thing: an expression over the columns of the row, which
  must be a boolean. A row is taken if it is true *or null*.
- A check with no name is given one: the table's name, the name of the column if the expression names exactly one column
  (wherever the check was written), and `check`, joined by `_`; if that is taken, the same with 1, 2, ... after it. Names are
  given in the order the checks are written.
- A row is tested for its nulls first (23502), then against the checks **in the order of their names**, and the first that is
  false is the error (23514). An expression that raises (a division by zero) is that error, when its turn comes. Only then is the
  row's key looked at (23505).
- The expression may not have a subquery, an aggregate, a parameter, or a column of another table.

**Design.**

- *Where a check is kept.* Under the catalog, `0x00000000 0x09`, the table's number, the check's name: so a table's checks are
  read in one walk, in the order of their names, which is the order they are tested in. The value is the expression as the engine
  runs every expression: its IR (`docs/spec/ir.md`, an `Expr`), with what the IR does not say about its constants beside it (the
  notes of 6e). Not its text: the text would be parsed and lowered again at every statement that writes.
- *What is hashed.* The schema a commit says (6bl) gets a line for each check: the table's number, the name, and the SHA-256 of
  the value. A table with no such check has the lines it had, so no commit made before this says another schema.
- *When it is tested.* A row an `insert` is about to store and the row an `update` would leave, after the nulls and the range and
  before the key: the checks of the table, loaded once for the statement, each evaluated with the row bound. `on conflict do
  nothing` tests them before it looks at the key, as it does the nulls (6z).
- *What is refused when the table is made* (`engine-unsupported` unless said): an expression the evaluator does not compute; one
  with a parameter, `now()` or a subquery (the parser's and the lowering's own refusals); one whose type is not known to be a
  boolean before any row (PostgreSQL's 42804 for the ones it also rejects); a name longer than 63 bytes, which PostgreSQL cuts; a
  name given twice, or given after PostgreSQL made it for an earlier check (its 42710, which is not an error the engine has). A
  column that is not the table's is 42703.
- *The range of 6x stays what it is*: a check that is `c between lo and hi` of an integer column and two literals is still two
  integers beside the column, tested without the evaluator, and it takes the name PostgreSQL would give it, so that the names of the
  others are PostgreSQL's. It has no place in the order of names, so a row that is outside a range *and* makes a check raise
  another error than 23514 is `engine-ambiguous-error`, as two different errors are everywhere (6x).
- *What a table with such a check cannot do yet:* be renamed (the expression names its table; refused), or get a column with such
  a check by `alter table add column` (each row there would have to be tested; refused, as before). `drop table` takes its checks
  with it. `alter table ... add constraint / drop constraint` is the next piece and is why the names are PostgreSQL's from the start.

**Test (first).** `tests/engine_check.py`: the random history makes tables with checks of several columns, named and not, on
the column and on the table, with patterns, lengths and arithmetic that can raise, and writes rows that pass, fail and raise; the
fixed statements pin each rule above (the null that passes, the order of names by an error that depends on it, the name given
twice, what is refused). The log's test (`tests/engine_log.py`) holds the schema line. Mutants for each rule.

**Built.** The parser takes `[constraint name] check (...)` on a column, any number of them, and on the table (`src/stmt.cho`: the checks of
a statement are a chain off its root, in the order written; the first unnamed one of a column is still also the column's own, which
is what 6x read). `src/checks.cho` is the rest: `prepare` (lowered by `lower.check` over the one table, typed with no row bound,
named), `store`, `load`, `hold`. `tables.schema_text` writes the lines. `insert` and `update` load the table's checks and hold each
row (`src/execw.cho`); `drop table` removes them; `rename` and `add column` refuse as designed.

**Measured.**

- *Against PostgreSQL 16.15* (`tests/engine_check.py`): 36 seeds of 3,000 statements, three tables in ten with one to three checks
  drawn from 37 forms (on a column or the table, named or not, joined by `and`/`or`; one in 25 is one PostgreSQL refuses): no
  disagreement. 92 fixed statements pin the rules: the null that passes, the check before the key, the order of the names in both
  directions (by an error that depends on it), the name made of the column the expression names, the numbers after a name, a name
  given, a range beside a check. 23 statements refused on purpose, PostgreSQL's outcome beside each.
- *The schema* (`tests/engine_log.py`): a table with no check or with a range has no line; a check is a line by its name; another
  expression is another hash, the same one the same; a table dropped takes its lines.
- *38 mutants* (29 of the rules, 5 of the schema's lines, 3 of the parser's mark, 1 of the export tool), all killed. **What they
  found:** a condition that refused a constant that raises, which the evaluator had refused already; a row bound again after its
  checks, which nothing read; and two older mutants that had passed only because the engine refused `not between` and a range of
  another column, which are now checks: each has its fixed statements. One mutant was dropped as no change of behaviour (a row
  that failed its check being stored in a tree the statement's error throws away).
- *Found on the way, older than this:* `truncate` and `rename` of a name that is a sequence's or an index's said 42P01; PostgreSQL
  says 42809 or does it. Seen once a table could fail to be made for its check and leave its name to something else. Refused now.
- *The sibling's schema:* none of its 50 checks is refused (6bx).

## 6ca. A column that references another table's key

*The last of the three of 6bx: 19 references in the sibling's schema. Every one is written on a column and names one column, which is
the whole primary key of the other table; 11 say `on delete cascade`, 1 `on delete set null`, 7 nothing; 6 of the columns are their
own table's key. None is of two columns, none names its own table, none says `on update`.*

**What PostgreSQL does** (each line run on PostgreSQL 16.15 before it was written here; held by the differential).

- When the table is made: the other table must be there (42P01), the column must be its (42703) and be all of a key or of a unique
  constraint (42830), and the two types must compare (42804; `bigint` to `integer` does). With no column named, it is the primary key.
- A row stored with a value in the column must find a row of the other table with that key, **at the end of the statement**: a null
  finds nothing and passes; a statement whose second row has a key that is taken is 23505 even if its first row's reference is to
  nothing. Missing: 23503.
- A row of the other table that is deleted, or whose key changes, while rows reference it: 23503 with no `on delete`; with `cascade`
  those rows are deleted (and what references them in turn); with `set null` their column is made null. All of it is one statement:
  if anything in it is refused, nothing was done. `delete` of every row is 23503 if one reference says nothing, whatever the others say.
- The table referenced cannot be dropped (2BP01) or truncated (0A000) while it is referenced.

**Design.**

- *Kept* under the catalog twice, so each side finds it in one walk: by the referencing table (`0x0a`, its number, the column:
  the table referenced, by number and by name, and what `on delete` says) and by the table referenced (`0x0b`, its number, the
  referencing table's number, the column: the referencing table's name). A line of the schema that is hashed for each of the first.
- *The row that references.* The table referenced is another table, which the statement does not write, so whether the key is
  there is the same when the row is stored as at the end of the statement: it is looked up when the row is stored (one `get` by
  key), and only the **error** waits: 23503 is the statement's error if nothing else was. So the 23505 of a later row comes first, as
  in PostgreSQL.
- *The row that is referenced.* After a `delete`, or an `update` that changed a key, of a table that is referenced: each
  referencing table is walked, and a row whose reference finds no key in the tree the statement leaves is the violation. One
  walk a referencing table a statement, however many rows went. *(A cost stated, not hidden: the walk is of the whole referencing
  table. An index on the referencing column would make it a lookup for each row that went; that is the second piece's.)* With a
  reference that says nothing: 23503. With `cascade` or `set null`: done, by the second piece below. *(Corrected in place: the
  first piece refused these; the second does them.)*
- *Side by side* (6bw): a transaction that stores a reference has counted on a row it did not write, and one that takes a row out
  of a table that is referenced has taken what others may count on. Either is held to the rule of `serializable` whatever its
  level: put on the branch only if nobody committed meanwhile, else 40001. *(Corrected in place: the design first had the row
  referenced noted as a key the transaction wrote. That catches the deletion committed first; committed second it does not, since
  the row is the same bytes on the branch as when the transaction began. A key of no table among the keys noted says "alone"
  instead, `src/merge.cho`.)* It refuses more than PostgreSQL, whose lock is on the one row: two transactions that reference the
  same row, or any commit beside one that stores a reference. Stated.
- *Second piece:* `cascade` and `set null` done: the rows of the other tables are changes of the same statement (a change says its
  table, so the log has nothing new to learn), found table by table with a list in place of recursion: a table rows went from is
  walked for the tables that reference it, and a table that lost rows is put on the list in its turn. A row made null for `set
  null` is held to its nulls and its checks (23502, 23514). After the list, each table on it is walked once more, and a row that
  references nothing with a reference that says nothing is 23503. *A row held by one of its references and taken by another*
  (PostgreSQL's answer is by the order it comes to them, which is no order it promises): **refused**.
- *Refused:* a reference of several columns; one to a column that is not the whole primary key (PostgreSQL also takes a unique
  one); one to the table itself; a second reference on a column; `on update` other than nothing; `restrict`, on delete or on
  update (*corrected in place:* it was read as nothing, which is PostgreSQL 16's answer, 23503; CI's PostgreSQL 18.7 says 23001
  of the same statement, so which is right is a version's); types that are not the same
  (PostgreSQL takes what compares); a reference on a column added to a table; renaming either table; `drop table` and `truncate` of
  a table that is referenced (PostgreSQL's 2BP01 and 0A000).

**Built.** The parser reads `references` on a column (`src/stmt.cho`; a node in the chain the checks are in).
`src/refs.cho`: `prepare` and `store` when the table is made, `load`, `row_stored` and `failed` for the rows that reference, `gone`
for the rows referenced (with `child_pass` for `cascade` and `set null`, and `scan` for what is left), `forget` and `any` for `drop`, `truncate`, `rename` and the erase. Two keys of the catalog a reference
(`tables.ref_key`, `tables.refd_key`) and a line of the schema. 23503 is an error the engine has.

**Measured.**

- *Against PostgreSQL 16.15* (`tests/engine_check.py`): 63 fixed statements: the errors of the definition; a reference that finds
  its key, finds none, is null; the key that is taken coming first whichever row it is; `on conflict do nothing`; updates of the
  column; a row and a key that are referenced, and are not; inside a transaction; the tables dropped in the order that is allowed. No
  disagreement. 16 statements refused on purpose, PostgreSQL's outcome beside each (a unique column that is not the key, two types
  that compare, a table that references itself, `on update cascade`, a row held by one reference and taken by another, `drop` and
  `truncate` of a table that is referenced, the renamings, an erase).
- *`cascade` and `set null`* (the second piece; `tests/engine_check.py`, 46 more fixed statements, and the test now compares the
  changes of every table a statement may write, not only its own): a delete takes the rows that reference it and the rows that
  reference those; a column is made null; a row made null that fails its check, a key, a column that may not be null, a unique
  column; a delete still held by a reference that says nothing; inside a transaction rolled back; a delete of every row. No
  disagreement.
- *Side by side* (`tests/engine_sidebyside.py`): a reference stored while the row it references is deleted beside it: the second
  to commit is 40001, in either order, and no row is left that references nothing.
- *The schema* (`tests/engine_log.py`): a line for a reference, another when it says `cascade`, none once the table is dropped.
- *43 mutants* (37 of the rules, 3 of the rule side by side, 2 of the parser's mark, 1 of the schema's line), all killed.
- *The sibling's schema:* **45 of 49** statements as its migrations are written (6bx), from 18: every reference is taken. What is
  left is the four of 6bx's list.
- *Not measured:* the walk's cost on a large referencing table, and a random history with references (the fixed statements are all
  there is; the generator's tables do not reference each other).

*Found on the way:* the fixed statements of the differential are held to a table whose name a pattern reads from the statement;
names it did not read (`fc10` and on, of 6bz) were held to another table's rows, so their changes were compared with nothing. The
pattern reads them now, and they agree.

*Two mutants that cannot be told:* a delete that takes rows of other tables leaves its tree in `w.root`, and the statement takes it;
not taking it, or binding the statement's own table again after, changes nothing anyone sees, because the rows of a statement are
written in place on the pages it already wrote. They are not in the list; the code keeps the tree it means.

## 6cb. A check added to a table, and one dropped by its name

*Two of the four statements of the sibling's schema that 6ca left: a check of a table dropped by the name PostgreSQL gave it, then
another added under a name of its own. (The other two are a generated column, 6cc, and an `update ... where exists (...)` that
is the same feature as some of its queries, a subquery under `exists`, which is the next part's.)*

**What PostgreSQL does** (run on PostgreSQL 16.15 before it was written here):

- `alter table t add [constraint NAME] check (EXPR)`: the expression as a check written with the table (6bz), its name given or
  made the same way, but against the names the table has already: `check (n > 1)` beside a `t_n_check` is `t_n_check1`. Every row
  the table has is held to it first; one that fails is 23514, one whose expression raises is that error. A name the table has
  already is 42710.
- `alter table t drop constraint NAME`: any constraint of the table by its name (its key's `t_pkey` too). A name it does not have
  is 42704; `if exists` makes that a notice.

**Design.**

- *Parsed* as the other forms of `alter table` are (`src/stmt.cho`): `add [constraint NAME] check (...)` a check in the
  statement's chain (6bz's `n_check`) and `how` 3; `drop constraint [if exists] NAME` `how` 4 (5 with `if exists`), the name's
  token in the root's `ey`. Both are the engine's forms, refused by the proxy's guard as before.
- *Added* (`execc.alter_add`, `checks.prepare` as for a table that is made): the names already there are read first, so the name
  made is PostgreSQL's (the table's stored checks; `checks.preload`). Then the check is stored, the table's checks loaded and
  every row held to them in the order of the keys. Rows that fail one way and raise another are `engine-ambiguous-error`:
  PostgreSQL reads them in the order they are on its pages, which is no order the engine has.
- *Dropped*: the key of that name under the table's number, if it is one of the table's stored checks.

*Refused* (`engine-unsupported`): a name that is no stored check of the table: its key, a unique constraint or a range of 6x
(none of which the engine keeps by name), or none at all (PostgreSQL's 42704); a check added to a table that has a range of 6x
(whose name the engine does not keep, so the name made could be another than PostgreSQL's); a name given that the table has
(42710); `not valid`; the other forms of `alter table ... add` and `drop` (a key, a unique constraint, a reference).

**Built.** The parser's two forms (`src/stmt.cho`, `alter_table`), and `constraint` in `src/execc.cho`; `checks.preload` reads the
names a table has, and `checks.prepare` makes a name after them when told to keep them.

**Measured.**

- *Against PostgreSQL 16.15* (`tests/engine_check.py`): 42 fixed statements: checks added with a name and without (the names
  made after the ones the table has, one of them not the first in order), the rows the table has held to them (one that fails,
  one that raises), a check dropped by the name PostgreSQL made and the rows it held taken after, one added again under a name
  that was freed, a drop inside a transaction rolled back, and the sibling's own pattern (a check of the table with no name,
  dropped as `T_check`, and another added with a name of its own). No disagreement on seeds 1 to 3. 12 statements refused on
  purpose, PostgreSQL's outcome beside each (42704, its notice of `if exists`, the key dropped, a range's name, a table with a
  range, 42710, `not valid`, rows that fail and raise at once, a key, a unique constraint and a reference added, `cascade`).
- *16 mutants* (13 of the rules, 3 of the parser), all killed. One survived first: the names the table has read one only; the
  test had no table whose name to be made collided with one that was not its first. It has now.
- *The sibling's schema:* **47 of 49** statements as its migrations are written. Left: the generated column (6cc), and an
  `update ... where exists (...)` with its table under an alias, which is the next part's (a subquery under `exists`).

## 6cc. A generated column, and the functions of its expression

*The last statement of the sibling's schema that is its own (6cb): a column `generated always as (...) stored` whose expression is
made of four functions the engine did not have (`substr`, `encode`, `sha256`, `decode`). Two pieces: the four functions, and the
column.*

**The functions** (what PostgreSQL 16 does, run before it was written here; each held to it by a differential):

- `substr(text, from [, count])`: the characters from `from` (counted from 1; one before it shortens the count, as
  `substr('abcdef', 0, 3)` is `ab`), `count` of them or all; a negative count is 22011. Characters are UTF-8's. *(Corrected by 6ds: an end,
  `from + count`, below 0 gave all of the text, `substr('xyz', -3, 2)` `xyz` where PostgreSQL's is the empty text; fixed, C274.)*
- `encode(bytea, format)`: `hex` (lower case) or `base64` (a line break after every 76 characters, `=` to pad); the format's name
  in any case; another name is 22023 (`escape` too, here: it is PostgreSQL's and not built).
- `decode(text, format)`: `hex` (spaces, tabs and line breaks skipped before a pair, an odd count or another character 22023) or
  `base64` (the same characters skipped; `=` only as the third or fourth of four, a sequence cut short, or another character,
  22023; after the first `=` a character other than `=` is still read, as PostgreSQL's code does).
- `sha256(bytea)`: its 32 bytes. Of a text column it is 42883 (PostgreSQL has it for `bytea` only); a string literal is a `bytea`.
- A null argument is a null. Their code is in a file of its own (`src/bytefn.cho`), the evaluator keeping only which is which and
  the types: it is 1,836 lines of 2,000.

**The column.**

- *What PostgreSQL does*: the expression is computed for each row an insert stores and an update writes, after the defaults and
  before the checks; a value given to the column, by an insert or an update, is 428C9 (`default` written for it is taken). The
  expression may name the row's other columns and not another generated one (42P17), and only what is immutable: no `now()`.
- *Design*: the expression is kept as a check's is (IR and the notes of its constants), under the catalog by the table's number and
  the column (`0x0c`), with a mark on the column. A statement that writes rows loads them with the checks; a row is made whole by
  them where its defaults are filled, before its nulls, ranges and checks are held. Its type is the column's (a value of another
  is assigned as an insert's is, or is 42804). A line of the schema for each.
- *Refused*: `generated always as (...)` without `stored` (PostgreSQL 18's virtual columns), a generated column added to a table
  that has rows, one that is the key or is referenced, `default` written for one in an `insert` with no column list (the harness
  cannot tell it from a value), and an expression with anything the evaluator does not compute.

**Built.** The functions are `src/bytefn.cho` (new), with `bytes_fn` in the evaluator for their types and nulls; the column is
`src/gencol.cho` (new): `prepare` and `store` when the table is made, `load` and `fill` for the rows an insert or an update writes,
`forget` when it is dropped. The parser keeps the expression in the chain checks and references are in; `tables.gen_key` is the
catalog's key, `tables.generated` the column's mark, and the schema has a line for each.

**Measured.**

- *The functions against PostgreSQL 16* (`tests/bytefn_check.py`, a gate step on two seeds): 126 expressions (26 fixed, 100
  random, nesting the four as a generated column nests them) over 36 texts, each row asked alone so that each row's own error is
  compared. About 3,000 values and 1,300 errors a seed are PostgreSQL's; what is refused (about 250 a seed) is `escape` and the
  expressions whose constants alone raise, which the engine refuses everywhere (PostgreSQL raises those when it plans).
- *The column against PostgreSQL 16.15* (`tests/engine_check.py`): 46 fixed statements: the value after a default and before a
  check, computed again by an update, the errors of its expression, of its type, of not null and of a check, a value whose type
  is not assigned (42804), an integer into a text column, a column of the four functions over a base64 text, a table with one dropped and made again. No
  disagreement on seeds 1 to 3. 11 statements refused on purpose, PostgreSQL's outcome beside each (428C9, 42P17, a key that is
  generated, a default beside it, PostgreSQL 18's virtual column, a column added, a renaming).
- *The schema and the export tool* (`tests/engine_log.py`): a line for each, another when the expression is another, none once
  the table is dropped; a fixed table with one, so that the export tool takes its expression for no table (found at once: a
  stale build of the tool did).
- *44 mutants* (26 of the functions, 16 of the column and its schema line, 2 of the parser's mark), all killed. **What they
  found:** a test that lacked an expression of a type that is not assigned, now there; a check of the expression's error that
  the assignment after it made again, taken out; and that the change first made to how an identity column is found was not
  needed (a column is never both), so it was taken back.
- *The sibling's schema:* **48 of 49** as its migrations are written. The one left is an `update ... where exists (...)` with its
  table under an alias, which is a query's feature. 58 of its 134 queries run (55 before).

## 6cd. A cast to `text` is quiet

*Found by the sibling's queries (6bx): of the 30 it sends that were refused `engine-unsupported`, five are refused only for a
`returning` item that is a column cast to `text`.*

**The rule it changes.** A `returning` item, a join's condition, and the items of an `order by ... limit` read by an index must be
*quiet*: they may not raise an error for a row (6aa, 6k, 6bo), because PostgreSQL would raise it at that row and the engine has
done more by then. Quiet were columns, constants, comparisons, `and`, `or`, `not`, `is null` and `in`; a cast never was.

**What is true.** A cast to `text` raises for no value of any type the engine has: every value has a text form. So a cast to
`text` is quiet when its operand is, which is held as before (`(a / 0)::text` is not, `k::text || 'z'` is not). Other casts stay
refused: `'x'::integer` raises, and `bigint` to `smallint` does for a large value.

**Measured.** 9 fixed statements against PostgreSQL 16.15: the cast to text of a column of each type in a `returning` of an insert,
an update and a delete, nested, in a join's `on`, and in an `order by ... limit`; two refused on purpose, PostgreSQL's outcome
beside each, and two more that the mutants asked for (a cast to `smallint` that fits, one to `timestamptz` that PostgreSQL has not:
other casts stay refused). No disagreement on seeds 1 to 3. 2 mutants (no cast quiet, every cast quiet), both killed; a third (a
name that only begins with `text`) was no change any type name could show, and was dropped. *The sibling:* **63 of 134** queries run (58).

## 6ce. `on conflict` with a target, and `do update`

*Found by the sibling's queries (6bx): some of them are refused `on-conflict` for a target or a `do update`, which the engine did
not take; only `on conflict do nothing` with no target was (6z).*

**What PostgreSQL does** (measured on 16.15, each by a statement in `tests/engine_check.py`):

* The target names the columns of the key or of a unique index with no condition; any other set is 42P10.
* The target is the *arbiter*: it is looked at first. With `do nothing (u)`, a row whose `u` is taken is skipped; a row whose key
  is taken, the key not being the target, is 23505, as is a conflict on any other unique index.
* With `do update`, the row that is there is made what the assignments say, `excluded` being the row proposed with its defaults
  filled (an omitted column is its default, or null); the row made is held to the table as an update's is: not null, the checks
  (23514), the other unique indexes (23505), the references (23503); its generated columns are made again. `returning` gives the
  row inserted or the row made. A row met twice by one statement is 21000.

**What the engine takes (a choice).** `do nothing` with the key or a unique index as the target; `do update` with the key as the
target, for one proposed row, each assignment `c = excluded.c` (same type) or `c = now()` (a column of times, the transaction's time
as `default now()` stores it, 6bp). Refused, with the tag `on-conflict` or `engine-unsupported`: a target that is a constraint's name,
`do update` with no target or with a unique index as the target, a `where` on it, any other value (an expression of the row that is
there, a constant, `default`), an assignment to a column of the key, to a generated or an identity column, a column named twice
(PostgreSQL's 42601), a value of another type, and several proposed rows (the order in which PostgreSQL meets them decides 21000).

**How.** The parser makes the clause one node (kind 57: the target's tokens, then a pair for each assignment); `src/upsert.cho` reads
it against the bound table once (`prepare`: the mode, the target, the assignments) and makes the new row (`updated`); the insert
path (`src/execw.cho`) asks the target first, then the key, then the other unique indexes, as PostgreSQL does. The row made goes
through the same steps as an update's row: generated columns, nulls and ranges, checks, unique indexes (a value the row itself holds
does not count, `uniq.taken_by_other`), the tree, references, the change and the returned row. It is recorded as the insert it is
(the statement's IR, 6z).

**Measured.** 27 fixed statements against PostgreSQL 16.15 (three tables: a key and a unique index; a not-null column, a check, a
generated column and a reference; a check of two columns that the row proposed passes and the row made does not), 8 refused on purpose with PostgreSQL's outcome beside each, one under the test clock (`set d =
now()`), and 13 parser cases. No disagreement on seeds 1 to 3. 12 mutants (the target not first, a key skipped with an index as the
target, another index skipped, the row made unchecked against the unique indexes, counted as another, unchecked, referencing
nothing, the assignments not made, an assignment to the key, a column twice, several rows, a target with no index), all killed;
the first run left "the row made unchecked" alive, because every case whose row made broke a check had a proposed row that broke it
too, and PostgreSQL checks the proposed row first: the two-column check was added for it. 8 mutants of 6z, 6bo and 6cc were
rewritten to the new insert path, and are killed as before.
*The sibling:* **63 of 134** queries run, and 11 more are taken and stopped by a constraint only because the measure's parameters
are placeholders (`scripts/measure_client.py` now says so); some are refused for an `exists (...)`, which is next.

## 6cf. `exists (...)` with nothing of the statement around it

*Found by the sibling's queries (6bx): some of them, and its last migration, are refused for an `exists (...)`.*

**What PostgreSQL does.** An `exists` whose subquery names nothing of the statement around it is computed once (an initplan), and is
then a boolean. The planner throws away the subquery's items (`simplify_EXISTS_query`), so `exists (select 1 / 0 from t)` is true
for a table with a row, and raises nothing.

**The design.** As a scalar subquery is (6ac): before the statement, the driver (`src/drive.cho`) runs the subquery as the SELECT it
is, and puts a parameter in the place of `exists (...)`: `($N::boolean)`, bound to `true` if it gave a row and `false` if none.
`not exists (...)` is then `not ($N::boolean)`. Where it may stand is where a scalar subquery may: after `where`, `and`, `or`,
`not`, `when`, `then`, `else`, `having`, `on`, `between`, an operator, a parenthesis or a comma; never among the items of a SELECT
that is the statement, nor of a `returning` (its column would be named `exists`, the parameter's otherwise).

**What differs, and is refused.** The engine computes the subquery's items for every row, PostgreSQL none: a subquery whose items
raise an error, or are refused, refuses the statement (a refusal, never another answer). PostgreSQL computes an initplan only if it
is reached; the engine always, so the same holds of a subquery that raises anywhere. A subquery that names a column of the
statement around it (a correlated one) does not lower alone, and the statement is refused as before.

**Measured.** 17 fixed statements against PostgreSQL 16.15 (`exists` and `not exists` in the condition of an `insert ... select`,
with a parameter, with `on conflict do update`, in a SELECT's `where` under `and`, `or` and a `case`, in an update and a delete),
4 refused on purpose with PostgreSQL's outcome beside each (a subquery whose item raises at a row, a correlated one, one among the
items of a SELECT and of a `returning`). No disagreement on seeds 1 to 3. 4 mutants (one row false, among the items, a subquery that
raises answered, its parentheses left to the statement), all killed; the first run left two alive, because the refused cases were
`select exists (...)`, which the place after `select` already refuses, and `exists (select 1 / 0 ...)`, which is refused before it
runs: the cases became `select k, exists (...)` and `exists (select 1 / m ...)` with a row where `m` is 0. The place a value stands is one
function now (`value_place`), for both; the mutant of 6ac that asks it of a subquery after `in` was rewritten to it, and is killed. *The sibling:* no change
(**63 of 134**): of its 25 `exists`, 19 name a column of the statement around them, and the others use a parameter that the
statement uses again without a cast, which 6w refuses. Its client sends no parameter types (the server infers them, from a
parameter's first use), so the next step is to type a parameter as PostgreSQL does, and then the correlated `exists`.

## 6cg. A parameter used twice with no cast

*Found by the sibling's queries (6bx, 6cf): its client sends no parameter types (the Parse of `cancho-pg` names none, so the server
infers them), and some of its statements use a parameter more than once with no cast. 6w refuses a parameter used twice unless every
use has the same cast.*

**What PostgreSQL 16.15 does** (measured with `prepare` and `pg_prepared_statements.parameter_types`, a column `k bigint` and a
column `e text`):

| statement | PostgreSQL |
|---|---|
| `where k = $1 and $1 = 5` | `{bigint}` |
| `where k = $1 or $1 is null` | `{bigint}` |
| `where $1 is null or k = $1` | 42P08, no type for `$1` |
| `where k = $1 and $1 = 'x'` | 22P02 (`'x'` read as a bigint) |
| `where $1 = 'x' and k = $1` | 42883 (`bigint = text`) |
| `where k = $1 and length($1) > 0` | 42883 (`length(bigint)`) |
| `where k = $1 and $1 > 0::integer` | `{bigint}` |
| `select $1 from t where k = $1`, `select k, $1 ...` | 42P08, inconsistent (the item is made text at the end) |
| `values ($1, $1)` into `bigint, text` | 42P08, inconsistent |
| `update t set e = $2 where k = $1 and e <> $2` | `{bigint,text}` |
| `insert ... select $1, $2 where not exists (select 1 from t where k = $1 and e = $2)` | `{bigint,text}` |
| `insert ... values ($1, 'a') on conflict (k) do update set e = excluded.e where t.k = $1` | `{bigint}` |

So a parameter takes the type of the first use that gives it one, in the order PostgreSQL analyses the statement, and every later
use is then a value of that type (and the statement fails where that type does not fit). Uses that give no type (`is null`, an item
of a SELECT) can make it fail.

**The design (a choice).** Allow a parameter used more than once with no cast only where *every* use takes its type directly from
the same thing, so that the order PostgreSQL analyses it in cannot matter: the other side of a comparison that is a column, the column
a value is stored in (an inserted value, an assignment), each of the same type. Then PostgreSQL's first use gives that type and each
later use is a value of it where that type is wanted, which is what the engine computes reading each use alone. Any other use (`is
null`, an item, a function's argument, a comparison with a literal or an expression, an `in` list) refuses the statement, as now. *(Changed by
6dp 8, after its build: a comparison with a string literal, and an argument of `lower`, `upper` or `strpos`, give the parameter `text`, as PostgreSQL's
unknowns resolve; the rule that every use gives the same type is kept.)*

The check cannot be the evaluator's: it types a parameter when it reads it, row by row, and a statement over no row reads none, where
PostgreSQL fails at Parse. It is a pass over the lowered statement and its tables' columns, before anything runs, beside 6w's check
of the tokens; across a subquery the driver computes first (6ac, 6cf), the uses in the subquery and in what is left around it are
taken together.

**Built.** `exec.params_fit` (6w) no longer refuses a parameter whose every use is bare: it marks it, and counts its uses in the text
of the whole statement. `src/ptype.cho` reads each part of the statement as it is lowered (the statement, each subquery `prepare`
computes, the items of a `returning`) and notes, for every use, the type its place gives
it: the column on the other side of `=`, `<>`, `<`, `<=`, `>` or `>=`, the column of an inserted value, the column of an assignment,
each read from the table's definition in the tree. Any other place gives none. Before anything runs, a marked parameter must have
met one type, no use without one, and as many typed uses as the text names (`between` makes two of one). `text` and `varchar` are one
type to the engine, which has no `varchar` columns, so two text columns are the only text case. A `returning` item with a parameter
was refused before and still is.

**Measured.** 17 fixed statements against PostgreSQL 16.15 (an update that compares with the value it assigns, an
`insert ... select ... where not exists (...)` twice and with `exists`, a key inserted twice from one parameter, `or`, `between` on
both sides, two text columns, a null, a delete), and 13 refused on purpose, PostgreSQL's outcome beside each (a use under `+`, `is
null`, an item, a comparison with a constant, a column of another type either way round, a function's argument, one cast and one
bare, text that is no number, `like` on it beside a comparison with an integer column, alone and beside `between`, and `between` a
column of each type). *Corrected:* the mutant of 6w that makes `between` one use survived in CI, because the case that killed it
before (`$1 between k and n`, two integer columns) is answered now and the two readings agree there; `$1 between k and s` (integer and
text, PostgreSQL's 42883) was added. Two cases moved from refused to answered: `n > $1 or k = $1` and `$1 between k and n`, both of integer
columns. No disagreement on seeds 1 to 3 (of 3,000 statements, 654 to 673 with parameters, of which the engine answers 323 to 353).
10 mutants (a use with no type let through, two types one, the other side of a comparison
read on the wrong side, an inserted and an assigned value with no type, a parameter alone typed as an integer, a subquery's uses not
noted, the rule of 6w as before, what is known kept from the statement before, and 6w's mutant rewritten to the mark), all killed.
The first run left two alive. *A use with no type let through* was caught by the count of uses as well, except where `between`
makes two typed uses of one, and the cases with no type were ones the evaluator refuses anyway (`is null`, an item): `$1 like ...`
is one it takes as text where PostgreSQL has made `$1` an integer (42883), and it was added alone and beside `between`. *The
condition of an `insert ... select` not noted* changed nothing: that condition reads no table, so no use in it meets a type and the
count refuses it whether it is noted or not; the code that noted it was removed.
*The sibling:* **67 of 134** queries run (63).

## 6ch. `nullif`

*Found by the sibling's queries (6bx): with 6cg, the last thing some of them were refused for was `nullif`, a reserved word that
the parser refused where a call stands.*

**What PostgreSQL does.** `nullif(a, b)` is defined as `case when a = b then null else a end`: the comparison is resolved as `a = b`
is (an operator of the two types, 42883 if there is none, a string read as the other side's type), and the result has the type `a`
has after it. It has exactly two arguments (its own grammar: one is 42601).

**The design.** The parser reads `nullif` as a call, as it reads `coalesce`, `greatest` and `least`; the lowering writes it as the
`Case` it is defined as, with `a` written twice (`Case(1 pair, else: Op eq(a, b), null, a)`), so its comparison, its errors and its
type are the evaluator's for that `case`, and its column is named `nullif` (a call's name). No call of a function is in the IR, so a
token needs to grant nothing new. *The one difference:* the second `a` is read alone, so where `a` has no type of its own (a string,
a parameter, a null) it would be text where PostgreSQL's is `b`'s type; such a `nullif` is refused (`cannot-lower`).

**Measured.** 16 fixed statements against PostgreSQL 16.15 (each type, `a` an expression, under `coalesce` and a cast, in a `where`,
in an aggregate, a division by zero in `a`, `integer = text`, a cast parameter in a SELECT and in an `insert ... select`, an update
with `returning`), and 6 refused on purpose with PostgreSQL's outcome beside each (a string, a parameter or a null first, one
argument, `'x'` read as an integer before any row, a value out of `smallint`'s range). No disagreement on seeds 1 to 3. 5 mutants
(the else `b`, `<>` for `=`, a string or a parameter first taken, a null first taken, not read as a call), all killed, and the mutant
of 6ac's parser rewritten with `nullif` among the calls. *The sibling:* **68 of 134** queries run (67).

## 6ci. A subquery that names the statement around it

*Found by the sibling's queries (6bx): about 30 of the 55 it still sends that are refused are refused for a subquery that names a
column of the statement around it (an `exists`, a scalar subquery, an `in (select ...)`), and so is its last migration.*

*(Corrected by 6ds: an EXISTS whose subquery is an aggregate, `exists (select count(*) from cb where cb.x = ca.y)`, true for every row, was keyed
as the others and answered otherwise than PostgreSQL; it is refused `subquery` now, C274.)*

**What PostgreSQL does** (16.15, `ca(k, y)` and `cb(k, x, z)` with a null among each's values):

| expression, for each row of `ca` | PostgreSQL |
|---|---|
| `exists (select 1 from cb where cb.x = ca.y)` | true or false, never null (false where `ca.y` is null) |
| `not exists (...)` | the opposite, never null |
| `(select count(*) from cb where cb.x = ca.y)` | 0 where nothing matches |
| `(select max(z) from cb where cb.x = ca.y)` | null where nothing matches |
| `(select z from cb where cb.x = ca.y)` | the value; null if none; 21000 where two match, at that row only |
| `y in (select x from cb)` | true, or null where no match and the subquery has a null, else false |
| `y not in (select x from cb)` | null for every row that matches nothing if the subquery has a null |

**The design (a choice): a keyed subquery.** Where the subquery names the statement around it only in conjuncts of its own `where`
of the form `inner = outer` (`inner` an expression of its own tables, `outer` one of the statement's columns or a parameter), its
value for a row depends on that row only through `outer`. So it is computed once, before the statement, as the driver computes an
uncorrelated one (6ac, 6cf), grouped by `inner`: `select distinct inner ...` for an `exists`, `select inner, agg(...) ... group by
inner` for a scalar aggregate, `select inner, v ...` for a scalar value. Its place is then written as an expression of `outer` over
constants: `coalesce(outer in (c1, ...), false)` for `exists` (`false` when there is none), `case outer when c1 then v1 ... else d end`
for a scalar (`d` 0 for `count`, null otherwise). A key seen twice for a scalar value is PostgreSQL's 21000 only at a row that reaches
it, so it is refused. A null `inner` is dropped (it equals nothing).

Everything else stays refused: a correlation that is not such an equality, or is under an `or` or a `not`, a subquery that names the
statement in its items or a join's `on`, nested correlation, `in (select ...)` (its nulls, above, are for later), and a subquery whose
computed form is larger than the statement may be.

**Built: the `exists` of one equality.** In `prepare` (src/drive.cho), an `exists (...)` whose subquery does not lower alone is tried
as a keyed one: for each conjunct of its `where` that is a column, `=`, a column, the SELECT of one side with the other conjuncts is
run, and the side is the subquery's own if it runs and the other side's SELECT does not. The values are written with the inner
column's type (`'v'::integer`, a quote doubled), a null dropped, and with no value `outer in (null::type)`, so that a comparison of two
types PostgreSQL has no operator for is still the error it is (42883). The scalar subquery and `in (select ...)` are not built yet.

**Measured.** 21 fixed statements against PostgreSQL 16.15 (`exists` and `not exists`, under `and` and `or` around them, with another
conjunct before and after the equality and on either side of it, with a parameter and a `between`, a column of text with a quote in
it, a bigint beside an integer, a time, no value, a null on each side, in an update with `returning` and a delete), and 9 refused on
purpose with PostgreSQL's outcome beside each (the correlation under an `or`, two of them, not an equality, a `limit` after it and
after another conjunct, in a join's `on`, among the items, integer = text with values and with none). The case that 6cf pinned as
refused (a correlated `exists`) is answered now. *(Corrected by 6do: in a SELECT, the correlation under an `or`, one that is not an
equality and a `limit` (after the equality and after another conjunct) are answered now, as joins against the room, and were moved to
6do's answered statements; in a join's `on` and integer = text are refused still.)* No disagreement on seeds 1 to 3. 7 mutants (no value an untyped null, a null value
kept, no `coalesce`, a quote not doubled, a `limit` taken, the conjunct before and the one after dropped), all killed, and 6cf's two
rewritten to the new branch; a first run left two alive: a `limit` after a later conjunct, which was added, and the handling of
`between`'s `and`, which changed nothing (the text around the conjunct taken out is copied whole) and was removed. *The sibling:*
**49 of 49** migrations, **69 of 134** queries run (68); most of its other correlated `exists` are under an `or`, which is next.

**Built next: a disjunction, several correlations, an item.**

* *A WHERE that is a disjunction* at the subquery's own depth: the `exists` of `a or b` is the `exists` of `a` or the `exists` of `b`,
  so each disjunct (its own parentheses taken off) is an `exists` of its own, keyed or, if it names nothing of the statement around, a
  constant computed once; they are written or'd in parentheses. A disjunction inside a conjunct stays refused *(corrected: since 6cr one is spread over
  the other conjuncts)*.
* *Several correlations:* each conjunct `a = b` of two columns is classified alone: a side that lowers over the subquery's tables with
  `where false` (nothing is read) is the subquery's own; one side so and the other not is a correlation, both so is a conjunct of its
  own. All the correlations are taken out together and the inner sides computed as one SELECT: one correlation is written as before,
  several as `coalesce((o1 = 'v'::t and o2 = ...) or ..., false)`, a row with a null left out, and with none a comparison of each
  outer side with a null of its type.
* *Among the items* of a SELECT or a `returning`: where a value stands, or as a whole item, whose column PostgreSQL names `exists`; the
  rewritten item is given ` as "exists"` then (an item with its own name keeps it; an item that is more than the `exists` is named as
  PostgreSQL names it, `?column?`).

**Measured.** 20 more fixed statements against PostgreSQL 16.15 (a disjunction with a constant disjunct each way, of two keyed ones, of
parenthesised conjunctions with a parameter, under `not`; two correlations, with a conjunct kept, of an integer and a text, with no
value, beside an equality of the subquery's own columns; `exists` as each item, the first, named, under `not`, uncorrelated, compared,
under `distinct`), and 4 more refused on purpose (a disjunction inside a conjunct, an expression of the outer row, a parameter among a
`returning`'s items). Five cases pinned as refused by 6cf and 6ci are answered now. No disagreement on seeds 1 to 3. 12 mutants for the three (the first step's rewritten to the new code: four as they were, its two of a conjunct dropped made one,
its `limit` unchanged; and an equality of its own taken for a correlation, the rows of two correlations and-ed, a disjunct with no correlation false, a disjunct's parentheses kept, a whole
item not named, the first item refused), all killed; a thirteenth, an `exists` taken wherever it stands among the items, changed
nothing any statement can show (an `exists` stands after an operator or a word an expression follows, which `value_place` takes,
or else the statement is not SQL before or after; the one other place, a simple `case exists (...) when`, is rewritten to what
PostgreSQL answers), and was dropped. *The sibling:* **70 of 134** queries run (69): its other `exists` are in
statements that are refused for something else too, most of them a `string_agg` with an `order by`.

## 6cj. `string_agg` with an `order by`, and `chr`

*Found by the sibling's queries (6bx): about 8 of the 64 it still sends that are not answered need `string_agg(x, sep order by k)`,
several with `chr(10)` as the separator; for most of them it is the last thing refused after 6ci.*

**What PostgreSQL does** (16.15, measured):

| | PostgreSQL |
|---|---|
| `string_agg(s, ',' order by s)` over `b`, `a` | `a,b`; a null value is left out (no separator for it) |
| over no row, or only nulls | null |
| `string_agg(s, null order by s)` | the values with nothing between them |
| `order by n desc`, `nulls first` | as an `order by` of a SELECT orders (a key's ties in an order PostgreSQL does not promise) |
| `string_agg(k, ...)`, `k` an integer | 42883: there is no `string_agg(integer, unknown)` |
| `chr(65)`, `chr(233)` | `A`, `é` (a code point, as UTF-8) |
| `chr(0)`, `chr(-1)`, `chr(1114112)` | 54000, 22023, 54000 |

**The design (a choice).** The parser reads `order by` (with `asc`, `desc`, `nulls first|last`) after the arguments of a call, and the
lowering writes `string_agg(x, sep order by k)` as a `Call` of four arguments, `string_agg(x, sep, k, dir)`, `dir` a constant of
the direction and the nulls: the IR's grammar has no such clause and needs none, a call's name being free (an effect `call
string_agg`). The grouped executor (6l) keeps, for each such aggregate, the group's values and keys in a buffer of the statement,
sorts them by the key when the group is complete, and joins them; two equal keys whose values differ are an order PostgreSQL does
not promise, so the statement is refused (`engine-order-dependent`), as is a `string_agg` with no `order by` over more than one
value, and a result larger than a stored value may be. `chr(n)` is a function of the evaluator, its errors PostgreSQL's.

**Built.** The parser takes `order by <one key> [asc|desc] [nulls first|last]` before a call's `)` (the call's frame keeps the
direction in its second field, below 0 as every frame's is; a second key is a syntax error), and renders it back; the lowering writes
`string_agg(x, sep, dir, key)` and refuses an `order by` in any other call (`cannot-lower`). The grouped executor makes the separator
and the key two parts of each row's record after the value; a row's key, value and separator are kept in the statement's room for
checks (`w.ck`, which a SELECT does not use) and, when the group is complete, sorted by the key (an insertion sort, of at most 4,096
values a group) and joined into a stored text, read as the aggregate's value. A null value is left out, a null separator is none,
no value is null. `chr` is the evaluator's, for an integer from 1 to U+D7FF; a negative one is 22023; 0 and the code points above
are refused: 0 and a surrogate are PostgreSQL's 54000, which the evaluator has no code for yet, and the code points after the
surrogates PostgreSQL answers in a UTF8 database, which the engine does not write yet. *Corrected while it was measured:* a check of
`chr` through `psql` against a database that is not UTF8 says 54000 for every code point above 127; the differential's database is
UTF8, and is the one the table above and the tests hold to.

*The measure, corrected:* `scripts/measure_client.py` read four of the sibling's statements with the `@` its client puts a number in
before sending them, which no server takes; it puts `1` there now, as it puts `1` for the parameters. That is part of the change in
its count below, not the engine's.

**Measured.** 22 fixed statements against PostgreSQL 16.15 (each direction and each place of the nulls, a null separator, no row, a
null value, a group with `having`, a time key, a text with a quote, an expression as the value, `coalesce` around it, `chr(10)` as the
separator, an integer value's 42883; `chr` of one, two and three bytes, of an expression, of a null, of a bigint's 42883), and 8 refused
on purpose with PostgreSQL's outcome beside each (no `order by`, equal keys of different values, two keys, another aggregate's `order
by`, a parameter among its arguments, `chr(0)`, a surrogate, a code point after the surrogates, `chr` of a negative number at a row). 10 mutants (DESC ascending, nulls
always last, equal keys an answer, a separator before the first value, a group's values kept for the next, a value of any type, the
direction not written, `chr`'s two bytes one too high, a surrogate taken, DESC parsed as ascending), and 6ch's mutant rewritten; 8
parser cases. *The sibling:* **76 of 134** queries run (70, of which the four of the measure above).

## 6ck. `in (select ...)` with nothing of the statement around it

*Found by the sibling's queries (6bx): 6 of the 17 it sends that are refused for a subquery have an `in (select ...)`.*

**What PostgreSQL does** (16.15, `ia(k, y)` with a null `y`, `ib(k, x)` with a null `x`):

| | PostgreSQL |
|---|---|
| `y in (select x from ib)` | true where it matches, otherwise null (the subquery has a null) |
| `y not in (select x from ib)` | false where it matches, otherwise null |
| with no null in the subquery | true or false; null only where `y` is null |
| an empty subquery | `in` false and `not in` true, for every row, a null `y` too |
| `y in (select x::text ...)`, `y` an integer | 42883 |
| two columns | 42601 |

**The design.** As `exists` (6cf): computed once before the statement, and its parentheses written as a list of constants of its
column's type, `y in ('1'::integer, ...)`; a null among the values adds one `null::type`, which makes a value that matches nothing
null as PostgreSQL's is. An empty subquery is false whatever `y` is, which no list says: the whole `y in (...)` is written
`(false and y in (null::type))` (false, the comparison still made), and `not in` its negation, where `y` is a column; otherwise it is
refused. A subquery that names the statement around it, or of more than one column, is refused as before.

**Measured.** 17 fixed statements against PostgreSQL 16.15 (`in` and `not in` with a null among the values, with none, of an empty
subquery, the left side qualified, in a `where` beside another condition, of text with a quote in it, of an expression, with a
parameter, in an update with `returning` and a delete), and 5 refused on purpose with PostgreSQL's outcome beside each (empty with a
left side that is no column, one that names the statement around it, two columns, a subquery in it, integer = text). Two cases that
6ac pinned as refused are answered now, and its check of refusal tags takes a correlated `in` for its example. No disagreement on
seeds 1 to 3. 5 mutants (a null left out, an empty subquery null, `not in` of an empty one `in`, among the items refused, the values
not read), all killed, and 6ac's mutant of the output columns rewritten. *Corrected after CI:* 6ac's mutant that takes a scalar
subquery after any word for a value survived, and was dropped: a subquery after `in` is this section's now, before the scalar one
is looked at, and after any other word (`from`, `any`) the text written in its place is refused as the subquery was; the case that
killed it before, `n not in (select ...)` of no row, is answered now. *Found while it was built:* the left side `t.c` was first
read as `c` (the one-token column was tried before the three-token one), leaving `t.` before the rewritten text. *The sibling:*
**77 of 134** queries run (76).

## 6cl. A scalar subquery that names the statement around it, and a subquery among the items

*Found by the sibling's queries (6bx): about 8 of the 57 it still sends that are not answered have a scalar subquery that names a
column of the statement around it, most of them among the items, where 6ac refuses any subquery.*

**What PostgreSQL does** (16.15, `sa(k, y)` and `sb(k, x, z)`, a null among each's values; `x` has 4 twice):

| | PostgreSQL |
|---|---|
| `(select count(*) from sb where sb.x = sa.y)` | the count, 0 where nothing matches (a null `y` too) |
| `(select max(z) ...)`, `(select coalesce(max(z), -1) ...)` | the aggregate over the rows that match; over none, what it is over no row (null, -1) |
| `(select z from sb where sb.x = sa.y)` | the value; null where none matches; 21000 at a row two match, and only there |
| the name of an item that is the subquery | the name of the subquery's item: `count`, `max`, its alias, its column, `?column?` for an expression |
| under a call (`coalesce(...)`), or an operand (`+ 1`) | the call's name, `?column?` |
| under a cast, or the `else` of a `case` | the subquery's item's name, through the cast or the case |

**The design.** As 6ci for `exists`: the subquery's conjuncts `inner = outer` are the correlations (each classified alone), the others
kept. Its item over no row (`select item from ... where false`) says what it is: one row, an aggregate, whose value is the default for
an outer value that matches nothing; no row, a value, whose default is null. An aggregate is computed `group by` the inner sides,
a value is computed with them, and a key that two rows have is PostgreSQL's 21000 at the rows that reach it: refused. Its place is
written `(case outer when k1 then v1 ... else default end)` (several correlations: `case when o1 = k and o2 = ... then`), with no key
`case when outer = null::type then default else default end` (the comparison still made). Among the items, a subquery that is the
whole item is given the name PostgreSQL gives it (` as "count"`); one under a cast or as a case's `else`, whose name PostgreSQL takes
through them, is refused; elsewhere the name is the expression's around it, which the rewritten text keeps. The same holds of an
uncorrelated scalar subquery (6ac), which 6ac refused among the items.

**Built.** The subqueries the driver computes moved to a file of their own, `src/subq.cho` (the buffers `Sub`, `scalar`, the SELECTs
written from tokens, `exists`, `in`, and this), as `src/drive.cho` would have been over 2,000 lines; `drive.Sub` is `subq.Sub` now. A
scalar subquery whose SELECT does not lower alone goes to `keyed_scalar`: one item, a FROM and a WHERE of conjuncts with no `or`,
nothing after them, no DISTINCT; its correlations as `exists`'s, then `keyed_value` as the design says. Among the items, a subquery that
is the whole item, or has its own name (`as x`), is taken, and the whole one is given its name (` as "count"`): the alias, with or with
no AS; the column; the call, folded to lower case as PostgreSQL folds a name that is not quoted; `?column?` for any other expression; a
cast or a CASE as its item is refused. A subquery under a cast or as a CASE's ELSE among the items is refused.

**Measured.** 20 fixed statements against PostgreSQL 16.15 (count, max and an expression over an aggregate, each where nothing matches
and with a null key; a value of a unique key; the names of each kind, an alias with no AS, folded case; under `coalesce`, beside `+`, in
a `where`, with a conjunct kept, two correlations, a text key, no key; uncorrelated ones as each item, the first, named; in an update),
and 7 refused on purpose with PostgreSQL's outcome beside each (an expression of the outer row, the correlation under an `or`, under a
cast, as a CASE's ELSE, a LIMIT, DISTINCT, a key two rows have). Three cases 6ac pinned as refused are answered now. *(Added by 6do:
in a SELECT, a value with `order by ... limit 1` is answered now, as a join against the room; the seven above are refused still, and a LIMIT
with no ORDER BY among them.)* No disagreement on
seeds 1 to 3. 10 mutants (an aggregate's default null, not grouped by the keys, a key twice taken, a null key a value, a call named
after its last token, a name not folded, a correlated and an uncorrelated whole item not named, under a cast answered, an item with its
own name refused), all killed after one case was added (an item with its own name first among the items, where the comma before it no
longer lets it through); 6ac's four rewritten to the new code, two of them dropped with the check they changed. *The sibling:* **78 of
134** queries run (77); most of its other scalar subqueries are in statements refused for something else too.

## 6cm. A Query message of several statements

*Found by running the sibling's own tools against the server (step 4 of 6bx's plan): its migration tool sends each migration as one
Query message of several statements, `begin;` first and `commit;` last, and the server took one statement a message. It refused the
first migration whole.*

**What PostgreSQL does** (16.15, measured over the protocol, a message at a time; `t(k integer primary key, v text)`):

| A Query message | PostgreSQL |
|---|---|
| `insert ...; insert ...` | each answered in turn (description, rows, CommandComplete), one ReadyForQuery after the last |
| `insert (3); insert (3); insert (4)` | INSERT, then 23505, and nothing after: the third is not run, and **the first is rolled back**: the statements of a message outside a transaction are one, implicit |
| `begin; insert; commit;` | BEGIN, INSERT, COMMIT: the client's own transaction, as if sent one by one |
| `begin; insert (6); insert (6); commit;` | BEGIN, INSERT, 23505; the COMMIT is not run, and the transaction is left failed (ReadyForQuery `E`) |
| `insert (7); begin; insert (8); commit; insert (9)` | all five answered, all three rows there: a BEGIN makes the implicit transaction the client's, and its COMMIT ends it |
| `insert (16); begin; insert (17)` | the transaction is left open (`T`), both rows in it |
| `insert (10); commit; insert (10)` | a warning, COMMIT, then 23505: the COMMIT committed the first row, the error rolls back only what is after it |
| `insert (11); rollback; insert (12)` | a warning, ROLLBACK; 11 is not there, 12 is |
| `insert; begin isolation level serializable; ...` | 25001 at the BEGIN: a level is set before a transaction's first statement, and this one's was run (as `repeatable read`; `read committed`, the level it has, is taken) |
| `;;`, `; -- nothing` | EmptyQueryResponse |
| `select ...;;select ...; -- the end` | the two selects: an empty statement, or one of blanks and comments, is no statement |
| `'a;b'`, `"a;b"`, `-- x;`, `/* a /* b; */ c; */` | no cut: a semicolon in a string, a quoted name, a line comment or a comment (nested, as PostgreSQL's are) is none |

**The design.** The server cuts the message's text into statements at each `;` that is in no string, quoted name or comment, and drops
the ones that are blanks and comments only. None is the empty query; one is run as a message of one statement always was (6al). Of
several, each is run in order and answered as a simple query is, without its ReadyForQuery, and the first that fails ends the message:
one ReadyForQuery comes after it, with the transaction's state. A statement other than a BEGIN (or `start transaction`) that is run
while the connection is in no transaction first begins one, quietly (nothing is answered for that BEGIN unless it fails), and the message
remembers it is implicit: after the last statement it is committed, quietly, and when a statement failed it is rolled back, quietly. A
BEGIN in it makes it the client's (the message no longer ends it), and is answered as a BEGIN inside a transaction is; one with a level
there is PostgreSQL's 25001, refused `level-after-statement`. A COMMIT or ROLLBACK in it ends it as PostgreSQL's does, and what comes after
begins another. A COMMIT or ROLLBACK when there is no transaction is run in one begun for it: the engine answers either as it does alone,
where PostgreSQL warns.

The cut does not look for a dollar quote or an escape string (`E'...'`, in which a backslash takes the quote after it): the engine's
lexer refuses both, so the statement either begins in is refused whatever it is cut into, and as it is the first that fails, nothing
after it is run. *A choice:* when the lexer takes either, the cut must too, and the test's two checks of their refusal will fail first.
Whether a message waits for another connection's transaction is decided for the whole message, as before: a message of several is not
one statement that only reads (6bs), so it waits. A message between an error of the extended protocol and its Sync is answered, as one
of one statement always was there (PostgreSQL skips it), and what follows it is still skipped.

**Built.** `wire.statement_end` and `wire.no_statement` cut the text; `serve.queries` runs the pieces, `serve.quiet` the BEGIN, COMMIT
and ROLLBACK of an implicit transaction (an `answer` of `ext` 3, whose output is dropped unless it failed); `drive.begins` tells a BEGIN.
No new state: whether the message's transaction is implicit is the message's, and ends with it.

**Measured.** `tests/engine_multi.py`: 36 messages, each sent to the engine's server and to PostgreSQL 16.15 on one connection each,
and after each both tables read back on both; the messages, tags, SQLSTATEs, column names, rows and transaction states are the same
(notices are not compared: the engine sends none). Then what only the engine answers: a refusal among several is the one it is alone; a
dollar quote, tagged or not, and an escape string are refused whole and nothing after them runs; `start transaction` makes an implicit
transaction the client's; a message between an error and its Sync leaves what follows skipped. 20 mutants (one statement run for
several, the rest run after a failure, no implicit transaction, one left open after a failure, one rolled back at the end, a BEGIN that
does not make it the client's, a level taken after a statement, one refused after a COMMIT, what was skipping not restored, the quiet
BEGIN answered, empty statements counted, a cut in a string, a quoted name, a line comment and a comment, a line comment to the end,
comments not nested, a comment alone a statement, `start transaction` and `begin` not seen), all killed. *The sibling:* its migration
tool applies its **17 migrations** to the engine's server (it applied none).

## 6cn. A SELECT with no FROM, of constants

*Found by running the sibling's own server checks against the engine's server (step 4 of 6bx's plan), once 6cm let its migrations
in: the store it puts in front of a database ends what it sends with a SELECT of a constant and no FROM, which the engine refused
(`cannot-lower`), so that every request that reached the database failed.*

**What PostgreSQL does** (16.15): `select <items>` with no FROM is one row. A literal integer is `integer` if it fits, `bigint` if not;
a string or a null that nothing gives a type is `text`; an item is named `?column?` unless an alias, a cast (`int4`, `text`) or a
call names it. An error of constants alone (`1 / 0`, `2147483647 + 1`, `'x' + 1`, `-32768::smallint`) is raised when it plans:
22012, 22003, 22P02. `select *` is 42601. A WHERE, an ORDER BY or a LIMIT over the one row is as over any row; a DISTINCT is the row.

**The design.** The IR's `Select2` has a FROM of at least one table (`docs/spec/ir.md` 6), and its verifiers hold it to that: a SELECT of
constants is not given an IR. `drive.run` takes it before the lowering when it is the items and nothing else: no FROM, no other clause,
no call (a call with no FROM is the IR's statement `Call`, the engine's own functions, and any other is an effect a token must grant),
no subquery. Each item is lowered alone as a column's default is (`lower.literal`) and computed over no row (`eval.eval`, as
`src/execc.cho` computes a default), and the row is written into the answer as `facts.last` writes its own; the names are the
lowering's for any SELECT (`lower.output_names`). An error of constants is refused as the evaluator refuses one (6e: whether
PostgreSQL raises it depends on where the constant sits), and so is a parameter, which nothing here gives a type. **It reads nothing,
so it is in no record** (6au), and nothing is asked of the token: it has no effect a token could grant or deny. *A choice:* a record
of it would be a statement no verifier reads, as no IR says it. *(Corrected by 6dk 2: a WHERE, a parameter with a cast, a call and a subquery
are answered now, in `src/nofrom.cho`; each outermost call is held to the token and recorded as the statement `Call` it is, and what a subquery
reads is recorded as 6co records it. One of constants alone still reads nothing and is in no record.)*

**Built.** `drive.bare` (the shape), the branch of `drive.run` that takes it, `execd.constant_row` (the row). A text that `prepare`
wrote (6ac: a subquery computed first) is not taken: what its subquery read would be in no record of a statement that reads nothing.
*A read:* today no such text reaches the branch (`src/subq.cho`, `src/drive.cho` `prepare`): with no FROM, a scalar subquery's value
and a `nextval` are put in as bound values, which the branch refuses, and an `exists` or an `in (select ...)` is not rewritten and is
refused when its item is lowered. The check is kept for a rewrite that would write a constant, and has no mutant (none could fail).

**Measured.** `tests/engine_check.py`: 9 fixed statements against PostgreSQL 16.15 (integers either side of 2^31, signs, a string, a
null, booleans, `||`, `%`, casts, `in`, `like`, `ilike`, `between`, `is null`, an alias with and without AS, a quoted one, `distinct`),
the rows, the types and the names the same, and two inside a transaction that commits, whose log the three verifiers read
(`tests/engine_wire.py`); and 16 refused on purpose with PostgreSQL's outcome beside each (the four errors of constants, `select *`, a
call, `now()`, three subqueries, a WHERE, an ORDER BY, a LIMIT, a number that is no integer, a value bound to a parameter). No
disagreement on seeds 1 to 3 of 3,000. 8 mutants (lowered as any other, a clause ignored, values bound ignored, a string of no type, a
refusal answered, no row; held to `tests/engine_wire.py`: recorded, and a call of the engine's own taken for a constant), all killed.

## 6co. What a subquery reads, the statement reads: the token, and the record

*Found while building 6cn, by reading `src/serve.cho` and `src/drive.cho`: every subquery the driver computes before the statement (6ac, 6cf, 6ci, 6ck,
6cl: a scalar subquery, `exists`, `in (select ...)`, a subquery among the items) was run with no token asked, and the statement the engine then ran was the text
with the subquery's value in its place: the token was asked for that statement's effects, and the record of its commit named only it.* So a token for one table
was answered a statement that read another through a subquery, and the log of a commit did not say that table was read: **C187's "a statement is run only if
the token allows every effect the verifier infers from its IR", and C188's "a commit's effects are exactly its statements'", were false for such a statement
since 6ac**, and are corrected in place.

**The design.** Every SELECT the driver runs for a statement's subqueries is a statement the engine ran for it: `subq.scalar`, which all of them go through,
keeps the IR it lowered each to (`Sub.rd`, a u32 length and the bytes each; a probe over no row, as 6ci runs, too: it ran). `drive.run` is given them
(`reads`, empty for a text `prepare` did not write) and holds each to the token as it holds the statement (`42501 effect-denied`, before anything runs), and
records each after the statement, as the SELECT of a RETURNING is recorded after its write (6au). A subquery whose IR does not fit what is kept is not run,
and the statement is refused. *A choice:* the order in the record is the statement and then its subqueries, though they ran first: a record's statements are
the shapes it ran, and the verifier's effects are their union, which the order does not change.

**Built.** `Sub.rd`, `subq.reads_clear`, `subq.reads`, `keep_read` (`src/subq.cho`); `prepare` clears the reads; `run` takes them; the server and the test program
give `subq.reads(sub)` for a text `prepare` wrote.

**Measured.** `tests/engine_wire.py` (`logins`): a token that may read and write one table is refused six statements that read another only through a subquery
(an `in (select ...)`, an `exists`, a scalar subquery among the items and in a WHERE, an `exists` among the items, an update by `in (select ...)`), each
`42501 effect-denied`; a token for every table is answered each; one that reads its own table through a subquery is answered. And a transaction that wrote one
table and read the other only through a subquery commits a record whose effects have the read of the other (and the log of that server verifies at L2, as
before). `tests/engine_check.py` agrees with PostgreSQL on seeds 1 to 3, the test program recording the same. 5 mutants (the reads not asked of the token, not
recorded, not kept, the reads of the statement before kept, the server not giving them), all killed.

## 6cp. `pg_advisory_xact_lock`: the lock a plain transaction holds already

*Found by running the sibling's own server checks against the engine's server (6bx, step 4): with 6cm and 6cn in, most of the refusals they met
(`engine-unsupported`) were of PostgreSQL's transaction-scoped advisory lock.*

**What PostgreSQL does** (16.15, measured over the protocol): one row, a column named `pg_advisory_xact_lock` of type `void` (oid 2278, size 4), whose value
is an empty text; the lock is held until the transaction ends, and outside one until the statement does. The function is strict: a null key (`null`,
`hashtext(null)`, a null parameter) answers null and takes no lock. One key is a `bigint` (`hashtext` of a text is an integer), two are `integer`s; a
parameter alone is typed as the key; `'x'` is 22P02; `1.5`, three keys, a bigint and an integer, and a text are 42883 (no such function).

**The design.** A plain transaction already has the database to itself (6aq): while it is open every other connection's statement waits, except a read
beside it (6bs), which takes no lock. So every lock such a transaction asks for is held, by it alone, until it ends, and a lock asked for outside a
transaction is held while the statement runs and nobody else's transaction is open: **the lock is answered, and nothing more is done**; the exclusion is
the one the engine gives anyway, and is stronger than the lock's (it holds against every other writer, not only the ones that ask for the same key).
Three things keep that true:

- a statement that takes a lock is not one that only reads (`drive.reads_only`), so it is not let through beside another connection's transaction (6bs):
  it waits, as PostgreSQL's waits for the holder of the same key;
- a transaction beside the others (6bv) does not have the database to itself, so it is refused a lock, `lock-beside`, and has failed (a lock no
  other transaction respects is not given) *(corrected by 6cw: every transaction's keys are held in a table, and one beside the others takes them
  as a plain one does)*;
- only `pg_advisory_xact_lock` is answered. A session's lock (`pg_advisory_lock`), which outlives its transaction, and the ones that try
  (`pg_try_advisory_xact_lock`) are refused as before.

The call is the IR's statement `Call` (a call with no FROM), so a token is asked for it (and for `hashtext`) as for any call, and it is recorded as any statement
in a transaction that commits. Its keys are computed as a column's default is, over no row, for whether one is null: one key a bigint or `hashtext` of a text,
two integers, a parameter given the key's type; any other is refused. The answer's type is the engine's first that is no column's: `row.t_void`, oid 2278.

**Built.** `execd.advisory`, the branch of `drive.run` that takes the call, `drive.locks` and the refusal in `serve.answer` (`pre` 7), the word in
`drive.reads_only`, `row.t_void` and its oid and size.

**Measured.** `tests/engine_check.py`: 8 fixed statements against PostgreSQL 16.15 (a bigint key, a key above 2^31, `hashtext` of a string, two keys, a null
key and `hashtext(null)`, and in a transaction that commits, a parameter as the key and inside `hashtext`), the rows, types, names and nulls the same; and 9 refused on
purpose with PostgreSQL's outcome beside each (`'x'` and a parameter that is no number, 22P02; four calls of no such function, 42883; the session's lock and the one
that tries, and a lock over a table's rows). No disagreement on seeds 1 to 3 of 3,000. `tests/engine_beside.py`: a lock, by either protocol, waits beside another
connection's transaction. `tests/engine_sidebyside.py`: refused in a transaction beside the others, which has then failed; answered in a plain one. 10 mutants (the
call refused, two keys refused, a null key a void, `hashtext` not looked for, a key of any type taken, a parameter key a text, the void a text, the void null; a lock
that reads; a lock beside the others), all killed.

## 6cq. `split_part`

*Found by running the sibling's own server checks against the engine's server (6bx, step 4): with 6cp in, the refusal they met most was a subquery
computed first (6ac) whose SELECT calls `split_part`, which the evaluator did not have (`engine-unsupported`, then `subquery`).*

**What PostgreSQL does** (16.15): `split_part(text, delimiter, n)` is the n-th field of the text cut at each place of the delimiter, from the left, the places
not overlapping (`split_part('aaa', 'aa', 2)` is `a`); a negative n counts the fields from the end; a field past the last (either way) is the empty text; an
empty delimiter makes the whole text one field (`n` 1 or -1 is the text, any other the empty text); a null operand is null; n 0 is 22023 ("field position must
not be zero"); n of a type that is not an integer is 42883. Its type is text; it works on bytes, so a multi-byte character is never split by a one-byte delimiter
it does not contain.

**The design.** A function of `eval`'s text functions (6cc's `bytes_fn`, number 13), its operands text, text and an integer as `substr`'s are converted; the
field is found in `bytefn.split_at` and is a part of the text, so nothing is copied. As every function of `eval`, an error of constants alone is refused
(PostgreSQL raises it when it plans).

**Built.** `bytefn.split_at`, `cut_at`; the number and the branch in `src/eval.cho` (1,988 lines).

**Measured.** `tests/engine_check.py`: 18 rows of a table of texts, delimiters and positions (left, right, past either end, an empty text, an empty delimiter
with 1, -1 and 2, several bytes, overlapping places, a multi-byte character, nulls in each operand), and a WHERE on it, a cast of a field that is a number, a
position of type bigint (42883), and a position 0 at the row (22023), against PostgreSQL 16.15; and 2 refused on purpose with PostgreSQL's outcome beside them
(a position 0 of constants alone, 22023; two operands, 42883). No disagreement on seeds 1 to 3 of 3,000. 7 mutants (no such function, a position 0 a field, the
position a text, a negative position from the left, a field past the last the last, an empty delimiter no field from the end, a field ending after its
delimiter), all killed.

## 6cr. An `exists` with a disjunction among its conjuncts

*Found by running the sibling's own server checks against the engine's server (6bx, step 4): with 6cq in, the refusal they met most (`reserved-word`, the
`exists` left in the text unlowered) was an `exists` whose WHERE is conjuncts `inner = outer` and one disjunction in parentheses, each of its disjuncts
naming the statement around in its own way, which 6ci refused.*

**What PostgreSQL does:** what the logic says. `exists (select ... where k and (d1 or d2))` is true for a row exactly when a row of the subquery satisfies `k`
and `d1`, or `k` and `d2`; AND is distributive over OR in SQL's logic of three values as in two (Kleene's), and a WHERE keeps a row only where its condition is
true, so `exists (... where k and (d1 or d2))` is `exists (... where k and d1) or exists (... where k and d2)`.

**The design.** `keyed` (6ci) took a WHERE with an OR at its own depth as a disjunction of conjunct lists, each keyed. A WHERE with none is now looked at
for one conjunct that is a disjunction in parentheses: each of its disjuncts, its parentheses taken off and cut at its own ANDs, is put beside the other
conjuncts, and that list is keyed as 6ci keys one, or, if it names nothing of the statement around, computed once as `true` or `false`; the lists are or'd.
To key a list whose conjuncts are not one run of tokens, `keyed_part` is now `conjuncts` (the cut) and `keyed_list` (the keying of a list of ranges).
Of two such disjunctions the last is spread: the other is a conjunct kept beside each disjunct, which lowers only if it names nothing of the statement around,
and otherwise refuses the statement as before. A disjunction deeper down (inside a disjunct) is not spread: the disjunct that holds it does not lower.

**Built.** `conjuncts`, `keyed_list`, `keyed_spread`, `or_at` (`src/subq.cho`, 984 lines).

**Measured.** `tests/engine_check.py`: 10 fixed statements against PostgreSQL 16.15 over three tables with nulls among the keys (a disjunction of conjunctions
naming two outer columns; one of plain correlations, as an item; one naming the outer side of a left join; under `not exists`; a disjunct that names nothing
of the statement around, beside a conjunct that names nothing either; the disjunction first among the conjuncts; in an update's WHERE; and the case 6ci pinned as
refused), the rows the same; and 2 refused on purpose with PostgreSQL's outcome beside them (two disjunctions, the other naming the statement around; a
disjunction inside a disjunct). No
disagreement on seeds 1 to 3 of 3,000. 6 mutants (not spread, the other conjuncts left out, the disjunction kept beside its disjunct, a disjunct not cut at its
ANDs, a constant disjunct false, a disjunct keeping its parentheses), all killed; 6ci's mutants of the
conjuncts rewritten to the new code, and killed.

## 6cs. A parameter in a join's condition

*Found by running the sibling's own server checks against the engine's server (6bx, step 4): with 6cr in, the statement 6cr answers given its value as a
constant was refused when the value came as a parameter, as the sibling sends it. Every join with a parameter in its WHERE or an ON was refused
(`engine-unsupported`), the simplest among them; with a parameter among its items it was answered.*

**Why it was refused.** A join's conditions must be quiet (6k): PostgreSQL computes a condition for the rows its plan chooses, so one that could raise an error
for some row would make the answer depend on the plan. A parameter was not on the list of what is quiet.

**What PostgreSQL does:** a parameter's value is converted to the type it meets when the statement is bound, before any row is read: a value that is wrong for it
(`'abc'` for an integer) is 22P02 whatever the rows, none among them. So a parameter raises nothing that depends on a row: it is as quiet as a constant.

**The design.** A parameter is quiet. That holds because every expression held to the rule is computed over no row before any row is read, where the
engine finds what is wrong with a parameter's value (and refuses it, as it refuses a parameter wrong for its type on one table): a WHERE by
`via.where_static`, which runs for a join as for one table; an ON by `join_load`; an item, for its type. *A read* (`src/execs.cho`): that is the order of
`execs.select`, so nothing else is added.

**Built.** One tag in `execs.quiet`.

**Measured.** `tests/engine_check.py`: 6 fixed statements with parameters against PostgreSQL 16.15 (in a join's WHERE, in a left join's ON, in a comma join's
WHERE, two of them under an OR, a null one, and the statement of 6cr with one), the rows the same; 3 refused on purpose with PostgreSQL's outcome beside them
(a value wrong for the type in a WHERE, in an ON, and in a WHERE of a join with no pair of rows to compute it at: 22P02, the engine's refusal before any row). No
disagreement on seeds 1 to 3 of 3,000, whose parameters reach joins now. 1 mutant (a parameter not quiet), killed; 6k's of the arithmetic rewritten to the new
line.

## 6ct. SELECTs joined by UNION and UNION ALL

*Found by running the sibling's own server checks against the engine's server (6bx, step 4): with 6cs in, the refusal they met most (`set-operation`) was a
UNION of two SELECTs.*

**What PostgreSQL does** (16.15): the SELECTs' rows put together from the left (`a union b union all c` is `(a union b) union all c`); after a UNION one of each
row (nulls equal, as DISTINCT has them), after a UNION ALL all of them; the columns named as the first SELECT names them; each column of one type in every
SELECT, or integers of several (the widest: bigint over integer over smallint); `integer` beside `text` is 42804, a different number of columns 42601; the order
of the rows is the plan's (none is promised); an ORDER BY, a LIMIT or an OFFSET at the statement's own depth is the whole result's.

**The design.** The IR has no set operation (`docs/spec/ir.md` 6), and its verifiers would have to learn one: instead the driver runs each SELECT as a statement of
its own, as it runs a subquery's (6ac), and puts their rows together. `drive.run` looks for a UNION at the statement's own depth before it parses; `union_run`
then, for each SELECT, parses, lowers, holds it to the token, runs it, and records it (each SELECT is a statement of the commit, as a subquery's is, 6co), and
appends its rows; after a UNION the rows so far are made one of each by `execs.distinct_rows`, the DISTINCT a SELECT has (the stored bytes of the items
compared: equal values of the integer types are stored alike). The columns are the first's, named by the lowering; their types are checked against each SELECT's,
integers widened, any other mix refused. An ORDER BY, a LIMIT or an OFFSET at the statement's own depth is refused (it would otherwise be the last SELECT's), as
are the other set operations, a SELECT with no table (6cn's is not taken here), and a transaction beside the others' reading (no mode but the plain one).

**Built.** `union_at`, `union_run`, `to_answer`, `from_answer`, `is_integer`, `widest` (`src/drive.cho`); `execs.distinct_rows`. The rows so far are on the heap
(16 MiB, as the answer's own): a region holds 64 KiB.

**Measured.** `tests/engine_check.py`: 13 fixed statements against PostgreSQL 16.15 (a UNION of one column with nulls, a UNION ALL of two, the left-to-right
chain both ways, integers widened either way, text with a literal, aggregates, a join and a subquery among the SELECTs, a parameter used in two SELECTs, and one
in a transaction that commits, whose log the verifiers read), the rows (as sets), types and names the same; 6 refused on purpose with PostgreSQL's outcome beside
each (an ORDER BY and a LIMIT over the whole, a different number of columns, integer and text, SELECTs of no table, EXCEPT). No disagreement on seeds 1 to 3 of
3,000. `tests/engine_wire.py`: a token for one table is refused a UNION that reads another, and a UNION's read is in its commit's record. 9 mutants (not
looked for, UNION ALL one of each, UNION every row, integers not widened, any two types taken, an ORDER BY the last SELECT's, a different number of columns
taken; a SELECT not held to the token, not recorded), all killed.

## 6cu. A key of several columns read by its first

*Found by timing the sibling's own server checks against the engine's server (6bx, step 4: every statement's time from its message to its ReadyForQuery,
through a local proxy): one read, run some 57,000 times in a run, took 181 of the 255 seconds its statements took, about 3 ms each, on a table whose key is
two columns, and the time grew with the table.* The engine read a table by its key only when the key is one column (6h's `bounds`); with a key of two, even
given whole, every row was read.

**What the stored key is** (*a read*, `src/row.cho` `stored_key`): the key's columns one after the other, each as a key column of one is stored (an integer in 8
bytes with its sign bit flipped, a text with each zero byte doubled and two zero bytes after it). Each part ends where it can be told to: so the rows whose
first key column has one value are the keys that begin with that value's bytes, one run of the tree, and a range of the first column is one run too.

**The design.** `bounds` takes the key's first column whatever the number of columns, and sets the first key to read (`lo`) and the last (`hi`) from it as it
did for a key of one. The scan stops after `hi` (`exec.after_key`): a key that begins with all of `hi` is now within it, not after it (what follows is the key's
later columns). For a key of one column nothing changes: a key that begins with all of `hi` is `hi`. Every row read is still judged by the whole WHERE, so the
bounds may only read too many, never too few; a condition on a later key column narrows nothing (it is judged on the rows of the first's run). As for a key of
one (6bo), the key's run is read in preference to an index. An UPDATE or a DELETE reads by the same bounds.

**Built.** Two lines: the test of the number of key columns in `via.bounds`, the end of `exec.after_key`.

**Measured.** `python3 scripts/measure_key.py build/engine`, a table of 20,000 rows keyed by a text of 200 values and an integer, means of 20 runs:

| statement | before | after |
|---|---|---|
| `where g = 'g5' order by n` | 8.09 ms | 0.17 ms |
| `where g = 'g5' and n = 205` (the whole key) | 13.65 ms | 0.15 ms |
| `where g > 'g98'` | 8.10 ms | 0.20 ms |
| a key of one column, `where k = 77` | 0.08 ms | 0.07 ms |
| `count(*)`, the whole table | 6.12 ms | 6.12 ms |

`tests/engine_check.py`: 20 fixed statements against PostgreSQL 16.15 over two tables keyed by two columns (a text first and an integer first; values that are
prefixes of each other, an empty text; `=`, `<`, `<=`, `>`, `>=`, a range, the whole key, no row, a parameter; an UPDATE and a DELETE by the first column, then
both tables read whole), the rows the same; seeds 1 to 3 of 3,000. One statement of 6bo's index reads is now read by the key (its WHERE fixes the key's first
column too), and the count of index reads says so. 2 mutants (a key of several read whole, a key that begins with the bound after it), killed; 6bo's of the last
key rewritten to the new end, killed; 6bo's of a text bound without its end dropped, as it is equivalent now (CI found it surviving): a bound that is a
beginning, without its end, reads the keys that begin with the value's bytes too, more rows and never fewer, each judged by the WHERE.

*The sibling:* the read that took most of its statements' time now reads by its key (its mean, which includes the rows it returns and the proxy's own time,
from 3.2 to 2.5 ms); its checks are unchanged at 155 of 161. What fails is its concurrent writers, each waiting for the transaction before it (a BEGIN waits 14
ms on the mean): the engine runs one transaction at a time (C184), and that, not a statement's time, is now what such a load meets. *Not built:* a parameter cast
(`$1::text`) is not a constant to `bounds` (a cast is not among what cannot raise there), so such a condition does not bound the read.

## 6cv. Writers that wait for each other: what more concurrency would buy, and three ways to it (design, not built)

*Design only: nothing here is built, and the choice among the ways is the owner's. Asked for by the owner (30 Nov 2026: "go with the concurrency
design"), after 6cu left the sibling's own server checks failing only where many writers come at once.*

**What there is.** A plain `begin` has the database to itself (6aq): while its transaction is open every other connection's write waits,
and only a read may go beside it (6bs). Transactions that name `serializable` or `repeatable read` run beside the others on their own trees
and are merged at their commits, the first committer of a row winning (6bv, 6bw); a plain `begin` was kept as it is by the owner's choice
there, so that a client written for one writer at a time sees nothing change and is never refused `40001`. Neither sibling names a level.

**What was measured** (the sibling's server checks against the engine's server, every message timed through a local proxy, 6bx step 4;
the proxy's own time is in the statements' times, so the share of the engine is if anything smaller):

| over the 2,033 transactions of one run | |
|---|---|
| open in all (from its BEGIN's answer to its end) | 139.8 s |
| of it in its own statements, answer to answer | 25.7 s (18 %) |
| of it waiting on its client, between its statements | 114.0 s (82 %) |
| the median transaction | open 45.4 ms, 4.4 ms of it in statements |
| the 90th percentile | open 101.8 ms, 55.4 ms in statements |

And 60 writers at once: 13 of them were not answered within their client's 20 seconds, each BEGIN waiting for the transactions before it
(14 ms on the mean over the run). So **for four fifths of the time a transaction holds the database, the engine is idle**, waiting for a client
to send its next statement, and every other writer waits with it. The engine runs one statement at a time (one thread, one page file), and
nothing here changes that: what more concurrency buys is the overlap of one transaction's client time with another's statements. On this load
the bound is about five times the writers' throughput; the measure that would hold a built way to it is the sibling's 60 writers answered
within 20 seconds, all 60.

*Corrected (30 Nov 2026), in place: the measure above was the proxy's, not the engine's or the client's.* The local proxy wrote each message of
the extended protocol to the engine as a write of its own, with Nagle's algorithm on, so most statements waited about 44 ms for a delayed
acknowledgement, and its timer put that wait between statements, where it read as the client's. One client sending a prepared insert 40 times,
each answer timed: 0.7 ms straight to the engine, 44.0 ms through the proxy as it was, 1.1 ms with the proxy's sockets `TCP_NODELAY` and the
messages up to a Sync written at once. With the proxy so corrected, the same run: 2,034 transactions open 17.6 s in all, 17.2 s of it (98 %) in
their own statements, 0.4 s waiting on the client, the median open 2.7 ms; and the 60 writers all answered within their 20 seconds, with plain
transactions. So **the engine was not idle for four fifths of a transaction's time, and the 60 writers need none of the three ways.** With the
writers' transactions beside the others instead (a level named), the same 60 answered and were no faster (the fastest 30 writes in 0.47 s
against 0.39 s). The rest of this section stands as design; (b) is built (6cw) as a lock by key, not for a gain measured here.

**(a) Keep it.** One writer at a time, with its waiting. Nothing to build; a client that wants more names a level (6bv).

**(b) Locks for the transactions beside the others, and a client that asks for them.** A client that writes concurrently names
`repeatable read` (6bw) and runs again on `40001`. What is missing for that today is the lock such a client takes to order its own writers:
`pg_advisory_xact_lock` is refused beside the others (6cp), because the engine's whole exclusion is what makes it held. So: a table of advisory
locks held by transactions beside the others, by key; a statement that asks for a key another open transaction holds **waits** (parked, as a
statement waits for a plain transaction now, 6aq) and is run when the holder ends; a plain transaction still excludes everyone. Writers that
take a lock on the thing they write then never conflict on it, and the merge of 6bw has nothing to refuse them for; writers of different keys
run beside each other. *What it asks of the client:* the level in its BEGIN, and running a transaction again on `40001` (from a unique value
taken meanwhile, or a row written without the lock). *Size:* the lock table, the waiting, deadlock between two waiters (refused, PostgreSQL's
`40P01`), tests of interleavings (`tests/engine_sidebyside.py`'s way). Smaller of the two that build.

**(c) A plain `begin` beside the others, at `read committed`.** What PostgreSQL's default is: each statement sees what is committed when it
starts and the transaction's own writes; a write to a row another open transaction wrote **waits** for that transaction to end, and is then
made against the row as it is; no `40001` ever. In the engine: a plain transaction keeps its writes as a set of keys and rows (as 6bw notes
them) over the branch, and each statement runs on the branch as it is now with that set put on it; a statement that would write a key, or
take a unique value, another open transaction holds is not finished: what it did is dropped, and it is run again from the start when the
holder ends (PostgreSQL re-reads the one row; running the statement again is the engine's equal of it for a statement of one table, and is
not the same for every statement: where it differs it is to be measured and refused). A definition still takes the database to itself.
Advisory locks are then real locks by key, as in (b). *What it asks of the client:* nothing. *Size:* large, and it changes what every
existing client sees (a plain transaction would no longer have the database to itself, which 6aq promises and 6bv kept): the owner's
choice of 6bv to turn over, with its measure.

**Not in any of them.** More than one statement at a time (one thread), and anything of PostgreSQL's `serializable` for a plain `begin`.

*Recommendation, for the owner to overturn:* (b) first. It builds on what 6bw has (trees, merges, `40001`), it changes nothing for a client that
does not ask, and it can be measured at once by the sibling's 60 writers with the level in their BEGIN and a retry. (c) only if a client that
cannot be changed is to be served concurrently.

## 6cw. Advisory locks for every transaction, and their waits

*Design, written before the code: 6cv's way (b), the owner's choice (30 Nov 2026: "b").*

**What changes.** `pg_advisory_xact_lock` stops being answered from the database's being one writer's (6cp) and becomes a lock by key that a
transaction holds until it ends: a plain one, and one beside the others (6bv, 6bw), which until now was refused one (`lock-beside`). So a client
that names `repeatable read` and runs a transaction again on `40001` can order its own writers by a key while writers of other keys run beside
each other, as 6cv measured would let them overlap *(corrected: 6cv's measure was the proxy's own delay; see its correction)*.

**The key** (*a choice*): `pg_advisory_xact_lock(k)` locks the bigint `k`; `(k1, k2)` locks the pair, a key of another kind (PostgreSQL keeps the two
apart too); `(hashtext(t))` locks the text `t`, by a hash of its bytes the engine computes (64 bits), not PostgreSQL's `hashtext`: so a text and
the integer PostgreSQL's `hashtext` gives for it are two locks here and one there, and two texts whose hashes meet are one lock here (more
exclusion, never less). A null key locks nothing (6cp).

**Holding and waiting.** The server keeps a table of the keys held, each with the connection that holds it. A statement that takes a key:

- held by no one, or by its own transaction: it runs; in a transaction (plain, beside the others, or the implicit one of a Query of several,
  6cm) the key is recorded as its transaction's, and outside one it is held only while the statement runs, and not recorded;
- held by another connection's open transaction: **it does not run, and waits**: its message stays where it is, as a write waits for a plain
  transaction (6aq), and it is run again when the holder ends. Nothing of it was done, so nothing is undone;
- held by a transaction that waits, through others' waits, for a key this one holds: **deadlock**, PostgreSQL's `40P01`, refused `deadlock`,
  and the transaction fails (PostgreSQL refuses one of the two; here it is the one that would close the circle).

A transaction's keys are released when it ends: commit, rollback, the end of its connection, or its being ended for idling. A transaction that
idles while someone waits for one of its keys is ended after the limit, `25P03`, as 6aq ends a plain one that idles while another waits.

**What waits cannot do.** A key taken by a statement of a Query of several (6cm) that would wait is refused instead (PostgreSQL's `55P03`,
`lock-busy`): the statements before it in the message have run, and running the message again would run them twice.

**Not in it.** The session's locks (`pg_advisory_lock`) and those that try (`pg_try_advisory_xact_lock`), as before; and PostgreSQL's `hashtext`
value (above).

**Built.** In `src/serve.cho`: the table of keys and the waits in the server's globals (`g_locks`, 256 keys; `g_waits`, one a connection),
`lock_holder`, `lock_take`, `locks_free`, `deadlock`; in `answer`, before the page file is begun for the statement, the key asked for and what comes of
it (`st[26]`: the statement waits; `st[27]`: inside a Query of several), and after its end the keys given up; `step` keeps a waiting message, and
`execute_message` puts the portal back as it was; `finish` gives a connection's keys up; the loop ends a holder that idles while someone waits. In
`src/drive.cho`, `lock_key` (the statement parsed and lowered in the subqueries' buffers); in `src/execd.cho`, `advisory_key` (6cp's computing of the
arguments, now giving the key) and `text_hash`. 6cp's refusal beside the others is gone.

**Measured.** `tests/engine_sidebyside.py`: beside the others, a key one transaction holds is waited for by another until the holder commits, and a key
nobody holds is not; two that each wait for the other's key (text keys): the one that closes the circle is refused `40P01`, its transaction fails, and its
rollback lets the other on; a plain transaction's key is waited for by one beside it, by the extended protocol, and given at the plain one's commit; in a Query of
several a key another holds is `55P03` and the message's implicit transaction is rolled back; a key whose holder's connection closes is given to the waiter;
a holder that idles 1.5 s (the limit given) while another waits is ended `25P03` and the key given. `tests/engine_check.py`, 6cp's statements, unchanged; seeds
1 to 3; `tests/engine_beside.py` (a lock waits beside a plain transaction), `tests/engine_wire.py`, `tests/engine_multi.py`, all as before. 10 mutants (a held key not
waited for, a deadlock waited for, a lock in a Query of several waiting, a key not recorded, keys not given up at the end, keys given up after every statement,
a waiting message read past, a waiting Execute's portal lost, a closed connection's keys kept, a holder that idles left alone); 6cp's of the refusal dropped
with the refusal, and 6aq's of a portal run again rewritten to its new place. *The sibling's 60 writers* are measured when it names a level (6cv); not here *(corrected: measured in 6cv's correction, all 60
answered either way, and a level named made them no faster)*.

## 6cx. The session's advisory locks

*Design, written before the code. Asked for by the owner (30 Nov 2026: "go with the advisory lock, then the subquery"), after the sibling's own server
checks were left with these refusals by tag: engine-unsupported 7, all of them this function; unknown-table 2, syntax 2, subquery 1.*

**What changes.** `pg_advisory_lock(k)` and `(k1, k2)`, `pg_advisory_unlock` of the same keys, and `pg_advisory_unlock_all()`, refused until now
(6cp, 6cw: `engine-unsupported`), are answered as PostgreSQL 16 answers them (measured there, `psql` against the throwaway server):

- `pg_advisory_lock` holds its key **for the connection**, not its transaction: across commits and rollbacks (one taken in a transaction that rolls
  back is still held), until it is unlocked or the connection ends. It answers one row, a `void`.
- It counts: a key locked twice is held until it is unlocked twice.
- `pg_advisory_unlock` answers a `boolean`: true if the connection held the key at the session's level (one count is given up), false if not, a key
  held only by its transaction (`pg_advisory_xact_lock`) included. PostgreSQL also sends a WARNING with the false; the engine sends no notices, so
  that line is not sent (*a difference, stated*).
- `pg_advisory_unlock_all()` gives up every key the connection holds at the session's level, and answers a `void`; its transaction's keys stay.
- A null key: the functions are strict, so null is answered and nothing is locked or unlocked.
- The key is 6cw's: a bigint, a pair of integers, or a text by the engine's hash. A key is one key whatever level holds it: a session's key is waited
  for by another connection's transaction lock and the other way round.

**Waiting** is 6cw's, unchanged: a `pg_advisory_lock` asking for a key another connection holds, at either level, does not run and waits (its
message kept), in a transaction or out of one; a circle is `40P01`; in a Query of several it is `55P03`. An unlock never waits.

**Holding.** 6cw's table gains, for each entry, the level it is held at (0: the transaction's; `n` > 0: the session's, `n` times). A transaction's end
gives up its level-0 entries only; the connection's end gives up all of them. 6cw's rule that ends a holder idling while another waits for its key
ends it only if it is in a transaction (`25P03`, as before): a connection that holds a session's key between transactions is not idling in one, and
PostgreSQL does not end it either. A waiter then waits until the key is unlocked or its holder's connection ends.

**Where the answer comes from.** The table is the server's, and the statement is run by the engine: the server takes or gives up the key before the
statement runs (as 6cw takes a transaction's), and for `pg_advisory_unlock` it tells the run what to answer, in a slot of the evaluation's
context next to the clock's (6bp).

**Not in it.** `pg_try_advisory_lock` and `pg_try_advisory_xact_lock`, the shared forms (`_shared`), PostgreSQL's WARNING, and `pg_locks` (as before).

**Gate, written before the code** (`tests/engine_sidebyside.py`, in `fixed`, and `tests/engine_check.py` beside PostgreSQL):

1. Against PostgreSQL: lock, lock, unlock, unlock, unlock answers void, void, true, true, false; an xact-held key's unlock is false; a key locked in a
   transaction that rolls back is still held (its unlock is true); `pg_advisory_unlock_all()` answers void and the next unlock is false; a null key
   answers null.
2. Two connections: a session's key held by one is waited for by the other's `pg_advisory_lock` outside any transaction, and given at the first's
   unlock; at its connection's close; a transaction's lock waits for a session's key, and a session's lock for a transaction's key.
3. A holder of a session's key that idles past the limit, outside a transaction, while another waits, is **not** ended.
4. A key held twice is given only at the second unlock.

**Built.** In `src/serve.cho`: 6cw's table of keys takes a fifth int, the level (`session_entry`, `lock_take` with the level, `lock_give` for an unlock,
`locks_free` that gives up the transaction's keys, or the session's, or both); in `answer` the function asked for (`key[3]`) decides: an unlock gives up one
count and tells the run what to answer (`execd.unlock_answer`), `unlock_all` gives up the session's keys, a session's lock is taken whether a transaction is
open or not, and nothing is done in a failed transaction (the statement is refused there as every one is); `finish` gives up both levels; the rule that
ends an idle holder asks that it be in a transaction. In `src/drive.cho`, `advisory_op` (which function), `lock_word` (the words the server looks for), and
`reads_only` keeps only the transaction's lock waiting for a plain transaction: a session's lock waits only for its key, and an unlock for nothing (found by
the gate: a plain transaction waiting for a session's key while the unlock that would give it waited for the plain transaction, neither going on). In
`src/execd.cho`, `advisory` answers an unlock's boolean from the slot after the clock's, and `advisory_key` reads the arguments of a call of any name.

**Measured.** `tests/engine_sidebyside.py`, the four of the gate, all as PostgreSQL 16.15 answered them in `psql` (void, void, true, true, false; false for a
transaction's key; true after a rollback, then false; void for `unlock_all`, then false for both keys; null for a null key); the waits by both levels both
ways; a holder idling 3 s past a 1.5 s limit outside a transaction kept, and its key given at the second unlock, and at its connection's close.
`tests/engine_check.py` seeds 1 to 3, with 8 more fixed statements (locks of each kind of key, a parameter, a null, an unlock of a null, `unlock_all`)
and 5 refused beside PostgreSQL's outcome; `tests/engine_beside.py`, `tests/engine_wire.py`, `tests/engine_multi.py` as before. 10 mutants, all
killed (a session's key not taken, not counted, every count given up at once, an unlock answering true, a transaction's key unlockable as a session's,
a session's key given up with its transaction, `unlock_all` giving up nothing, an idle session's holder ended, an unlock waiting for a plain
transaction, an unlock answering a void); 6cw's five whose text moved re-anchored and killed, and 6cp's three.

## 6cy. A join in a subquery, a UNION in an `in`, and a subquery in a join's WHERE

*Design, written before the code. Asked for by the owner (30 Nov 2026: "then the subquery"), after 6cx left the sibling's server checks with one
refusal tagged `subquery`. What the engine refuses there, each alone, over tables `t(k, g)` and `u(k)`:*

| | the engine before this |
|---|---|
| `select b.k from t a join t b on a.g = b.g where a.k = 1`: a table joined with itself, even as the statement | `engine-unsupported` |
| `k in (select k from t where ... union select k from u where ...)` | `subquery` |
| a join whose WHERE holds `k in (select ...)`, or a `not exists (...)` that names the statement around it (6ci) | `engine-unsupported` |

A join of two different tables inside an `in` is answered already, and so is a `not exists` whose WHERE holds an OR (6cr).

**Why a table cannot meet itself.** The IR names a column by its table's name, never the alias (`docs/spec/ir.md` section 2, `Col table column`), so
two aliases of one table are one table to the evaluator. Giving the IR aliases changes its grammar, its verifiers and the ids of stored statements:
*not this* (a choice, stated). What this does instead is narrower, and exact where it applies.

**(a) What names no column is quiet in a join.** 6k runs a join only if every condition is *quiet*, so that no error comes from a row PostgreSQL
would not have reached: columns, constants, parameters, comparisons, AND, OR, NOT, IN, a cast to text. The driver writes a computed subquery as
casts of constants (`'7'::bigint`, 6ck) or `coalesce((y) in (...), false)` (6ci), which are not on that list. The rule gains two things: a part
of the condition that names no column is quiet whatever it is, because its value is the same for every row and an error computed from constants
alone is refused already (`src/eval.cho`: PostgreSQL folds constants when it plans); and `coalesce(...)` is quiet when what it is given is.

**(b) An `in` of SELECTs joined by UNION.** `y in (S1 union S2 ...)`, `union all` too, no `Si` naming the statement around it: each is computed as
6ck computes one, and the lists are put together. Exact: `in` asks whether a value is among them, so removing duplicates changes nothing, and a null
in any part is a null in the list. Each part has one column, all of one type (integers of two widths, which PostgreSQL widens, are refused here.
*Corrected by 6do: they are widened to `bigint`, as PostgreSQL widens them*); an empty part adds nothing, and all empty is 6ck's empty subquery.

**(c) A join of two tables in an `in`, a table with itself among them.** `y in (select a.c from t a join v b on a.x = b.z where ...)`: the item
names one of the two (`a`), the ON is one equality of a column of each, and each conjunct of the WHERE names one of them only. Computed in two
steps, each a SELECT of one table: `select distinct b.z from v b where <b's conjuncts>`, then `select a.c from t a where <a's conjuncts> and a.x
in (<those values>)`. Exact because the outer `in` asks only membership: the join gives `a.c` once for each `b` that meets it, the two steps once,
and `in` cannot tell. (A null `a.x` or `b.z` meets nothing either way; a null among `b`'s values makes the inner `in` null where it would be false,
which a WHERE drops as it drops false.) `inner join` is the same join; a `left` join, a third table, an item of both, an ON of more than one
equality, or a conjunct naming both, is refused as before. A part of (b) may be a join of (c). *(Corrected by 6do 1: each part of an `in`
is run first as the engine runs any SELECT, so a left join, a third table, an item of both, an ON of two conditions and a conjunct naming
both are answered now; this two-step form is what is tried after it.)*

**Gate, written before the code** (`tests/engine_check.py`, beside PostgreSQL 16, over `fc58` to `fc61`):

1. A table joined with itself in an `in`, by constant and by parameter; conjuncts on either side; nulls in the joined columns; no row meeting; `not in`.
2. `in (S1 union S2)` and `union all`: with nulls, an empty part, both empty; parts that are joins of (c).
3. An inner and a left join whose WHERE holds an `in (select ...)`, a correlated `not exists (...)`, and both under an OR; `coalesce` among the items.
4. The three in one statement, with ORDER BY, LIMIT and a parameter.
5. Refused, PostgreSQL's outcome beside each: an item of both tables, a third table, a left join inside the `in`, a conjunct naming both, a part
   of two columns, parts of integer and of text.

**Built.** In `src/execs.cho`, `quiet` lets a cast of constants through (`constant_end`: no column, nothing the server chooses, no call, so no
aggregate either; found by the gate, where a `count(*)` under a cast had been taken for a constant) and `coalesce` as quiet as what it is given. In
`src/subq.cho`, `in_list` cuts an `in`'s text at each UNION (and UNION ALL) of its own depth, runs each part (`part_run`), and writes the values that are
not null into a buffer of their own (`lst`); `join_plan` reads a join of two tables (its item, its tables and aliases, the ON, each conjunct's table by
`side_of`, which refuses a column whose table is not said) and `joined` writes and runs its two steps in a second buffer (`q2`). In `src/drive.cho`, 6ck's
branch takes its list from `in_list`. The gate found two more things the engine now answers, both by (a): an EXISTS among a RETURNING's items, which the driver
writes as a cast parameter (refused until now as "a parameter among the items of a RETURNING"), and a RETURNING's scalar subquery, computed before the
statement as PostgreSQL's sees the table before it; both are moved from the refused cases to the fixed ones, compared with PostgreSQL.

**Measured.** `tests/engine_check.py`, seeds 1 to 3: 24 more statements beside PostgreSQL 16.15 (8 of (c), 7 of (b), 4 of (a), 3 of RETURNING, and the three
in one statement twice, by parameter, with ORDER BY and LIMIT), and 13 more refused with PostgreSQL's outcome beside them (an item of both tables, a third
table, a left join and a conjunct of both inside the `in`, an ON of two equalities, a part of two columns, parts of integer and text and of two integer
widths, a column of the other table with its table not said, a column both have, a cast of a column in a join, an aggregate under a cast in a RETURNING,
two forms). `tests/engine_beside.py`, `engine_wire.py`, `engine_multi.py`, `engine_sidebyside.py` as before. 13 mutants, all killed (a cast of constants not
quiet, `coalesce` not quiet, a column or a call taken for a constant, a UNION not cut, UNION ALL taken for a part, parts of two types put together, a part's
null lost, either table's conjuncts dropped, no value of the other table taken for every value, the ON's sides swapped, a column whose table is not said
taken for either); 6k's of a cast to text and 6ck's of the values computed re-anchored and killed; one equivalent dropped with the check it held (a star
under a constant, which only a call holds).

## 6cz. Drivers on the engine: declared parameter types and binary parameters

*Design, written before the code. Asked for by the owner (30 Nov 2026: "do it"), after a measure of the Python drivers against the engine alone (no
proxy, no PostgreSQL), the same five steps for each (a table made, an insert by parameters, a select by parameter):*

| driver | what it sends (seen at a relay in front of PostgreSQL 16) | the engine |
|---|---|---|
| psycopg2 | text it has filled in itself: simple queries | answered |
| psycopg 3 | `Parse` declaring each parameter's type (an integer as `int2`, a text as unknown, 0); `Bind` with an integer in binary | `parameter-types` |
| pg8000 | `Parse` with no types, `Describe` of the statement, text values | `describe-statement` |
| asyncpg | `Parse` with no types, `Describe` of the statement, binary values and binary results | `describe-statement` |

Three pieces, in order: (1) declared types and binary parameters, this section, for psycopg 3; (2) the description of a statement, for pg8000; (3) binary
results, for asyncpg. Each is a section of its own, written before its code.

**Declared types are casts.** PostgreSQL gives a parameter whose type `Parse` declares that type, exactly as a cast `$n::type` would: the same type for
every use, the same operators chosen, the same errors. So the server writes the declaration into the statement's text when it keeps it: each `$n` outside a
string, a quoted name or a comment, whose declared type is one of the engine's (16 `boolean`, 20 `bigint`, 21 `smallint`, 23 `integer`, 25 `text`, 1114
`timestamp`, 1184 `timestamptz`), is followed by `::` and the type's name *(corrected while building: the design named `bytea` and `varchar` too, which
the engine has neither as a column nor as a cast, so a parameter of either would only have been refused later; they are refused here as `numeric` is)*. A type of 0 (and 705, unknown) declares nothing. Any
other type is refused as before (`parameter-types`). *(Corrected: the design read a `$` after a letter, a digit or `_` as part of a name, not a
parameter; the engine's lexer refuses a name with a `$` in it, so the distinction changed no answer and is not made.)*

**Binary values are turned into text.** A value `Bind` sends in binary is read by its parameter's type, which the cast says (`$n::name` in the kept
text), and written in the form the engine reads text in: `int2`, `int4` and `int8` as big-endian two's complement (their digits), `bool` one byte (`t`
or `f`), `text` the bytes themselves, `timestamp` and `timestamptz` microseconds since 2000-01-01 as an `int8` (the engine's own count, 6bp, written as
the engine writes a time, with no zone: it is read through the declared type's cast, and a time with none is UTC to the engine). A binary value of a parameter with no declared type, of a length its
type does not have, or of a time out of the engine's range, is refused (`binary-format`, as before). Results stay text: a binary result is (3).

**Gate, written before the code.**

1. `tests/engine_wire.py` *(as built, `tests/engine_drivers.py`)*, beside PostgreSQL: `Parse` with declared types, each of the seven *(nine as first
   written, see above)*, by text and by binary values (the least and greatest of each integer, a negative, a null, a quote and an empty text, a time
   before 2000 and after), the answers byte for byte as PostgreSQL's; a
   `$1` inside a string, a comment and a quoted name left alone; a declared type the engine has not (`numeric`) refused `parameter-types`; a binary value
   with no declared type, and an `int4` of three bytes, refused `binary-format`.
2. `tests/engine_drivers.py` (new): psycopg2 and psycopg 3 against the engine alone, each through a parametrised insert, `executemany`, a select by
   parameter, a transaction that commits and one that rolls back; their rows the same; pg8000 and asyncpg refused with their tags until (2) and (3).

**Also needed, found by the gate:** psycopg 3 sends `DEALLOCATE ALL` after every rollback. The server now answers `deallocate [prepare] all` in a Query
alone: the connection's named statements are forgotten (`DEALLOCATE ALL`), and in a failed transaction it is `25P02`, as every statement there is.
`deallocate` of one name is not answered (refused as before). And the engine described a `timestamp` and a `timestamptz` column as of no fixed size
(-1) where PostgreSQL says 8 (the test client's check of a description did not know the two types); corrected.

**Built.** In `src/wire.cho`: `declared` (the seven types), `types_known`, `typed` (the text kept with the casts written in), `param_oid` (a parameter's
type read back from its cast), `bind_types` and `bind_text` (each value's format, and a binary one as text), `deallocate_all`, the sizes of the two time
types. In `src/serve.cho`: `parse_message` keeps the typed text and refuses a type the engine has not; `bind_message` reads the format codes and turns
binary values into text; the Query of `deallocate all`. A `$` after a name is not looked for apart: the engine's lexer refuses a name with a `$` in it.

**Measured.** `tests/engine_drivers.py` (new, in the gate): beside PostgreSQL 16.15, 15 steps the same message for message (the seven types by binary
values at their ends, before and after 2000 and at the ends of the engine's time range, a null; by text; by name with binary and text mixed and a
type of 0; unknown, 705; a `$1` in a string, a comment and a quoted name; a declared bigint changing a sum's type; `deallocate all` and `deallocate prepare
all`, a named statement gone after it, `25P02` in a failed transaction); refused with their tags: `numeric` and `varchar` declared, a binary value of an
undeclared parameter, an `int4` of three and of five bytes, a boolean byte of 2, format codes of 2 for 3 values and of 3 for 1, a code of 2. The drivers:
psycopg 3 and psycopg2 against the engine alone, the same rows; pg8000 and asyncpg refused `describe-statement`. `tests/engine_wire.py` (its refused
Parse now declares `numeric`), `engine_multi.py` (the same), `engine_beside.py`, `engine_sidebyside.py` pass. 14 mutants (13 of `drivers:`, all killed;
one equivalent dropped with the distinction it held, a time's zone in the text of a binary value), and 2 older ones re-anchored.

## 6da. Drivers on the engine: the description of a statement

*Design, written before the code: 6cz's second piece, asked for by the owner (30 Nov 2026: "then go with describe for pg8000").*

**What pg8000 sends** (seen at a relay in front of PostgreSQL 16): for every statement, `Parse` (unnamed, no types) and `Sync`; then `Describe` of the
statement and `Sync`; then `Bind` (text values), `Execute` and `Sync`. It ignores the `ParameterDescription` it is sent (its handler does nothing) and
decodes the rows by the types of the `RowDescription`. The engine refuses the `Describe` (`describe-statement`, 6am): its columns are known when it has run.

**What the engine answers.** A `Describe` of a statement (the unnamed one, or one by name; `26000` if there is none) is answered with a
`ParameterDescription` and then:

- for a statement that only reads (6bs's test, `drive.reads_only`): it is **run once with every parameter null**, and its `RowDescription` sent, nothing
  else (no rows, no tag). A read writes nothing and is held to that (6bs), so running it changes nothing; its cost is paid twice (*a choice*: the engine
  has no other way to know an expression's type than to compute it);
- for a statement that may answer rows but is not such a read (a SELECT that draws from a counter, calls one of the engine's functions or an advisory
  lock's, a SELECT INTO) and for any statement with a `returning`: refused, `describe-statement`, as now (running it would write);
- for any other statement (an INSERT, UPDATE or DELETE without `returning`, a definition, BEGIN, COMMIT, ROLLBACK): `NoData`, without running it.

**The parameters' types.** `ParameterDescription` gives each `$n` (up to the highest the text names) the type its cast or its declaration (6cz) gives it,
and `text` (25) to one with neither. *A difference, stated:* PostgreSQL infers a type from where the parameter stands (`k = $1` is the column's type); the
engine does not, here. pg8000 does not read this message; a driver that does (asyncpg) is 6cz's third piece.

**In a failed transaction** the run is refused as any statement there is (`25P02`), as PostgreSQL refuses a `Describe` of a statement that returns rows.

**Gate, written before the code** (`tests/engine_drivers.py`, beside PostgreSQL where the answer is PostgreSQL's):

1. `Parse`, `Describe` of the statement, `Sync`, for a SELECT with and without parameters, by name and unnamed, over a join, with an expression and a
   null and a cast: the `RowDescription` (names and types) as PostgreSQL's; an INSERT, an UPDATE, a DELETE, a CREATE TABLE, a BEGIN: `NoData` as
   PostgreSQL's; the rows of the table the same afterwards (nothing ran).
2. Refused `describe-statement`: an INSERT with `returning`, a SELECT of `nextval`, of `pg_advisory_unlock_all()`; `26000` for a name that is not there.
3. pg8000 against the engine alone: a table made, a parametrised insert, a select by parameter, a transaction that commits and one that rolls back, its rows
   those of psycopg 3; asyncpg still refused.

**Built.** First a move, by concern: `src/serve.cho` was 32 lines under its ceiling, so the extended protocol's messages (Parse, Bind, a portal's
Describe, Close, and the layout of what a connection keeps) went to `src/messages.cho`, unchanged; `serve.cho` is 1,797 lines with this. Then: in
`src/wire.cho`, `param_count`, `parameter_description` and `rows_kind` (a first word that may answer rows; any `returning`); in `src/serve.cho`,
`describe_statement`, which answers or refuses as above and runs a read through `answer` in a fourth mode (4: its description alone, no rows, no tag).

**Measured.** `tests/engine_drivers.py`: a Describe of ten statements beside PostgreSQL 16.15, the same messages and the same columns (a select by
parameter, one with an expression, a null and a cast, a join of two tables, aggregates, one by a declared type; NoData for an insert, an update, a delete,
a definition, a begin), one by name, `26000` for a name not there, `25P02` in a failed transaction as PostgreSQL's; the parameters described as `bigint`
by a cast, `boolean` by a declaration and `text` with neither; the tables the same after them (nothing ran); refused `describe-statement`: a `returning`, a
select of `nextval`, of `pg_advisory_unlock_all()`, of `pg_advisory_lock($1)`, a `$65`, `values`, `show`. **pg8000 against the engine alone**: a table, a
parametrised insert, a transaction rolled back, a select by parameter, its rows those of psycopg 3 and psycopg2. asyncpg gets past the description and
stops where this section said it would: it reads the parameters' types, and `text` is not an integer's. 10 mutants, all killed; 10 of the older ones moved
with their code to `src/messages.cho`, 3 re-anchored.

## 6db. A commit's signing key, derived once

*Asked for by the owner (30 Nov 2026: "do the speed step 1 first"), the first of the steps that would bring a commit's cost nearer PostgreSQL's. A change
of no behaviour: every byte of the log is the same; written beside the code, which is three places, and held by the verifiers and a measure.*

**What was measured.** `scripts/measure_commit.py build/engine` (new: 300 inserts, each its own transaction, one client, a server with a signing key and one
without): 0.65 ms a commit without the log, **5.55 to 5.83 ms** with it (three runs). `std.ed25519` (the compiler's `tests/programs/ed25519_bench.cho`, 200
rounds): `sign` 3.27 ms a call, `sign_with_public` 1.64 ms. A commit derived the public key from the seed **twice**: once inside `sign`, and again in
`facts.seal` to compare it with the log's key; together about 3.2 ms of the 5.5.

**The change.** The server derives the public key once, when it starts (`proxy/engine.cho`), and keeps it beside the seed (`serve.g_pub`); `facts.seal` is
given both (64 bytes) and signs with `sign_with_public`, and takes the log's key from them. Given 32 bytes (the test program, the soak) it derives as before.

**Measured after.** The same script: 0.64 to 0.76 ms without the log, **2.60 to 2.77 ms** with it: a commit about twice as fast. What is left of the log's
cost: one signature (1.6 ms) and about 0.4 ms of encoding, hashing and the log's entries in the tree. The next steps (a faster `std.ed25519`, fewer
syncs, commits that share one) are each a section of their own when they are taken.

**Held by.** The three verifiers over every log the server tests make (`tests/engine_wire.py`), which refuse a commit signed under any key but the
log's; 2 mutants (the public key taken from the wrong bytes of the 64; the seed given as the public key), both killed. That `sign_with_public` is used
at all is not a behaviour: a mutant back to `sign` is equivalent, and only the measure tells them apart (a smoke run of it is in the gate).

## 6dc. Branches on the engine's server: fork, serve, merge (design)

*Design, written before the code. Asked for by the owner (30 Nov 2026: "then fork and merge"). The proxy has them (`docs/m2-branches.md` D1 to D42); the
engine's page file and test program have a fork (6o: a copied slot) and `AS OF`; its server serves one branch, `main`, and its log names no other. What a
client sees is to be the proxy's; how it is done is the engine's.*

**What a client sees (the proxy's, unchanged).**

- `select cancho_fork('<name>')`, outside a transaction, under a token that grants `call cancho_fork`: the connection's branch is forked as `<name>`
  (a name not taken; 1 to 63 bytes of `[a-z0-9_]`). The answer is one row, the new branch's name. (D2, D3.)
- The database a client logs in to is its branch; a name that is no branch is `3D000` (`login-branch-unknown`), one the token does not allow is as now.
  (D1, D3.)
- `select cancho_merge('<source>')`, outside a transaction, on the target branch: a three-way merge by key (D34); any conflict aborts it (`40001`,
  `merge-conflict`, naming up to ten keys and their tables); a schema that differs is `merge-schema-differs`; the token needs `call cancho_merge` and `write`
  on every table of the target (D38); one commit with two parents. (D34 to D40.)
- The log is one log of chains (D4, `spec/commit.md` section 6): a branch's first commit has `seq` 0 and one parent, the commit it was forked at.

**How the engine does it.**

1. *A branch is a slot.* The page file has 16 root slots, kept together in each superblock (M3a), so a commit that touches two of them is still one
   superblock write. Slot 0 is `main`. A fork takes the first empty slot and gives it the connection's branch's tree: **O(1)**, the tree shared page for page
   (6o). At most 15 branches; a fork beyond is `53400` (`branch-limit`), and a branch is not deleted in this section.
2. *A branch knows its name and its fork point*: an entry of the catalog (log space, kind 16; `branch_key`) in its own tree, written by the fork in the new tree:
   the name, the source branch's name, and the fork point (the source's last commit id, its state, its `seq`). `main` has none.
3. *Its chain starts at the fork.* The fork resets the new tree's head (log space, kind 4) to `seq` 0, the fork point as the only parent and its state as
   the parent state; `facts.seal` writes the branch's name, not `main`. Nothing is written to the log by the fork itself (*a choice*: the proxy's fork
   appends a first commit, D2; here the branch's first commit is its first write, whose parent says where it came from, as `spec/commit.md` allows).
4. *One log, read out in an order the verifier accepts.* Each branch's records stay in its own tree, keyed by its `seq` (6as); a forked tree carries the
   source's records up to the fork point, which are not its own. `logexport ... log` reads every branch and writes **a linearisation of the commit graph**:
   a commit after its parents, a branch's commits in `seq` order. Any such order verifies (section 6 of the spec asks only that a parent be earlier).
5. *An erase while there is more than one branch is refused* (`erase-branches`, stage A): a fork shares its source's pages, so a row erased on one branch
   is still in the file through the other; erasing on every branch is a later section.
6. *Serving a branch.* A connection has a slot; every place the server uses `roots[0]` for "the branch" uses the connection's slot. A plain transaction
   still has the whole database to itself (6aq), whatever branch it is on (*a choice*: simpler, and it keeps every rule of 6aq to 6cx as it is).
7. *Merge* (stage B): the base is the nearest common ancestor of the two tips (the fork point, or the last merge); the base's rows are read `AS OF` it in
   the target's tree (the history is in the tree, so it is there). For each table, by key: source unchanged since the base, the target's row stays; target
   unchanged, the source's row (or its absence) is applied; both the same, nothing; else a conflict. All tables are judged before anything is applied. The
   rows are applied by the engine's own writes, so the commit's facts are what was applied, and its record has two parents, the target's tip and the
   source's.

**Stages.** **A**, this section's first PR: fork, serving a branch, the branch's chain, the export. **B**, the second: merge.

**Gate, written before the code.**

- *A:* `tests/engine_branches.py` (new): a fork from `main` and from a branch; writes on each, the other unchanged; a login to each, to a name that is no
  branch (`3D000`), and with a token whose branch pattern does not allow it; `AS OF` on a branch, at a commit before the fork and after; a fork in a
  transaction refused; a sixteenth branch refused; an erase with two branches refused; a restart (the branches are there, with their names); the log exported and verified by the three
  verifiers at L1 and L2, `branches=N`; a crash between the fork and the next commit (the fork is durable, or it is not there; never half).
- *B:* an oracle as D41: random writes on two branches, a Python reference of the three-way merge over the rows, compared with the target after the merge,
  every key; conflicts named and the target unchanged and no commit; the commit's two parents verified; `merge-schema-differs`; the token's `write`;
  a merge raced by a commit on either side.
- Mutants on each rule.

**As built (stage A).** `src/branches.cho` (new: the table of names in the server's globals, `fork_name`, `fork_tree`), the branch entry
(`tables.branch_key`, kind 16 of the log space: kind 13 was taken), `facts.seal` naming the branch and numbering its records after its base, and in
`src/serve.cho` a connection's slot (`st[28]`) wherever the server had used `roots[0]`, the login's database as the branch, and `fork_step`.
`logexport ... log` writes every branch's own records; with merges (6dd) it writes them in rounds, each record after its parents.

- *Measured:* `python3 tests/engine_branches.py build/engine build/enginecheck` passes all its checks: the forks, the refusals (an empty name and one
  of 64 bytes among them), a branch of a branch and one of a branch with no commit of its own, the logins, `AS OF` before and after a fork, a restart, a
  server killed right after a fork, and the log of four, then five, branches verified by the three verifiers at L1 and L2.
- *Found by a mutant:* a fork of a branch that has no commit of its own numbered the new branch's records after a place no record was at, and nothing
  noticed (the place is only ever read as a number). The export now checks that the fork point's record is where the entry says; the mutant is killed.
- *Mutants:* 15 on the rules (`MUTANT_ONLY="branches: " python3 tests/mutants.py wire`), 3 on the export (`"export: branches"`), all killed.

## 6dd. Merge on the engine's server (design, 6dc stage B)

*Design, written before the code. Asked for by the owner (30 Nov 2026: "go ahead with the merge"). What a client sees is the proxy's (`docs/m2-branches.md`
D34 to D41, M2e-2); how it is found and applied is the engine's, and where the two differ it is said here.*

**What a client sees.** `select cancho_merge('<source>')`, simple protocol, outside a transaction, on the target branch (the connection's). The answer is
one row, one column `cancho_merge`: how many keys it applied. The commit is on the target, with **two parents**, the target's tip and the source's tip in
that order; its `state` is the chain over both parents' states (`spec/state.md` section 4); its statement is the call, its effect `call cancho_merge`;
its `changes` are the facts of the rows it applied. The rule is D34: for every table, by key, over the row's image (its values; the salts of 6ag are not
compared): the source unchanged since the base, the target's row stays; the target unchanged, the source's row (or its absence) is taken; both changed to
the same image, nothing; else a conflict. Every table is judged before anything is applied.

**Refusals,** each with its tag: `merge-malformed` (the statement is the call and not of its shape: one quoted name of 1 to 63 bytes of `[a-z0-9_]`; the
proxy's `merge-bad-name` is this one here, as the fork's is), `merge-in-transaction` (25001), the call not granted (42501, as the fork's),
`merge-unknown-branch` (3D000), `merge-same-branch` (55000), `merge-denied` (42501: the token may not write every table of the target, D38),
`merge-no-base` (55000), `merge-schema-differs` (55000), `merge-conflict` (40001, naming up to ten keys as `<table> <key>`), `merge-constraint` (23505 a
unique value, 23503 a reference), `merge-beside-transaction` (25001: a transaction beside the others is open, as for an erase, 6bv) *(corrected: not
built, and not needed: a merge is a statement that writes, and a transaction beside the others that commits after it is put on the branch by 6bw's rule,
which holds each key it wrote to what the branch held when it began, the merge's writes included; an erase is refused there only because of the sweep it
makes)*. A refused merge leaves the target as it was and the log without a commit. *Departures from the proxy, choices:* a merge that has nothing to take (the source has no commit
since the base) answers 0 and makes no commit, where the proxy makes one with no facts; `merge-raced` cannot happen, since the server runs one statement
at a time.

**The base.** The proxy walks the commit graph it rebuilt from the log (D35). The engine keeps, instead, what it needs where it needs it:

1. *A merge leaves a note in the target's tree* (log space, kind 17, `merged_key(<source's name>)`): the source tip it took (its `seq`, id) and when (the
   page file's commit number, which only grows). That tip is an ancestor of both branches from then on.
2. *The candidates* for a merge of S into T: T's note for S and S's note for T (each a commit both have as an ancestor: the one merged and, through the
   merge's second parent, the other), and the two fork points, S's and T's, where a fork point counts only if the other branch's history has it (its
   `AS OF` key is in that tree: then it is an ancestor of both).
3. *The nearest:* a note before a fork point (each was made after both branches existed), and of two notes the later; of two fork points the one with the
   later transaction in T's tree. Between one pair of branches merged back and forth this is the nearest common ancestor (each merge's source tip descends
   from the tip the merge before it took). Through a third branch it can be an older common ancestor than the graph's nearest: then more keys are judged
   as changed on both sides, and the merge refuses more (a conflict where the proxy would take one side), or, where a side changed a row and changed it back,
   takes the other side's change. Said, not solved.
4. *No candidate:* `merge-no-base`. The base's rows are its tree as of it (`facts.as_of`), in whichever of the two trees has its `AS OF` key (the source's
   first). A history trimmed past it (6bb) is `merge-no-base` too.

**Schemas.** The base, the target and the source must hold the same schema (the hash of 6bc): `merge-schema-differs` if not (*a choice*, stricter than
the proxy's, which compares tables and columns: a table's number is the tree's, and two trees that made the same table apart may number it apart).

**Applying.** The keys the source changed since the base are found by walking each table's rows in the base and in the source side by side (the
catalog's tables, by number: indexes, references and the log space are not rows). They are noted in a tree of keys of the shape `merge.onto` reads (6bw),
and `merge.branch` (new, beside `onto`) does D34 over them: a pass that judges every key (the target against the base, then against the source), counting
conflicts and naming the first ten; then a pass that puts the source's row, bytes and salts as they are, or takes the key out, as `onto` does (the record
of what the key held, 6n; the indexes, 6bo; a unique value another row of the target holds: `merge-constraint`, 23505) *(corrected: a row is put as an
update puts it, through `exec.row_put` and `exec.row_del`, with its fact (`exec.change`): the key's salt kept and a new salt for the row, 6ag. A copy of
the source's bytes would have left the merge without facts, which `onto` never needed (its transaction's statements made them), and the rows are judged by
their images, so their salts need not agree)*. Then each reference (6ca) whose
table or whose table referenced the merge changed is held over the whole result: every row of the referencing table must find its key, or the merge is
`merge-constraint` (23503) *(corrected: every reference of every table of the result is held, changed or not: simpler, and linear in the referencing
tables as the walk is in all of them)*. *A departure:* PostgreSQL would cascade a delete the source made into the target's rows that reference it (`on delete
cascade`); here that is refused.

**The commit.** The merge runs as a statement of its own: the connection's transaction number, the writes noted as any statement's (`exec.remember`), the
call kept as its statement (`exec.stmt_add`, as the erase's is), and `session.close` makes the commit. Two things are added to the tree before it does:
the note of rule 1, and the second parent (kind 18, `parent_key`: the source tip's id and state), which `facts.seal` reads, uses and takes out.
Sequences are not merged (D39): a counter keeps the target's value.

**The log, read out.** With merges a branch's commit can have a parent on a branch that the export writes later. `logexport ... log` writes in rounds: each
branch's records in order, as far as each one's parents are written, until all are (*a branch's first commit and a merge are the only records with a
parent on another branch*); a round that writes nothing with records left is `damaged`.

**Cost,** to be measured: the walk is linear in the rows of every table of the base and the source (as the proxy's join); the references held are linear
in the referencing tables. A structural walk that skips the pages both trees share would make it linear in what changed: not in this section.

**Gate, written before the code** (`tests/engine_merge.py`, new):

- *The oracle* (D41's, on the engine): random inserts, updates and deletes on `main` and on a fork, on three tables (one with a unique index, one with a
  reference), then a merge; a Python reference of D34 over the rows read from the three (the base read `AS OF` the fork point) decides conflict or result;
  the engine must refuse exactly where it does, naming its keys, leave the target and the log as they were, and else hold its result, row for row. Seeds.
- *Fixed:* the commit's two parents and its effect; a second merge of the same branch (its base is the first merge's source tip: a row the first merge
  took and the target changed since is the target's, no conflict); a merge the other way (the source's rows and the target's); a merge between two
  branches forked from `main` (the earlier fork point is the base); `merge-no-base` (a branch of a branch, merged into `main`, which has neither fork point);
  each refusal of the list above; a token that may not write every table; a unique value and a reference broken by the merge (`merge-constraint`); a
  restart and a merge after it (the notes are in the trees); the log of forks and merges verified by the three verifiers at L1 and L2, `branches=N`.
- Mutants on each rule.

**As built.** `merge.changed`, `merge.branch`, `merge.references_hold` (`src/merge.cho`, beside 6bw's `onto`), `refs.holds`, the base and the statement
in `src/branches.cho` (`merge_base`, `merge_check`, `merge_into`, `merge_refusal`), the second parent in `facts.seal`, two keys of the log space
(`merged_key`, kind 17; `parent_key`, kind 18), and in `answer` (`src/serve.cho`) the call run as the engine's own writes. A merge that applies nothing
is still a commit, as the proxy's is: `exec.stmts_define` counts the call as it counts an erase. `logexport ... log` writes the commit graph in rounds
(`put_graph`); the export of `main` alone from a commit (`log UPTO FROM`) is unchanged, and the walk of the branches it had replaced is gone.

- *The oracle agreed on every trial:* `python3 tests/engine_merge.py build/engine build/enginecheck 60 SEED` at seeds 1 and 2: 120 merges, of them 15
  conflicts (each naming the keys the reference names, in its words), 6 unique values taken, 2 references broken, 71 merged row for row, 26 with
  nothing to take; every refused one left the target and its last commit as they were.
- *Fixed:* the commit's two parents (the target's tip, the source's), its effect `call cancho_merge`, its `state` the chain over both parents' states
  (recomputed with `tools/state.py`), its facts one for each key taken; a second merge of the same branch on the first one's note; the other way; two
  branches forked from `main` at different commits (the earlier fork point, and the later commits of `main` the second one has are taken as its
  changes, as they are); `merge-no-base`; each refusal; a restart and two merges after it; the log of forks and merges verified by the three verifiers
  at L1 and L2 before and after the restart.
- *Two of my test's expectations were wrong, the engine right:* a branch that had merged a sibling forked later held that sibling's view of `main`, so a
  row it then changed was its change alone, not a conflict; and `cancho_last_commit()` counts a branch's commits, one more than the last `seq`.
- *Found while building:* a byte count one too long for a constant message read past it and stopped the server (the language's bounds check, not a
  wrong answer); the test's second merge found it.
- *Measured* (`python3 scripts/measure_merge.py build/engine ROWS CHANGED`, three servers each, the commit signed and synced): 100 changed rows of
  2,000: 30 to 45 ms; 100 of 20,000: 228 to 241 ms; 1,000 of 20,000: 301 to 388 ms. Linear in the table, as said: about 11 ms for each thousand rows
  walked, and a small part for the rows taken. The structural walk that would skip the pages both trees share is what would make it linear in what changed.
- *Mutants:* 24 on the rules (`MUTANT_ONLY="merge: " python3 tests/mutants.py wire`) and 2 on the export's order (`"export: merge"`), all killed; the
  export's damaged-record mutant re-anchored on the graph's walk. Five survived the first run and each was answered by a case of the test: the facts of
  the rows taken counted (two), the later of two notes, the later of two fork points, and a fork point the target has not (that mutant, as first written,
  changed nothing and was rewritten).

## 6de. The agent keeps its key: a login by challenge, and commits the agent attests (design)

*Design, written before the code. Asked for by the owner (1 Dec 2026, "go-ahead", on the step `docs/comparison.md` section 5
names first). Nothing here is built.*

**What is missing.** A client logs in with its token and the 32-byte seed of the token's last key (`src/login.cho`), so the
server learns the key: it could append blocks to the token and make commits in the agent's name, and L2 would accept them,
because L2 checks the token's chain and grants, "not who presented it" (`docs/spec/token.md` section 1). Every guarantee of
`docs/comparison.md` section 3 therefore holds against the agent and not against the server's operator.

**The aim.** The agent's key never leaves the agent, and every commit made in its name carries its own signature, which a
verifier checks without the server. A commit that has no such signature is visible as one: the server can still make
commits, but no longer *as* the agent.

**Two pieces, in stages.**

1. *A login by challenge (stage 1).* The server proves nothing new; the client proves it holds the last key without sending
   it, through PostgreSQL's SASL exchange, with a mechanism of Cancho DB's own, `CANCHO-ED25519`:
   - the client asks for it with a startup parameter, `cancho.attest` = `1`; the server answers `AuthenticationSASL`
     naming the mechanism (without the parameter, the password login of today is unchanged);
   - `SASLInitialResponse`: the token, its bytes as stored (`docs/spec/token.md` section 1);
   - `AuthenticationSASLContinue`: a fresh 32-byte nonce and the log's public key;
   - `SASLResponse`: the Ed25519 signature, by the token's last key, over
     `"cancho-db/login/v1" || 0x00 || nonce || log key || database`;
   - the checks are those of a login today (chain, revocation, expiry, principal, branch pattern), and the signature in
     place of the seed: `login-bad-proof` if it does not verify. A nonce is used once.
   *A choice:* the operator may refuse the seed login altogether (a server option), so that no client can hand its key over
   by mistake.
2. *Commits the agent attests (stage 1).* After each commit made in a session that logged in by challenge, the server sends
   the commit's record, before the statement's answer, as a `ParameterStatus` message named `cancho_commit` whose value is
   the record in hexadecimal. `ParameterStatus` is a message a server may send at any time and a driver keeps or ignores.
   The client checks what it can, and if all of it holds it sends back a message of Cancho DB's own (`'a'`, an
   *attestation*): the Ed25519 signature, by the token's last key, over
   `"cancho-db/attest/v1" || 0x00 || commit id`. What the client checks before it signs:
   - the record decodes, and its `token` is the id of its own token, its `principal` its own, its `branch` the one it
     logged in to;
   - its `time` within 30 seconds of the client's clock (`docs/comparison.md` section 4.2: an attested commit's time is
     bounded by the client too);
   - its `seq` greater than that of the last commit the client attested on that branch (an attestation is never asked twice
     for one place in the chain; commits of other sessions between the agent's own are expected, and each carries its own
     author's attestation, or none);
   - its `statements` number as many as the statements the client sent since its last commit *(corrected: no more than the client sent since the last
     commit it attested. How many statements a commit names depends on rules the client does not reproduce, the statements of an implicit
     transaction among them; a server that adds one is still caught)*;
   - its effects are allowed by the client's own token (the server checked them already; the client does not trust that).

   The server keeps the attestation in the tree (a kept item of a new kind, under the commit's id) and `logexport ...
   attest` writes the store *(as built: the record sent is the whole record, with the server's signature, which the client checks under the log key
   the server named at the login; the server takes an attestation only from a session that logged in by challenge, checks that its commit is one of
   the branch's and that the signature is by the token's last key (`attest-malformed`, `attest-unknown-commit`, `attest-bad-signature`, each ending
   the connection), keeps up to 16 (`attest-too-many`), and writes them, kind 9, when the session is idle and no other connection's transaction holds
   the database, with a commit of the page file)*. A client that finds anything wrong attests nothing and says why on its side; the commit stays,
   unattested, and the verifier shows it.

**Detection, not prevention (a choice).** The commit is durable before it is attested, so an attestation never holds a commit
back, and the engine needs no new waiting state. The alternative, the server waiting for the attestation before the commit is
made, prevents an unattested commit from being visible at all; it costs a round trip in every commit and a statement parked
as 6cw parks a lock's waiter. It is left for later, if detection proves too weak.

**What L2 checks, in addition** (`docs/spec/token.md`, a new section, and the three verifiers):

- `--attest FILE`: a store, magic `CHODBAT1`, of entries (commit id, signature) *(as built: each entry a `u32` length, 96, and the bytes; a store
  shorter than its magic or cut in an entry is `attest-truncated`, another magic `attest-bad-magic`, an entry not of 96 bytes `attest-bad-encoding`;
  `docs/spec/token.md` section 9)*. An entry whose signature does not verify
  under the last key of the token of the commit it names: `attest-bad-signature`; an entry for no commit of the log:
  `attest-unknown-commit`.
- `--require-attest`: every commit must have a valid entry: the first that has none is `commit-unattested`. Without it the
  verdict counts them: `ok ... attested=N`.

**What it proves, and what it does not.** With `--require-attest`, every commit in the log was seen and accepted by the
holder of its token's last key: the server cannot make a commit in the agent's name, nor shift an attested commit's time by
more than 30 seconds, without a commit the verifier refuses. It does not prove that the
server ran the agent's statements faithfully, or that the commit's `changes` are what they did: the client checks the number
of statements, not which, because a statement's id hashes its lowered IR and a salted hash of its constants
(`docs/spec/ir.md` section 8), which the client cannot recompute without the schema and the salt. *Stage 2* closes that:
the client asks for the schema text whose hash the record names (`schema`, 6bc), lowers its own statements with the same
code as the server, and compares the ids. That needs the lowering as a library the client can run, so it is a section of
its own.

**Where the client side lives.** Drivers know neither the mechanism nor the attestation, so they talk, unchanged, to a small
**sidecar** on the agent's own machine: it holds the token and its key, logs in by challenge, relays the driver's messages,
and attests. Stage 1's sidecar is `tools/sidecar.py` (the verifiers' language, with `cryptography`); one in cancho, built
from the same modules as the server, comes with stage 2 *(corrected: the sidecar was written in cancho from the start,
`proxy/sidecar.cho`, and `tools/sidecar.py` was removed before this part merged; see As built)*. The sidecar listens only on the agent's machine, so the key's
boundary is that machine.

**Merges and the owner.** A merge is a commit like any other: its record goes to the session that merged, whose sidecar
attests it. An owner who merges with a seed login makes commits that are unattested, and the verifier says so.

**Gate, written before the code** (`tests/engine_attest.py`, new, through the sidecar and around it):

- a login by challenge: the password carries no seed (the test reads what crossed the wire); a wrong signature, a signature
  over another nonce, a nonce used twice, a token whose chain does not verify: each refused with its tag; without the
  startup parameter the seed login is unchanged, and refused when the server is told to refuse it;
- every commit of a session through the sidecar attested; the log, its tokens, statements and attestations verified by the
  three verifiers with `--require-attest`;
- an attestation dropped: `commit-unattested`; one altered: `attest-bad-signature`; one copied onto another commit:
  `attest-bad-signature`; one for no commit: `attest-unknown-commit`;
- a commit the server makes in the agent's name (the test logs in with the seed, as a server that kept it could):
  `commit-unattested`;
- a record changed in flight (a shim between the server and the sidecar): another token, branch, time out of the window, a
  `seq` not after the last attested, one statement too many: the sidecar attests none of them, and each commit is
  `commit-unattested`;
- a merge through the sidecar, attested;
- *measured:* a commit with and without the attestation (`scripts/measure_commit.py`, a sidecar variant), one client;
- vectors for the new store and rules, run by the three verifiers; mutants on each rule, the server's and the verifiers'.

**As built (the login by challenge).** `src/challenge.cho` (the startup parameter, the SASL messages, what is signed, the signature
judged), `login.check_signed` beside `login.check` (the two share every rule after the proof: `after_proof`), and in `src/serve.cho`
two states of a login's own (4: the token is awaited; 5: the signature is) and the end both kinds of login share (`admit`). The
nonce is 32 bytes of the salts' generator (`exec.fresh`, 6ag: SHA-256 of a seed read from the system, never kept, and a counter),
asked for afresh at each login. The engine takes `logins=challenge` to refuse the password that carries the key. To keep
`src/serve.cho` under 2,000 lines, the fork's step (6dc) moved to `src/branches.cho`, unchanged.

- *Measured:* `python3 tests/engine_challenge.py build/engine build/enginecheck` passes all its checks: a login by challenge
  (after `AuthenticationSASLFinal`), no seed in the bytes the client sent, the mechanism, nonce and log key the server names,
  writes committed under the token and verified at L2 by the three verifiers, two logins asked two nonces; eleven refusals, each
  with its tag (another key, another nonce, a replayed signature, another database, a response not 64 bytes, two other
  mechanisms, one of the same length, a broken chain, an expired token, a branch the token does not allow, a database that is no branch); a message
  that is no SASL response (`08P01`); a parameter other than `1` (the password login); the password login as it was; and a
  server told `logins=challenge` refusing it (`28000 login-challenge-required`) and taking the challenge.
- *Mutants:* 13 on the rules (`MUTANT_ONLY="challenge: " python3 tests/mutants.py wire`), all killed, with those of the fork
  re-anchored where its step moved.
- *Not yet:* the attestations (the second piece of this section) and the sidecar.

**As built (commits the agent attests).** `src/attest.cho` (the record sent, an attestation checked, kept and written), the
connection's flag (`st[29]`) and its queue in the arena (`layout.pending_at()`), in `src/serve.cho` the record written before the answer
(and taken back if the commit is not made) and the message `'a'`; an implicit transaction's record kept by `quiet`, whose answer is
otherwise dropped; `logexport ... attest` and a `usage` line for them; `tools/verify.py --attest FILE [--require-attest]`; and
the sidecar, `proxy/sidecar.cho` (`build/sidecar LISTEN_PORT SERVER_HOST SERVER_PORT PASSWORD_FILE`: it listens on
127.0.0.1 only, keeps eight driver connections at once with one poller, and splits statements with the server's own
`src/cut.cho`, which the move gave a file of its own so the sidecar does not take in the engine). Its reach is pinned in
`tests/authority.sh`. To make room, the server's layout (the indices of its globals, a connection's state and buffers) moved, unchanged, to
`src/layout.cho`, and the mutants that named it were re-anchored.

- *Measured:* `python3 tests/engine_attest.py build/engine build/enginecheck` passes: through the sidecar, statements one at a time and two in
  one Query, a transaction, twenty commits more than the server's queue holds, a fork, a write on the branch and a merge, every commit attested
  and the log verified with `--require-attest`; the store altered six ways, each with its tag; a commit made with the seed in the agent's name
  `commit-unattested`; a record changed between the server and the sidecar seven ways (re-signed with the log key, but for one), none attested
  and each reason the sidecar's; the server's four refusals; an attestation sent in the client's own transaction, and one while another
  connection's transaction holds the database, each written after and kept; no record sent to a session that logged in with the password.
- *Measured, the cost* (`python3 scripts/measure_commit.py build/engine 300`, 300 single-row commits, three runs, nothing else running):
  3.13 to 3.30 ms each with the password, 13.26 to 14.06 ms through the sidecar. *(Corrected: this line gave 8.72 to 10.04 ms, measured
  through `tools/sidecar.py` by `scripts/measure_attest.py`, both removed; the sidecar in cancho first measured 15.97 to 16.75 ms, signing
  with `ed25519.sign`, which derives the public key at each signature, and now derives it once, as the engine does since 6db.)* The difference
  is three signature operations of `std.ed25519` for each commit: the sidecar verifies the record (4.1 ms) and signs it (2.0 ms), and the server
  verifies the attestation (4.1 ms) (200 of each, timed by a small cancho program over `std.ed25519` alone: 392 ms to sign, 816 ms to
  verify); then a second sync of the page file. A faster `std.ed25519` is the compiler's work, not this repository's *(and it was done,
  cancho#943: through the sidecar 3.63 to 4.16 ms against 1.84 to 2.29 with the password, 6dg)*; writing the attestations
  with the next commit would save the sync.
- *Mutants:* 11 on the server's rules (`MUTANT_ONLY="attest: " python3 tests/mutants.py wire`), 1 on the export, and 12 on the
  sidecar's checks (`python3 tests/mutants.py sidecar`), all killed.
- *Not yet:* the cancho and Go verifiers' `--attest` and its vectors (the next part: until then only `tools/verify.py` reads the store);
  attestations a connection holds when it closes are lost if another
  transaction held the database until then (the commit is then `commit-unattested`, never wrongly attested).

## 6df. The SQL a client needs next (a plan; measured before anything is built)

*The owner asked (1 Dec 2026) for the SQL to be extended until `cancho-ota` is covered. Its repository is private, so what is written
here of it is counts and refusal tags only (6bx's rule); which of its statements need which feature is kept with it, not here.*

**Two measures.** (a) Its statements one at a time (`scripts/measure_client.py`, its commit feb14de, the engine at fa5597b): 49 of 49
migration statements run, and 89 of 134 queries (78 at 6cl); 11 more are stopped only by a constraint on the measure's placeholder
values. Refused: 8 `subquery`, 8 `engine-unsupported`, 6 `syntax`, 6 `reserved-word`, 2 `insert-select`, 2 `unsupported-statement`,
1 `unknown-table`, 1 `nondeterministic`; 7 of the refused are strings it completes at run time, which a static measure cannot judge. *(Measured again with 6di built, the same
client commit: 49 of 49 migration statements, **96 of 134 queries**, 12 more stopped only by a placeholder's constraint; refused: 8 `subquery`,
8 `engine-unsupported`, 2 `syntax`, 2 `reserved-word`, 2 `insert-select`, 2 `unsupported-statement`, 1 `unknown-table`, 1
`nondeterministic`. The end-to-end check: 1,599 of 1,599, as after 6dh.)* *(And with 6dj built: **98 of 134**, 12 stopped by a placeholder's constraint; refused: 12
`engine-unsupported`, 3 `subquery`, 2 `syntax`, 2 `insert-select`, 2 `unsupported-statement`, 1 `reserved-word`, 1 `unknown-table`, 1
`nondeterministic`: most of the statements no longer refused `subquery` are now refused for something further in them. The end-to-end check:
1,599 of 1,599.)* *(And with 6dk built: **103 of 134**, 13 stopped by a placeholder's constraint; refused: 11
`engine-unsupported`, 3 `subquery`, 2 `syntax`, 1 `reserved-word`, 1 `unknown-table`; none is refused `insert-select`,
`unsupported-statement` or `nondeterministic` any more. The end-to-end check: 1,599 of 1,599.)* *(And with 6dl built: **105 of 134**, 13 stopped by a placeholder's
constraint; refused: 10 `engine-unsupported`, 3 `syntax`, 2 `subquery`, 1 `unknown-table`. The end-to-end check: 1,599 of 1,599.)* *(And with 6dm built: **109 of 134**, 13 stopped by a placeholder's
constraint; refused: 7 `engine-unsupported`, 2 `syntax`, 2 `subquery`, 1 `unknown-table`. The end-to-end check: 1,599 of 1,599.)* *(And with 6dn built: **110 of 134**, 13 stopped by a placeholder's
constraint; refused: 6 `engine-unsupported`, 2 `syntax`, 2 `subquery`, 1 `unknown-table`. The end-to-end check: 1,599 of 1,599.)*
*(And with 6do built: **111 of 134**, 13 stopped by a placeholder's constraint; refused: 6 `engine-unsupported`, 2 `syntax`,
1 `subquery`, 1 `unknown-table`. The end-to-end check: 1,599 of 1,599. Of these refusals, measure (a) made eight itself. The
`unknown-table` is a table the client's migration tool makes before the migrations, and measure (a) does not; made first, it is
**112 of 134**, and 50 of 50 migration statements. Seven are pieces of a statement that the client completes before it sends it
(measure (a) reads each literal alone; this is why 6do could not reproduce the `syntax`): completed as the client completes them
(by hand, on the engine, with the client's schema), 5 of the 7 are answered. Refused as complete statements: **4**, 3
`engine-unsupported` and 1 `subquery`. 6do's ten shapes were bisected from the pieces, so most of them were answered before 6do;
6do's own claim, that those shapes written again over this repository's tables agree with PostgreSQL 16, stands.)*
*(And with 6dp built: **113 of 134**, 13 stopped by a placeholder's constraint; refused: 4 `engine-unsupported`, 2 `syntax`,
1 `subquery`, 1 `unknown-table`, all eight of them measure (a)'s own: the table the client's migration tool makes (made first: **114 of
134**, and 50 of 50 migration statements) and the seven pieces of statements that the client completes before it sends them. Completed
as the client completes them (by hand, on the engine, with the client's schema, by the extended protocol with its parameters), **every
one is answered**, and so is every complete statement that was refused with 6do built. The end-to-end check: 1,599 of 1,599. This is
the "Done is" below, as far as measure (a) and a hand count can show it: the hand count is not a check that runs again.)*
*(Corrected by 6dr: "every one is answered" is false. The sibling's own end-to-end checks, run later with its database on the engine's server, found a
transaction of its that makes temporary tables refused whole (its first statement `unsupported-statement`, so every statement after it failed), and one
statement refused only once its tables have rows (a correlated subquery inside an aggregate's argument, `subquery`); the hand count had judged neither. The
latest measure (a) before 6dr, one statement at a time: 56 of 56 migration statements; 126 of 149 queries run, 15 more stopped by a constraint on the
measure's placeholder values; refused 5 `engine-unsupported`, 2 `syntax`, 1 `subquery`, most of the 8 pieces of statements the client completes before
it sends them. 6dr builds what was found. With 6dr built, measured again: measure (a) is unchanged (56 of 56; 126 of 149, 15 stopped by a constraint, the same 8 refused, most of them
pieces the client completes). Of the ten of the sibling's end-to-end checks that failed on the engine before 6dr, 2 now pass; 1 fails
the same 4 checks on PostgreSQL 16 (its own expectation, not the engine); 4 fail on one statement of the transaction that makes temporary tables
(the temporary tables are made and read; the statement is a correlated EXISTS whose correlation is not an equality, refused `subquery`, so the
transaction is rolled back); 3 fail only on statements of the checks themselves: a catalogue the engine does not have (2), a regular expression
in the WHERE of a join (refused `engine-unsupported`, 1) and a function the engine does not have (1). The export the sibling makes is answered
whole.)*
*(With 6ds built, measured again: of those seven, the 4 that failed on the transaction that makes temporary tables pass all their checks but those
that make the transaction fail on purpose with a trigger (3 pass whole; 1 fails 4 checks, the engine having no triggers), and that transaction
commits; the regular expression in a join and the function are answered (1 more script passes whole); what is left fails only on the catalogue
(2 scripts, 3 checks).)* *(With 6dt built, measured again: those 2 scripts pass all their checks, each with PostgreSQL's exit status; of the
seven, only the 4 trigger checks of 1 script still fail. Measure (a) is unchanged: 56 of 56 migrations, 126 of 149 queries; measure (b) below
is 1,599 of 1,599, so the join bound of decision 8 refuses none of its statements.)*
(b) **Its own end-to-end check, with its database on the engine's server** (new, and the measure that counts): **1,592 of 1,599** checks
pass; 1,599 of 1,599 against PostgreSQL 16 on the same machine. The 7 that fail are refused `engine-too-big`. *(Measured again with 6dh built, the engine at
the commit that builds it: **1,599 of 1,599**.)*

**The engine's work, in this order (choice)**, each a section of its own, held to PostgreSQL by the differential, with its mutants, and
measured again by both measures:

1. **Large values** (6dh): a value that does not fit a row (800 bytes, the tree's limit) is stored out of line, in pages of its own,
   written copy-on-write with the row, freed with it, wiped by an erase, and carried whole in the commit's record (whose limit is 16 MiB,
   `docs/spec/commit.md`). *(Corrected by 6dh: the record carries the hashes of the row images, never the images (6as); a large value is
   in the image a verifier hashes, not in the record.)* First, because it is what the end-to-end check is refused on.
2. **Time**: `interval` (literals, a time plus or minus one, a number times one), `at time zone`, `to_char` with a format. *(Built: 6di.)*
3. **Subqueries**: in `from` (with a set operation or `distinct on` inside), a subquery within a subquery, a scalar subquery with
   `order by ... limit`. *(Built: 6dj.)*
4. **Statements**: `insert ... select` from a table, `select` with a `where` and no `from`, `with` a writing statement that
   returns rows. *(Built: 6dk.)*
5. **Functions and aggregates**: `string_agg` with its own `order by`, `count(distinct ...)`, `md5`, `left`, `split_part`. *(Built: 6dl.)*
6. **Building JSON**: `json_build_object`, `json_agg`, `jsonb_pretty`, and the casts between `json`, `jsonb` and `text`. *(Built: 6dm.)*
7. **`nextval`** on a sequence the schema made. *(Built: 6dn, a SELECT with no FROM that draws; with a FROM, `currval` and `setval` refused.)*

**Done is:** the end-to-end check passes on the engine as it does on PostgreSQL, and every statement of measure (a) runs, the partial
ones as the client completes them.

## 6dg. A faster `std.ed25519`, measured here

The compiler moved from cancho 1d3ec24 to 1506cec (cancho#943: `std.ed25519` on the 51-bit field, and `verify` as one double-scalar
multiplication: in its own bench, `sign_with_public` 1.8 to 0.14 ms and `verify` 3.9 to 0.11 ms). Since cancho's Rust was removed, CI
builds the compiler from its seed with clang (`scripts/build-standalone.sh`), not with `cargo`; one file was reformatted by the newer
`cancho fmt`, and nothing else changed in this repository's sources.

- *Measured* (`python3 scripts/measure_commit.py ENGINE 300`, the engine built by each compiler, alternating, three runs each, one machine
  the same hour, load about 1): a commit with the log **2.10 to 2.36 ms** (the old compiler's engine: 4.15 to 4.77 ms); without the log
  1.41 to 1.48 ms against 1.32 to 1.71, the same, which says the difference is the signature. Through the sidecar (6de), one run of the
  new engine: **3.63 to 4.16 ms** a commit against 1.84 to 2.29 ms with the password (13.26 to 14.06 against 3.13 to 3.30 before, on the
  machine before a restart, which runs this measure about a third slower now: the old compiler's engine gave 2.60 to 2.77 ms with the log
  then and 4.15 to 4.77 now).
- `sh scripts/check.sh checks`: all green with the new compiler.

## 6dh. Large values (design, written before the code)

**Why.** A stored row is at most 748 bytes (6n: the tree's 800, less the 32 bytes of salts and the history entry's flag), and a longer
one is refused `engine-too-big`, never cut. It is the one refusal between the engine and the client of 6df's end-to-end check, and
PostgreSQL takes a text value of a gigabyte.

**What the engine has to work with** (read: `src/btree.cho`, `src/exec.cho`, `src/pstore.cho`, `src/facts.cho`, `src/erase.cho` paths
named below). A tree entry is a key of at most 200 bytes and a value under 1024 (`next_after` answers `klen * 1024 + vlen`); the sweep
(6c) and `purge` (6bh) know two page types, leaf and internal, and treat any other as damage; history entries copy the old value whole
(6n); an erase finds what to remove through the by-key entries and leaves the zeroing of old pages to the sweep (6bf); a commit's facts
carry the hashes of row images, not the images (6as), and the verifiers get images from the exported dumps; a message is at most 1 MiB
(`layout.in_size()`), and a stored text value carries a 16-bit length (`src/row.cho`).

**The choice: out-of-line values are tree entries, not pages of a new type.** A value is cut into parts of 768 bytes stored under the
key `0xFFFFFFFD` + table (4) + value id (8) + part (2), in the same tree as the row. *(Corrected while built: the key has no table, `0xFFFFFFFD` + id (8)
+ part (2). A table renamed writes its rows again (6ar), and an id is a key's anyway, below; `src/large.cho` `part_key`.)* Pages of a new type (PostgreSQL's TOAST is a table,
not a page type either) would need the sweep, `purge`, the page checker and the crash tests taught a third kind of page; entries ride on
what the tree already guarantees: copy-on-write, a fork's sharing, the sweep's reach, the crash tests. The record's 700-byte parts (6as)
are the same pattern, already built.

- **In the row**, a value longer than **512 bytes** (choice) is a reference: a new column tag, the value's length in bytes (4), its
  length in characters (4, for `length`), and its id (8). A row then holds any number of large values in 17 bytes each. *(As built: tag 10 a
  text, 11 a bytea; a value a statement has made and not yet stored is held the same way with tag 12 or 13 and, for the id, where it is in the
  statement's staging, `Work.big`, 16 MiB; such a row is never in the tree. The characters are checked against the parts when a value is read whole.
  The row's other values stay as they were: a row of two texts of 500 bytes is still more than 748 bytes and refused `engine-too-big`.)*
- **The id** comes from a counter entry of the tree (`0xFFFFFFFD` + table + `0xFF...`), so a rollback takes it back with everything else,
  and ids are unique within a tree, which is all a key needs. *(Corrected while built: `0xFFFFFFFD` and eight bytes `0xFF`, no table. Two trees
  that forked, and a transaction's tree beside the branch's (6bw), give the next id each to a value of its own: a row is never moved between trees
  with its references, below.)*
- **Each row version owns its parts** (choice): an insert or an update writes new parts for every large value of the new row, even one
  the update did not change. Sharing parts between versions would save the copy and need a count of owners; the copy is measured, and
  sharing is the next step if it matters. *(Corrected before it was built, at the owner's review: **versions of a key share parts by id**, with
  no count. New parts are written only for a value that is new: an insert, an update that sets the column to another value (set to the same
  value, it keeps the reference, `largex.place_kept`), a row taken by a merge from another branch or put by a transaction on a branch that moved
  (`large.detach`, `largex.carry`), and a row an update moves to another key, so that no id is named under two keys. Every other version of the
  row names what the one before it named. An update of another column of a row with a 50 kB value writes 17 bytes of it, measured below.)*
- **The parts live as long as the version**: a delete moves the row to history (6n) and its parts stay, so `AS OF` and a merge read
  them; `cancho_history_trim` deletes the parts of each version it trims; dropping or truncating a table deletes its parts with its rows;
  **an erase deletes the parts of every version it removes**, through the same by-key entries it walks now, and the sweep zeroes the
  pages, as for any entry (6bf). *(Corrected with the sharing: the parts live as long as **a version of their key names them**. A version goes
  out of the tree without a record in three ways, and each notes the values it names (`exec.lose_row`, into `Work.lfree`): written over or
  removed in the transaction that wrote it (`exec.remember` finds the key's first record of the transaction there, and the version is not it),
  trimmed (6bb), erased (6bf). When the statement ends, `largex.settle` takes out the parts of each value noted that neither the row at its key
  nor any history entry of the key (found by its key, 6bi) names; until then nothing is taken out, so every row a statement holds can still
  be read whole. Dropping and truncating a table delete its rows as a delete does, into the history (6ai, 6ao): their parts stay with it and go
  with its trim. In a transaction of one statement a version is always recorded, so the common write costs no look.)*
- **A value's limit** is 1,000,000 bytes (choice: under the 1 MiB message, so a statement that carries one fits); longer is
  `engine-too-big`, as now. A key column, an indexed column and a unique column keep the in-row limit: a large value there is
  `engine-too-big`. *(Corrected while built: **in this part a value is at most 65,535 bytes, and a row's values together, whole, at most
  65,536** (the evaluator's slot for a bound row, `exec.row_slot`, and the `u16` length of an inline value); a statement is at most 65,536 bytes
  once lowered (`drive.Run.ir`, as before), so one row's large value a statement. Longer is `engine-too-big` (or the lowering's `too-big`),
  never a value cut and never a stop. 1,000,000 bytes stays the aim, for a part that streams a value rather than holding it whole. A key, an
  indexed and a unique column: `row.stored_key` and `row.index_part` refuse a reference, `engine-too-big`.)*

**Reading.** A row is decoded as now; a reference is resolved when the value is needed whole: as an item of a `select` or `returning`
(the answer is built from the parts; a row of answers over the 1 MiB output buffer is `engine-too-big`), in the image of a fact (the
change buffer is 16 MiB, and a commit's images must fit it), and in an export. What is answered without the parts: `is null`,
`length`, `octet_length` (from the reference), and `coalesce` and `case` that pass the value through. **Any other expression over a
large value** (`=`, `like`, `~`, `||`, a cast) **is refused `engine-large-value`** in this part: each is a resolution into the
evaluator's buffers, which are sized for in-row values, and is built when a client asks for it. A `check` that reads a large value with
`length` works; one with `~` is refused when the row is written. *(Corrected while built, at the owner's choice: **inside a statement a value is
whole.** A statement's values already pass through the evaluator's arena (256 KiB) and the row staging (64 KiB); out of line is only how the tree
holds them. So a row bound for the evaluator is resolved into its slot (`exec.bind_at`: a scan, the row an update or a delete reads, a join's
rows, the row a check or a generated column reads, the rows RETURNING reads), and **every expression works on a large value** as on any:
`=`, `like`, `~`, `||`, `coalesce`, `length`, a check. There is no `engine-large-value`. What overflows a buffer is refused: a value over
65,535 bytes made by `||` is `engine-too-big` where it is stored or answered; an expression whose values fill the arena is
`engine-unsupported`, as any was before. Images are made of the rows resolved (`exec.change_def`), and so are the export's and the test
program's dumps. The pattern matcher kept four arrays of integers a character in a region of 64 KiB, so a text of more than about 2,000
characters stopped the program; it now keeps two bytes a character, each array in a region of its own, and refuses a text of more than 65,535
characters (`regex.matches`). The test program printed a value of at most 4,096 bytes; it prints 65,536.)*

**Merge (6dd) and fork (6dc).** A fork shares the tree, parts included. A merge writes the rows it takes as new versions, so it writes
their parts (the copy above). *(As built: the merge reads a large value of the source in the source's tree and writes it under an id of the
target's (`merge.take`); whether a row changed is asked of the values whole, so a row both sides set to one large value, under an id each, is no
conflict (`largex.same_rows`). A transaction beside the others put on a branch that moved (6bw) carries its rows the same way (`largex.carry`).
`AS OF` replays the history onto a tree that shares every page of the real one, its parts among them: a reference of the past is read there.)*

**Gate, written before the code.**

- The differential (`tests/engine_check.py`'s random histories, against PostgreSQL) with text and bytea values of 0 to 200,000 bytes,
  around 512 and the 768-byte part, through insert, update of the large column and of another, delete, `returning`, a rollback, and a
  `select` of them; `length`, `octet_length`, `is null`, `coalesce`, and a `check` with `length`. *(Corrected: texts of 0 to 60,000 bytes,
  the limit above, with `=`, `like`, `~` and `||` too. The engine has no `bytea` column (6cz: "neither as a column nor as a cast"); the tags of
  a bytea are written by the same code as a text's and are not tested until there is one.)*
- Refused, with PostgreSQL's answer beside each: a large value compared, matched, concatenated, cast; in a key, an index, a unique
  column; over 1,000,000 bytes. *(Corrected: in a key, an index, a unique column; over 65,535 bytes. Compared, matched and concatenated are
  answered.)*
- `AS OF` before and after an update of a large value; a fork and a write on each side; a merge that takes a large value.
- **An erase leaves no byte of the value in the file**: the test that holds an erase to that (6bf) with a value of 100 kB, every
  version of it, after the sweep and after a restart. *(Corrected: 50 kB, the limit above.)*
- **Crash**: the crash test of gate 2 (6m) with large values, a kill at every durable step; the failing-`fsync` test.
- **The log**: the three verifiers at L3a over a log with large values (the images hashed whole).
- *Measured:* a commit that writes a 50 kB value, and one that updates another column of its row; the file's growth for 1,000 such
  updates; and the client's end-to-end check (6df), which must then pass.
- Mutants on the cut, the reference, the counter, each deletion of parts (trim, drop, erase) and the refusals.

**As built** (2 Dec 2026).

- *Code.* `src/large.cho` (new): the parts and their keys, the counter, `resolve` (a row whole), `store` (its staged values written out of
  line), `stage`, `detach` (a row's references read and staged, for another tree or another key). `src/largex.cho` (new): the executor's
  side: `place` and `place_kept` (a value into the row a statement makes), `bind_row`, `same_rows`, `carry`, and `settle`. `src/row.cho`:
  tags 10 to 13, `row_ok_as`; `stored_key`, `index_part` and an image refuse a reference. `src/exec.cho`: the `Work`'s staging (`big`, 16
  MiB), notes (`lfree`, 1 MiB) and room for two rows whole (`lx`); a bound row's slot (`row_slot`, 64 KiB each, `ctx` 16 KiB and eight
  slots); `bind_at`; `change_def`, `row_put`, `remember` and `lose_row` as above. `params_fit` moved from `src/exec.cho` (1,997 lines) to
  `src/ptype.cho`. And their callers: `execw` (insert, update, a row moved, the erase), `facts.trim`, `merge` (`take`, `same_image`,
  `onto`), `branches.merge_into`, `drive.run` (a statement begins and is settled), `checks` and `gencol` (a row bound with the pager), `via`
  and `execs` (a row bound in its slot), `regex.matches`; the two exporters (`usage` says `large` too), and the test program.
- *Tests.* `tests/engine_large.py` (new, `scripts/check.sh` at 400 statements, seeds 1 and 2), as its first section says: at seed 1, 400
  statements, 143 of them writing a value over 512 bytes, 178 changes, 97 commits' facts, 38 RETURNINGs, 76 selects and 93 errors
  PostgreSQL's, 17 refused `engine-too-big` (all of them ones that may be); every value no version names out of the page file after two
  commits and a sweep, and after a restart; an erase of a row with five versions of 50 kB values; a trim; a dropped table; AS OF; a fork.
  `tests/engine_crash.py`: the same crash test with a second history of large values (174 steps, 348 crashes, each state found).
  `tests/engine_log.py`: a table of large values in its fixed history (written, shared, written over in a transaction, moved, renamed
  twice, deleted), the log verified by the three L3a verifiers on seeds 1 to 3. `tests/engine_merge.py`: a merge of large values, AS OF
  before it, a conflict of two, a restart. `tests/engine_sidebyside.py`: two transactions at repeatable read that write large values
  both commit with every value whole, and the log verifies. The rest of the gate's engine tests unchanged and passing.
- *Mutants.* 25 in `tests/mutants.py engine` labelled `large:` (judged by `tests/engine_large.py`, seeds 1 and 2), 2 `merge: large values`
  and 1 `side: large values` in `wire`: all 28 killed (`MUTANT_ONLY="large:" python3 tests/mutants.py engine $(which cancho)`). One more
  was written and dropped as equivalent: the characters counted wrongly both when a value is staged and when it is read back. The 38
  mutants whose text moved (the callers above, `params_fit`, the matcher, `merge`) were rewritten to the new text and are killed.
- *Measured* (`python3 scripts/measure_large.py build/engine 100 1000`, three runs, one machine, a server with the log, one client): a
  commit that inserts a row with a 50 kB text, **5.4 to 5.9 ms**, against 2.1 to 2.8 ms with one of 100 bytes; one that updates another
  column of such a row, **3.1 to 3.8 ms**, against 2.4 to 2.9 ms (the two images are made of the rows whole: 66 parts read twice); 1,000
  more such updates write **no part**: 6,601 parts and 5,092,420 bytes before and after, the history 404 to 1,404 entries, 32,072 to 124,072
  bytes (`usage`). The page file grew 10.9 to 11.2 MiB over them, as it does for any 1,000 commits before their pages are swept: a copy of
  the value each would have been 48 MiB.
- *Not yet.* A value over 65,535 bytes and a row's values over 64 KiB together (a part that streams a value); a row of several texts of
  500 bytes (each stays in the row, and the row is over 748 bytes); a `bytea` column; a statement over 64 KiB once lowered, so one large
  value a statement; the staging of one statement (16 MiB) and its facts' images (16 MiB: about 160 rows of 50 kB changed in one
  statement); a generated column's value of more than about 28 KiB (`tmp`); a parameter's values together 64 KiB, as before; a version
  let go in a transaction of several statements is noted in 1 MiB (about 35,000 a statement); an expression that fills the arena is
  `engine-unsupported`, not `engine-too-big`.

## 6di. Time: `interval`, `at time zone`, `to_char` (design, written before the code)

**Why.** 6df's second item. 6bp's first two slices made a time a value that is stored, compared and taken from the clock; what a client
then writes is arithmetic on it (`now() - interval '24 hours'` in a `where`, `now() + interval '30 days'` in an insert, `now() - ($1::int *
interval '1 minute')` with a parameter), a time read in UTC (`at time zone 'UTC'`), and a time written in a format (`to_char`). 6bp refused
all three. This slice answers them as PostgreSQL 16 does in a session whose zone is UTC, and refuses the rest of what PostgreSQL reads.

**What the engine has to work with** (read: `src/eval.cho`, `src/time.cho`, `src/parse.cho`, `src/lower.cho`, `src/exec.cho`, `src/execs.cho`,
`docs/spec/ir.md`). A value of the evaluator is six ints (type, state, `a`, `b`, constant, spare); a time is its microseconds since 2000-01-01
in `a`. A cast is the IR's `Cast` with a free type name (`docs/spec/ir.md` §6), so a cast to a new type needs no IR change. A built-in
function (`length`, `coalesce`, `split_part`) is a `Call` whose effect is `call <name>`, which a token allows as it allows any call
(`call *`, or the name); `now()` is a `Nondet`; `~` is lowered to a `Call` of `textregexeq`, a name the SQL never spells: so an operator
lowered to a call is an existing convention. The one place a value is written into a row is `exec.enc` (6bp), and every sort, `distinct`,
group and `union` compares the values so written. `src/eval.cho` is at 1,988 lines, `src/parse.cho` at 1,999, `src/exec.cho` at 1,991: room is
made by moving code by concern before anything is added.

**1. An interval is a value, not yet a column type (choice).**

- *What it is*: PostgreSQL's triple, months (32 bits), days (32 bits) and microseconds (64 bits). In the evaluator, type 15 (`row.t_interval`),
  the microseconds in `a` and the months and days together in `b` (months × 2³² + days); `coalesce`, `case`, `greatest`, `least`, `in` and
  the slots carry `a` and `b` as they do for any value, so nothing else has to learn it.
- *Not stored*: a column of type `interval` (`create table`, `add column`) is refused `engine-unsupported`; so is an interval that reaches
  `exec.enc` anywhere but an answer (a key of `group by`, of `order by`, of `distinct`, of a `union`, an aggregate's argument): `enc` refuses it
  rather than writing what would sort as its text. Stored in a text column it is its text, as PostgreSQL's assignment cast does.
- *Sent to a client*: an interval that is an item of a `select` (one not sorted by it nor `distinct`) or of a `select` with no `from` is written
  as text when its row is made, and the column is described as PostgreSQL's `interval` (1186, 16 bytes). The text is PostgreSQL's default
  `IntervalStyle = postgres` (`EncodeInterval`): `1 year 2 mons 3 days 04:05:06.789`, `00:10:00`, `1 mon`, `-1 days`, `-1 days +02:00:00` (a
  sign before a part that follows a negative one), hours past 24 as they are (`100:00:00`). A scalar subquery of an interval is bound back
  as `'...'::interval`, which the reader below reads. *(Corrected while built: an `in (select ...)` of intervals is, a scalar subquery of one is refused, below.)*
  *(Corrected by 6dj: a scalar subquery of an interval is answered, its value bound as `($n::interval)`.)*

**2. What is read (choice).** `interval '...'`, `'...'::interval`, `cast('...' as interval)`, and a parameter cast to interval (`$1::interval`),
whose text is read the same way:

- one or more `<integer> <unit>`, the unit after spaces or none (`1day`), case-insensitive: `microsecond(s)`, `us`, `usec(s)`, `usecond(s)`;
  `millisecond(s)`, `ms`, `msec(s)`, `msecond(s)`; `second(s)`, `sec(s)`, `s`; `minute(s)`, `min(s)`, `m`; `hour(s)`, `hr(s)`, `h`; `day(s)`,
  `d`; `week(s)`, `w`; `month(s)`, `mon(s)`; `year(s)`, `yr(s)`, `y`; seconds alone may have a fraction of up to six digits;
- `hh:mm`, `hh:mm:ss`, `hh:mm:ss.ffffff` (hours of any size, minutes to 59, seconds to 60, as PostgreSQL's `DecodeTimeCommon`);
- a sign before any number or time (`-1 days +02:00:00`), and `ago` at the end, which negates the whole.

PostgreSQL reads the fields right to left and refuses a unit given twice (`1 day 1 day`, `1 hour 01:00`): this does the same, so that when a
text has two faults the error is the one PostgreSQL finds first. *Errors, PostgreSQL's*: a text with no field, or with a word that is no unit
(`foo`, `1 day foo`, ``) is `22007`; a unit twice, `22007`; a number past 64 bits, a field past its own range (more than 2³¹ − 1 days, a
minute of 60 in a time) is `22015`; months in all past 2³¹ − 1 (`178956971 years`) is `22008`. *Refused, `engine-unsupported`, because
PostgreSQL reads them*: a fraction of any unit but seconds, or of more than six digits; `decade`, `century`, `millennium` and their
abbreviations; ISO 8601 (`P1D`), SQL's `1-2` and `1 2:03`, the fields of `interval '1' day`; a number with no unit (`'1'`); `@`, a comma, a
sign apart from its number, `mm:ss.f`, a unit word with no number, a word PostgreSQL takes for a longer one (`microsecondsxyz`); `infinity`
(PostgreSQL 16 says `22007`, measured; a later version reads it); `ago` anywhere but at the end (16 reads `1 day ago 2 hours` as `-1 days
-02:00:00`, measured; a later version refuses it); a text of more than 128 bytes. A text that
is no interval and is a constant is refused as a constant that raises always is here (6bp): PostgreSQL raises it when it plans, whatever the rows.

**3. Arithmetic, as PostgreSQL does it in UTC (choice of what, PostgreSQL's of how).**

- `timestamp ± interval`, `timestamptz ± interval`, `interval + timestamp[tz]`: `timestamp_pl_interval`'s three steps, each on the result of
  the one before: the months by the calendar (the month moved, the day of the month cut to the month's last: 31 January + 1 month is 29 February
  in 2024 and 28 in 2023; 29 February + 1 year is 28 February), then the days, then the microseconds. A step whose result PostgreSQL holds and
  the engine does not (before year 1 or after 9999) is refused `engine-unsupported`; past PostgreSQL's own range (294276 AD, 4714 BC) it is
  its error, `22008`. `timestamptz` is the same arithmetic: in UTC a day is always 24 hours.
- `timestamp - timestamp`, `timestamptz - timestamptz` (and one of each, read in UTC as 6bp does): an interval of days and microseconds,
  `justify_hours` of the difference, as PostgreSQL's `timestamp_mi` (`29 days`, `-29 days -10:00:00`).
- `interval ± interval`, unary `-`: each field added with its overflow, `22008`.
- `integer * interval`, `interval * integer` (any of the three integer types): PostgreSQL has no such operator; it converts the integer to
  `double precision` and multiplies each field in floating point. Where that is exact (each product's magnitude under 2⁵³) the answer is the
  product; months or days out of 32 bits are `22008`; a microsecond product past 2⁵³ is refused, `engine-unsupported`, where rounding in
  floating point would decide it.
- `interval / integer`: only when each field divides exactly (`interval '3 mons' / 3`): there is nothing to cascade then. A division that
  would carry a fraction of a month into days and of a day into time (`interval '1 mon' / 2` is `15 days`) is refused; `/ 0` is `22012`.
- `=`, `<>`, `<`, `<=`, `>`, `>=`, `between`, `in`, `greatest`, `least` between intervals: by `interval_cmp_value`, a month of 30 days and a
  day of 24 hours (`interval '1 mon' = interval '30 days'` is true), compared without overflow.
- An operand that is a literal of no type (`now() - '1 day'`) is refused: PostgreSQL chooses the operator by the other operand (`timestamp -
  timestamp` there, so `22007`), which this slice does not reproduce. A numeric or float factor is refused (no such type here). Any other pair
  is PostgreSQL's `42883`.
- A constant expression that raises (`interval '2147483647 days' + interval '1 day'`) is refused, as 6bp's constants are.

**4. `at time zone` (choice).** `x at time zone z` is lowered to the call `timezone(z, x)`, as PostgreSQL itself does, so `timezone(z, x)`
written so is the same. A `timestamptz` gives the `timestamp` of that moment in the zone, a `timestamp` gives the `timestamptz` of that time in
the zone: in UTC both keep the number and change the type. The zone is a text (a constant, a parameter, or a column's value) that names UTC,
case-insensitively, as PostgreSQL 16 reads it on this machine: `utc`, `gmt`, `uct`, `z`, `zulu` (PostgreSQL's own abbreviations) and
`etc/utc`, `etc/gmt` (in every zone database). *Measured on PostgreSQL 16.15 here*: `Universal` is refused there (`22023`; Ubuntu's zone
database has no such link any more), and `Etc/UCT`, `Etc/Zulu`, `Etc/Universal` are links of the same kind; they are refused here,
`engine-unsupported`, as is every other zone: a named one, an abbreviation, a POSIX or offset string (`UTC+2`, `+02`, whose sign PostgreSQL
inverts), a text with a space. A null zone or time is null. The time must have its type (a literal of none is refused: PostgreSQL finds two
functions for it).

**5. `to_char(t, f)` (choice).** `t` a `timestamp` or a `timestamptz` (written in UTC), `f` a text (a constant, a parameter, a column). The
format is read as PostgreSQL's `parse_format` reads it, a keyword at a time, the longest first and case as written: `YYYY`, `YYY`, `YY`, `Y`,
`MM`, `DD`, `DDD`, `HH24`, `HH12`, `HH`, `MI`, `SS`, `MS`, `US` (and their lower-case spellings), `AM`, `PM`, `am`, `pm`, `A.M.`, `P.M.`,
`a.m.`, `p.m.`, `Mon`, `MON`, `mon`, `Month`, `MONTH`, `month` (blank-padded to 9), `Dy`, `DY`, `dy`, `Day`, `DAY`, `day` (to 9), `TZ`, `tz`
(`UTC` and `utc` for a `timestamptz`, nothing for a `timestamp`), `OF` (`+00`, for both); the prefix `FM` (no padding, no leading zeros; `FM`
before what is no keyword is dropped, as PostgreSQL drops it); a double-quoted text copied, a backslash in it quoting the next character; a
backslash outside quotes is itself unless a `"` follows; every other character copied. *Refused, `engine-unsupported`*: every other keyword
PostgreSQL reads (`Q`, `WW`, `W`, `IYYY`, `IW`, `ID`, `I...`, `J`, `D`, `CC`, `RM`, `SSSS`, `SSSSS`, `TZH`, `TZM`, `FF1`-`FF6`, `FX`, `AD`, `BC`,
`Y,YYY` and their spellings), the suffixes `TH`, `th`, `SP` and the prefix `TM`: their answers are not reproduced, so none is guessed. `to_char`
of a number, an interval, a text, or a literal of no type (PostgreSQL's `42725`) is refused. An empty format is null (PostgreSQL's
`to_char` answers null for it), a null one null. The result is a text of at most 65,535 bytes, the engine's own limit; longer is refused.

**6. The IR and the effects (choice: nothing new).** An interval literal is a `Cast` to `interval` of a text `Const`; `at time zone` is a
`Call` of `timezone` with two arguments; `to_char` a `Call` of `to_char`. The effects are `call timezone` and `call to_char`, which a token
allows as any call; the IR spec and the verifier are unchanged, and `tests/authority.sh` holds what each program reaches as before (no new
capability). The parser learns `interval` as a type (refused for a column by the engine, passed to PostgreSQL by the proxy), `interval
'...'` (a cast of the string), and `at time zone` as an infix operator of PostgreSQL's precedence (`AT`: tighter than `*`, looser than
unary `-` and `::`), rendered as `(x AT TIME ZONE z)` for the proxy. A generated column whose expression has an interval or `to_char` in it is
refused: PostgreSQL refuses most of them (`42P17`: `interval_in`, `interval_out`, `to_char` and `timestamptz + interval` are not immutable).

**7. Room (choice: moves by concern, each unchanged).** `like` and its helpers from `src/eval.cho` to `src/bytefn.cho` (the bytes of a
text); PostgreSQL's reserved words and the closed list of type names from `src/parse.cho` to `src/lex.cho` (words, which the lexer reads);
the new code in new files: `src/interval.cho` (read, write, compare and add intervals and times) and `src/tochar.cho` (the format), both
pure functions on bytes and ints, each in every build list that has `src/eval.cho`.

**Gate, written before the code.**

1. *The differential* (`tests/engine_check.py`, a new fixed list held to PostgreSQL in UTC, none refused): each form of literal, each unit and
   abbreviation, signs, `ago`, a fraction of seconds, each error (`22007`, `22015`, `22008`) from a column's text; each arithmetic pair;
   31 January + 1 month in a leap year and not, 29 February ± 1 year, 31 March − 1 month, a month, a day and time at once, negative intervals,
   a difference of times both ways, overflow; each comparison and the 30-day month; each `at time zone` spelling both ways; `to_char` with
   every pattern on several times (midnight, noon, 12:xx, 31 December, years before 1000), `FM`, quotes and backslashes; intervals sent to the
   client and into a text column; and a list refused on purpose, each with PostgreSQL 16's answer beside it.
2. *Random histories*: the generator's conditions on a time column get interval arithmetic and `at time zone`.
3. *With the clock*: `now() - interval '24 hours'` in a `where`, `now() + interval '30 days'` in a `values` list and in an insert's
   `select`, `now() - ($1::int * interval '1 minute')` with a parameter, held to the test program's clock; through the server, by the
   extended protocol with parameters (`tests/engine_wire.py`), held to the test's own clock; the log of such commits verified by the three
   verifiers (`tests/engine_log.py`).
4. *The parser*: `tests/parse_diff.py` generates `at time zone` and `interval '...'`, the rendering's plan PostgreSQL's.
5. *Mutants* of `src/interval.cho`, `src/tochar.cho` and the glue, each routed to the test that kills it.
6. *Measured*: a select over 10,000 rows with `to_char`, and one with interval arithmetic, against the same select without it.

**As built** (2 Dec 2026).

- *Room first, each a move by concern and unchanged:* `like` and its two helpers from `src/eval.cho` to `src/bytefn.cho`, and `text_ok` (is it UTF-8 PostgreSQL
  stores) from `src/exec.cho` to `src/bytefn.cho`; PostgreSQL's reserved words and the closed list of type names (`type_code`) from `src/parse.cho` to
  `src/lex.cho`, where `parse.is_reserved` now asks. Six mutants whose text moved were re-anchored to the new files, and one of 6bp's (arithmetic on a time refused) rewritten to the new dispatch; all seven killed.
- *Code.* `src/interval.cho` (new): `parse` (the fields read left to right, then decided right to left with PostgreSQL's masks of units and its checks of
  each field, so the first fault it meets is the error), `format`, `cmp`, `civil` and `day_number` (the calendar), `add_time` (the three steps), and the
  values of the evaluator: `read`, `to_text`, `op` (every arithmetic pair, and `no_operator` for the rest), `neg`. `src/tochar.cho` (new): the keyword table
  in PostgreSQL's order, `format`, `utc`, and `call` (`to_char` and `timezone`). `src/eval.cho`: type 15, the casts to and from text, the comparison, the
  dispatch of arithmetic on a time or an interval and of the two calls. `src/parse.cho`: `interval '...'`, a field after an interval refused
  (`unknown-construct`), `AT TIME ZONE` of precedence 10; `src/lex.cho`: `interval`, code 12. `src/lower.cho`: the operator lowered to `timezone(z, x)`, and
  its column named `timezone`. `src/exec.cho`: `enc` refuses an interval. `src/execs.cho` and `src/execd.cho`: an interval item made its text where it is
  answered (not sorted by, not `distinct`); an aggregate of intervals refused. `src/drive.cho`: a `union` of intervals refused. `src/subq.cho`: an interval
  read back as `'...'::interval`. `src/answer.cho` (1186), `src/wire.cho` (16 bytes), `src/row.cho` (`t_interval`), `src/gencol.cho` (`timeish`).
- *Tests.* `tests/engine_check.py`: `INTFIXED`, **308 statements on two tables, none refused, each answer PostgreSQL 16's in UTC**: 88 literals one at
  a time (each unit and abbreviation, `hh:mm[:ss[.f]]`, signs, `ago`, a fraction of seconds, the limits of each field), 19 texts of a column that are
  PostgreSQL's errors (`22007`, `22015`, `22008`), the casts; a time plus and minus months, years, days, hours and a column's interval over ten times
  (31 January + 1 month in 2024 and 2023, 29 February ± 1 year and ± 4 years, 31 March − 1 month, 9999-12-31 − 1 day, years 5 and 999), differences of
  times both ways and of the two types, intervals added, negated, multiplied by the three integer types and divided, the overflows (`22008`), the
  comparisons and the 30-day month, `greatest`, `least`, `coalesce`, `case`, an `in (select ...)` of intervals; `at time zone` in ten spellings, from a
  column, a parameter and a null; `to_char` with 115 formats on ten times (midnight, noon, 12:34, 31 December, years 5, 999 and 9999), `FM`, quotes,
  backslashes, an empty and a null format, a format from a column and from a parameter; the operators there are not (`42883`) and the casts (`42846`).
  `INTUNSUP`, **94 statements refused on purpose, each beside PostgreSQL 16's answer** (the forms of input not read, the zones but UTC, the patterns not
  written, a sort, a `distinct`, an aggregate, a `union` of intervals, an `interval` column, two generated columns PostgreSQL refuses with `42P17`).
  `clocked`: with the test program's clock, `now() - interval '24 hours'` in a `where`, `now() + interval '30 days'` in a `values` list and an insert's
  `select`, `now() - ($1::int * interval '1 minute')` by parameters, `to_char` and `at time zone` of the rows, held to what the clock says, and three
  statements no clock changes held to PostgreSQL's. The random histories: a condition on a time is now and then a time plus or minus an interval cast
  from a text (which the extended protocol's statements turn into `$n::interval`), the time in UTC, or a difference of two times against an interval
  (59, 26 and 33 statements in seeds 1 to 3, drawn from a stream of their own so the histories are otherwise the ones they were); the three seeds agree.
  `tests/engine_wire.py`: through the server by the extended protocol, an insert with `now() + interval '30 days'`, an insert's `select` with `now() -
  interval '1 day'`, `now() - ($1::int * interval '1 minute')` with `$1` bound, and `$3::interval * 2` sent to the client as PostgreSQL describes it,
  held to the test's own clock. `tests/engine_log.py`: the log of commits that did the same verifies at L2 with the statements, by the three verifiers.
  `tests/parse_diff.py`: the generator writes times, intervals, `AT TIME ZONE` and `to_char`; 400 of them alone, every rendering's plan PostgreSQL's
  (371) or the same error (29). `tools/gen_parse.py`: 18 cases of the parser by hand. `tests/eval_check.py` passes unchanged.
- *Mutants.* 81 new, all killed: 74 in `tests/mutants.py engine` labelled `interval:` and `tochar:` (the reading, writing, comparing and
  adding of intervals, the calendar, the format, the zones, and the glue in eval, lower, exec, execs, execd, drive, answer, subq and gencol), judged by
  `ENGINE_CHECK_ONLY=interval python3 tests/engine_check.py` (the fixed lists, the refusals and the clock's part, under a second a run); 6 `parse:` judged
  by the parser's cases; 1 in `wire` (an interval's size in a description) judged by `tests/engine_wire.py`. One first survived (`a constant that is no
  interval is its error`: a cast of a constant refuses its error anyway), and was killed by a statement added for it, a constant compared with a column of
  a table no row of which is read (`22007` when PostgreSQL plans). One was not written, as equivalent: a time field assigning the microseconds where
  it could add them (any unit of a day or less beside a time is the error `22007` first).
- *Measured* (`python3 scripts/measure_key.py build/engine times`, three runs, one machine, a server with no log key, the mean of 20 statements by the
  simple protocol over a table of 10,000 rows): all of them with their `timestamptz`, **17.5 to 19.4 ms**; with `to_char` of seven patterns, **27.1 to 28.9
  ms**; with a time plus `interval '1 month 2 days 03:00'`, **22.3 to 26.7 ms**; with `at time zone 'utc'`, 19.2 to 20.6 ms (the same). A count of the rows
  after a constant time, 5.6 to 6.3 ms; after `now() - interval '30 days'`, 8.1 to 11.7 ms; after `t - interval '1 mon'`, 9.4 to 10.1 ms. So about a
  microsecond a row for `to_char` or a month added, on top of what the row costs anyway.
- *Found on the way.*
  - **An overflow stops the program**: the first run of the fixed list ended with `-4` at the text `2562047789 hours`. `mul64` multiplied and then asked
    whether the product had wrapped; a multiplication that overflows traps. It now asks first, as `eval.arith` does.
  - `Universal` is not UTC to PostgreSQL 16 on this machine (`22023`: Ubuntu's zone database dropped the link); it was in the list to verify, and is
    refused here, with `Etc/UCT`, `Etc/Zulu` and `Etc/Universal`, which are links of the same kind.
  - PostgreSQL 16 reads `ago` anywhere (`1 day ago 2 hours` is `-1 days -02:00:00`) and `infinity` is its `22007`; both are refused, as a later version
    answers them otherwise.
  - A scalar subquery of an interval is refused: the engine computes a scalar subquery with `distinct` (to find a second row), which compares the
    stored values, and an interval is not stored. An `in (select ...)` of intervals is answered. *(Corrects the design, which said both.)*
    *(Corrected by 6dj: neither scalar path computes with `distinct`. The one that names nothing around it is run as written and its value was bound
    only as a `bigint`, `integer`, `smallint`, `boolean` or `text`, which refused an interval and a time alike; the keyed one (6cl) runs `sub_run_by`
    with `distinct` false. Since 6dj a time and an interval are bound too, and a scalar subquery of an interval is answered; as a whole item whose own
    item is a cast it is refused by 6cl's naming, as any such item is, and with an alias it is answered.)*
  - A statement is refused when the arithmetic of any row it computes leaves the engine's years, even a row its `where` then drops: with a row of
    9999-12-31, `where k = 1 and t + interval '1 month' > ...` is refused (the conjuncts are computed together). PostgreSQL answers.
  - The engine has no join of a table with itself; the differences of times are tested against constants of each type instead.
- *Not yet.* An `interval` column, and an interval sorted, grouped, made distinct, aggregated, in a `union`, in a scalar subquery *(answered since
  6dj)* or an item of a grouped `select`; any zone but UTC: named zones would come from `cancho-tz` (an IANA zone library in cancho, conformance-tested), a later slice, and
  a POSIX or offset string after them; a fraction of any unit but seconds, ISO 8601 and the SQL standard's forms, `decade` and longer units; an interval
  times a `numeric` or a float, a division that carries a fraction down; `justify_*`, `age`, `extract`, `date_trunc`, `date` and `time`; `to_char`
  of a number or an interval and the patterns not listed in 5; a parameter declared `interval` by `Parse` (refused `parameter-types`, as before) and
  `$1::interval` described as `text`, not `interval`, in a `ParameterDescription` (6da's rule).

## 6dj. Subqueries: in `from`, within each other, and a scalar one with `order by ... limit` (design, written before the code)

**Why.** 6df's third item. The engine computes a subquery before its statement and puts what it gave in its place in the text: a value
(6ac), a boolean (6cf), a list (6ck, 6cy), or a keyed `case` or `coalesce` where it names the statement around it (6ci, 6cl, 6cr). What it
refuses today, measured with `build/enginecheck` at 61af615: a subquery in `from`, a *derived table* (`subquery`, the parser's); a subquery
inside another (`subquery`: the inner text is run as a SELECT and does not parse); `distinct on` (`reserved-word`); and a scalar subquery
that gives more than one row (`subquery`), where PostgreSQL says `21000`. A client writes all four: the latest row of each key, a count over
a `union`, a subquery that reads another's answer.

**What the engine has to work with** (read: `src/drive.cho`, `src/subq.cho`, `src/exec.cho`, `src/execs.cho`, `src/via.cho`, `src/ptype.cho`,
`src/lower.cho`, `src/tables.cho`, `docs/spec/ir.md`).

- `drive.prepare` reads the statement's tokens once, left to right, and for each `(select` where a value, an `exists` or an `in` stands runs
  the subquery's text alone (`subq.scalar`: lex, parse, lower, `execs.select`) and writes the statement again in `Sub.text`; the server
  (`src/serve.cho`) and the test program (`proxy/enginecheck.cho`) then run that text, or the statement as it was when `prepare` answers
  -1 (nothing to do) or -2 (refused: the parser then refuses the statement, `subquery`). It runs only outside a transaction's AS OF (mode 0).
- Every SELECT run for a subquery is kept (`Sub.rd`, 6co): `drive.run` holds each to the token and records it after the statement. So the
  record of a commit already names what its subqueries read, as statements of their own, and the IR has no subquery (`docs/spec/ir.md` 1,
  6): **a subquery needs no IR**, and neither does a UNION, whose SELECTs are recorded one by one and put together by the engine (6ct).
- The executor finds a table by its name in the tree (`exec.bind_table`, `exec.bind_join`, `tables.find`) and reads its rows from the tree
  (`exec.scan_next`, `execs.join_load`); a RETURNING's SELECT is already fed rows the statement kept in memory (`exec.scan_next`, `w.ret == 2`).
  An index is used only through `w.nix` and a key (`via`); a definition with no key and no index is read whole.
- The lowering resolves every name through the schema as a text, a line `name: col col ...` a table (`lower.find_table`, `nth_column`), which
  `exec.schema` makes from the tree; `exec.schema` is called by `src/drive.cho` and `src/subq.cho` only. `*` is expanded from that line.
- An answer's rows are stored values (`exec.enc`: a tag, then the value), the layout of a stored row, inline, at most 16 MiB and 262,144 rows
  (`exec.rows_size`, `max_rows`); a row bound for the evaluator is resolved into a slot of 64 KiB (`large.resolve`, `large.max_row`).
- A scalar subquery is **not** computed with `distinct` (6di says so, and is corrected here): the one that names nothing of the statement
  around it is `subq.scalar` of its own text, and the keyed one runs `sub_run_by` with `distinct` false. What refuses an interval there is
  the list of types a value is bound as, `bigint`, `integer`, `smallint`, `boolean` and `text`, which refuses a time too.
- `src/exec.cho` is at 1,955 lines, `src/lower.cho` 1,987, `src/parse.cho` 1,969, `src/execs.cho` 1,890, `src/drive.cho` 1,843: the new
  code goes in new files, and room in `exec.cho` is made by a move.

*Measured on PostgreSQL 16.15 here* (each is a statement of the gate below):

- **A derived table needs no alias in PostgreSQL 16** (16 made it optional): `select * from (select k, g from t)` is answered. The brief
  this slice was written from says 16 requires one; that is not so, and the engine answers it too. `select d.k from (select k from t)` is
  `42P01`.
- The columns are named as the SELECT's items are named (`k::text` is `k`, `'x'` and `k + 1` are `?column?`, `count(*)` is `count`); a
  column list renames the first ones (`d(g)` over two columns gives `g, g`); more names than columns is `42P10`. Two columns of one name are
  answered by `*` and are `42702` where a name refers to them.
- A UNION's columns are named by its first SELECT; `select * from t, lateral (select k) d` is answered.
- A scalar subquery of two rows is `21000` only where PostgreSQL computes it: among the items, for a statement that gives a row (an
  aggregate's one row over an empty table included); not over no row, not under `limit 0`, not in a `where` whose other condition no row
  meets first.
- `distinct on (g) ... order by k, g` and `distinct on (g + 0) ... order by g, k` are `42P10`; `distinct on (g, k) ... order by k, g`,
  `order by g` alone, `order by g, g`, `order by t.g, k` and `order by 2, 1` (positions) are answered; with no ORDER BY the first row of each
  group is whichever the plan meets first.

**1. What is answered (choice: PostgreSQL 16's semantics).**

- *A derived table*, `(select ...) [as] alias [(c1, ...)]`, or with no alias, after `from`, `join` (any of the engine's join forms) or a
  comma of a FROM, at any depth. The outer query reads it as it reads a table: WHERE, joins with tables and with other derived tables,
  GROUP BY, aggregates, ORDER BY, LIMIT, OFFSET, `*` and `d.*`. Its columns are named as PostgreSQL names them (the lowering's
  `output_names`, which 6ct already holds to PostgreSQL), the first ones renamed by a column list; their types are the SELECT's answer's.
- *Inside a derived table*: anything the engine answers in a SELECT, a UNION or UNION ALL of SELECTs (6ct's rules: the first SELECT's
  names, integer widths widened, an ORDER BY or a LIMIT at the UNION's own depth refused), `distinct on` (5), its own subqueries (3).
- *Refused, each with a tag, each where PostgreSQL answers or raises*: `lateral` (`engine-unsupported`; correlated derived tables are not
  built); a derived table that names a column of the statement around it (it does not lower alone: `engine-unsupported`; PostgreSQL's
  `42P01`); a column list longer than the columns (PostgreSQL's `42P10`; `engine-unsupported`); two columns of one name where any token of
  the statement spells that name (PostgreSQL's `42702` if it names them, an answer if not: `engine-unsupported`, which never answers
  differently); a column name with a space, a colon or a line end in it (the schema's text cannot hold it); a column of a type no table
  has (an interval, `void`); a statement that spells a quoted name beginning with `#`, the derived tables' own (below).

**2. Evaluation (choice).**

- *Computed once, before the statement, into a bounded room*: each derived table's SELECT is run by the driver as a subquery is, and its
  rows copied into the statement's room for derived tables, two new buffers of `exec.Work`: `vt`, 16 MiB of rows (an answer's size), and
  `vti`, where each row starts (262,144 rows in all, an answer's) and, for each of at most 16 derived tables, its name, its definition (as a
  table's, at most 800 bytes and 64 columns) and its rows. A statement whose derived tables do not fit is refused **`engine-too-big`, never
  cut short**. The buffers are allocated zeroed, so they cost memory only when a statement uses them.
- *Read as a table*: the name of the derived table in the text it is written into is `"#dN"` (N from 1), and `exec.schema` adds a line
  for each to the schema the lowering reads. `exec.bind_table` and `exec.bind_join` find a derived table's name before the tree's and bind
  its definition, with no index and no key (so `via` reads it whole); `exec.scan_next` reads its rows in the order they were made;
  `execs.join_load` copies them as a joined table's; `ptype` finds a column's type in it. Each derived table is a table of its own to a join,
  so a derived table over `t` may be joined with `t` (6cy's rule that a table meets itself only once is about tables of the tree).
- *The statement's, and nobody else's*: `prepare` empties the room before it starts; `drive.run` empties it when the text is not one
  `prepare` wrote, and after every statement. A quoted name beginning with `#` in the statement is refused, so no text names one but the
  driver's.
- *An error raised computing a derived table refuses the statement* (`engine-order-dependent`): PostgreSQL computes it as part of the plan
  and pushes the outer conditions into it (`select * from (select k, 10 / g from t) d where k = 1` reads one row), so whether it meets the
  row that raises is its plan's. A refusal inside it refuses the statement with that refusal's tag.
- *Not quadratic*: a derived row is copied once into the room and once per read of it; measured (6, below) against the same SELECT on the
  table, at 10,000 and 20,000 rows.
- *Correlated subqueries keep what the engine does* (6ci, 6cl, 6cr: computed once by their keys, a LIMIT refused), now wherever they
  stand, inside a derived table or another subquery too, as the keyed forms are written in the text at their place; `lateral` is refused.

**3. Nesting (choice).** The subqueries are computed innermost first: a *pass* runs every subquery whose text has no `(select` in it,
wherever it stands, and writes the statement again with each in its place; the next pass finds their parents with nothing inside them, and
so on. The depth of a subquery is how many `(select` hold it, the statement's own subqueries at 1: **a subquery may stand at depth 4**, so a
statement takes at most four passes, and one with a subquery at depth 5 is refused `engine-too-big` before any of them runs (the depth is
counted on the tokens first). Each pass reads the previous pass's text from a buffer of its own (16 KiB, the text's limit since 6ac).
What a pass writes for a subquery is what 6ac to 6cy write, now also inside a derived table or another subquery: a subquery that is a whole
item of any SELECT's list is given the name PostgreSQL gives it (` as "max"`), so that the column of the derived table, or the item of the
subquery around it, is named as PostgreSQL names it.

**4. A scalar subquery with `order by ... limit` (choice).** One that names nothing around it is run as it is written, so its ORDER BY,
LIMIT and OFFSET are its SELECT's (they are answered today, measured). No row is null, one row its value, as before. **Two or more rows are
PostgreSQL's `21000` where the engine can know that PostgreSQL computes it**: among the items of a SELECT that is the statement, whose value
decides no row's presence. There the statement is run with a null in its place: if it gives a row, its answer is the error `21000`; if it
gives none, that answer is PostgreSQL's (which never computed the subquery); if it raises an error, it is refused `engine-order-dependent`
(PostgreSQL's projection may raise either first). Anywhere else two rows are refused as today (`subquery`). A correlated one with a LIMIT is
refused as 6cl refuses it. The value is bound as `bigint`, `integer`, `smallint`, `boolean`, `text`, and now also `timestamp`,
`timestamptz` and `interval`, whose texts the engine writes as PostgreSQL does and reads back (6bp, 6di); `bytea` stays refused.

**5. `distinct on` (choice).** Read by the driver, not the parser (which refuses it as before, so the proxy does too):
`select distinct on (e1, ..., em) items from ... [order by o1, ...] [limit L] [offset F]` is run as `select items, e1, ..., em from ...
order by o1, ..., e1, ..., em` with no LIMIT or OFFSET; of its rows, sorted, the first of each run of rows whose `e`s are equal (as
DISTINCT has them: by stored value, nulls equal) is kept, then F are skipped and L kept, and the `e` columns dropped. *Its errors,
PostgreSQL's* (`transformDistinctOnClause`): an ORDER BY expression that is one of the `e`s after one that is not, or an `e` that is in no
ORDER BY expression while one of them is not an `e`, is `42P10`, answered as an error (PostgreSQL raises it when it plans, whatever the
rows); an expression is an `e` when its IR is an `e`'s (so `t.g` is `g`), and a position (`order by 2`) is its item. *Ties*: where a row
ties the first of its group on every ORDER BY expression and differs from it in an item, which row PostgreSQL gives is its plan's, and the
statement is refused `engine-order-dependent` (with no ORDER BY, every group of more than one different row). L and F are integer
literals, or the statement is refused. Inside a derived table, its rows are the derived table's; **at the top level**, the SELECT is run
as a derived table and the statement becomes `select * from "#dN"`, which reads its rows in the order they were kept, the ORDER BY's.

**6. The IR and the effects (choice: no IR change, no verifier change).**

- Each SELECT run for a derived table, for each SELECT of a UNION inside one, and for each subquery at any depth, is a statement the
  engine ran: it is held to the token and recorded with the statement (6co), with the effects inference gives it, `read t` for each table
  and `read t.c` for each column it names.
- A statement that reads a derived table is lowered over `"#dN"`, which is no table: its IR would record `read #d1` and ask the token for
  it. What is held to the token and recorded for it instead is **its reading of the stored tables**: an IR `Select2` (`docs/spec/ir.md` 6)
  whose items are the columns of the tree's tables it names anywhere (items, WHERE, ON, GROUP BY, HAVING, ORDER BY), whose FROM is those
  tables (commas, no ON), with no other clause; if it reads only derived tables, nothing, as 6cn's SELECT of constants is nothing. Its
  inferred effects are exactly the statement's own less the derived tables'. The same is done for a subquery that reads a derived table.
  This is a choice of the kind 6ct made: the putting together of what was read is the engine's, and the record says what was read.
- So a commit's effects are what PostgreSQL's reading implies: `read t` and `read t.c` of each table and column a derived table, a
  subquery or the statement names, and nothing of the derived tables. `docs/spec/ir.md` and the three verifiers are unchanged, and
  `tests/authority.sh` holds what each program reaches as before (no new capability).

**7. Writes (choice).** `update ... from (select ...)` is refused `engine-unsupported` before the subquery runs (`update ... from` is
refused, `syntax`, by the parser), and `delete ... using` as before (`unknown-construct`); a derived table inside a subquery of a write
(`delete from t where k in (select k from (select ...) d)`) is computed as any subquery is.

**8. How a refusal of these gets out (choice).** `prepare` answers -1 and -2 as before, and now -3: the statement is refused with a tag, or
raises an error PostgreSQL raises when it plans (`42P10`), kept in `Sub`. The server and the test program then call `drive.refuse`, which
puts it in the `Run` as `run` would; after `run` of a text `prepare` wrote they call `drive.settle`, which applies 4's `21000`. New
SQLSTATEs: `21000` and `42P10`.

**9. Room (choice: a move by concern, unchanged).** `sqlstate` and `refusal_name` (codes to names) from `src/exec.cho` to `src/codes.cho`.
New files: `src/vtab.cho` (the room for derived tables, pure functions on its buffers: a table's place, its name, definition and rows, its
line in the schema, and the reading of the stored tables an IR names) and `src/derived.cho` (the driver's part: a derived table found in
the text, its alias and columns, run, a UNION inside it, `distinct on`, 21000), each in every build list that has `src/exec.cho`.

**Gate, written before the code.**

1. *The differential* (`tests/engine_check.py`, a fixed list `SUBFIXED` on tables with nulls, an empty table and duplicates, held to
   PostgreSQL 16, none refused): derived tables with WHERE, joins (with a table, with each other, a left join, a comma), GROUP BY,
   aggregates, ORDER BY, LIMIT and OFFSET inside and outside; `union` and `union all` inside; `distinct on` with ties broken, nulls, several
   expressions, positions, `t.g`, LIMIT and OFFSET, at the top level and inside; nested derived tables and subqueries at depths 1 to 4;
   scalar subqueries with ORDER BY and LIMIT giving 0, 1 and 2 rows (the 21000 among the items, and its 0-row answer); no alias, a column
   list, the names PostgreSQL gives; a time and an interval through a scalar subquery; parameters inside. And `SUBUNSUP`, refused on
   purpose, each beside PostgreSQL 16's answer (lateral, depth 5, a column list too long, duplicate names named, a tie in `distinct on`, an
   error inside a derived table, 21000 in a WHERE, `update ... from`).
2. *Random histories*: the generator's SELECTs are now and then wrapped as a derived table, or a scalar subquery put in a derived table
   (from a stream of their own, so the histories are otherwise the ones they were); seeds 1 to 3.
3. *Through the server*, by the extended protocol with a parameter inside a derived table and inside a nested subquery
   (`tests/engine_wire.py`); a token for one table refused a derived table over another, and the commit's record names its reads.
4. *The log*: commits made by `insert ... values ((select ... from (select ...) d))` and an update whose WHERE has a nested subquery verify
   with the three verifiers (`tests/engine_log.py`).
5. *Mutants* of `src/vtab.cho`, `src/derived.cho` and the glue, labelled `subquery:`, routed to `ENGINE_CHECK_ONLY=subquery`, all killed.
6. *Measured*: a SELECT of a derived table over 10,000 rows (and 20,000) against the same SELECT on the table.

**As built** (2 Dec 2026).

- *Room first, each a move by concern and unchanged:* `sqlstate` and `refusal_name` from `src/exec.cho` to `src/codes.cho` (their callers in `src/serve.cho`,
  `src/drive.cho` and the test program name `codes.` now); the text pass, `prepare` and `item_name`, from `src/drive.cho` to `src/pass.cho`, where 6ae's
  mutants of it now point (`drive.prepare` is the entry the server calls, and calls it). 23 mutants whose text moved were re-anchored to the new files, and ten
  whose lines this slice changed were rewritten to break the same thing in the new lines; all killed, with the rest of their groups (78 runs).
- *Code.* `src/vtab.cho` (new): the room for derived tables, pure functions on `Work.vt` and `Work.vti` (a table begun, a row added, the rows of the last one
  emptied for a UNION's one of each, a type widened, a joined table's rows loaded, the schema's lines), and the reading of the stored tables an IR names
  (`reads_derived`, `shape`). `src/derived.cho` (new): the depth, a leaf, the place of a `(select` (FROM, LATERAL, an UPDATE's FROM), a derived table with its
  alias and column list (`table`), its SELECT run with a UNION inside (`compute`, `part`, `one_of_each`), DISTINCT ON written again (`distinct_on`) and its rows
  kept (`keep_first`, 42P10 by PostgreSQL's rule, ties refused), and the statement's state for after it (`refuse`, `why`, 21000). `src/pass.cho`: passes
  innermost first, a mark of the list of items for each depth of parentheses (inherited by a call's or a cast's), the derived table's branch, 21000, a time and an
  interval bound. `src/exec.cho`: the two buffers in `Work`, `bind_derived` for the first table and a joined one, a derived table's scan, its lines in
  `schema`. `src/execs.cho`: `join_load` of a derived table, `order_cmp`. `src/ptype.cho`: a parameter's type from a derived table's column. `src/subq.cho`:
  four buffers in `Sub`, `keep_read` keeping the reading of stored tables. `src/drive.cho`: `refuse`, `settle`, `permitted_read` and `keep_stmt` (the token and
  the record of a statement over derived tables), the room emptied for a text `prepare` did not write. `src/codes.cho`: `21000`, `42P10`. `src/serve.cho` and
  `proxy/enginecheck.cho`: `refuse` for -3, `settle` after a prepared text. Every build list that has `src/exec.cho` has `src/vtab.cho`, and every one that has
  `src/drive.cho` has `src/codes.cho`, `src/pass.cho` and `src/derived.cho`.
- *Tests.* `tests/engine_check.py`: `SUBFIXED`, **152 statements on five tables, none refused, each answer PostgreSQL 16's** (`dq1` with nulls and repeated
  values, `dq2`, the empty `dq0`, `dqt` of times, `dqb` of 40 texts of 1,500 to 2,943 bytes): derived tables with and without an alias, a column list shorter
  than the columns, the names PostgreSQL gives (`count`, `?column?`, a quoted alias, an alias that is a table's name); WHERE, GROUP BY, HAVING, aggregates,
  ORDER BY, LIMIT and OFFSET inside and outside; joins with a table (the one the derived table reads too), with another derived table, left, comma; empty
  tables and a join with nothing; `union` and `union all` inside, integers of two widths, nulls, three SELECTs; DISTINCT ON with ties broken, nulls, two
  expressions, positions, `t.g`, LIMIT and OFFSET, no ORDER BY, at the top and inside, and its two `42P10`s; nesting at each depth to 4, a scalar subquery in
  a derived table and in a subquery's WHERE, a derived table in an `in`, a scalar subquery and an `exists`; scalar subqueries with ORDER BY and LIMIT of one
  row, none, two (`21000`; its answer of no row; an aggregate's one row over an empty table; `limit 0`), OFFSET, a `timestamptz` and a `timestamp`;
  parameters inside, and one used twice bare against a derived table's columns; correlated subqueries inside a derived table (a count, an `exists`, a
  value: keyed, as 6ci and 6cl compute them); an insert, two updates and a delete that read through derived tables.
  `SUBUNSUP`, **26 refused on purpose, each beside PostgreSQL 16's answer** (LATERAL twice, depth 5, a column list too long, two columns of one name named
  and read by `*`, a name with a space, an interval column, DISTINCT ON's ties, its NULLS FIRST, its LIMIT by parameter, an error inside a derived table that
  PostgreSQL's plan does not meet, 21000 in a WHERE, under a CASE and after an item that raises, `update ... from`, a derived table that names the statement
  around it (in an `exists` and in a scalar subquery), the driver's own name spelled, a UNION's ORDER BY inside, a UNION of integer and text inside, a subquery under a cast among the items).
  `ENGINE_CHECK_ONLY=subquery` runs the two alone, in under a second. 6ac's pinned refusal of a subquery in another (`UNSUP`) is answered now and is in
  `SUBFIXED`'s form; 6di's of a scalar subquery of an interval is answered in a WHERE and with an alias (`INTFIXED`). The random histories: now and then a
  SELECT of the history is read as a derived table, counted, or in another (149, 156 and 176 of them in seeds 1 to 3, 36, 32 and 41 of those with parameters, drawn
  from a stream of their own so the histories are otherwise the ones they were); the three seeds agree. `tests/engine_wire.py`: `subqueries`, through the
  server by the extended protocol with parameters inside a derived table, a nested one, a DISTINCT ON, a scalar subquery with `LIMIT $1` of one row and of two
  (`21000`), an insert and an update that read through derived tables; its log at L2 with statements and by the three verifiers; and in `logins`, a token for
  one table refused five statements that read the other only through a derived table and one that joins a derived table of its own table with the other, one
  of its own table through two answered, and the record of a
  transaction that read through one naming `read lu` and `read lu.v` and nothing of the derived table. `tests/engine_log.py`: `subqueried`, five commits
  made by statements that read through derived tables, nested ones, DISTINCT ON, a scalar subquery with LIMIT, a join of a stored table with a derived one (a
  column read only in its ON, another only in its WHERE): their statements counted (3, 3, 7, 2, 3), their effects exactly the ones written in the test, the
  log at L2 with statements by the three verifiers of L2 (and refused with a statement taken out or changed) and by the three of L3a.
- *Mutants.* 54 new: 44 in `tests/mutants.py engine` labelled `derived:` (the room, the depth, leaves, the place, the alias and column list, two columns of one
  name, a UNION inside, DISTINCT ON, the passes, the marks of the lists of items, 21000, the types bound, the executor's binding, scan and schema, a
  parameter's type), judged by `ENGINE_CHECK_ONLY=subquery`; 6 labelled `log:` (a statement over derived tables told as itself, what it read not told, an ON,
  a WHERE, the derived tables named, a subquery over them kept as itself), judged by `tests/engine_log.py`; 4 in `wire` labelled `subtoken:` (the token asked
  for the derived tables, not for what was read, the server's `refuse` and `settle`), judged by `tests/engine_wire.py`. All killed. Three first survived and were
  killed by statements added for them: a derived table's row running to the end of all the rows (values past the definition's are never read, until the rows
  pass the 64 KiB a bound row holds: `dqb`'s long texts), and the driver's name spelled (with an alias the lowering looks the alias up, not the name: the case is
  now one with no alias), and what a statement over derived tables read not asked of the token (every case read the other table inside the derived table:
  one now joins a derived table of its own table with the other). One was dropped as equivalent: LATERAL taken for a derived table leaves the word in the text, which the parser refuses (only the tag
  differs). Not written, as equivalent: `same_item` without its shortcut for one item (it compares an item's IR with itself); `join_load` reading the tree for
  a derived table too (no key of the tree is under a derived table's number); `shape` keeping a column twice (effects are a set); a derived table joined with
  itself (no statement can name one twice); an UPDATE's FROM taken for a derived table (the parser refuses `update ... from`). And the four mutants of 6ac
  labelled `subquery:`, which the new route first took by its prefix, are judged by the whole differential as before (this slice's are `derived:`).
- *Measured* (`python3 scripts/measure_key.py build/engine derived`, three runs, one machine, a server with no log key, the mean of 20 statements by the simple
  protocol), ranges over the runs, on 10,000 rows and on 20,000: all the rows, **21.5 to 25.3 and 45.4 to 46.4 ms** from the table, **23.6 to 27.0 and
  50.6 to 53.5 ms** from a derived table of them; a count with a condition, 6.4 to 9.1 and 12.1 to 17.5 against 8.3 to 9.4 and 19.8 to 23.7; GROUP BY, 8.4
  to 9.0 and 18.4 to 22.5 against 9.9 to 11.5 and 16.2 to 25.7; ORDER BY with LIMIT 10, 6.4 to 8.4 and 16.0 to 19.4 against 8.8 to 10.5 and 18.9 to 22.5;
  a count, 4.9 to 6.0 and 8.4 to 13.2 against 8.2 to 10.0 and 12.9 to 17.8 through two derived tables, one in the other; DISTINCT ON, 12.2 to 14.2 and 21.8
  to 22.1, beside a GROUP BY of the same groups, 9.6 to 11.7 and 16.4 to 18.5. So a derived table costs a few milliseconds per 10,000 rows on top of the
  reading (the copy into the room and the reading out of it, about 0.2 to 0.4 µs a row), and twice the rows cost about twice: it grows with the rows, as the
  table's own reading does, not with their square.
- *Found on the way.*
  - **PostgreSQL 16 takes a derived table with no alias** (16 made it optional): the brief this slice was written from said 16 requires one. It is answered.
  - **Two columns of one name gave a wrong answer**: `select * from (select k::text, 'x', k + 1, ...) d` has three columns named `?column?`, and a column is
    read by its name (the IR's `Col` names the table and the column), so `*` gave the first one's values for all three. The first run of `SUBFIXED` found it;
    such a table is refused wherever a `*` or the name reads it, and answered where nothing does (`count(*)`).
  - 6di's finding that a scalar subquery is computed with `distinct` was wrong (corrected there): what refused an interval, and a time, was the list of
    types a value is bound as. Both are bound now, so a scalar subquery of the latest time, the common case of `order by ... limit 1`, is answered.
  - The mark of a list of items, made one per depth of parentheses, first lost the list inside a call's or a cast's parentheses: `select cast((select count(*)
    ...) as text)` was answered with the column named `text`, where PostgreSQL says `count` (6cl refuses it). 6ac's pinned refusal found it; a parenthesis that
    is no subquery's now takes its parent's mark.
  - The reading of the stored tables first walked an `Opt`'s flag as a node, and every statement over derived tables was refused `effect-denied` (no token
    was even set): the first run showed it.
- *Not yet.* `lateral`, a derived table that names the statement around it, and a correlated scalar subquery with a LIMIT (6cl); `21000` anywhere but a whole
  item of a SELECT that is the statement; two columns of one name read by that name or by `*`, a name with a space or a colon, an interval column in a
  derived table; DISTINCT ON with `nulls first|last` (the engine's ORDER BY refuses them) or a LIMIT or OFFSET by parameter; `update ... from` and `delete ...
  using`; a SELECT with no FROM as a derived table; an index or a key bound for a derived table (it is read whole, its WHERE applied after the copy); CTEs.
  *(Corrected by 6dk: a SELECT with no FROM as a derived table, and CTEs, read-only and one that writes, are answered since 6dk 2 and 3.)*

## 6dk. Statements: `insert ... select`, a SELECT with no FROM, and `with` (design, written before the code)

**Why.** 6df's fourth item. What a client writes and the engine refuses, measured with `build/enginecheck` at c57b8c7: `insert into t (k, n, v)
select ... from t where ...` (the parser's `insert-select`: only 6ac's form with no FROM is taken); `select coalesce((select ...), -1)`, `select
(select count(*) ...)`, `select exists (...)`, `select 1 where exists (...)`, `select $1::bigint + 1`, a derived table `(select $2::bigint as k)`,
`k in (select 1)` (`engine-unsupported`, `cannot-lower`, `subquery`: 6cn answers constants alone); and `with u as (update ... returning 1) select
count(*) from u` and `with x as (select ...) select ... from x` (`unsupported-statement`). The common shapes are the next number of a key (`insert
... select $1, coalesce(max(v), 0) + 1, ... from t where k = $1`), a row inserted only under a condition, a value or a flag read with nothing around
it, and a write whose rows are counted.

**What the engine has to work with** (read: `src/stmt.cho` `insert`, `src/drive.cho` `run` and `bare`, `src/execd.cho` `constant_row`,
`src/execw.cho` `insert`, `src/pass.cho`, `src/subq.cho` `scalar`, `src/derived.cho`, `src/vtab.cho`, `src/exec.cho` `start`, `src/session.cho`
`close`, `src/wire.cho` `rows_kind`, `src/lower.cho` (the SELECT with no FROM), `docs/spec/ir.md`).

- *The IR* (`docs/spec/ir.md` 2, 6): an `Insert` is a table, its columns and rows of expressions, and a row that names a column (`Col`) is
  malformed; no tag of v1 or v2 holds a SELECT inside an INSERT, a subquery, or a CTE (§1 says so: "no subqueries, no `RETURNING`, no CTEs").
  A `Select2` needs a FROM. The one SELECT with no FROM the lowering takes is `select f(...)` of one call and nothing else, which is the
  statement `Call` (tag 5: the expression `Call` with another tag).
- *What the engine already does around them*: a subquery is computed before its statement and a parameter with a cast is put in its place
  (6ac), what it read held to the token and recorded with the statement (6co); a derived table is computed into the statement's room and read
  as a table, and a statement over derived tables is recorded as what it read of the stored tables (6dj, `vtab.shape`). RETURNING runs a
  SELECT over the rows a write kept, and records it after the write (6aa, 6au). An INSERT's rows are made (`checked`, `staged`), then stored
  in order by `store_rows`, which holds each to the table (nulls, checks, keys, unique indexes, ON CONFLICT) and looks references up at the
  end (6ca). A constant that raises is noted before any row (`checked`), as PostgreSQL raises it when it plans.
- *How a statement's write reaches its commit*: `session.close` commits when the tree the statement leaves is another and `exec.changes_of`
  is above 0; the kind of the statement plays no part. A SELECT's `exec.start` empties the counts and changes, so a write followed by a read
  in one statement has to keep them across the read.
- `src/lower.cho` is at 1,987 lines, `src/parse.cho` 1,969, `src/exec.cho` 1,925, `src/execs.cho` 1,906, `src/stmt.cho` 1,853, `src/drive.cho`
  1,491: nothing is added to the first five but a few lines, and the new code goes into new files.

*Measured on PostgreSQL 16.15 here* (each is a statement of the gate below):

- `insert ... select` reads the table as it was before the statement: `insert into t (k, n, v) select 1, coalesce(max(n), 0) + 1, 'z' from t
  where k = 1` inserts one more than the largest; `insert into t select k, n, 'q' from t` is `23505` on the first row (its own key), and with `on
  conflict do nothing` inserts none.
- An item is assigned to its column as a VALUES item is: an integer into a `text` column is its text; a `text` into a `bigint` is `42804`;
  `5000000000::bigint` into an `integer` is `22003` **even with `where false`** (the constant is cast when the statement is planned); an item of a
  column out of range is `22003` at its row. A literal or a parameter with no type (`'x'`, `$2`, `null`) takes the column's type, as in VALUES.
- `select 1 where false` is no row; `select 1/0 where false` is `22012` (folded when planned); `select 1 where 1` is `42804`. The columns of a
  SELECT with no FROM are named `?column?`, after a call (`coalesce`), after a scalar subquery's own item (`count`), and `exists`.
- `with u as (update s set x = 99 where id = 1 returning id) select x from s where id = 1` answers the old `x`: the SELECT reads the tables
  as they were before the statement, and the rows the CTE returns. `with d as (delete ...) select count(*) from d`, a writing CTE with no
  RETURNING read by name, is `0A000`. Two writing CTEs in one statement are answered. `with x as (select ...)` referenced twice is answered.

**1. `insert ... select ... from` (choice: PostgreSQL 16's semantics).**

- *The shape*: `insert into t [(columns)] select [distinct] items from ... [where ...] [group by ...] [having ...] [order by ...] [limit ...]
  [offset ...] [on conflict do nothing | on conflict (...) do nothing] [returning ...]`, the SELECT anything the engine answers (joins,
  aggregates, derived tables, subqueries, a UNION). `on conflict ... do update` is refused when more than one row is selected, as a VALUES list of
  several rows is (`engine-unsupported`; PostgreSQL's `21000` where two rows meet one key). *(Corrected by 6dk's build: it is refused whatever the
  rows, by the parser, `on-conflict`: the statement is written again in 6ac's form, which takes no DO UPDATE.)* A `nextval` in it is refused (PostgreSQL
  draws one a row; 6ad draws one a statement).
- *Computed before the statement, into the derived tables' room* (6dj): the driver runs the SELECT as a derived table, so it reads the tables
  as they were (PostgreSQL's snapshot) and its rows are bounded by the room: 262,144 rows and 16 MiB of rows (an answer's), past which the
  statement is refused **`engine-too-big`, never cut short**. An item that is a literal of no type, a parameter of no cast or `null` alone is
  not computed there (a `0` stands in its place, which keeps the positions an ORDER BY or a GROUP BY names): it is assigned to its column as a
  VALUES item is. *(Corrected by 6dk's build: every item that is a constant, literals, parameters, casts, operators and parentheses with no column and no
  call, is written again as it is, not only one of no type: a constant computed in the SELECT missed PostgreSQL's `22003` of `5000000000::bigint` into an
  `integer` with `where false`, which is raised when the statement is planned.)* In a SELECT with a UNION every item is computed (PostgreSQL types a
  UNION's own literals as `text`).
- *Then inserted as one VALUES row, once for each row*: the statement is written again as `insert into t (columns) select X1, ..., Xm [on
  conflict ...] [returning ...]` (6ac's form with no FROM), where `Xi` is the item as written for one not computed and `($p::type)` for one
  computed, `$p` a parameter of the engine's own (6ac), of the derived table's column type; the executor makes that row once for each row of
  the derived table, the parameters bound to that row's values (their text, read back as 6dj binds a scalar subquery's value). So each value
  is assigned to its column as PostgreSQL assigns a value of that type (integer widths with `22003`, an integer into `text`, `text` into an
  integer `42804`), and a constant of the row is checked before any row (`22003` with no row). A `bytea` column of the SELECT is refused
  (`engine-unsupported`; a text that is read back as one is not bound here, 6dj).
- *Order of errors, PostgreSQL's*: the rows are stored in the SELECT's order, each held to the table before the next (`store_rows`); an error
  in making row `j` (`22003`) is raised after rows `0` to `j - 1` are stored, so a key met twice before it is `23505` first; a reference that
  finds nothing is the statement's error at its end (6ca), after every row. An error raised computing the SELECT refuses the statement
  (`engine-order-dependent`, as 6dj's derived tables: PostgreSQL might meet it after a row's error).
- *Identity columns, defaults, generated columns, checks, references, unique indexes* are the INSERT's, unchanged.

**2. A SELECT with no FROM (choice).**

- *The shape*: `select [distinct] items [where condition]`, the items and the condition any expression of constants, parameters with a
  type, casts, calls and the values the driver put in for scalar subqueries, `exists (...)` and `in (select ...)` (6ac, 6cf, 6ck); no
  other clause (`group by`, `having`, `order by`, `limit`, `offset`: refused as before). One row, or none if the condition is false or null.
- *Wherever it stands*: as the statement; as a subquery's SELECT (a scalar subquery, an `exists`, an `in`'s list) and as a derived table's
  (`from (select $2::bigint as k) p`), through `subq.scalar`, which all of them go through.
- *Errors*: a condition that is not a boolean is `42804`; an error of the statement's types (`42883`, `42804`) is raised; an error of a
  value (`1/0`) is refused as 6cn refuses it (PostgreSQL folds constants when it plans, with or without the condition). A parameter alone,
  with no type (`select $1`), is refused (PostgreSQL's `42P18`). *(Corrected by 6dk's build: PostgreSQL 16 does not say `42P18`. By the simple protocol
  there is no parameter, `42P02`; by the extended protocol it types the parameter `text` and answers. The engine refuses both, `engine-unsupported`.)* `now()` stays refused (it is no call: below).

**3. `with` (choice).**

- *A read-only CTE*, `with x [(columns)] as [[not] materialized] (select ...)`: written into the text in place of each reference to `x` in a
  FROM (after FROM, JOIN, or a comma of one) as the derived table `(select ...) as x [(columns)]`, so it is computed as 6dj computes one,
  once for each reference; a later CTE may read an earlier one. PostgreSQL inlines such a CTE or computes it once; both read one snapshot, so
  the rows are the same.
- *A writing CTE*, `with u [(columns)] as (insert | update | delete ... [returning ...]) select ...`: the write runs first, as the statement
  it is (its token, its RETURNING, its changes); the rows it returns become a derived table, read by the SELECT where it names `u` in a FROM;
  the SELECT then runs over the tree as it was before the write (PostgreSQL's snapshot: it sees the tables as they were, and the write only
  through `u`). The statement's answer is the SELECT's; the tree it leaves is the write's. `u` read in a subquery of the SELECT, a writing CTE
  without RETURNING that the SELECT names, a second writing CTE (PostgreSQL answers it), a writing CTE whose own body is an `insert ...
  select ... from`, and a main statement other than a SELECT after a writing CTE are refused (`engine-unsupported`). `with recursive` is
  refused (`engine-unsupported`); so is a CTE name spelled twice.
- *Where*: the read-only CTEs and the subqueries are the driver's text pass (`prepare`); the writing CTE is `drive.run`'s, which runs the
  write and the SELECT as two statements of its own and keeps the write's counts and changes across the SELECT (restored after it).

**4. The IR and the effects (choice: no IR change, no verifier change).** Each statement is recorded as what it writes and what it reads,
in the IR there is:

- `insert ... select ... from`: the `Insert` of the one row written again (its values are the engine's parameters and the items not
  computed; no `Col`), `write t`; the SELECT run for the derived table, recorded as 6dj records a SELECT it ran (`read` of each table and
  column it names, `call` of each call); and the RETURNING's SELECT, as 6au. A token that may write `t` and not read `s` is refused `insert into
  t select ... from s` (`42501 effect-denied`), before anything runs. The rows written are in the commit's facts, as every INSERT's are; the
  `Insert` is the shape of each row, as an INSERT with parameters is.
- A SELECT with no FROM: each outermost call of its items and its condition is recorded as the statement `Call` of that call (the form the
  lowering already gives `select f(...)`), held to the token as `call f`; what its subqueries read is recorded as 6co records it. One with no
  call and no subquery reads nothing and is in no record (6cn). Inside a subquery, its calls are what the subquery is recorded as.
- `with`: a read-only CTE is a derived table (6dj: what it read of the stored tables); a writing CTE is its write's statements (the IR of the
  write and of its RETURNING), then the SELECT's reading of the stored tables, then the subqueries': exactly the statements that ran. So a
  commit's effects are those of the writing statement plus the reads. `docs/spec/ir.md` and the three verifiers are unchanged, and
  `tests/authority.sh` holds what each program reaches as before.
- *Open, for an IR change*: none needed by 1 to 3. A record that says *which* rows an `insert ... select` wrote in the IR (rather than in the
  facts) would need an `Insert` whose rows are a SELECT (a v4 tag); it is not proposed.

**5. Through the server (choice).** The extended protocol's Describe of a `with` that writes is refused `describe-statement` (it would run
the write), as one with RETURNING is (6da): `wire.rows_kind` says 2 for a text whose first word is `with` and that has `insert`, `update` or
`delete`. *(Corrected by 6dk's build: it was already refused, and `rows_kind` is unchanged. A Describe runs a statement only when `drive.reads_only`
says it only reads, which takes a `select` alone, so every `with` is refused `describe-statement`, a read-only one too; the change to `rows_kind` was
written, found unreachable by its mutant, and taken out.)* A `with` is never read beside a transaction (`drive.reads_only` takes a `select` alone).

**6. Correlated scalar subqueries (stretch: built only if 1 to 5 are done and green).** 6cl computes one that names the statement around it
by one equality, once, keyed; nested inside an `in (select ... where c = (select ...))` or another scalar subquery it is refused. Computed
for each outer row, with a bound on the work, would answer those.

**7. Room (choice).** New files: `src/insel.cho` (the driver's part of 1: the INSERT's SELECT found, its items, computed, the row written
again), `src/nofrom.cho` (2: the shape, the row, the calls recorded), `src/cte.cho` (3: the CTEs read, a reference written as a derived table
or as the writing CTE's, the writing CTE's rows kept). Each in every build list that has `src/derived.cho`.

**Gate, written before the code.**

1. *The differential* (`tests/engine_check.py`, `STMTFIXED` on tables with nulls, an empty table, a composite key, a check, a reference and a
   unique index, held to PostgreSQL 16, none refused): `insert ... select` with WHERE, joins, aggregates, the next number of a key, casts of
   parameters and constants, `distinct`, `order by ... limit`, a UNION, a derived table, a subquery, zero, one and many rows, nulls, RETURNING
   with a cast, ON CONFLICT DO NOTHING (with and without a target), the errors `23505`, `23502`, `23514`, `23503`, `22003` (of a row and of a
   constant with no row), `42804`, the table read as it was; `insert ... select ... where` with no FROM under a subquery's condition; SELECTs with
   no FROM (constants, parameters, expressions, scalar subqueries, `exists`, casts, a WHERE true, false and null, the names PostgreSQL gives),
   as a derived table and in an `in`; `with` writing (update, delete, insert, each with RETURNING read by `count(*)`, its columns, a WHERE, a
   join with a table that it wrote, which shows the old rows) and read-only (once, twice, a column list, one reading another). And `STMTUNSUP`,
   refused on purpose, each beside PostgreSQL 16's answer (two writing CTEs, `with recursive`, a writing CTE read in a subquery or without
   RETURNING, `select $1`, ON CONFLICT DO UPDATE of several rows, a `nextval`, a `bytea` item, a SELECT past the room). `ENGINE_CHECK_ONLY=
   statements` runs them alone.
2. *Random histories*: the generator now and then writes an insert as `insert ... select ... from` another table of the history, and a
   write with RETURNING as a writing `with` whose rows are counted (from a stream of their own); seeds 1 to 3.
3. *Through the server* (`tests/engine_wire.py`), by the extended protocol with parameters: the next number of a key by `insert ... select`
   with `$1` used twice, a row under a condition, a SELECT with no FROM of a parameter's cast and of a subquery, a writing `with`; and a token
   that may write `t` and not read `s` refused `insert into t select ... from s`, and one that may read both answered.
4. *The log* (`tests/engine_log.py`): commits made by `insert ... select` and by a writing `with`, their statements counted and their
   effects exactly those written in the test, verified by the three verifiers at L2 and L3a; `tests/engine_crash.py` with `insert ... select`
   in its histories, the insert's path having changed.
5. *Mutants* of the new files and the glue, labelled `statements:`, routed to `ENGINE_CHECK_ONLY=statements`; the log's labelled `log:`, the
   server's in `wire`.
6. *Measured*: an `insert ... select` of 10,000 rows against 10,000 inserts in one transaction.

**As built** (2 Dec 2026). 1 to 5 are built; 6 is not (below). No IR change and no verifier change: `docs/spec/ir.md` and the three verifiers are
untouched, and `tests/authority.sh` passes as before.

- *Code.* `src/insel.cho` (new, 289 lines): `spot` (an `insert into t [(columns)] select` with a FROM or a UNION at its own depth, before its ON CONFLICT or
  RETURNING), `tail`, `constant_end` (an item of literals, parameters, casts, operators and parentheses, its alias taken off), `rewrite` (the SELECT written into
  `b.text` with ` 0 ` for each constant item, computed by `derived.compute`, and the statement written again as `insert into t [(columns)] select X1, ..., Xm
  tail`, each computed `Xi` a `($p::type)` of a parameter of the engine's own added null, its column of the derived table noted). `src/cte.cho` (new, 347):
  `read` (the CTEs, their column lists and bodies, which of them writes; `recursive`, a name twice, more than 8, a body that is no SELECT, INSERT, UPDATE or
  DELETE, two that write and no main statement refused), `inline` (each reference to a read-only CTE at a FROM's place written as `(body) as name [(columns)]`),
  `parts` (the writing CTE and its main statement), `refs` (the main statement's references to the writing CTE written as the derived table of its rows; one in a
  subquery refused). `src/nofrom.cho` (new, 203): `shape`, `engine_call`, `calls` (each outermost call of the items and the WHERE as the statement `Call` it is),
  `row` (the row, or none, over nothing, by `execd.constant_row`): 6cn's branch moved out of `src/drive.cho` and grown by the WHERE, the parameters, the
  calls and the subqueries. `src/vtab.cho`:
  the row source (`set_source`, `source`, its parameters' first number, count and where their text ends, and the derived column each takes, `vti[4..7]` and
  `vti[160..]`), emptied with the room. `src/execw.cho` `insert`: with a row source, the one row's constants checked first (`before_rows`, `22003` with no row),
  then the row made once for each row of the source with its parameters bound again (`bind_row`, each value's text as `answer.text` writes it), a row that
  raises stopping the making, the rows before it stored, and their error first. `src/pass.cho`: a `with` inlined before the passes, an `insert ... select`
  rewritten after them, and a CREATE or ALTER left alone. `src/drive.cho`: `with_run` (the writing CTE run as a statement of its own, its rows made a derived
  table by `returned_table`, the main SELECT run over the tree as it was with the write's counts and changes kept aside, the record put together), the branch
  of `run` that takes a SELECT with no FROM through `nofrom`, and an `insert ... select` or a `with` in a failed transaction answered `25P02`. `src/subq.cho`:
  a buffer for the CTEs' text; `src/exec.cho`: `changes_set`; `proxy/enginecheck.cho`: the changes of a SELECT
  that wrote printed. The three new files are in every build list that has `src/derived.cho` (`scripts/check.sh` twice,
  `tests/authority.sh`, `tests/mutants.py` twice); `src/answer.cho` is added to the export tool's lists, as `src/execw.cho` now imports it.
- *Tests.* `tests/engine_check.py`: `STMTFIXED`, **96 statements on four tables, none refused, each answer PostgreSQL 16's** (`st1` of a composite key, `st2`
  with nulls, the empty `st0`, `st3` with a check, a reference and a unique index): `insert ... select` with WHERE, joins, GROUP BY and HAVING, the next number
  of a key (three times, by parameters with and without casts, one used twice), `distinct`, `order by ... limit`, a UNION and a UNION ALL, a derived table, a
  scalar subquery among the items, zero, one and many rows, nulls, RETURNING with a cast and `*`, ON CONFLICT DO NOTHING with and without a target, its own table
  read as it was (`23505` on the first row), the errors `23505`, `23502`, `23514`, `23503`, `22003` of a row and of a constant with no row, `42804`, and a key met
  again before an integer out of range on the next row (`23505` first); SELECTs with no FROM of constants, parameters, scalar subqueries, `exists`, casts, a
  WHERE true, false, null and of a subquery, the names PostgreSQL gives, as a derived table and in an `in`; `with` writing (an update, a delete, an insert, each
  with RETURNING read by `count(*)`, by its columns, with a WHERE, joined with the table it wrote, which shows the old rows, a column list) and read-only (once,
  twice, a column list, one reading another, beside a writing one). `STMTUNSUP`, **19 refused on purpose, each beside PostgreSQL 16's answer** (`with
  recursive`, and a CTE named `recursive`; two writing CTEs; a writing CTE read in a subquery, read without RETURNING (`0A000`), or before a main statement that
  is no SELECT; a name twice (`42712`); a writing CTE whose own body is an `insert ... select ... from` (PostgreSQL's `23505` there); `select $1` (`42P02`); `upper` with no FROM; `now()`; `1 / 0`
  with no FROM and in an `insert ... select` with no row (`22012`); a `nextval` of no sequence; ON CONFLICT DO UPDATE; an ORDER BY before a UNION (`42601`);
  an error raised computing the SELECT (`22012`, 1's `engine-order-dependent`); a name a writing CTE returns twice; `$1` used twice with no cast and no
  FROM, which no column types, 6cg). Six refusals of a SELECT with no FROM (6cn's and 6ac's) are answered now
  and are in `FIXED`. `ENGINE_CHECK_ONLY=statements` runs them alone. The random histories: now and then an INSERT of the history is written as `insert ...
  select ... from` another table, and a write with RETURNING as a writing `with` whose rows are counted or read, from a stream of their own (42, 35 and 30
  of the first kind, 105, 86 and 83 `with` in seeds 1 to 3, the histories otherwise the ones they were); the three seeds agree. `tests/engine_wire.py`: `statements_wire`, by the extended
  protocol, the next number of a key with a bare `$1` used twice, a row under a condition, a SELECT with no FROM of a parameter's cast, a subquery and an
  `exists`, one as a derived table, a writing `with` committed, and one described first refused `describe-statement`, writing nothing; in `logins`, a token that
  may write `lt` and not read `lu` refused `insert into lt select ... from lu` by both protocols, one for both answered, a writing `with` of `lt` answered, one
  whose SELECT reads `lu` refused, and one for a token that may not read `lt` refused. `tests/engine_log.py`: `statemented`, four commits made by two `insert
  ... select`, a writing `with` whose SELECT also reads a stored table, and a transaction of both: their statements counted (2, 2, 3, 4), their effects exactly
  the ones written in the test, at L2 with statements by the three verifiers of L2 (and refused with a statement taken out or changed) and by the three of
  L3a; its random histories have writing `with`s (their two statements counted from the change lines they print). `tests/engine_crash.py`: an `insert ...
  select` in two of its six steps and a writing `with` in one, every crash point (215 steps, 430 crashes).
- *Mutants.* All in `tests/mutants.py engine`, all killed: 19 new, 2 of 6cn's rewritten, 2 re-anchored, 1 dropped. 16 labelled `statements:` (an insert ...
  select not spotted, a constant item computed, ON CONFLICT taken into the SELECT, the parameters taking the first columns, one row whatever the source has,
  the parameters bound once, a row that raises stopping nothing, no row ending at the row, a CTE not inlined, `with recursive` read as `with`, a name twice
  taken, W's changes dropped, the main SELECT reading the tree W wrote, W's changes not kept aside, a returned name twice taken, a parameter used twice with no
  cast answered), judged by `ENGINE_CHECK_ONLY=statements`; one labelled `with:` (a refused statement's draws kept), judged by the whole differential on three
  seeds, since the second seed found it; four labelled `stmts:`, judged by `tests/engine_log.py`: a writing `with`'s commit naming only its SELECT, only its
  write, and 6cn's two of `wire` rewritten for what 6dk 2 turned round (a SELECT with no FROM was in no record, and is now the `Call` of each call: one not
  recorded, and a call taken for a constant). Four first survived and were killed by statements added for them: a parameter used twice with no cast answered
  (no case had one with no FROM: `select coalesce($1, $1)` now), a row that raises stopping nothing (no case had an error of a stored row before the row that
  raises: one now has), `with recursive` read as `with` (the parser's next token refused it anyway: a CTE named `recursive` now shows it), and a writing
  `with`'s commit naming only its write (its SELECT read nothing stored in every case: one now joins a table); 6cn's two rewritten first survived too, `wire`
  holding nothing of a read's record, and are killed by a SELECT with no FROM in a transaction of `statemented`. 6cn's two of `src/drive.cho` whose text moved
  to `src/nofrom.cho` were re-anchored, and one was dropped: `values bound are no matter` held 6cn's refusal of a parameter, which 6dk 2 answers. One written
  for 5 was dropped with the code it judged (5's correction). Not written, as equivalent: the item count of an `insert ... select` checked against the derived
  table's (they are the same SELECT's), and the ` 0 ` written for a constant item replaced by another constant (only its position is read).
- *Measured* (`python3 scripts/measure_key.py build/engine statements`, two runs of three, one machine of 4 cores, a server with no log key, the simple
  protocol): 10,000 rows of three columns copied by **one `insert ... select`: 211 to 300 ms**; the same rows inserted by **10,000 INSERTs in one
  transaction: 4,735 to 5,436 ms**, about 20 times as long. The difference is the work a statement costs (its text read, lowered, held to the token and
  recorded, and a round trip) against the work a row costs; the one statement's 10,000 rows are bound and checked one by one, as the INSERT's own are.
  6dj's room bounds one at 262,144 rows (`engine-too-big`, never cut short).
- *Found on the way.*
  - **An aggregate's SELECT writes into the buffer of changes** (`w.chg` is its scratch): the main SELECT of a writing `with` that counted its rows overwrote
    the write's changes, and the test program read past them (a crash, found by the first `count(*)`). The changes are copied aside and back around it.
  - **A name a writing CTE returns twice was read wrongly**: `with w as (insert ... returning cast(k as text), *) select * from w` has two columns named `k`, and
    `*` gave the first one's type for both (the second seed found it). It is refused, as 6dj refuses a derived table's, **and the refusal gives back what the
    write drew**: the write had run and drawn an identity value, which a refused statement must not (the next insert's value was one more than PostgreSQL's).
    The draws noted before the write are put back when the statement is refused after it.
  - **A subquery in a CREATE TABLE's check would have been computed into the definition** once a SELECT with no FROM is answered: `create table c (n integer
    check (n > (select 1)))` became `check (n > 1)`. `prepare` leaves a CREATE or an ALTER alone, and it is refused `subquery` as before (PostgreSQL's `0A000`).
  - **An `insert ... select` in a failed transaction was refused `insert-select`** (the parser's tag, which the driver reached only after the mode was
    read) instead of `25P02`: answered as every statement there is.
  - A constant item computed in the derived SELECT missed PostgreSQL's `22003` with `where false` (it is raised when the statement is planned, with no row): the
    design's "a literal of no type, a parameter of no cast or `null` alone" is corrected in 1 below; every constant item is written again as it is.
  - The `-x` of an item was first read as the constant `-` and the alias `x`: an alias with no AS is taken only after what ends a value.
  - A buffer of 220,000 bytes asked of a region is past its one chunk of 65,536: the buffers of `with_run` are boxes of the heap.
- *Corrections of this section's design, in place*: 1's constants, 1's ON CONFLICT DO UPDATE, 2's `select $1`.
- *Not yet.* 6: a correlated scalar subquery nested in an `in` or another scalar subquery stays refused; computed for each outer row it would need a bound on
  the work, not designed. Two writing CTEs; a writing CTE read in a subquery or whose main statement is not a SELECT; a writing CTE whose own body is an
  `insert ... select ... from` (refused, as the design said); ON CONFLICT DO UPDATE in an `insert ... select`; a `nextval` in one (refused `insert-select`);
  a `bytea` item; `with recursive`. A RETURNING of `n::bigint` from an `integer`, a scalar subquery cast to text, and `upper` or `lower` with no FROM were
  refused before this slice and still are. *Open, for an IR change:* none needed; the record of *which* rows an `insert ... select` wrote is in the facts, as 4
  says, and an `Insert` whose rows are a SELECT (a v4 tag) is not proposed.

## 6dl. Functions and aggregates: a table joined with itself, `md5`, `left` and `right`, `count(distinct ...)` (design, written before the code)

**Why.** 6df's fifth item. What a client writes and the engine refuses, measured with `build/enginecheck` at 8727ea9 on generic tables (`t (k bigint primary key,
g integer, v text)`, `u (x bigint primary key, series integer, parent bigint)`):

- *A table joined with itself*: `select b.k from t a join t b on a.g = b.g where a.k = 1`, the same with a third table joined, and inside a derived table, are
  `engine-unsupported`; `select (select count(*) from t a join t b on a.g = b.g)` is `subquery`; `where exists (select 1 from t a join t b on a.g = b.g where
  a.k <> b.k)` is `reserved-word`. *(Corrected by 6dl: answered now; the tag was the refusal of the self-join inside the `exists` reported under the word,
a misleading tag that this slice does not change for bodies still refused.)* (An `in (select b.k from t a join t b ...)` is answered already, by 6cy's two
steps.) The largest blocker by count.
- `md5(v)`: `engine-unsupported` (no such function in the evaluator; the compiler's `std` has `sha256` and no MD5, read: `std/crypto.cho` at the pinned revision).
- `left(v, 1)`, `right(...)`: `reserved-word` (`left` and `right` are the join's words, and the parser refuses a reserved word where an operand stands).
- `count(distinct g)`: `reserved-word` (`distinct` after a call's parenthesis).
- Answered already, to be pinned: `string_agg(v, ',' order by k)` (6cj), `split_part` (6cq).
- *Stretch*: `select x, (select count(*) from t f where f.g in (select series from u s where s.series = (select series from u where x = o.parent))) from u o`,
  `subquery` (6dk 6, open).

**What the engine has to work with** (read: `src/lower.cho` `wname_scope`, `scope_add`, `lower_plain`; `src/exec.cho` `bind_table`, `bind_join`; `src/eval.cho`
`find_col`, `scalar_fn`, `bytes_fn`; `src/execs.cho` `cover`, `grouped`, `accumulate`, `set_slots`; `src/parse.cho` (a call's frame, the reserved words);
`src/drive.cho` `run`; `src/subq.cho` `scalar`; `docs/spec/ir.md` 1, 2, 6).

- *The IR names a column by its table's name* (`Col(table, column)`; ir.md 1: "aliases replaced by base tables"). The lowering already lowers a self-join:
  `select b.k from t a join t b on a.g = b.g where a.k = 1` is a `Select2` whose FROM is `t, t` and whose columns are `Col(t, ...)` (measured with
  `build/lowercheck`). What refuses it is the executor: the evaluator finds a column by its table's name among the bound tables (`eval.find_col`), so two
  tables of one name cannot be told apart, and `exec.bind_join` refuses a table already bound (`tid == w.tid`). The IR the token is held to and the record told is
  right as it is; the IR the executor runs cannot be.
- Every name of a table the lowering writes goes through one function, `wname_scope`, which already writes another name than the table's own for a table read
  `AS OF` a commit (`t@<id>`, 6be), and `lower_plain` already lowers a statement a second time, for the executor only, under other names (6be: "the IR that is
  kept, shown to a token and recorded, is `lower`'s").
- A stored table's name is an identifier (`execc.name_ok`: letters, digits and `_`), so a name with `#` in it is no stored table's; a derived table's begins
  with `#` (6dj).
- *Aggregates* (6i, 6cj): `cover` makes each aggregate an entry of `pos` (its kind: 1 count, 2 sum, 3 min, 4 max, 5 string_agg); each row's GROUP BY values and
  aggregate arguments are a record of `chg`; with GROUP BY the records are sorted by group, and with none the aggregates are accumulated row by row.
  `string_agg`'s ORDER BY is lowered as two more arguments of the `Call` (6cj: "a call's name being free").
- *The parser* refuses `left` and `right` as operands because they are reserved (`lex.is_reserved`), with an exception already for `coalesce`, `greatest`,
  `least` and `nullif` followed by `(`; and `distinct` after `(`, as any reserved word.
- Sizes: `src/lower.cho` 1,987 lines, `src/parse.cho` 1,969, `src/eval.cho` 1,942, `src/exec.cho` 1,932, `src/execs.cho` 1,906, `src/drive.cho` 1,727.

*Measured on PostgreSQL 16.15 here* (each is a statement of the gate below, in a UTF8 database):

- `select * from t join t on true` and `select * from t a join t a on true` are `42712`, and so is `select * from t a join u a on true` (two tables of one alias),
  which **the engine answers today** (a divergence found while measuring: its lowering takes the first of two entries of one name). An unqualified column of a
  self-join is `42702`.
- `md5('abc')` is `900150983cd24fb0d6963f7d28e17f72`, `md5('')` `d41d8cd98f00b204e9800998ecf8427e`, `md5('é')` `66ddcd97cfdeabb2f6fb8a999b4bc76f` (the bytes
  of the text), `md5(null)` null, `md5('abc'::bytea)` the same as of the text; `md5(1)` and `md5(k)` of a bigint are `42883`. Texts of 55, 56, 64 and 1,000
  bytes (the padding's edges) are in the gate.
- `left('abcdef', 2)` `ab`, `left('abcdef', -2)` `abcd`, `left('abcdef', 10)` `abcdef`, `left('abcdef', -10)` empty, `left('héllo', 2)` `hé` (characters,
  not bytes), `right('abcdef', 2)` `ef`, `right('abcdef', -2)` `cdef`, `right('héllo', 4)` `éllo`, a null either side null; `left('abc', 2::bigint)` and
  `left(5, 1)` `42883`; `left('abc', 2::smallint)` and `left('abc', '2')` answered; `left('abc', -2147483648)` empty and `right('abc', -2147483648)` `abc` *(Corrected by 6dl, after CI: that `abc` is PostgreSQL 16's, which negates the count and keeps -2147483648; PostgreSQL 18.7, CI's, gives
  ''. The engine answers as 16 does, and `tests/engine_check.py` checks it alone, a note on any other version, as it does the refusals.)*
- `count(distinct g)`, `count(distinct v)`, `sum(distinct g)`, `min(distinct g)`, `max(distinct v)` over `t` are 2, 4, 3, 1, `d`; a null is not counted;
  over no row `count(distinct g)` is 0; with GROUP BY, in a HAVING, a scalar subquery and a derived table, answered; `sum(distinct g)` of an `integer` is a
  `bigint`. `count(distinct *)` is `42601`, `count(distinct g, k)` `42883`, `upper(distinct v)` `42809`, `string_agg(distinct v, ',' order by k)` `42P10`,
  `count(distinct v) over ()` `0A000`.
- `string_agg` over no row is null, over only nulls null, a null value left out (6cj, measured again).
- The stretch statement answers `(1, 2), (2, 2), (3, 1)`.

**1. A table joined with itself (choice).**

- *What is answered*: a table named more than once in one SELECT's FROM under different aliases (`t a join t b`, `t a, t b`, `t a left join t b`, three
  times), wherever a SELECT stands: the statement, a derived table, a scalar subquery, an `exists`, an `in`, a UNION's part, the SELECT of an `insert ...
  select` or of a CTE. Each alias is a table of its own to the join, read whole (no index for a joined table, as for any second table, 6cy); the first
  occurrence keeps its index and its key (`via`).
- *Two names, one IR*: the statement is lowered by `lower` as today, and **that IR is what the token is held to and the record is told**: a `Select2` whose
  FROM names `t` twice and whose columns are `Col(t, c)`; its inferred effects are `read t` and `read t.c` of each column named through either alias, exactly
  what PostgreSQL reads. **For the executor only**, it is lowered a second time by `lower_apart`, a third mode of `wname_scope` beside `lower_plain`'s: an
  entry of the scope whose table an earlier entry already names is written `t#N` (N its place in the FROM, 1 to 9), in the FROM and in every `Col` of it. The
  executor binds `t#N` to the stored table `t` (`bind_join` finds the table by the part before `#`, and allows it when the names differ), and the evaluator
  tells the two apart by their names. The second lowering is done only when the first IR names a table twice. *(Corrected by 6dl: `#N` takes two bytes
  of a name the executor holds to 63, so a table whose name has 62 or 63 bytes is refused `engine-unsupported` when it is joined with itself; and a derived
  table is never told apart, each, a CTE's every use among them, being an entry of its own under its own name: the executor refuses one named twice.)* 6be's `lower_plain` (a table read `AS OF` a
  commit) is unchanged: a self-join of tables read as of a commit stays refused.
- *Where*: `drive.run` (the statement and a UNION's parts) and `subq.scalar` (every subquery, derived table and CTE body) lower apart before `execs.select`;
  the IR kept for the record is the first one.
- *Errors*: two entries of one visible name (an alias, or a table's name with no alias) are PostgreSQL's `42712`, which the engine has no code for: refused
  (`cannot-lower`), in the lowering's scope, **for two different tables too** (today's wrong answer above). An unqualified column of a self-join is `42702`, as
  today (`ambiguous-column`).

**2. `md5` (choice).** A function of the evaluator, `md5(text)` and `md5(bytea)`, giving a `text` of 32 lowercase hexadecimal digits of the MD5 (RFC 1321) of
the value's bytes; a literal of no type is a text; another type `42883`; a null null. MD5 is written in cancho in `src/bytefn.cho` beside `sha256` (no `std`
has one, and a function earns its way into `std` by a second program asking for it). PostgreSQL's `md5` is immutable, so a generated column may use it, as
the engine's evaluator then lets it.

**3. `left` and `right` (choice).** The parser reads `left` and `right` followed by `(` as calls, as it reads `coalesce` (nowhere else: `t left join u` is
the join as before). Each is a function of the evaluator, `(text, integer)`, counting characters (UTF-8, as `length` does, 6by): `left(s, n)` the first `n`,
or all but the last `-n` if `n` is negative; `right(s, n)` the last `n`, or all but the first `-n`. The integer is an `integer` or a `smallint`, or a literal of
no type read as one; a `bigint` is `42883`, as `split_part`'s position is (6cq). The result is a part of the text, so nothing is copied.

**4. `count(distinct ...)` and `sum`, `min`, `max` (choice).**

- *Parsed*: `distinct` after a call's `(` is kept on the call (the call node's star field, 2: distinct) and rendered back.
- *Lowered* (no IR change): `count(distinct x)` is the `Call` `count` of one argument, a `Cast` to the type name `distinct` of `x`. A `Cast`'s type name is free
  and adds no effect (ir.md 6), so the effects are `call count` and the reads of `x`, as `count(x)`'s; no text a client writes lowers to it (a cast's name is
  one of the parser's types). The same for `sum`, `min`, `max`.
- *Computed*: `min(distinct x)` and `max(distinct x)` are `min(x)` and `max(x)`. `count(distinct x)` and `sum(distinct x)` keep every row's record (with no
  GROUP BY too, then one group), and when a group is complete the non-null values of the argument are sorted (a merge sort of their places in the records, in
  the statement's own buffers, `gix` and `jix`, free by then) and counted, or summed, once for each run of equal values. Equal is equal as stored, as GROUP BY's
  groups are (6i). `sum(distinct x)` of an `integer` or a `smallint` is a `bigint`, as `sum`'s; of a `bigint` refused (PostgreSQL's `numeric`, as `sum`'s).
- *Refused, each with a tag*: `distinct` in `string_agg` (PostgreSQL's `42P10` unless the ORDER BY is the value, and an order of equal values the engine cannot
  promise) and in any call that is not one of the four (PostgreSQL's `42809`), an interval's distinct values (`'1 day'` equals `'24 hours'` to PostgreSQL and
  is not stored alike; *(Corrected by 6dl: refused by 6di's refusal of any aggregate of an interval, `count(x)` too, before the distinct values are reached;
  no check of its own was kept)*), `count(distinct *)` (PostgreSQL's `42601`, the parser's syntax error), two arguments (`42883`), and anything past the bounds a grouped
  query has today (262,144 rows, 16 MiB of records: `engine-too-big`).

**5. Pinned, already answered (choice: tests only).** `string_agg(x, sep order by y)` with nulls among the values, over no row (null), with GROUP BY;
`split_part`; and the composition `coalesce(left(md5(string_agg(a::text || ':' || b, ',' order by a)), 14), '')` over a derived table that joins two tables.
*(Corrected by 6dl: not all answered already: with an `integer` `b`, `':' || b` is a text joined to an integer, which the evaluator refused (`42883` is
PostgreSQL's only for two non-texts; a text and any other non-array value is the text of the value, its `anynonarray` concatenation). Built: `||` of a text
and an integer, a smallint or a bigint, either side, joins the text with the integer's text; two integers stay `42883`.)*

**6. A correlated scalar subquery with subqueries inside it (stretch: built only if 1 to 5 are done and green).** 6dk 6 left it open: 6cl computes a correlated
scalar subquery once, keyed by one equality, and refuses one whose body has a subquery of its own. Computing such a body once for each outer row would need a
bound on the work and is not designed here; if it is not built, it stays refused `subquery` and is written below as open.

**7. The IR and the effects (choice: no IR change, no verifier change).** A self-join is a read of one table: recorded as the `Select2` `lower` gives (1), held to
the token as it is, so a token that may read `t.g` and `t.k` and not `t.v` is refused a self-join that names `b.v` and answered one that does not. A distinct
aggregate is its function's `call` (4). `md5`, `left` and `right` are `call md5`, `call left`, `call right`, as every function is. `docs/spec/ir.md` and the three
verifiers are unchanged; `tests/authority.sh` holds what each program reaches as before.

**8. Room (choice: moves by concern, unchanged).** `lower.output_names` (the names of a SELECT's columns, which the lowering's callers ask for after it) moves
from `src/lower.cho` to `src/outnames.cho`, the helpers it reads made public, so that `lower_apart`, the `42712` and the distinct marker fit. New files:
`src/apart.cho` (1's glue: whether an IR names a table twice, the second lowering, the SELECT run over it) and `src/aggd.cho` (4's distinct aggregates: the
values of a group sorted and counted). `md5`, `left` and `right` go in `src/bytefn.cho`, which `src/eval.cho` already reads. Each new file in every build list
that needs it.

**Gate, written before the code.**

1. *The differential* (`tests/engine_check.py`, `FUNCFIXED` on tables with nulls, an empty table, repeated values and multi-byte texts, held to PostgreSQL 16,
   none refused): self-joins (inner, left, comma, three times, with a third table, by the key and not, with `$1`, `count(*)`, GROUP BY, ORDER BY, LIMIT, `*`
   and `a.*`), inside a derived table, an `exists`, an `in`, a scalar subquery, a UNION, an `insert ... select` and a CTE; `md5` of texts of 0 to 1,000 bytes,
   multi-byte, null, bytea, a parameter, in a WHERE and a GROUP BY; `left` and `right` at every edge above; `count(distinct ...)` with and without GROUP BY,
   nulls, over no row, in HAVING, a scalar subquery and a derived table, `sum`, `min`, `max` distinct; and 5's pinned statements. `FUNCUNSUP`, refused on
   purpose, each beside PostgreSQL 16's answer (`42712` three ways, `count(distinct *)`, `upper(distinct v)`, `string_agg(distinct ...)`, `count(distinct g, k)`,
   a distinct interval, `md5(1)`, `left(5, 1)`, `left(v, 2::bigint)`, the stretch statement if not built). `ENGINE_CHECK_ONLY=functions` runs them alone.
2. *Random histories*: now and then a SELECT of the history is replaced by a self-join of one of its tables, or one with `md5`, `left`, `right` or
   `count(distinct ...)`, drawn from a stream of their own, so the histories are otherwise the ones they were; seeds 1 to 3.
3. *Through the server* (`tests/engine_wire.py`), by the extended protocol: a self-join with a parameter, `md5` and `left` of a parameter, `count(distinct
   ...)`; and a token that may read `t.k` and `t.g` and not `t.v` answered a self-join over `k` and `g` and refused one that names `b.v`. *(Corrected by 6dl:
   built with a token that may read `t` and `t.k` only, answered a self-join over `k` and refused one over `g`: a token of three grants is past the 255 bytes
   a login's token is held to.)*
4. *The log* (`tests/engine_log.py`): a commit whose statements are a self-join read in a transaction and a write, and one with a distinct aggregate in an
   `insert ... select`: their effects exactly the ones written in the test, by the three verifiers at L2 and L3a.
5. *Mutants*, one per change, labelled `functions:`, judged by `ENGINE_CHECK_ONLY=functions`; the log's `log:`, the server's in `wire`; equivalent ones written
   down as not written.
6. *Measured* (`python3 scripts/measure_key.py build/engine functions`): a self-join over 10,000 rows beside the same join of two tables of the same rows;
   `md5` and `left` over 10,000 rows beside the plain SELECT; `count(distinct ...)` beside `count(...)`; `string_agg` in groups over 10,000 rows.

**As built** (2 Dec 2026). 1 to 5 are built; 6 is not (below). No IR change and no verifier change: `docs/spec/ir.md` and the three verifiers are
untouched, and `tests/authority.sh` passes as before.

- *Code.* `src/lower.cho`: `wname_scope` writes `name#N` in `lower_apart`'s mode (`repeats`, `copy_name`); `scope_add` refuses two entries of one visible
  name (`cannot-lower`, PostgreSQL's `42712`); `lower_as` takes a mode (0 `lower`, 1 `lower_plain`, 2 `lower_apart`); a call's `distinct` is lowered as the
  `Cast` to `distinct` of its one argument, and refused (`cannot-lower`) with two arguments, with an ORDER BY, or in `nullif`. `src/outnames.cho` (new, 82
  lines): `output_names`, moved unchanged from `src/lower.cho` (8), the helpers it reads made public. `src/apart.cho` (new, 78): `repeats` (does a `Select2`'s
  FROM name one table twice) and `select` (the statement lowered apart into a buffer of its own and run, or run as it is). `src/exec.cho` `bind_join`: a name
  with `#` after its first byte is the stored table before it, which may be one bound already; a derived table so named is refused. `src/aggd.cho` (new, 156):
  the kinds 8 (`count` distinct) and 9 (`sum` distinct), and `finish`, which sorts a group's non-null values by their stored bytes (a merge sort of their places
  in `gix` and `jix`) and counts or sums their runs, the sum's two signs apart. `src/execs.cho`: `cover` reads the distinct `Cast`, the records are kept when a
  distinct aggregate is there (with no GROUP BY as one group), `group_aggs`, `finish` called when a group is complete. `src/bytefn.cho`: MD5 (RFC 1321) and
  `md5_hex`, and `left_right`, by characters. `src/eval.cho`: `md5` (16), `left` (17), `right` (18) in `scalar_fn` and `bytes_fn`; `||` of a text and an
  integer (5's correction). `src/parse.cho`: `left` and `right` before `(` read as calls; `distinct` after a call's `(` kept in the call's star field and
  rendered. `src/drive.cho` (the statement and a UNION's parts) and `src/subq.cho` (every subquery, derived table and CTE body) run through `apart`; the IR
  kept is `lower`'s. The three new files are in every build list (`scripts/check.sh` three times, `tests/authority.sh` twice, `tests/mutants.py` three times).
  Sizes after: `src/lower.cho` 1,983 lines, `src/parse.cho` 1,983, `src/eval.cho` 1,977, `src/execs.cho` 1,957, `src/exec.cho` 1,942, `src/drive.cho` 1,729.
- *Tests.* `tests/engine_check.py`: `FUNCFIXED`, **83 statements on four tables, none refused, each answer PostgreSQL 16's** (`fn1` with nulls, repeated
  values and multi-byte texts, `fn2`, the empty `fn0`, `fn3`): self-joins inner, left, by a comma, three times, with a third table, by the key and not, with
  GROUP BY, ORDER BY, LIMIT, `*` and `a.*`, inside a derived table, an `exists`, an `in`, a scalar subquery, a UNION, an `insert ... select` and CTEs (one
  joined with itself, aliased or not); `md5` of texts of 0, 55, 56, 64 and 1,000 bytes, multi-byte, null, a bytea, in a WHERE and a GROUP BY; `left` and
  `right` at every edge of the design; `count`, `sum`, `min`, `max` distinct with and without GROUP BY, nulls, over no row, in HAVING, a scalar subquery and
  a derived table; `string_agg` with its own ORDER BY, `split_part`, the composition; `||` of a text and an integer, a smallint or a bigint either side;
  five errors, `42883` of `md5(1)`, `md5(k)` of a bigint, `left(5, 1)`, `left(v, 2::bigint)` and `left(v, k)`, answered as PostgreSQL's. `FUNCUNSUP`, **16 refused on purpose, each beside PostgreSQL 16's answer** (`42712` four ways, the comma's
  among them, `42702`, `count(distinct *)` `42601`, `count(distinct g, k)` `42883`, `upper(distinct v)` `42809`, `string_agg(distinct ...)` `42P10` and,
  ordered by its value, answered by PostgreSQL, a distinct aggregate over a window `0A000`, two distinct intervals, `sum(distinct k)` of a bigint, `md5` of
  `repeat`, the stretch statement). The self-join that 6cl's list
  of refusals held (`select a1.k from fz a1 join fz a2 ...`) is answered and left that list. `ENGINE_CHECK_ONLY=functions` runs them alone. The random
  histories: now and then a SELECT is replaced by a self-join of its table, or one with `md5`, `left`, `right` or a distinct aggregate, from a stream of their
  own (self-joins answered 29, 30 and 39 times in seeds 1 to 3, the others refused only for a table of the history not yet made or as PostgreSQL errs); the
  three seeds agree. `tests/parse_cases.cho`: the refusals of `f(distinct a)` and `left(a, 1)` are answered cases now, with `count(distinct a + 1)`,
  `count(distinct)`, `f(a, distinct b)`, `right(a, - 2)`, and `left` and `right + 1` as operands (`reserved-word`) added (329 cases). `tests/engine_wire.py`:
  `functions`, by the extended protocol, a self-join with `$1`, `md5` and `left` of parameters (multi-byte), `count(distinct ...)`; a token that may read the
  table and its `k` answered a self-join over `k` and refused one over `g`; a self-join read as of a commit refused `engine-unsupported`.
  `tests/engine_log.py`: `functioned`, three commits (a self-join read in a transaction with an insert of an `md5`, an `insert ... select` of `count(distinct
  ...)` and `left`, an update whose `in` reads a self-join): their statements counted (2, 2, 3: the `in` over a join runs as two SELECTs, 6cy), their effects
  exactly the ones written in the test, at L2 with statements by the three verifiers of L2 and by the three of L3a.
- *Mutants.* 34 labelled `functions:` in `tests/mutants.py engine`, judged by `ENGINE_CHECK_ONLY=functions`, one `log:` (the IR kept for a self-join is
  `lower_apart`'s) by `tests/engine_log.py`, one `parse:` (distinct not rendered), and the earlier `join: a table joined to itself is taken` moved to `wire` and
  rewritten for `again` (a self-join read as of a commit taken); all killed. Twelve of earlier slices were re-anchored where their text moved or grew
  (`split_part`, `nullif` twice, `ptype`, `bytefn: sha256`, `names` twice to `src/outnames.cho`, `grouped: the sum of no rows`, `derived: a joined derived
  table`, `log: the statement run on the past`, `lower: a table read as of a commit`, `parse: any reserved word`), and run again: killed. Three first
  survived: a distinct interval counted and a derived table told apart keeping its own name were unreachable (the code was taken out: an interval is refused by
  6di before, and no derived table is named twice, now refused), and the sum's signs added together, equivalent (below). Two CTE self-joins and a second
  distinct interval were added while looking. Not written, as equivalent: `repeats` passing over an entry read as of a commit (no such statement is lowered
  apart); the lowering's refusal of `f(distinct a, b)` and of a distinct `string_agg` (the executor refuses both too); the sum's values below zero added with
  those above (only an `integer` or `smallint` is summed, whose parts cannot leave the range, and the answer is the same); a derived table named twice bound
  (none is).
- *Measured* (`python3 scripts/measure_key.py build/engine functions`, one machine of 4 cores, a server with no log key, the simple protocol, tables of 10,000
  rows): one run on an idle machine. **A self-join costs what a join of two tables of the same rows
  costs**: `count(*)` of `kf a join kf b on a.k = b.k` 13.6 s, of `kf a join kh b` 13.4 s; by `g` with `a.k = 5`, 13.7 s and 14.2 s. Both are seconds because
  a joined table is read whole for each row of the first (6cy, no index for a second table), not because of the self-join. Over 10,000 rows `select k, s`
  takes 15.6 ms, with `md5(s)` 26.0 ms, with `left` and `right` 20.0 ms; `count(g), count(s)` 5.2 ms, the same distinct 8.0 ms; grouped by `g`, `count(s)`
  7.0 ms and `count(distinct s)` 7.3 ms; `string_agg` with its ORDER BY 8.4 ms, and the composition 11.1 ms.
- *Found on the way.*
  - **`t a join u a` was answered** (the lowering took the first of two entries of one name): refused now, `42712`'s `cannot-lower`, with the self-join's.
  - **5's composition was refused with an integer `b`**: `||` of a text and an integer is built (5's correction).
  - **An `exists` over a self-join was tagged `reserved-word`**: answered now. A body refused for another reason still comes out under that tag *(corrected by
    6dq 2b: refused `subquery` now, the tag of `in (select` and `(select`)*.
  - A column named `x` in a test table met the differential's own alias of a snapshot: renamed. A token of three grants is past the login's 255 bytes (the
    gate's 3, corrected).
  - **Found by CI, after the build** (PostgreSQL 18.7 there, whose `right('abc', -2147483648)` is `''` where 16's is `abc`, had made `checks` fail for every
    mutant judged by it, and so hidden two that survive):
    - **A writing `with` refused while its SELECT is lowered kept W's identity draws.** `with w as (insert ... returning id) select * from w, w` is refused
      `cannot-lower` now (1's 42712), after W ran, where before it was refused as the tables were bound; `with_run` gave the draws back for a refusal of the
      executor only, so the next insert's identity was 2 where it is 1. Any outcome but S's error gives them back now (S's error is PostgreSQL's, after W
      drew). Checked by the engine alone in `tests/engine_check.py` for both paths (a refusal as W's rows are made a derived table, and one of the
      lowering), and by the mutant "a SELECT that does not lower keeps the draws"; the mutant "the draws of a refused statement stay" (6dk), which had
      lived on a random history of seed 1 that 6dl's own stream changed, is killed by the same check.
    - **The mutant "an update does not read the table's checks" (6bz) lived**: without the load, an update reads the checks the statement before it left,
      and every update of a table with checks in the fixed list came after a write of the same table. A table with none written in between is added (`fc90`,
      `fc91`).
- *Corrections of this section's design, in place*: the `exists` measured at 8727ea9, 1's name lengths and derived tables, 4's interval, 5's composition,
  the gate's 3.
- *Not yet.* 6: a correlated scalar subquery whose body holds a subquery of its own stays refused `subquery`; computed once for each outer row it would need
  a bound on the work, not designed. A self-join of tables read `AS OF` a commit; `string_agg(distinct ...)`; `sum(distinct ...)` of a `bigint` (PostgreSQL's
  `numeric`); an interval's distinct values (as any aggregate of one); a table whose name has 62 or 63 bytes joined with itself *(and, found
  by 6dq, one of 61 to 63 bytes refused `engine-too-big` when written as the first table: built in 6dq 2a)*; `md5($1)` of a parameter of
  no type; `repeat()`; `bytea` columns. A join condition with arithmetic (`a.k = b.k + 1`) is refused as before (6k). *Open, for an IR change:* none needed.

## 6dm. Building JSON: `json_build_object`, `json_agg`, `jsonb_pretty` and the casts; `lower` and `upper`; arithmetic of scalar subqueries (design, written before the code)

**Why.** 6df's sixth item. What a client writes and the engine refuses, measured with `build/enginecheck` at d420b62 on generic tables (`t1 (k bigint primary key,
a integer, s text)`, `t2 (k bigint primary key, b text)`):

- `select json_build_object('a', 1)` and `select jsonb_pretty('{}')`: `engine-unsupported` (no such function in the evaluator); `select '[1]'::json` and a column of
  type `json`: `unknown-type` (the parser's closed list of type names has neither `json` nor `jsonb`); `select json_agg(k order by k) from t1`: `cannot-lower` (an
  ORDER BY in a call is lowered for `string_agg` alone, 6cj).
- `select k from t1 order by lower(coalesce(s, '')), k`: `engine-unsupported`, **because of `lower`, not of the ORDER BY**: the evaluator has neither `lower` nor
  `upper`. An ORDER BY of an expression over the FROM's columns is answered already: `order by coalesce(s, ''), k`, `order by s || 'x', k`, `order by
  coalesce(y.b, '') || x.s desc, x.k` over a left join, `order by coalesce(d.s, 'z'), d.k` over a derived table and `order by coalesce(k, 0) + 1` with a GROUP BY
  each gave PostgreSQL's rows. *(This corrects the reading the plan was given, that an ORDER BY of an expression is refused.)*
- `select (select count(*) from t1) + (select count(*) from t2)`: `subquery`. `src/pass.cho` takes a subquery that begins an item only as the whole item (or one
  with its own name), and the token before it, `select`, is not a place a value stands (`subq.value_place`); each one alone is answered.
- `select to_char(now() at time zone 'utc', 'YYYY')`: `engine-unsupported`. A SELECT with no FROM refuses a `now()` anywhere in it (`nofrom.take`, 6cn: a `now()`
  is no call, and a bare one has no statement to be recorded as).
- *Stretch* (6dl 6): a correlated scalar subquery inside an aggregate's argument, and inside another scalar subquery: measured with `string_agg` and `max`,
  **both are answered already** by 6cl's keyed path (`select string_agg(coalesce((select max(r.b) from t2 r where r.k = d.k), '-'), ',' order by d.k) from t1 d`,
  and the same inside `(select ... from t1 d where d.a = 1)`): the correlated subquery is computed once, grouped by its correlation, and written into the text
  as a CASE over the keys before the statement around it is computed. With JSON built, the stretch's shape (a `json_agg` of objects with a correlated
  `json_agg` inside each) takes the same path, and its bound is 6cl's (below, 10). What stays open is 6dl 6 itself: a correlated subquery whose own body holds a
  subquery that names a statement two levels out.

**What the engine has to work with** (read: `src/eval.cho` `convert`, `unify`, `step`, `scalar_fn`; `src/execs.cho` `cover`, `accumulate`, `finish_strings`,
`set_slots`, `emit_group` and the rows of `select`; `src/execd.cho` `constant_row`; `src/exec.cho` `enc`; `src/answer.cho` `oid`; `src/wire.cho` `type_size`;
`src/subq.cho` `type_name`; `src/pass.cho` `pass`; `src/nofrom.cho` `take`; `src/lex.cho` `type_code`; `src/lower.cho` (a call's ORDER BY); `src/row.cho`
`json_string`; `src/time.cho` `format`; `docs/spec/ir.md` 2, 3, 6).

- A value of the evaluator is six ints; a text is `b` bytes of the arena at `a` (262,144 bytes a row). 6di added `interval` as a type the evaluator computes and
  never stores: `exec.enc` refuses it, and an answer's interval is written as its text where the row is made, the column described as `interval` (1186). That
  is the model here.
- A stored value, and so an answer's value, is at most 65,535 bytes (a `u16` length, C258).
- `string_agg(x, sep order by key)` is lowered as the `Call` `string_agg(x, sep, dir, key)` (6cj), and computed as an aggregate whose rows' records are kept in
  `ck` (32,768 bytes, at most 4,096 entries a group), sorted by the key when the group is complete and joined; two equal keys of different values are an order
  PostgreSQL does not promise (`engine-order-dependent`).
- `src/row.cho` writes a row's image as `to_jsonb` does (6r): `json_string` is PostgreSQL's `escape_json`, and the keys are in jsonb's order (length, then
  bytes). `time.format` has a mode that writes a time as JSON does (`T`, `+00:00`).
- Sizes: `src/eval.cho` 1,977 lines, `src/lower.cho` and `src/parse.cho` 1,983, `src/execs.cho` 1,957, `src/exec.cho` 1,942: room is made by moving code by
  concern before anything is added, and the new code goes into new files.

*Measured on PostgreSQL 16.15 here* (a UTF8 database with the C locale, the session in UTC; each is a statement of the gate below):

- `json_build_object('a', 1, 'b', 2)` is `{"a" : 1, "b" : 2}` (a space either side of the colon, `, ` between pairs), `json_build_object()` is `{}`, of type `json`
  (114). A text is escaped as `escape_json` does: `\"`, `\\`, `\b`, `\f`, `\n`, `\r`, `\t`, any other byte under 32 as `\u00XX` in lower case; `/`, byte 127 and
  every byte of a character above ASCII as they are. A timestamptz is `"2026-12-03T03:47:55.123456+00:00"`, its fraction's trailing zeros dropped (`.1`, none at
  all for whole seconds), a year under 1000 with its zeros (`0005-01-01T00:00:00+00:00`); a timestamp the same with no zone; integers of the three types and
  booleans as they are; a null `null`; a `json` value as it is (`[1,2]`, its spaces kept), a `jsonb` one as its text (`{"a": 2, "z": 1}`); an interval as its
  text in quotes. Duplicate keys are kept (`{"a" : 1, "a" : 2}`).
- A key: a null is `22004`; a `json` or `jsonb` one `22023`; an integer `"1"`, a boolean `"true"`, a time quoted as above. An odd number of arguments is
  `22023`. A literal of no type is a text; a parameter of no type is `42P18` by the extended protocol (`42P02` by the simple). `json_build_object` and `json_agg`
  are `stable`; `json_in`, `jsonb_in`, `jsonb_pretty`, `lower`, `upper` are `immutable`.
- `'...'::json` keeps the text as written, spaces and all (` {"a" :  1 } `); what is not JSON is `22P02` (`{"a":1`, `01`, `1.`, `.5`, `-`, `1e`, `tru`, ``, a
  text of blanks, `[1,]`, `{"a":1,}`, a tab inside a string, `"\x"`, `"\u12"`, `[1,2] x`, a form feed between tokens; a newline, a carriage return and a tab
  between tokens are blanks). `"\u0000"` and `"\ud800"` are taken as `json`; as `jsonb` the first is `22P05` and the second `22P02`.
- `jsonb`: keys by length and then bytes (`{"": 5, "a": 3, "b": 2, "aa": 1, "ab": 4}`), a key given twice the last one (`{"z": 2, "é": 3}` from `{"é":1,"z":2,
  "é":3}`), `": "` and `", "`; escapes decoded (`é` is `é`, a surrogate pair one character, `\/` is `/`) and the text written again by `escape_json`;
  a number as `numeric` writes it: `1.0` stays `1.0`, `1e2` is `100`, `1E-2` `0.01`, `-0` `0`, `-0.0` `0.0`, `0.10` `0.10`, `1.5e1` `15`, `1.50e1` `15.0`,
  `0.0e-3` `0.0000`, `100e-2` `1.00`, `12E+1` `120`, `1e1001` a 1 and 1,001 zeros, `1e-1001` its decimal.
- `json` has no `=` (`42883`), no ordering (`order by`, `group by`, `distinct`, `union`: `42883`; `union all` is answered), no `min` or `max` (`42883`), no
  `greatest` (`42883`); `count` of it is answered. `jsonb` has `=` and an ordering of its own; no `min` or `max` either (`42883`). `coalesce(null::json, '[]')`
  reads the literal as `json`. `json || 'x'` is a text (`anynonarray || text`).
- The cast from `json` to `jsonb` is an assignment cast (`pg_cast.castcontext` `a`), not an implicit one: `jsonb_pretty(json_build_object('a', 1))` is `42883`,
  and `jsonb_pretty(json_build_object('a', 1)::jsonb)` is answered; `jsonb_pretty(x)` of a text column is `42883`, of a literal of no type is answered.
- `jsonb_pretty`: four spaces a level, `"key": value`, a comma at the end of each line but the last; **an empty object or array is not written `{}` or `[]`**:
  `jsonb_pretty('{}')` is `{` newline `}`, and one at depth `d` is `{`, a newline, `4d` spaces and `}` (`{"a":{}}` gives `{\n    "a": {\n    }\n}`). *(The plan
  expected `[]` and `{}`; PostgreSQL 16 does not write them so. Whether a later version does is not measured here: see the gate, 1.)* A scalar is itself;
  null is null.
- `json_agg(x order by y)`: `[1, 2, null]` (`, ` between elements, a null as `null`), of type `json`; over no row null; of texts `["a", "b\""]`; of `json`
  values as they are (`[[1], {}]`), with no newline between them (PostgreSQL writes `, \n ` only between arrays and rows, which the engine does not make); of
  times quoted; `order by x desc nulls last` as an ORDER BY's. With GROUP BY one array a group.
- `select (select 1) + (select 2)` is `3`, named `?column?`; `select json_build_object('a', 1)::text` is named `json_build_object`.
- `lower('ABC É')` in the C locale changes the ASCII letters alone; `upper('ß')` is `ß`. `lower(1)` is `42883`.

**1. `json` and `jsonb` are values the evaluator computes, not column types (choice).**

- *What they are*: types 16 (`json`) and 17 (`jsonb`) of the evaluator (`row.t_json`, `row.t_jsonb`), a text in the arena as a text is: a `json` value is its
  text as written or as built; a `jsonb` value is always **its canonical text**, PostgreSQL's output of it (`{"a": 1, "b": [1, 2]}`), so that `jsonb::text`,
  `jsonb_pretty` and a client read it with no other form. `coalesce`, `case`, the slots and the parameters carry them as any value.
- *Not stored*: a column of either type is refused (`create table`, `add column`: `engine-unsupported`, the parser now reading both names); `exec.enc` refuses
  them as it refuses an interval, so a `json` value is never a key of an ORDER BY, a GROUP BY, a DISTINCT, a UNION, a derived table's column or an aggregate's
  argument but `json_agg`'s (PostgreSQL's `42883` for `json`, and an order of its own for `jsonb`, refused alike). Into a text column it is its text, PostgreSQL's
  assignment cast.
- *Sent to a client*: an item of either type that is answered (not sorted by, not DISTINCT) is written as its text when its row is made, as 6di writes an
  interval, the column described as `json` (114) or `jsonb` (3802), of no fixed size. A scalar subquery of one is bound back as `($n::json)` or `($n::jsonb)`.
- *Compared*: `json` with anything by `=`, `<` and the rest, `in`, `greatest`, `least` is PostgreSQL's `42883`; `jsonb` compared is refused (`engine-
  unsupported`: its ordering is not the text's). `||` with either is refused. Arithmetic, LIKE and NOT are the errors they are for a text. *(Corrected by 6dm:
  that holds for `json` (`42883`, as PostgreSQL); `jsonb` has operators of its own named `-`, `||` and the rest, so arithmetic and LIKE of a `jsonb` are refused
  `engine-unsupported`, as `in` of either is.)*

**2. What is read (choice).** `'...'::json`, `cast('...' as json)`, a literal that meets `json` (`coalesce(x, '[]')`), `$n::json`, and the same for `jsonb`, and
`text::json` of any text value. The text is read by PostgreSQL 16's JSON grammar (`json_lex`): a value of `{}`, `[]`, a string, a number
`-?(0|[1-9][0-9]*)(\.[0-9]+)?([eE][+-]?[0-9]+)?`, `true`, `false`, `null`; blanks (space, tab, newline, carriage return) between tokens; in a string, a byte of 32
or more, or `\"`, `\\`, `\/`, `\b`, `\f`, `\n`, `\r`, `\t`, `\uXXXX` (hex of either case). Anything else is `22P02`, as a value's error (a column's text),
refused as a constant's (PostgreSQL raises it when it plans: `json_in` is immutable). *Refused, `engine-unsupported`*: a `\u0000` and a `\uD800` to `\uDFFF` that is
not a high surrogate followed by a low one, in either type (PostgreSQL 16 takes them as `json` and errs as `jsonb`; which a later version does is not measured
here); nesting deeper than 100 (PostgreSQL's limit is its stack's); in `jsonb`, a number whose exponent is beyond ±1,000 or whose scale passes 16,383 (numeric's
limits, not reproduced). A `json` value is the text unchanged; a `jsonb` one is its canonical text, made as 3 says.

**3. The canonical text of `jsonb` (choice of how; PostgreSQL's of what).** The text is parsed into a list of nodes (an object's and an array's members, a
string's decoded bytes, a number's digits) with an explicit stack (no recursion, as everywhere in the evaluator), in a scratch region sized by the text. Each
object's members are sorted by their keys' decoded bytes, shorter first then bytewise, a stable sort, and of equal keys the last kept; then written: `{`, `"key":
value` joined by `, `, `}`; arrays `[`, `, `, `]`; a string by `escape_json`; a number as `numeric_in` and `numeric_out` make it (the digits, the point moved by the
exponent, the scale `max(0, fraction digits - exponent)`, leading zeros dropped, no sign on a zero); `true`, `false`, `null`.

**4. `json_build_object(k1, v1, ...)` (choice).** A `Call` the evaluator computes: an even number of arguments, at most 100 (PostgreSQL's limit is 100 arguments,
`54023`; more is refused); written into the arena as `{`, `key : value` pairs joined by `, `, `}`. A value: integers, booleans, texts, null, the two times, `json`
and `jsonb` values as the measured list above says; a literal of no type is a text; a parameter of no type, a bytea and an interval are refused (`engine-
unsupported`). A key: a text, a literal of no type, an integer, a boolean, a time (quoted as a value is); null is `22004` (a new code of the evaluator, `22004` in
`src/codes.cho`); `json` or `jsonb` `22023`; an odd count `22023`. These are errors of a value (a row's), and refused when every argument is a constant, as
every error of constants is (6bp). The result is a `json` that is never a constant to the planner (the function is `stable`), and at most 65,535 bytes when
it is answered or stored (the arena holds 262,144 a row).

**5. `json_agg(x order by key)` (choice).** Lowered as `string_agg` is (6cj): the `Call` `json_agg(x, dir, key)`, `dir` the constant of the direction and the nulls'
place. Computed as `string_agg` is, with its records in `ck`: each row's `x` is written as JSON (4's values; a null is the text `null`, which is counted), the
records sorted by the key when the group is complete, joined by `, ` between `[` and `]`; over no row null; two equal keys of different values
`engine-order-dependent`. Refused: `json_agg(x)` with no ORDER BY (its order is PostgreSQL's to choose, as `string_agg`'s), `json_agg(distinct x)`, a key of
`json` or `jsonb`, an `x` of a type 4 refuses. *The room* (choice): `ck` grows from 32,768 to 262,144 bytes and a group's entries from 4,096 to 32,768, for
`string_agg` too; the answer is at most 65,535 bytes (C258), past that `engine-too-big`, never cut short. Its type is `json`.

**6. Casts and `jsonb_pretty` (choice).** `json::text`, `jsonb::text`: the text. `json::jsonb`: the canonical text (3). `jsonb::json`: the text, as it is.
`jsonb_pretty(j)`: `j` a `jsonb` or a literal of no type (read as one); a `json`, a text or anything else is `42883` (2's measure: no implicit cast); null null.
Written from the canonical text by one scan: a container at depth `d` (the number of containers around it) is its bracket, then each member on a line of its own
indented by `4(d + 1)` spaces (`"key": value` in an object), a comma after each but the last, then a newline, `4d` spaces and the closing bracket; an empty one
is its bracket, a newline, `4d` spaces and the closing bracket; a scalar is itself.

**7. `lower` and `upper` (choice).** Functions of the evaluator on a text (a literal of no type is one; anything else `42883`; null null) that change the ASCII
letters alone, as PostgreSQL does in a database whose `LC_CTYPE` is C. This is the engine's collation (D-M3-5, section 8's Q4: C, byte order) carried to case:
in a database with another `LC_CTYPE` PostgreSQL changes other letters too, which is not claimed. They are `immutable`, so a generated column may use them.

**8. ORDER BY an expression (choice: tests only).** Answered already (the measure above). Pinned by the gate with joins, left joins, derived tables, GROUP BY,
`desc`, `nulls first` and `nulls last`, ties broken by a further key, and `lower(coalesce(...))`; the order of texts is the bytes' (Q4). *(Corrected by 6dm:
`nulls first` and `nulls last` in a statement's ORDER BY are refused before this section (`unknown-construct`, `src/stmt.cho`), with a column as with an
expression; the gate pins the default place of nulls, and the refusal is in `JSONUNSUP`. In a call's ORDER BY (`string_agg`, `json_agg`) they are taken.)*

**9. Arithmetic of scalar subqueries (choice).** In `src/pass.cho`, a subquery that begins an item (after `select`, `distinct`, `returning` or a comma of the
list) and is followed by an operator (a punctuation token that is not `::`, `,`, `)`, `(`, `[` or `.`) is a value: computed and replaced by its parameter as
any other, the item's name then the expression's (`?column?`, PostgreSQL's). A subquery followed by `::` stays as 6cl left it (its name would be its item's,
through the cast).

**10. A call with `now()` in it, in a SELECT with no FROM (choice).** `nofrom.take` refuses a `now()` only where it is not inside an outermost call: inside one it
is the `Nondet now` among the arguments of the statement `Call` the SELECT is recorded as, whose effects are `call f`, each inner `call`, and `nondet now`
(ir.md 3), held to the token as such. A bare `now()` item stays refused (6cn).

**11. The stretch (choice: the keyed path, no new code).** A correlated scalar subquery inside an aggregate's argument, or inside another scalar subquery, is 6cl's
keyed subquery: one SELECT over the inner table, grouped by its correlations, its values written into the statement's text as a CASE over the keys, before the
statement around it is computed. *The bound on the work*: one SELECT, of at most 262,144 rows (6dj's room), and the text it writes at most 16 KiB (the pass's
room); past either the statement is refused (`engine-too-big`, `subquery`). A `json` value in it is written as `'...'::json` (`subq.type_name`). 6dl 6, a
correlated subquery whose body holds a subquery naming a statement two levels out, stays open.

**12. The IR and the effects (choice: nothing new).** `json_build_object`, `json_agg`, `jsonb_pretty`, `lower`, `upper` are `Call`s (`call json_build_object`, ...),
which a token allows as any call; a cast to `json` or `jsonb` is the IR's `Cast` with a free type name (ir.md 6), no effect; `json_agg`'s ORDER BY is two more
arguments of its `Call`, as `string_agg`'s. `docs/spec/ir.md` and the three verifiers are unchanged, and `tests/authority.sh` holds what each program reaches as
before.

**13. Through the server (choice).** RowDescription gives 114 and 3802, of size -1. A parameter declared `json` by `Parse` stays refused (`parameter-types`,
6cz), and `$1::json` is described as `text` in a ParameterDescription (6da's rule, as `$1::interval`). The binary format of a result is not given for either
(as for every type, 6cz).

**14. Room (choice: moves by concern, each unchanged).** From `src/eval.cho` to `src/bytefn.cho`: `parse_int`, `parse_bool` and `int_text` (a text read as an
integer or a boolean, an integer written as a text). From `src/execs.cho` to a new `src/oagg.cho` (the ordered aggregates): `cmp2`, `key_cmp`,
`finish_strings`, `string_parts`. New files: `src/json.cho` (reading, writing and the evaluator's glue: the casts, `json_build_object`, `jsonb_pretty`, `lower`,
`upper`, a value written as JSON) and `src/jsonb.cho` (the canonical text and the pretty one: pure functions on bytes). `lower` and `upper`'s bytes in
`src/bytefn.cho`. Each new file in every build list that has `src/eval.cho` or `src/execs.cho`. *(Corrected by 6dm: `parse_bool` stayed in `src/eval.cho`,
which `convert` alone uses and whose move was not needed for room; `lower` and `upper`'s loop is in `src/json.cho`'s `call`, beside the other functions of the
section, not in `src/bytefn.cho`.)*

**Gate, written before the code.**

1. *The differential* (`tests/engine_check.py`, `JSONFIXED` on tables with nulls, an empty table, multi-byte and escaped texts and times, held to PostgreSQL 16,
   none refused; `ENGINE_CHECK_ONLY=json` runs it alone): `json_build_object` of every value type and key type, nested, with `case`, `coalesce`, scalar
   subqueries, `count(*)` and `count(distinct ...)`, a nested `(select json_build_object(...) from ... where k = $1)` and `(select coalesce(json_agg(... order by
   ...), '[]'::json) from ... where k = $1)`, `to_char(now() at time zone 'utc', ...)` (held to the run's clock, as 6di's `clocked`), the whole `::text`; the errors
   (`22004`, `22023` of a key and of an odd count, `22P02` of a column's text, `42883` of `json = json`, of `jsonb_pretty(json)`, of `lower(1)`); `json_agg` of each
   type, with nulls, over no row, with GROUP BY, HAVING, in a scalar subquery, `coalesce(json_agg(...), '[]'::json)`, ties of equal values; the casts each way,
   the texts kept as written, a column's text read as `json` and `jsonb`; `jsonb`'s keys, duplicates, numbers and escapes; `jsonb_pretty` of nested values; ORDER BY
   expressions over joins, left joins, derived tables and GROUP BY, `lower` and `upper`; `(select ...) + (select ...)` and with a FROM. `JSONUNSUP`, refused on
   purpose, each beside PostgreSQL 16's answer (a `json` column, ORDER BY, GROUP BY, DISTINCT and UNION of `json`, `jsonb` compared, `json_agg` with no ORDER BY
   and with DISTINCT, `\u0000`, a lone surrogate, nesting past 100, an exponent past 1,000, a parameter of no type, a bytea and an interval value). `JSONPINNED`:
   statements whose answer is PostgreSQL 16's as written in the test (`jsonb_pretty` of empty containers, among others): the engine must give it; PostgreSQL 16
   must too; another version's differing answer is a note, as for `right(t, -2147483648)` (6dl).
2. *Random histories*: SELECTs of `json_build_object`, `json_agg` and `jsonb_pretty` of a table of the history, `order by lower(coalesce(...))` and `(select count(*)
   ...) + (select count(*) ...)`, drawn from a stream of their own and **put after** a SELECT of the history, never in its place, the split of the history
   between its two processes kept at the statement it was: the histories of seeds 1 to 3 are otherwise the statements they were.
3. *Through the server* (`tests/engine_wire.py`), by the extended protocol: the composition of 4 with `$1` used in four subqueries, its RowDescription (114,
   3802, 25), a `json_agg` in a scalar subquery with a parameter, and `jsonb_pretty`. *(Corrected by 6dm: a parameter used with no cast is taken only where each
   of its uses meets a column of one type (6cg), so the server's test uses `$2` in two subqueries, each against the same column, and a cast `$1::integer`; the
   differential's extended statements use one in three places. A bare parameter used twice where no column types it, `lower($1), $1::text`, stays refused.)*
4. *The log* (`tests/engine_log.py`): a commit whose transaction reads by `json_build_object`, `json_agg` and `lower` and writes a built object's text into a text
   column: its statements counted, its effects exactly the ones written in the test (`call json_build_object`, ..., `nondet now` where a clock is read), by the
   three verifiers at L2 and L3a.
5. *Mutants*, one per change, labelled `json:`, judged by `ENGINE_CHECK_ONLY=json`; the log's `log:`, the server's in `wire`; equivalent ones written down as not
   written. Before the build commit, the `engine` group's mutants judged by the whole differential, and those whose code moved, run again.
6. *Measured* (`python3 scripts/measure_key.py build/engine json`): `json_agg(json_build_object(...))` over 10,000 rows, `jsonb_pretty` of a large object, ORDER BY
   an expression over 10,000 rows beside ORDER BY a column.

**As built** (3 Dec 2026). 1 to 13 are built, and the stretch (11) is answered on 6cl's keyed path with the bound written there (13's RowDescription is
tested; its ParameterDescription and a `Parse` that declares `json` are 6da's and 6cz's rules unchanged, not tested again here). No IR change and no verifier
change: `docs/spec/ir.md` and the three verifiers are untouched, and `tests/authority.sh` passes as before.

- *Code.* `src/json.cho` (new, 634 lines): `valid` (PostgreSQL 16's JSON grammar, an explicit stack of 100 containers in a region), the writers of a value
  and a key (`put_value`, `put_key`), `convert` (the casts of 2 and 6, a `jsonb` made canonical), `element` (a value as `json_agg` writes it) and `call`
  (`json_build_object`, `jsonb_pretty`, `lower`, `upper`). `src/jsonb.cho` (new, 569): `put_escaped` (`escape_json`), the canonical text (strings decoded and
  written again, numbers as `numeric` writes them, an object's members sorted by a stable merge sort, the last of equal keys kept), built in place in the
  arena with no recursion, and `pretty`. `src/oagg.cho` (new, 307): the ordered aggregates moved from `src/execs.cho` (`string_parts`, `cmp2`, `key_cmp`,
  `finish_strings`), with `json_parts` and json_agg's `[`, `, ` and `]` added, and the insertion sort of a group's entries replaced by a stable merge sort
  through `gix` and `jix` (32,768 entries a group would be too slow by insertion). `src/bytefn.cho`: `parse_int` and `int_text` moved from `src/eval.cho`.
  `src/eval.cho`: the type names, the hook of `convert`, `unify`, `greatest`/`least`, arithmetic, LIKE and `in` of the two types, and the functions 19 to
  22 (`json_build_object`, `jsonb_pretty`, `lower`, `upper`). `src/execs.cho`: `json_agg` (kind 10) in `agg_code`, `cover`, `accumulate` and `set_slots`, the
  value written as JSON as each row is read, and an answered item of either type made its text as its row is made (`select`, `emit_group`, which now knows
  whether the statement is DISTINCT). `src/execd.cho` (a SELECT with no FROM) the same. `src/exec.cho`: `enc` refuses either type, null or not; `ck` is
  262,144 bytes (`src/checks.cho` keeps the 32,768 its checks had). `src/answer.cho`: 114 and 3802. `src/lower.cho`: `json_agg`'s ORDER BY.
  `src/lex.cho`, `src/parse.cho`, `src/subq.cho`, `src/row.cho`, `src/codes.cho` (`22004`): the names. `src/gencol.cho`: `json_build_object` in a generated
  column is `42P17`, as `stable`. `src/nofrom.cho`: 10. `src/pass.cho`: 9, and the two base fixes below. Sizes after: `src/parse.cho` 1,989 lines,
  `src/lower.cho` 1,983, `src/exec.cho` 1,946, `src/eval.cho` 1,939, `src/execs.cho` 1,802, `src/drive.cho` 1,730.
- *Tests.* `tests/engine_check.py`: `JSONFIXED`, **160 statements on five tables, none refused, each answer PostgreSQL 16's** (`jt1` with nulls, times,
  booleans, multi-byte and escaped texts, `jt2`, the empty `jt0`, `jt3` of JSON texts, `jt4` of 30 texts each read as `json` and as `jsonb` row by row,
  22P02 or not), every item of the gate's 1, with `coalesce((select json_agg(... order by ...) ...), '[]'::json)`, nested `(select json_build_object(...)
  ... where k = $1)` and a parameter used in three places by the extended protocol, and the stretch's shapes (a `json_agg` of objects each with a correlated
  `json_agg`, and the same inside another scalar subquery); `JSONUNSUP`, **52 refused on purpose, each beside PostgreSQL 16's answer**; `JSONPINNED`, 5;
  the clock (`to_char(now() at time zone 'utc', ...)` in a built object, held to the clock set and to PostgreSQL's text for that time).
  `ENGINE_CHECK_ONLY=json` runs them alone. The random histories: after a SELECT, now and then, a SELECT of `json_build_object`, `jsonb_pretty`, `json_agg`,
  an ORDER BY of `lower` or `upper`, or a sum of two counts, from a stream of their own (`SEED * 547 + 29`), put in where no transaction is open and the two
  processes still parted at the statement they parted at: 113, 112 and 114 put in for seeds 1 to 3, answered 105, 109 and 94 (read in one process, seeds 1 and 3: the rest refused
  for a table of the history not made yet, `unknown-table` or, for a sum of counts over one, `subquery`; three times as an order PostgreSQL does not promise;
  twice `engine-unsupported` for a sum of two counts, not looked into further *(corrected by 6dq: the table counted was not made yet, PostgreSQL's `42P01`, so
  no answer lost; tagged `subquery` since)*); the statements the histories had are otherwise the same
  (checked: the history without them is the one d420b62 drew). `tests/engine_wire.py`: `jsons`, by the extended protocol, the composition with `$2` in two
  subqueries, its RowDescription 114, `json`, `jsonb` and text described 114, 3802 and 25, `jsonb_pretty`, `json_agg(...)::jsonb` in a scalar subquery beside
  a quotient of two (20, 3802), and an insert of a built object into a text column, whose log verifies at L2 with statements and by the three verifiers.
  `tests/engine_log.py`: `jsoned`, three commits (a transaction that reads by `json_build_object` and `lower`, reads the clock in a built object with no FROM,
  and inserts `json_agg(upper(...) order by ...)::text`; an update to a built object of two counts and `jsonb_pretty`; an `insert ... select` of
  `json_build_object(...)::jsonb::text`): their statements counted (4, 3, 2), their effects exactly those written in the test (`call json_agg`, `call
  json_build_object`, `call lower`, `call to_char`, `call timezone`, `call upper`, `nondet now`; `call count`, `call jsonb_pretty`; no effect for a cast),
  the texts written PostgreSQL's, at L2 with statements by the three verifiers of L2 and by the three of L3a.
- *Mutants.* 88 labelled `json:` in `tests/mutants.py engine`, judged by `ENGINE_CHECK_ONLY=json`: all killed. 17 first survived; 9 were killed by statements
  added for them (an integer, boolean and time key not null, `lower('XYZ')`, an argument's error before an odd count, a built object's text cast in a row,
  a key with a quote in `jsonb`, an EXISTS between a call's arguments, a qualified column cast in a scalar subquery, `(select k::text z ...)`, the 30
  texts of `jt4`, `jsonb - 1`, an object of 1,025 members); 8 are equivalent and written down as not written in the file. Ten mutants of earlier slices were
  re-anchored where their text moved or grew (6cg's parameter twice, two of 6dk's no FROM, 6cl's own name, two of `string_agg`'s, two `grouped:`, two
  `interval:`); they and every other mutant of `src/pass.cho`, `src/nofrom.cho`, `src/oagg.cho` and the moved `parse_int` (50 in all) were run again, each judged by its own part of the tests (the whole differential on three seeds for most): all killed.
- *Measured* (`python3 scripts/measure_key.py build/engine json`, one machine of 4 cores, a server with no log key, the simple protocol, a table of 10,000
  rows), one run, the load about 2: `select k, s` 17.5 ms, the same as `json_build_object('k', k, 's', s, 't', t)` 22.2 ms, with
  `lower` and `upper` 21.0 ms, the object cast to `jsonb` (its canonical text) 33.8 ms and through `jsonb_pretty` 38.5 ms. Grouped by `g` (97 groups),
  `json_agg(s order by k)` 10.2 ms against `string_agg` 11.8 ms; over 2,000 rows (read by the key's range) 2.1 ms against 1.9, and of objects 3.3 ms;
  `jsonb_pretty` of an array of 500 objects 1.3 ms. The composition (an object of two counts, a difference of two scalar subqueries and an ordered
  `json_agg` of objects in a scalar subquery) 19.1 ms. `json_agg` of objects over all 10,000 rows is refused `engine-too-big` (its answer passes 65,535
  bytes), in 6.3 ms. An ORDER BY of `lower(coalesce(s, ''))` 19.1 ms against 16.3 ms of the column. The gate's 6 asked for `json_agg(json_build_object(...))`
  over 10,000 rows: that answer is past an answer's 65,535 bytes, so the refusal is what is measured.
- *Found on the way.*
  - **A subquery between two arguments of a call, followed by a comma, was refused `syntax`** (`json_build_object('a', (select ...), 'b', 1)`): `pass`
    took the comma as one that parts the items and gave the subquery an item's name. Parentheses inside the item list are now told from the list itself
    (`dx` 2 the list's depth, 1 one inside it), and only the list's commas lead an item; an EXISTS in the same place likewise.
  - **An error of a value in a SELECT with no FROM was answered as a null** (`select 5 / (select count(*) from t0)` answered null where PostgreSQL says
    `22012`): `constant_row` wrote a value in state 2 as a null. Refused now, as `nofrom.row`'s comment always said.
  - **A parameter used in two subqueries with no cast, each against a column of one type, was refused in a SELECT with no FROM** although 6cg had typed it:
    the no-FROM path refused any such parameter; it refuses one that met no type (`ptype.settled`).
  - **A scalar subquery whose item is a cast was refused** (`(select json_agg(... order by ...)::jsonb from ...)`, `(select k::text from ...)`): 6cl gave
    no name to an item with a cast. A column or a call cast (each `::` then a name of one word, to the item's end) is now named as the column or the call,
    as PostgreSQL's `FigureColname` does; another cast is refused as before. A scalar subquery of an interval as a whole item (6di's `INTUNSUP`) is answered
    by it and moved to `INTFIXED`.
  - **An empty object followed by a string in an array** (`[{}, "a"]`) lost the string's quotes in the canonical text: the `{` had asked for a key and the
    `}` did not take that back. Found by `jt4`'s texts; fixed, with its mutant.
  - The old refusals of `lower` and `upper` in 6cl's and 6dk's lists of what is refused on purpose became answers: those statements now use `initcap`,
    which is still refused.
- *Corrections of this section's design, in place*: 1's arithmetic and LIKE of `jsonb`, 8's `nulls first` and `nulls last`, 14's `parse_bool` and where
  `lower` and `upper` are, the gate's 3.
- *PostgreSQL 16 and 18.* Everything above is measured against PostgreSQL 16.15 here. Running PostgreSQL 18 was not possible in this session, so no
  difference between the two is measured; CI's run on 18.7 is the first, and a differing answer there is a note (`JSONPINNED`), not a change of the engine.
- *Not yet.* A `json` or `jsonb` column; `jsonb` compared, sorted, grouped or made distinct; `json_agg` with no ORDER BY, with DISTINCT, or with an ORDER BY
  of more than one key; `json_build_object` of an interval or a bytea, of a parameter of no type, or of more than 100 arguments; the JSON operators (`->`,
  `->>`, `@>`, `-`, `||`) and the other JSON functions (`jsonb_build_object`, `to_json`, `json_object_agg`, `jsonb_set`, ...); `\u0000` and a lone surrogate
  in a JSON text; nesting past 100, a `jsonb` object of more than 1,024 members open at once, a number with an exponent past 1,000; `lower` and `upper`
  beyond ASCII; `nulls first` and `nulls last` in a statement's ORDER BY; a cast of a scalar subquery itself (`(select ...)::text`); a json answer past
  65,535 bytes (`engine-too-big`); 6dl 6, a correlated subquery whose body holds a subquery naming a statement two levels out. *Open, for an IR change:*
  none needed.

## 6dn. `nextval` on a sequence the schema made: a SELECT that draws (design, written before the code)

**Why.** 6df's seventh item. Since 6ad a sequence is drawn from only inside the first row of an INSERT; everything else is refused. A client that keeps
ids in a sequence takes one with a bare `select nextval('<sequence>')`, usually by the extended protocol (Parse, Describe, Bind, Execute), and uses it in the
statements that follow. Measured with `build/enginecheck` at beeafc1, and the server's Describe read in `src/serve.cho` `describe_statement`:

- `create sequence s; select nextval('s')`, `select nextval('s'), 1`, `select 1 + nextval('s')`, `create sequence s2 minvalue 0 start 0; select nextval('s2')`:
  each `refused engine-unsupported` (`src/pass.cho` takes a `nextval` only in an INSERT; the text then reaches `nofrom.calls`, whose lowering refuses the
  call as `nondeterministic`, and which answers that as `engine-unsupported`).
- By the extended protocol, a Describe of the statement is refused `describe-statement` (6da: a SELECT that draws is not one that only reads, and running it
  to describe it would draw).

**What the engine has to work with** (read: `src/pass.cho` the `nextval` branch, `src/exec.cho` `seq_last`, `seq_put`, `seq_note`, `seq_replay`,
`seq_find`, `draw_set`; `src/execw.cho` `insert` (the draw an INSERT makes when its row is reached); `src/insel.cho` (refused in `insert ... select ...
from`); `src/drive.cho` `run` (the SELECT with no FROM, `nofrom.row`; `reads`, 6co), `reads_only`, `settle`; `src/session.cho` `close` (what is a commit
of the log); `src/serve.cho` `describe_statement`, `answer`; `src/execc.cho` `create_sequence`; `src/stmt.cho` `create_sequence`; `src/subq.cho`
`keep_bytes`; `docs/spec/ir.md` 2, 3).

- A sequence is 6y's counter under a name of its own: a catalog entry (its number and its least value, 12 bytes) and a counter that holds the value given
  next. A draw is noted outside the tree (`seq_note`) and written into the statement's tree (`seq_put`); a statement that fails and a transaction rolled
  back leave a tree without it, into which the notes are written again (`seq_replay`): a draw is never given back.
- The pass (`src/pass.cho`) puts the value the sequence gives next in the place of `nextval('name')` (a parameter `($n::bigint)`), and `exec.draw_set`
  tells the INSERT which counter to move when its row is reached. One draw a statement (`did`, `dval`).
- A SELECT with no FROM (6cn, 6dk 2) is computed by `nofrom.row`; its outermost calls are recorded as statement `Call`s and held to the token; what its
  subqueries read is in `reads` (6co), held to the token and recorded with it.
- A statement outside a transaction is a commit of the log if it changed rows or defined something (6bc, `session.close`); a SELECT is none.
- `src/exec.cho` is 1,946 lines and `src/drive.cho` 1,730; `src/pass.cho` 628.

*Measured on PostgreSQL 16.15 here* (psql, and the extended protocol by `tests/engine_wire.py`'s client; each is a statement of the gate below):

- `select nextval('ka')` of a new sequence is 1, named `nextval`, of type `bigint` (20, size 8); `minvalue 0 start 0` gives 0; `start 999999999999999999`
  gives it and then 1000000000000000000. Two in one statement are drawn left to right: `select nextval('ka'), nextval('ka')` is 2, 3; `nextval('ka') -
  nextval('ka')` is -1; `nextval('ka')::int, nextval('ka')::text, nextval('ka') as x, greatest(nextval('ka'), 2)` is 6, 7, 8, 9, named `nextval`, `nextval`,
  `x`, `greatest`; `(nextval('dz'))`, `nextval('dz')::varchar(5)` and `cast(nextval('dz') as int)` are named `nextval` (types 20, 1043, 23);
  `nextval('dz') - 1` is `?column?`.
- The name is read as `regclass`: `'KA'` and `'public.ka'` find `ka`, `'"KA"'` does not; `nextval('ka'::regclass)` and `nextval('ka'::text)` are answered.
- Errors: `select nextval('nope')` is `42P01`, raised while the statement is read: by the extended protocol at **Parse** (no ParseComplete), before any
  draw; `select zz, nextval('nope')` is `42703` (the column comes first) and `select nextval('nope'), zz` is `42P01`. `select nextval('ka'), 1/0` is `22012`
  **and draws nothing** (a constant's error is raised when the statement is planned), and so is `select nextval('ka'), (select 1/0 from pg_class limit 1)`.
  `select nextval('ka') where false` gives no row and draws nothing. A sequence made `maxvalue 2` gives 1, 2, then `2200H` ("nextval: reached maximum
  value of sequence "kb" (2)"), and the failed call changes nothing; `start 5 maxvalue 3` is `22023`. In a transaction that has failed, `25P02`.
- Parse and Describe of a statement that draws draw nothing (the next value after them was the first).
- A transaction that drew and is rolled back does not give the value back (6y); nor does a statement that fails after its draw.

**1. Where a SELECT draws (choice).** A SELECT that is the statement, with no FROM and nothing but its items: no WHERE, GROUP BY, HAVING, ORDER BY, LIMIT,
OFFSET, DISTINCT, INTO, FOR, set operation or `;`, and not under a `with`. In its items, `nextval('<name>')` wherever a value stands, outside any
subquery, with nothing before it that may leave it uncomputed: 6ae's rule as it is (`case` anywhere; `coalesce`, `and`, `or`, `in` before it). PostgreSQL
computes such a `nextval` once, and in the order of the text: the items left to right, a call's arguments and an operator's operands in order (measured
above). **At most 8** in a statement (choice: the room of `Work.dr`, below); more is refused `engine-too-big`. Anything else with a `nextval` stays refused:
a SELECT with a FROM, a WHERE, the clauses above, a `nextval` inside a subquery, under a CASE.

**2. The name (choice, 6ad's).** A string literal of lower-case letters, digits and `_`. Anything else is refused `engine-unsupported` beside PostgreSQL's
answer: a parameter, a column, `'KA'`, `'public.ka'`, `'ka'::regclass`, `'ka'::text`.

**3. The value, and when it is drawn (choice).** As 6ad: the pass puts the value the sequence gives next in the place of the call, `($n::bigint)`, the k-th
draw of a sequence in the statement its counter plus k. The draws are made by `drive.run` **after** the row is computed, each noted (`seq_note`) and
written into the statement's tree (`seq_put`), as the INSERT makes its own. So a statement refused draws nothing, and **one that raises an error with a draw
in it is refused `engine-order-dependent`** (PostgreSQL raises a constant's error before the draw and a row's after it, 6ad; measured above: `select
nextval('ka'), 1/0` draws nothing). A scalar subquery of more than one row beside a draw (6dj 4: PostgreSQL's `21000` before or after the draw) is refused
the same. A failed statement and a rollback do not give a draw back (6y, unchanged).

**4. The column's name (choice).** PostgreSQL names an item `nextval` when the item is the call, through parentheses and casts; the parameter in its place
would be named by the cast (`int8`). So the pass writes ` as "nextval"` at the end of an item that is the call, under parentheses and `::type` casts, with
no alias of its own. A `cast(... as ...)` around it and a cast with a modifier (`::varchar(5)`) are refused (not written: what they name is then the
pass's to work out). Any other item is named as before (`?column?`, `greatest`, its alias).

**5. Errors (choice).** *An unknown sequence*: PostgreSQL's `42P01` is raised while the statement is read, before any draw and before any error of a later
part; it is answered when that `nextval` is the first thing of the first item and followed by the item's end, a comma, an alias or an operator (not a cast,
whose type PostgreSQL looks up before its argument), and nothing is drawn. Anywhere else the statement is refused `engine-order-dependent`. *Past the
maximum*: **`create sequence` takes `maxvalue n`** (choice, needed to reach `2200H` at all: the engine takes no start over 18 digits, so a counter cannot
come near the default maximum, 2^63 - 1, in any number of draws a database will make). The catalog entry of a sequence made with it is 20 bytes (the
maximum after the least value); one of 12 bytes has the default; `minvalue` above `maxvalue` *(as built: or equal to it, PostgreSQL's `22023` too)*, and `start` above `maxvalue`, are refused as `start` below
`minvalue` is (`engine-unsupported`; PostgreSQL's `22023` beside it). A `nextval` past the maximum is `2200H` when it is the first thing of the first item,
the statement's only `nextval`, and the rest of the statement computes: it is run with a null in the call's place and settled after it as a scalar
subquery's `21000` is (6dj 4: `2200H` if it ran, refused `engine-order-dependent` if it raised); nothing is drawn. Anywhere else, and in an INSERT, it is
refused. *In a transaction that has failed*: `25P02`, as any statement (the pass does not run there).

**6. Durable and recorded (choice: no change to the IR, the record or the verifiers).** **Each draw is the statement `Call nextval(Const '<name>')`**: the
IR's statement tag 5, the form the lowering gives `select f('x')` (6dk 2), kept among the statement's `reads` (6co) by the pass: held to the token (`call
nextval`, 42501 `effect-denied` if not allowed) before anything runs, and recorded with the statement. **A statement that drew is a commit of the log**,
as a definition is (6bc): its statements (the SELECT's own calls, its subqueries' SELECTs, and a `Call nextval` a draw), its effects inferred from them,
and no fact (`changes` the empty hash). In a transaction, a draw makes the transaction one that commits to the log. So the three L2 verifiers re-derive
its effects from its statements, as any commit's, and the three L3a verifiers take a commit with no fact, as they take a definition's. **What no verifier
re-derives**, said plainly: the value drawn and the counter. No part of the log or of the state holds a counter (`docs/spec/state.md`: the state is rows),
and a statement's bound values are not in the record (L3b, not built). A restart goes on from the page file, whose committed tree holds the counter, as for
an identity column (6y). *The alternative, rejected:* the counters in the state, a spec change of `state.md` and of every verifier, for a value that is no
row and that a rollback does not take back (so it could not be a fact of the transaction that drew it).

*A correction found writing this, to 6ad:* an INSERT's `nextval` was held to no token and was in no record (the pass put the value in, and the statement
recorded is the INSERT with a parameter). The same `Call nextval` is now kept with the INSERT's draw too, as 6co did for subqueries; and an INSERT that drew
and stored no row (`on conflict do nothing`) is a commit of the log, as a SELECT that drew is. *What stays as it is:* a draw that a rollback or a failed
statement does not take back is in the page file and in no commit (there is no commit: 6y's identity draws are the same); a restart goes on past it.

**7. Describe, by the extended protocol (choice).** A SELECT whose only word of a write is `nextval` (`drive.draws_only`: 6bs's rule with `nextval`
allowed) is described as a read is (6da): run once with every parameter null, its description sent and nothing else, **with its draws not made**: the
working memory is told so (`quiet`), the pass computes the values and keeps neither a draw nor a record, and the tree is not changed, so nothing is
committed. RowDescription `nextval`, 20. *A difference, stated:* an unknown sequence's `42P01` is answered at Describe (or Execute), PostgreSQL's at Parse.

**8. What must stay right.** *The write-wait rule* (6bs): `reads_only` is unchanged, so a `select nextval(...)` beside another connection's transaction
waits like a write. *Transactions beside the others* (6bv, 6bw): a draw is a write (the counter is in the tree) and its notes are the connection's, as an
INSERT's. *A branch* (6dc): a SELECT draws from its branch's counter (6y's limit of the fork: two branches give the same numbers). *AS OF* (6be): the test
program's `!asof` runs no pass, so a `nextval` there is refused as before; the server's AS OF is a table's in a FROM, which a SELECT that draws has not.
*`insert ... select ... from`* (6dk 1): a `nextval` in it stays refused (`insel`).

**9. Not built (choice).** `nextval` in a SELECT with a FROM: PostgreSQL draws one a row in the order its plan reads them (a scan's order is its file's, which
the engine has not), so it is refused, beside PostgreSQL's answer. `currval` (the session's last value: a state of the connection the engine does not keep),
`setval` (a write of the counter), `lastval`: refused. `increment`, and every other option of `create sequence` but `maxvalue`: refused as before.

**10. Room (choice).** `Work.did` and `Work.dval` become one box `Work.dr` (the draws of the statement: how many, whether quiet, then a counter and a value
each) with `draw_clear`, `draw_count`, `draw_id`, `draw_value` in `src/exec.cho` *(as built: `draws` in place of `draw_count`, the count is `draw.count`)*; the rest is a new `src/draw.cho`: finding a sequence and its maximum,
adding a draw, making the draws, the statement `Call nextval`, the shape of a SELECT that draws and the name of its item. `exec.seq_find` moves there. In
every build list that has `src/pass.cho`.

**Gate, written before the code.**

1. *The differential* (`tests/engine_check.py`, `ENGINE_CHECK_ONLY=nextval`): `SEQFIXED`, each answer PostgreSQL 16's, none refused: the first value of a
   sequence, `minvalue 0 start 0`, `start 999999999999999999`, two draws in one statement and of two sequences, `nextval - nextval`, `+ 1`, `greatest(nextval(...),
   (select max(k) from t) + 1)`, the names (alone, cast, in parentheses, aliased, in an expression), a draw beside a scalar subquery and a parameter, draws in a
   transaction that commits and in one rolled back (not given back), a failed statement after a draw, INSERT draws (6ad) between SELECT draws, `maxvalue` to
   `2200H` and past it again, `42P01` of an unknown sequence first, `25P02` in a failed transaction. `SEQUNSUP`, refused on purpose, each beside PostgreSQL
   16's answer: a FROM, a WHERE, ORDER BY, LIMIT, DISTINCT, a UNION, a `with`, a `nextval` in a subquery, under a CASE, after a COALESCE, a parameter or
   another spelling as the name, `currval`, `setval`, `lastval`, `42P01` and `2200H` not first, an error of a row beside a draw (`::int` past its range, `1/0`),
   `cast(nextval(...) as int)`, `::varchar(5)`, nine draws, a `maxvalue` below the start. Where PostgreSQL 18's answer may differ, it is compared on 16 and a
   note on another version (as `right(-2147483648)`, 6dl).
2. *Random histories*: SELECTs that draw (alone, among other items, of `sq1`, `sq2` and a sequence that is not there) drawn from a stream of their own (`SEED
   * 613 + 37`), put after a statement in or out of a transaction, the split between the two processes kept; the statements the histories had are otherwise
   the same (checked against the history beeafc1 draws).
3. *Through the server* (`tests/engine_wire.py`, `drawn`): by the simple and the extended protocol, a Describe of the statement (`nextval`, 20), draws across two
   connections, a transaction rolled back (not given back), a token without `call nextval` refused `42501`, the server stopped and started again (the next
   value is the one after the last drawn), and its log verified at L2 with statements and by the three verifiers of L3a. `tests/engine_drivers.py`: the
   Describe that was refused (6da) is answered.
4. *The log* (`tests/engine_log.py`, `drawn`): a SELECT that draws is a commit whose statements are its `Call nextval`s and whose effects are `call nextval`
   (and its other calls and reads); a transaction of draws and an INSERT's draw; a rollback is none; a second process goes on from the right value; at L2 with
   statements by the three verifiers of L2, and by the three of L3a.
5. *Mutants*, one per change, labelled `nextval:` and judged by `ENGINE_CHECK_ONLY=nextval`, `log:` by `tests/engine_log.py`, the server's in `wire`; equivalent
   ones written down as not written. Then every older mutant of the files touched (6ae's 13 of the pass, 6ad's, 6bs's of `reads_only`, `with_run`'s) run
   again, each by its own route, and those whose text moved re-anchored.
6. *Measured* (`python3 scripts/measure_key.py build/engine nextval`): draws a second by the simple and the extended protocol, outside a transaction and inside one.

**As built** (3 Dec 2026). 1 to 10 are built. No IR change and no verifier change: `docs/spec/ir.md`, `docs/spec/state.md` and the three verifiers are
untouched, and `tests/authority.sh` passes as before.

- *Code.* `src/draw.cho` (new, 316 lines): the layout of `Work.dr` (how many counters, `quiet`, what stands for a call that cannot draw, how many calls,
  then each counter and its value after the draws), `find` (a sequence's counter and its maximum, from an entry of 12 or 20 bytes; `exec.seq_find` gone),
  `next`, `add` (at most 8 calls), `apply` (the draws written into the statement's tree, then noted), `keep_call` (the statement `Call nextval`), and the
  shape of a SELECT that draws: `select_shape`, `in_subquery`, `item_of`, `item_ok`, `whole` (whether the item is the call, through parentheses and `::`
  casts) and `first_alone`. `src/exec.cho`: `did` and `dval` become `dr` (`draws`, `draw_clear`, `draw_id`, `draw_value`), and `stmts_define` takes a
  `Call nextval` as making a commit (so a SELECT that drew is a commit of the log, and a transaction with one commits to it). `src/pass.cho`: the
  `nextval` branch takes a SELECT (6dn 1) beside the INSERT, names the item (4), stands a null for a call that cannot draw (5), and keeps the call (6);
  `drawn` refuses an error or a 21000 after a draw; `pass` is told whether it reads a CTE's body (`top_with`). `src/drive.cho`: `apply` after the row of a
  SELECT with no FROM, an error beside a draw refused, `settle`'s 42P01 and 2200H, and `draws_only` (7). `src/serve.cho` `describe_statement`: a SELECT that
  only draws is run quiet. `src/stmt.cho` and `src/execc.cho`: `maxvalue n`. `src/codes.cho`: `2200H`. `src/subq.cho`: `keep_bytes` public. Sizes after:
  `src/exec.cho` 1,943 lines, `src/serve.cho` 1,874, `src/stmt.cho` 1,868, `src/drive.cho` 1,775, `src/pass.cho` 689.
- *Tests.* `tests/engine_check.py`: `SEQFIXED`, **83 statements on eight sequences and a table, none refused, each answer PostgreSQL 16's** (every item of
  the gate's 1 that is answered, an INSERT's draws between a SELECT's, draws in a transaction committed and rolled back, `2200H` twice, `42P01` first,
  `25P02`); `SEQUNSUP`, **58 refused on purpose, each beside PostgreSQL 16's answer**, each followed by a draw that shows what PostgreSQL drew (`take_back`):
  the engine's counter is brought to PostgreSQL's with draws of its own where PostgreSQL drew and the engine refused. `ENGINE_CHECK_ONLY=nextval` runs them
  alone; in the full run they follow the other lists. The random histories: now and then (3 in 100 statements) a SELECT that draws from the history's `sq1`
  and `sq2` or from one not there, alone, two, with an alias, in `greatest`, beside a scalar subquery of the history's tables, from a stream of its own
  (`SEED * 613 + 37`), in a transaction or not: 99, 90 and 96 put in for seeds 1 to 3 of 3,000 statements, answered 76, 77 and 66 (the values, or `42P01`; the rest refused, not broken down here); the statements the histories had are otherwise the same (checked: the history without them is the
  one beeafc1 draws, seeds 1 to 5). `tests/engine_wire.py`: `drawn`, by the simple and the extended protocol, a Describe of the statement (`nextval`, 20),
  draws of two connections, the second's draw waiting for the first's transaction (6bs) and given the value after it, a rollback that gives nothing back,
  `2200H` and `42P01`, a token without `call nextval` refused `42501`, the server stopped and started again (the next value the one after the last drawn),
  and its log verified at L2 with statements and by the three verifiers of L3a. `tests/engine_log.py`: `drawn`, five commits (a SELECT's draw; a SELECT
  of two sequences beside a scalar subquery that counts; a transaction of a SELECT's draw and an INSERT's; an INSERT's draw alone, after a transaction rolled
  back; the second process's draw), their statements counted (1, 3, 3, 2, 1: a `Call nextval` a draw, the subquery's SELECT, the INSERT), their effects
  exactly those written in the test (`call nextval`; the subquery's read and `call count`; the INSERT's write), a rollback and a `42P01` none, the second process going on from the right value, at L2 with statements by the three verifiers of L2 and by the
  three of L3a. `tests/engine_drivers.py`: the Describe of a SELECT that draws, refused before (6da), answered as PostgreSQL's (columns and types, `2200H`
  not raised), nothing drawn by it, and a Parse, Describe, Bind and Execute in one Sync drawing once. `tests/engine_sidebyside.py`: a SELECT that draws in a
  transaction beside the others (6bv) is refused `40001` when another drew from the sequence meanwhile, as an INSERT's draw is. `tests/engine_branches.py`:
  each branch draws from its own counter (6y's limit, stated in 8).
- *Mutants.* 37 labelled `nextval:` in `tests/mutants.py engine`, judged by `ENGINE_CHECK_ONLY=nextval`; 2 `log:`, judged by `tests/engine_log.py`; 6
  `drivers: nextval:` in `wire`. All 45 killed. 11 first survived: 3 were killed by checks added for them (a null before a comma of the item, a type error
  beside a draw, and an Execute after a Describe in one Sync followed by a draw: the quiet run was not ended, and the drivers' test did not see it because
  the next Describe ended it); 8 are equivalent and written down as not written in the file. Re-anchored where their text moved: 6ad's three of the pass
  (`drive: a second nextval ...`, `... outside an insert ...`, `... given again`), `create_sequence`'s two (`sequence: a start below the least value ...`,
  `... IF NOT EXISTS ...`), 6dj's `derived: the next pass reads the statement again`, 6da's `drivers: a select that writes is run to be described`, and
  three of 6bv's `beside:` whose text `draws_only` repeats. Every older mutant of the files touched (`src/pass.cho`, `src/drive.cho`, `src/exec.cho`,
  `src/execc.cho`, `src/session.cho`, `src/serve.cho`, `src/stmt.cho`, `src/subq.cho`, `src/codes.cho`: 298 in `engine`, 227 in `wire`) was run again, each by its own route
  (`MUTANT_FILES`, new): all killed (319 and 233 with this slice's own among them).
- *Measured* (`python3 scripts/measure_key.py build/engine nextval`, one machine of 4 cores, a server with no log key, 2,000 statements each, three runs):
  outside a transaction a draw is a commit of the page file, **123 to 222 a second** by the simple protocol and **136 to 204** by the extended, about what an
  INSERT of one row committed alone costs (125 to 149 a second, measured beside it); inside one transaction **11,633 to 16,179** by the simple and **13,187
  to 23,805** by the extended, against `select 1` at 46,583 to 59,653 and 14,173 to 43,093.
- *Changed from the design, and why.*
  - *1, the item.* The planner folds a strict operator or function with a null constant away, and with it the `nextval` (measured: `nextval(...) + null`,
    `+ nullif(1, 1)`, `greatest(nextval(...) + null, 5)` and a parameter bound null draw nothing); `between` computes its operand twice; `and false` and `or
    true` fold. So an item that holds a parameter, `null`, `and`, `or`, `between`, an operator of more than one character beginning `-` or `#`, or a call
    other than `nextval`, `greatest` and `least` is refused (`item_ok`), a subquery's text not looked into. The draws stay right where they are taken.
  - *1, the guard.* A second check in the lowered path, written first, could not be reached (the pass's `select_shape` is the only door) and was removed: it
    would have hidden its mutants.
  - *5.* `minvalue` equal to `maxvalue` is refused too (PostgreSQL's `22023`: the least value must be below the greatest), and a `maxvalue` past 18 digits is
    refused (`22003` beside it).
  - *6, Describe.* A quiet run keeps no `Call nextval`, so a token without `call nextval` is refused at Execute, not at Describe.
  - *10.* `draw_count` is `draw.count`; the draws of a statement refused as -2 (not run as written) are not cleared there, since nothing reads them before
    the next statement clears them (`session`'s `draw_clear`).
- *Found on the way.* An INSERT's draw (6ad) was in no record and held to no token (corrected in 6), and is now both; no other bug of the base.
- *PostgreSQL 16 and 18.* Everything above is measured against PostgreSQL 16.15 here; `nextval` mode compares on 16 and notes on any other version.
  PostgreSQL 18 was not run in this session.
- *Not yet.* `nextval` with a FROM, a WHERE or any clause; in a subquery, under a CASE or after a COALESCE; `currval`, `setval`, `lastval`; a name other
  than a lower-case literal; `cast(... as ...)` around the call; `increment` and the other options of `create sequence` but `maxvalue`; `minvalue`
  below zero; more than 8 calls in a statement (`engine-too-big`); a draw beside any error (`engine-order-dependent`); two branches give the
  same numbers (6y). *What no verifier re-derives* (6): the value drawn and the counter.

## 6do. The remaining shapes: correlated subqueries as joins against the room, an `in` that is any SELECT (design, written before the code)

**Why.** The last slice of 6df's plan: its "Done is" asks that every statement of measure (a) run. The owner bisected the ten refused there and sent
their shapes with names of his own (`docs/m3-engine.md` keeps the client's statements out, 6bx). Each was written here again over tables of this
repository's own (`acct`, `prof`, `team`, `link`, `blk`, `grp`, `doc`, `pub`, `inst`, `orig`), with their parameters bound by the extended protocol as
a driver binds them, through the server (`build/engine` at 9a5f24a) and through the test program, on tables with rows and on empty ones (measure (a)'s
database has no rows), beside PostgreSQL 16.15.

*What each shape trips on, measured* (the constructs in general terms):

| | the shape | the engine at 9a5f24a |
|---|---|---|
| 1 | an `in` whose SELECTs are self-joins joined by UNION, under an OR under an AND, beside a correlated NOT EXISTS; after a left join, and after an inner join with a second ON condition | **answered as written**. Refused `subquery` as soon as the `in`'s join is anything but 6cy's two-step form: a second ON condition (`and y.k <> x.k`), a conjunct naming both tables, `distinct`, a third table, an ON in parentheses, `using`; and when the UNION's parts are integers of two widths. The `syntax` the owner measured was **not reproduced** |
| 2 | a correlated NOT EXISTS whose WHERE is an OR of two conjunctions, each a parameter and an outer column | answered while the inner table is small. With more than 63 distinct keys the keyed form (6ci, 6cl) is an `in` list longer than the parser's value stack takes (64 values, the list's and what stands before it; measured: 63 constants answered, 64 refused): refused `nested-too-deep`; past the 16 KiB text, `reserved-word` or `subquery` |
| 3 | a correlated EXISTS over a three-way join with a bare boolean in an ON, or'd with one over a self-join, beside `$2::boolean` and `is not null` | answered |
| 4 | a WHERE of a column equal to an uncorrelated scalar subquery and the rule of 2 or 3 | answered |
| 5 | a derived table of one parameter, `(select $2::bigint as k) p`, with a correlated NOT EXISTS and the rule of 1 on `p` | **refused `engine-unsupported`**: a SELECT with no FROM is refused whenever any parameter of the statement is used twice with no cast (`subq.scalar` asks `ptype.any`, which is the statement's, not the SELECT's) |
| 6 | `string_agg ... order by` hashed by `md5` over a derived table that is a join with the rule of 1 and its own `order by ... limit` | answered |
| 7 | an `in` whose WHERE holds an uncorrelated scalar subquery and the rule of 3 (correlated EXISTS naming the `in`'s own table) | answered |
| 8 | a correlated `count(*)` naming the outer table by its bare name under `coalesce`, beside other scalar subqueries | the count answered; a correlated scalar subquery **with `order by ... limit 1`** (the latest value of a key) refused `subquery` (6cl's "not yet") |
| 9 | a sum of two scalar counts, the first over an `in` whose WHERE holds a scalar subquery | answered |
| 10 | `json_build_object` (and `jsonb_pretty`) of scalar counts and of a scalar subquery of a `timestamptz` | answered |

So of the ten, two trip on something reproduced (5, and the LIMIT of 8), one on a size (2, on real data), and the `in` of 1 on a narrow form
nearby; the rest are answered as written. What the client's own text has that these do not, this repository cannot see; the owner measures it
again after this slice (6df's counts are his to write).

*Found beside them* (each a statement of the gate below, refused today where PostgreSQL answers): a correlated EXISTS whose WHERE holds a correlation
that is not an equality (`i.doc < d.id`), an expression of the outer row (`= d.id + 0`), `is not distinct from`, a LIMIT, a UNION in its body, a
correlation in an ON of its own join; a correlated `in`; a correlated count whose WHERE is an OR; an `in (select ...)` of more than 63 values.

**What the engine has to work with** (read: `src/pass.cho`, `src/subq.cho` `keyed`, `keyed_list`, `keyed_value`, `keyed_write`, `in_list`, `part_run`;
`src/derived.cho` `compute`, `part`, `distinct_on`, `keep_first`; `src/vtab.cho`; `src/execs.cho` `join_load`, `rows_next`, `quiet`; `src/ptype.cho`;
`src/parse.cho` `vpush`; `src/lower.cho` the star):

- A correlated subquery is computed once, grouped by its keys, and written into the statement's text as constants (6ci, 6cl). The text and the parser
  bound it: a list is at most 63 values (`vpush`, the value stack of 64), the text 16 KiB.
- The room (6dj) holds up to 16 derived tables of the statement, 262,144 rows, 16 MiB, read by the executor as tables; a join is a nested loop in
  the order the FROM is written (`rows_next`), a left join gives a row of nulls where no row met its ON, a join's every condition must be quiet (6k).
- `src/execs.cho` is 1,802 lines, `src/exec.cho` 1,943, `src/lower.cho` 1,983, `src/subq.cho` 1,447, `src/pass.cho` 689.

**1. An `in`'s SELECT is any SELECT (choice).** Each part of an `in`'s UNION is run as the engine runs a SELECT (`subq.scalar`: joins of any kind it
runs, self-joins since 6dl, DISTINCT); 6cy's two-step form is tried after it, for what it alone answers. Exact as 6ck is: `in` asks membership only.

**2. A SELECT with no FROM and a parameter used twice (choice).** It is refused only if one of *its own* parameters is one `src/ptype.cho` decides
(used twice with no cast); a cast parameter in it, beside such a parameter elsewhere, is answered.

**3. The text forms keep a bound (choice).** 6ci's list, 6cl's CASE and 6ck's list take at most **48 values** (the parser's stack of 64 values, with room
for what stands around them); beyond, a SELECT takes the room (4); a write is refused `engine-too-big`. *A narrowing, stated:* a write's `in` or
keyed EXISTS of 49 to 63 values was answered and is now refused. *(Corrected as built: the bound of 48 is a SELECT's only. A write has no room
to fall to, so it keeps the bounds it had (63 values, 2,048 for 6cl's CASE), and nothing is narrowed.)*

**4. A correlated subquery as a join against the room (choice).** Where 6ci, 6cl, 6cr and 6ck do not answer (a form they refuse, or more than 48
values), a subquery that stands in a SELECT with a FROM (the *frame*: the statement, a derived table's SELECT, a subquery's, a UNION's part) is
computed once into a table of the room, `D`, and the frame is given `left join "#dN" on <its correlation>` at the end of its FROM; the subquery's
place becomes an expression of `D`'s columns. Its WHERE's conjuncts are cut at the ANDs of its own depth; a conjunct that lowers over the
subquery's own FROM alone is *kept* (it filters `D`), any other is a *correlation*. A correlation's names that lower over the subquery's FROM are
its own columns: each becomes a column of `D` (`c1`, `c2`, ...), and the correlation, written over them, is a conjunct of the ON. A correlation `a = b`
with `a` the subquery's own and `b` naming none of its columns is a *key*: the first key is `D`'s first column `k`, its nulls left out of `D`
(they equal nothing), `D` sorted by it, and the ON written `"#dN".k = (b) and (...)`.

- *EXISTS, NOT EXISTS*: `D` is `select distinct` its columns and `true as m`; the join is *semi* (6); the place is `("#dN".m is not null)`, never
  null, as EXISTS is. Of a UNION: `exists (A union B)` is `exists (A) or exists (B)`, each part its own `D`, or a constant where it names nothing
  around.
- *A scalar subquery*: its item over no row says what it is (6cl): an **aggregate** is computed `group by` its keys into `D(k, ..., v, m)`; every
  correlation must be a key (else refused); the place is `(case when "#dN".m is null then <the item over no row> else "#dN".v end)`. A **value** is
  computed beside its keys, every correlation a key; a key two rows have is PostgreSQL's 21000 at the rows that reach it: refused (as 6cl). A value
  with **`order by ... limit 1`** is `distinct on` its keys, ordered by them and then its ORDER BY (6dj 5: a tie of two different values refused
  `engine-order-dependent`); another LIMIT, an OFFSET, refused. The place is `"#dN".v`, null where no row met it.
- *`x in (select y ...)`*, correlated, or not and of more than 48 values: three-valued as PostgreSQL's (true if a row has `y = x`; null if not and
  one has a null `y`, or `x` is null and a row is there; false otherwise): two tables, `DA` keyed on `y` with the correlation, and `DB` with
  the correlation and `(y is null or x is null)`, both semi; the place `(case when "#dA".m is not null then true when "#dB".m is not null then
  null::boolean else false end)`, `not` before it for NOT IN. Not correlated, `DB` is two constants (a null among the values; any value at all). `x`
  is a column or a parameter.
- *Where it stands*: the frame's WHERE; its items and ORDER BY when the frame has no GROUP BY, HAVING or aggregate. In an ON, a HAVING, a GROUP BY, a
  LIMIT, under a frame whose FROM has a comma (an ON after a comma cannot name what is before it), or in an UPDATE's, DELETE's or INSERT's own
  clauses: refused as before. A frame's bare `*` is written as each FROM entry's `q.*`, so `D`'s columns are none of its output.
- *Outer names*: whatever does not lower over the subquery's FROM, so a column of the frame by its alias or by its table's bare name (SQL's rule:
  the nearest scope first); one two frames out (a subquery's own correlated subquery naming the statement) is refused when the frame between is
  computed.

**5. Errors (choice).** `D` is computed whole before the statement, as a derived table: an error computing it refuses the statement
`engine-order-dependent` (PostgreSQL computes a correlated subquery only for the rows that reach it), a refusal with its own tag. The ON must be
quiet (6k), as any join's. The frame's WHERE is not held to 6k's rule when the only tables joined are rooms of this kind (each row of the frame
meets one joined row, so its WHERE sees the rows it saw before); it is when the frame joins tables of its own.

**6. The executor (choice).** A table of the room is marked *semi* (the first row whose ON is true is the only one) and *keyed* (sorted by its first
column). For a keyed table whose ON's first conjunct is `k = e`, `e` naming the tables before it, each row before it evaluates `e` once and the
rows of `D` whose `k` equals it are found by binary search (integers of any width, texts by their bytes, booleans, `timestamp` and `timestamptz`,
whose equality is their stored bytes'; any other pair of types reads every row); the ON is then computed over those rows only, so the answer is the
ON's whatever the search found. **The bound**: at most **1,000,000 rows of the room** are visited by one statement's joins of this kind, past which
it is refused `engine-too-big`, never cut short. So a keyed subquery costs its computing (the inner rows once) and a search per outer row; one that
is not keyed costs the outer rows times `D`'s, and is answered up to the bound.

**7. Recorded (choice: no IR or verifier change).** `D`'s SELECT is run by `subq.scalar`, held to the token and recorded (6co); the frame over the
room is recorded as what it read of the stored tables (6dj 6). No IR, spec or verifier change.

**8. Room (choice).** New `src/corr.cho` (the driver's part: the subquery read, `D` written and computed, the place, the joins put into their frames,
`*` written out), new `src/probe.cho` (the executor's: semi, the search, the bound), `vtab` the marks, a hook in `execs.rows_next` and `join_load`,
the fallbacks in `src/pass.cho`; each in every build list with `src/pass.cho` or `src/execs.cho`.

**9. Not built (choice).** A correlated scalar subquery whose correlation is not a key (refused); a correlated subquery whose own body names a
frame two out; a frame that is not a SELECT (an UPDATE's or a DELETE's WHERE keeps the text forms, to 48 values); one in an ON, a HAVING or a GROUP
BY; LATERAL; `= any (select ...)` (refused as before).

**Gate, written before the code.**

1. *The differential* (`tests/engine_check.py`, `ENGINE_CHECK_ONLY=correlated`): `CORRFIXED`, each answer PostgreSQL 16's, none refused, on tables
   with nulls among the keys, an empty one, and an inner table of 300 rows (past the text forms): the ten shapes in forms of this repository's own,
   with parameters by the extended protocol and with constants; an `in` of self-joins with a second ON condition, DISTINCT, three tables, `on (...)`,
   integers of two widths; a SELECT with no FROM beside a parameter used twice; EXISTS and NOT EXISTS keyed past 48 values, with a non-equality, an
   expression of the outer row, `is not distinct from`, an OR of conjunctions, a UNION body, an ON of its own naming the outer row, a LIMIT; a count
   and a max keyed past 48, under `coalesce`, by the bare table name; a value with `order by ... limit 1`, its none, its null; `in` and `not in`,
   correlated and of 300 values, with nulls on each side; inside a derived table, an `in`, an EXISTS, a UNION's part; `select *` and `t.*` of a
   frame; nested two deep. `CORRUNSUP`, refused on purpose, each beside PostgreSQL 16's answer: a tie of `order by ... limit 1`, a key two rows have,
   a non-key correlation of a scalar, `limit 2`, an OFFSET, a frame's ON, a HAVING, an UPDATE's WHERE past 48 values, the bound, a frame two out, a
   comma frame. Where PostgreSQL 18 could differ, the version-aware form.
2. *Random histories*: SELECTs with correlated EXISTS, NOT EXISTS, `in` and counts over the history's tables, from a stream of their own
   (`SEED * 709 + 43`); the histories' statements otherwise those they were (checked against 9a5f24a's, seeds 1 to 5); seeds 1 to 3 in full.
3. *Through the server* (a new `tests/engine_corr.py`; `tests/engine_wire.py` is over 2,000 lines): by the extended protocol, shapes with
   parameters, a token for one table refused a correlated subquery over another, the record of one naming what it read, its log at L2 with
   statements and by the three verifiers of L3a.
4. *Mutants*, one per change, labelled `corr:` and judged by `ENGINE_CHECK_ONLY=correlated`; then every older mutant of the files touched
   (`MUTANT_FILES`), re-anchored where their text moved.
5. *Measured* (`python3 scripts/measure_key.py build/engine correlated`): a correlated EXISTS over 10,000 outer rows and an inner table of
   10,000 rows, keyed and not keyed, and the bound's refusal.

**As built.** Commits: the design (16d114e), the gate before the code (e0beb83), the code with this section. Measured against PostgreSQL 16.15
on port 5594 (`sh scripts/pg_throwaway.sh start 5594`).

*The ten shapes, measured again* (the forms of this repository's own in `CORRFIXED`, each answered and the same as PostgreSQL's):

| | the shape | 9a5f24a | as built |
|---|---|---|---|
| 1 | an `in` of self-joins by UNION, under an OR under an AND, beside a correlated NOT EXISTS | answered; refused `subquery` for any join but 6cy's form, and for integers of two widths | answered, with a second ON condition, DISTINCT, three tables, `on (...)`, a left join, a WHERE across the join, two widths (1) |
| 2 | a correlated NOT EXISTS of an OR of two conjunctions | refused past 63 keys (`nested-too-deep`) | answered over 300 inner rows, as joins against the room (4) |
| 3 | a correlated EXISTS over a three-way join with a bare boolean in an ON | answered | answered |
| 4 | a column equal to an uncorrelated scalar subquery and the rules of 2 and 3 | answered | answered |
| 5 | a derived table of one parameter beside a parameter used twice | refused `engine-unsupported` | answered (2) |
| 6 | `string_agg` hashed over a derived table with its own ORDER BY ... LIMIT | answered | answered |
| 7 | an `in` whose WHERE holds a scalar subquery and the rule of 3 | answered | answered |
| 8 | a correlated count by the bare table name; the latest value of a key | the latest value refused `subquery` | answered (4) |
| 9 | a sum of two scalar counts | answered | answered |
| 10 | JSON of scalar counts and of a `timestamptz` | answered | answered |

The `syntax` refusal measured on shape 1 was not reproduced here, before or after; what measure (a) of 6df gives now is the owner's to measure
(its counts are not changed by this section).

**Built.** `src/corr.cho` (1,167 lines: the subquery read, the rooms written and computed, the place, the joins put into their frames, `*`
written out), `src/probe.cho` (219: the search, semi, the bound), `vtab` the marks and the count of visits (slots 8+8k+4 to +6, `vi[136]`),
`execs.rows_next` and `join_load` a call each, `subq` (an `in`'s part run as any SELECT first; two widths widened; `text_values`), `ptype.any_in`,
`pass.prepare_again`, and `drive.prepare` the fallback. `tests/engine_check.py` `CORRFIXED` (115 statements, 84 of them not tables or rows: 58 of
those refused at 9a5f24a) and `CORRUNSUP` (20), the stream of histories, `tests/engine_corr.py`, `scripts/measure_key.py correlated`.

**Decisions changed as built (corrections; each was written above as designed):**

- *Where the fallback is.* 8 put it in `src/pass.cho`. It is in `drive.prepare`: the pass runs as before; when it refuses a statement that
  begins with `select` (`-2`, or `-3` with no reason of its own), `corr.rewrite` writes the statement again with its rooms (at most
  `derived.max_depth()` rounds, innermost subqueries first), and `pass.prepare_again` prepares that text, its parameters tested as a part's
  (some moved into the rooms' SELECTs; the statement's are tested whole before). A statement the pass answers is never touched; when the
  rewrite takes nothing, the pass's own refusal stands.
- *The room's names.* 4 named `D`'s columns `k`, `c1`, `m`. They are `"#k"`, `"#c1"`, ..., `"#v"`, `"#n"`, `"#m"`, which no column of a frame
  can be: a frame's unqualified column, and its `select *`, would otherwise meet a column of the room (both were found by the gate).
- *The bound of 48 is a SELECT's* (3, corrected there).
- *Not answered, though the gate before the code listed them as answered*, each moved to `CORRUNSUP` with its tag: a correlation inside the
  subquery's own ON (`reserved-word`: the ON is in the room's FROM, where the frame is not); a key that is an expression of the outer row,
  `= o.y + 0` (`engine-unsupported`: the key side is in the ON, and an ON must be quiet, 6k; arithmetic may overflow); `is not distinct from`
  (`reserved-word`: the engine has no such operator, at 9a5f24a either). The other expression of the outer row in the gate, `coalesce(o.y, 0)`,
  is quiet and answered.
- *A LIMIT in an EXISTS.* `limit n` with n of 1 or more changes no EXISTS, and is dropped; `limit 0` is refused `subquery`.
- *A correlation that is not an equality* (`w.j < o.y`): in an EXISTS or an `in`, answered, the room not keyed (every one of its rows is read
  for each row before it, up to the bound); in a scalar subquery, refused `subquery`, as is a scalar's key with any other correlation beside it.
- *A key the search cannot compare* (a stored value of another kind than the room's first column): refused `engine-unsupported`, where 6 said
  the rows would all be read. Only an equality PostgreSQL rejects as a type error reaches it. A room whose first column is not sorted by
  `probe.compare` (two kinds in it) is not keyed, as 6 said.
- *An uncorrelated EXISTS* is left to the pass (computed once, 6ci); an uncorrelated `in` past 48 values takes the two rooms.
- *What is recorded of an `in` over a join* (7): its SELECT, run whole, is one statement of the record where 6cy's two steps were two
  (`tests/engine_log.py`'s self-join of `note`: 2 statements, not 3; the effects the same).

**Bugs found.** (i) At 9a5f24a, a SELECT's text forms of 49 to 63 values were written by the pass and then refused by the parser
(`nested-too-deep`); the cause of shape 2 on real data, now the bound of 3. (ii) Shape 5's: `subq.scalar` asked whether any parameter of the
statement was one `src/ptype.cho` decides, where only its own matter. (iii) Found in this slice's own code before commit: a frame searched for
at any parenthesis (a `coalesce(`'s); a room's name read before the room existed; a scalar subquery as the first item of a derived table not
taken (measured as a refusal by `measure_key.py` before it was fixed).

**Measured.**

1. `ENGINE_CHECK_ONLY=correlated PG_E2E_PORT=5594 python3 tests/engine_check.py build/enginecheck`: 115 statements, none refused, the same as
   PostgreSQL 16.15's (agree-changes=20, agree-ddl=14, agree-facts=17, agree-rows=81); 20 refused on purpose, each beside PostgreSQL's answer.
   None of the 20 was answered at 9a5f24a (the same run against a build of it).
2. `PG_E2E_PORT=5594 python3 tests/engine_check.py build/enginecheck 1500 N`, N = 1, 2, 3: `ok (PostgreSQL 16.15)`; SELECTs with a correlated
   subquery put into the histories: 61, 56, 54, of which the engine answers 57, 51, 46, each the same as PostgreSQL's.
3. `PG_E2E_PORT=5594 python3 tests/engine_corr.py build/engine build/enginecheck`: PASS (five statements by the extended protocol past the text
   forms, the bound refused `engine-too-big`, 42501 for a token that may not read the subquery's table, the log verified at L2 and by L3a).
4. `PG_E2E_PORT=5594 python3 scripts/measure_key.py build/engine correlated` (10,000 outer rows, 10,000 inner, through the server, one run;
   each answer the same as PostgreSQL 16.15's):

   | statement | time | answer |
   |---|---|---|
   | `count(*)` of the outer table alone | 3.9 ms | 10000 |
   | EXISTS, keyed | 34.3 ms | 10000 |
   | NOT EXISTS, keyed, a kept conjunct | 28.4 ms | 8000 |
   | a correlated count among a derived table's items | 34.3 ms | 2 (its max) |
   | `in` of 8,000 values | 34.8 ms | 8000 |
   | EXISTS not keyed (`<`), a room of 10 rows | 6.2 ms | 9956 |
   | EXISTS not keyed, a room of 2,000 rows: past the bound | 6.5 ms | refused `engine-too-big` (PostgreSQL: 9996) |

   So the keyed path is linear in the outer rows (a search per row), and an unkeyed one over two tables of 10,000 is refused, not run: its
   cost would be 10,000 times its room's rows.
5. Mutants (`MUTANT_ONLY='corr: ' PG_E2E_PORT=5594 python3 tests/mutants.py engine`), labelled `corr:` and judged by
   `ENGINE_CHECK_ONLY=correlated`: 46 written, one or more per change (the frame, each place, the grouped frame, the comma, the subquery's own FROM,
   the key and its sides, a scalar's other correlation, LIMIT 1, 2 and 0, DESC, the `in`'s null, its second room, its null left side, the count of
   no rows, each whole item's name, the stars, the kept conjuncts, a key two rows have, a tie, semi, the search's two halvings, its key side, the
   bound, the quiet rule both ways, the first level, a match, the join rows, the count of visits, an `in`'s join as any SELECT, two widths, the
   bound of 48, `any_in`, the parameters tested as a part, the room's name, the fallback, the parameters put back). 42 killed: 40 at the first
   run, and two after a statement was added for each (two statements of ~637,000 visits, the bound a statement's; a parameter of an uncorrelated
   subquery the pass computed before refusing). 4 equivalent, each built and run beside the build, and written down in `tests/mutants.py`: they
   change which statements are refused or with which tag, never an answer (where they answer what the build refuses, the answer is
   PostgreSQL's). Older mutants of the files touched (`MUTANT_FILES=src/subq.cho,src/pass.cho,src/drive.cho,src/vtab.cho,src/execs.cho,src/ptype.cho`):
   four re-anchored where their text moved (an `in`'s parts of two types, the values computed after the statement, a WHERE that can raise, a
   left join's row of nulls); of the engine's 284, 8 survived at first. 6do made them so: a SELECT the text forms refuse is now answered by
   the rooms, the same, so only a write tells them apart. Three were killed by three UPDATEs added to `CORRFIXED` (a correlated EXISTS of an
   OR of conjunctions, in and out of parentheses; a write keeps the text forms). Five are equivalent and written down: four of 6cy's two
   steps, which 6do 1 reaches only where any SELECT is refused and which then answer nothing found (a join of 1,125,000 rows with an item of
   10 values, by hand: refused `engine-too-big` by the build and by each of the four; so 6cy (c)'s form may be dead code, which is open);
   and parts of two types put together, refused the same because each value is written as the first part's type (`CORRUNSUP`'s integer and
   text UNION, PostgreSQL's 42804). *(Corrected by 6dq 4: the two steps are reached, by a join in an `in` whose WHERE is not quiet, which the first try
   refuses; the four are written back and killed by such statements, and "parts of two types" by a UNION of a `bigint` and a `text` of digits.)* The server's (`wire`) mutants of the three files: 38, all killed.

**Found after the build.** *What trapped:* a SELECT the pass refuses (a `json_agg` of two sort keys, 6dm's, beside eight more scalar subqueries:
1,044 bytes of text) ended the process, the test program's and the server's: `trap: region chunk exhausted`. `corr.rewrite` held a round's text and
the text it writes (16 KiB each) and the round's tokens (four `int`s a byte of text, 32 bytes) in one region, whose chunk is 64 KiB in all:
32,768 + 32 × (1,044 + 8) passes 65,536. The region before it, the statement's tokens alone, would have passed it at 2,041 bytes. At 9a5f24a the
same statement was refused `subquery`: the rewrite is reached only when the pass refuses. *Why the gate missed it:* its statements are short
(the longest of `CORRFIXED` under 1 KiB), and the differential's histories are short statements; nothing held a refused statement of more than a
kilobyte to the rewrite, and nothing swept lengths. *The fix:* every buffer of `src/corr.cho` that grows with the statement is one of `subq.Sub`'s,
allocated once on the heap (`cx`, `ck`, `co`, `ce`: a round's text, the tokens, the text written, the edits' text; 16 KiB each and 4 × 16,392
`int`s); the regions left are of a fixed size (the 96 edits, 3 KiB; a few hundred `int`s; `probe`'s key, 1,100 bytes), whatever the statement.
A statement longer than the 16 KiB the rewrite takes stays refused as the pass refused it, and a text written past 16 KiB `engine-too-big`.
Looked for elsewhere: `src/probe.cho` has one region, the key, bounded (a key over 1,024 bytes is refused). The older files' regions sized by the
input are bytes of at most a statement's 16 KiB, and are not this slice's.

*Tests that would have caught it*, each failing at 7b34b66 (run against a build of it) and passing now:
- `CORRUNSUP`: the shape with 8 and with 40 subqueries beside it, refused `subquery`, beside PostgreSQL's answer.
- `engine_check.corr_long` (in the correlated mode): 37 statements the pass refuses, made long. They include the shape with 0 to 140 subqueries
  beside it, 1 to 90 correlated counts among the items, 2 to 60 EXISTS and `in`s, a literal of up to 17,000 bytes, up to 1,700 items, and
  EXISTS nested up to 14 deep. Each is answered or refused with a tag, and the program answers a SELECT after them. Measured: 9 answered,
  10 `engine-too-big`, 9 `subquery`, 6 `reserved-word`, 3 `cannot-lower`.
- `tests/engine_corr.py`: the same 37 through the server, by the simple and the extended protocol. Each gets a SQLSTATE or a tag, the
  connection stays open, and a new connection is answered after them. At 7b34b66 the server's process ends at the first of them.
- Two mutants, `corr: a round's text, tokens and output are a region's` and `corr: the statement's tokens are a region's` (the buffers put back
  where 7b34b66 had them): both killed.

*(Corrected by 6ds: a WHERE `a or b and c` in a room's subquery was cut into `a or b` and `c`, and an EXISTS of an aggregate was joined as any
other; each answered otherwise than PostgreSQL at c9ef243 and is fixed, C274.)*

## 6dp. The last shapes: a UNION ordered as a whole, a correlation two levels down, a key of an expression, ordered aggregates of several keys, a cast of a scalar subquery (design, written before the code)

**Why.** 6df's "Done is" asks that every statement of measure (a) run as the client completes it. After 6do, four complete statements of the client are still
refused (6df's note). The owner bisected them into five constructs and sent them with invented names; each is written here again, in forms of this
repository's own (tables `a`, `b` and the gate's below), and measured with `build/enginecheck` at 7ae28cc beside PostgreSQL 16.15 (`sh scripts/pg_throwaway.sh
start 5594`). The client's statements are not here (6bx); what is said of them is the constructs, in general terms.

*What each trips on, measured at 7ae28cc:*

| | the construct | PostgreSQL 16.15 | the engine at 7ae28cc |
|---|---|---|---|
| 1 | `select id from a union all select id from b order by 1` (and `union`, and `order by 1 limit 60`) | the rows of both, sorted, cut | refused `engine-unsupported`: `drive.union_run` refuses an ORDER BY, a LIMIT or an OFFSET at the statement's depth (6ct). `union all` alone is answered |
| 2 | `select x.g, (select count(*) from b f where f.p in (select id from a q where q.g = x.g)) as n from (select distinct on (g) g, id from a order by g, id) x`, and the same with `a` as the frame | answered | refused `subquery`: the `in`'s subquery is a leaf whose frame is the count's SELECT; `x` is a name of neither, so `corr.shape` leaves it, and the pass refuses (6do 9: "a correlated subquery whose own body names a frame two out") |
| 3 | `select count(*) from a o where exists (select 1 from b l where l.nm = o.nm \|\| '.x')`, and `l.nm in (o.nm \|\| '.p', o.nm \|\| '.q', o.nm \|\| '.r')` | answered | refused `engine-unsupported`: the room's ON holds `o.nm \|\| '.x'`, and `execs.quiet` (6k) takes no `\|\|`. `l.nm = o.nm` and `l.nm in ('a', o.nm)` are answered |
| 4 | `select json_agg(nm order by g, nm) from a`, `string_agg(nm, ',' order by g desc, nm)` | answered | refused `syntax`: the parser takes one key in a call's ORDER BY (6cj) |
| 5 | `select (select coalesce(json_agg(nm order by nm), '[]'::json) from a)::json`, `select (select count(*) from a)::text` | answered, the column named after the subquery's item (`count`) | refused `subquery`: `pass` refuses a subquery among the items followed by `::` (its name would be its item's through the cast, 6cl) |

Measured beside them and answered already: `~`, `split_part` inside `json_agg`, `select distinct` in a derived table, `like '%.x'`, `count(distinct ...)`, `case`
inside `json_build_object`, a one-level correlated count, a sum of two (6do).

*Found while measuring 5* (a wrong answer, not a refusal): `select ((select count(*) from a))` is answered with its column named `int8`, and
`select ((select count(*) from a))::text` named `text`; PostgreSQL names both `count` (its `FigureColname` looks through parentheses and casts to the
subquery's item). The pass gives a name only to a subquery that is the whole item; one inside parentheses that are the whole item is written as `(($1::bigint))`,
whose name is the cast's type.

**What the engine has to work with** (read: `src/drive.cho` `prepare`, `union_run`; `src/pass.cho` `prepare`, `prepared`, `pass`, `item_name`;
`src/derived.cho` `compute` (a UNION in a derived table, 6dj); `src/corr.cho` `rewrite`, `candidate`, `shape`, `room`, `check`; `src/probe.cho` `enter`,
`only_marked`; `src/execs.cho` `quiet`, `join_load`, `cover`, `accumulate`; `src/oagg.cho`; `src/parse.cho` the call's ORDER BY and `frame_punct`, the
rendering; `src/lower.cho` the call):

- A derived table whose SELECTs are joined by UNION is answered (6dj): `select * from (select id from a union all select id from b) u order by 1 limit 3` gives
  PostgreSQL's rows, through every form the client's branches have (a left join, `in (select ...)`, a scalar subquery, a CASE, a coalesce; measured).
- The room's tables are marked `semi` (1) and `keyed` (2) by `vtab.set_flags`; `probe.enter` counts the visits of any marked table against 1,000,000, and
  searches a keyed one by the first conjunct of its ON, `"#dN"."#k" = (e)`, whether or not it is semi.
- `execs.quiet` takes columns, constants, comparisons, AND, OR, NOT, IS NULL, IN, `::text` and `coalesce`. `||` of the evaluator (IR op 16) joins two texts, or a
  text and an integer's text (6dl 5); a json is refused; nothing else it does raises an error PostgreSQL raises (PostgreSQL's limit, 1 GB, is past the arena's
  262,144 bytes, which the evaluator refuses as `engine-unsupported`).
- An ordered aggregate is the `Call` `string_agg(x, sep, dir, key)` or `json_agg(x, dir, key)` (6cj, 6dm 5); the executor makes the separator and the key parts
  (kinds 6 and 7) of each row's record, at most 64 parts a statement (`exec.max_parts`), and a group's entries `[agg][key][value][separator]` in `ck`.
- Sizes: `src/parse.cho` 1,989 lines, `src/lower.cho` 1,983, `src/drive.cho` 1,794, `src/execs.cho` 1,814, `src/corr.cho` 1,160, `src/pass.cho` 698,
  `src/oagg.cho` 307. `tests/engine_check.py` is 5,493 lines.

**1. A UNION's ORDER BY, LIMIT and OFFSET as a derived table (choice).** A SELECT whose SELECTs are joined by UNION or UNION ALL at its own depth, the last of them
followed by an ORDER BY, a LIMIT or an OFFSET at that depth (and none of the others), is written again before the pass as
`select * from (<the SELECTs>) "#u" <the ORDER BY, LIMIT, OFFSET>`, and that text is prepared as any statement (the UNION computed into the room by
`derived.compute`, its rows sorted and cut by the executor). Its columns are the first SELECT's, named as it names them (6ct, 6dj). *(Corrected after the
build: where two of those names are one, the derived table read by `*` was refused, `engine-unsupported`, where PostgreSQL answers; such a UNION is
written with its columns renamed and named again, 7 below.)*
- *The ORDER BY's keys*: an output column's position, or its bare name, each with `asc` or `desc`: what PostgreSQL takes for a UNION. Anything else is refused
  `engine-unsupported` before anything is computed, beside PostgreSQL's answer: an expression (`0A000`), a qualified name (`42P01`), `nulls first` (refused in any
  ORDER BY, 6dm 8). A name that is no column (`42703`), a position past the columns (`42P10`), a name two columns have (`42702`) are what the derived table
  gives (measured as refusals or the same error; the gate pins which).
- *Where*: the statement only, out of a transaction (`drive.prepare` runs for the plain mode alone). A UNION with an ORDER BY inside a derived table, a subquery or
  an `in`, and a parenthesised SELECT before a UNION, stay refused as before (open). *(Corrected as built: a statement that began `(select` was not
  refused at 7ae28cc but ended the process, the test program's and the server's; it is refused `unsupported-statement` now, below.)* A LIMIT with no ORDER BY is taken as a SELECT's is (the engine's rows of a
  LIMIT with no ORDER BY are not held to PostgreSQL's, which its plan chooses; the gate compares their count).
- *Bounds*: the room's (6dj): 262,144 rows, 16 MiB, past which `engine-too-big`; the text written is at most 16 KiB (a heap buffer, `Sub.ct`, never a region:
  6do's "found after the build").

**2. A correlation two levels down: the inner subquery lifted into the one around it (choice).** Where a leaf subquery `S2` names a table of none of its own
FROM and of no FROM of the SELECT around it (`S1`), but of a SELECT further out, and `S2` is `e in (select y ...)` or `exists (select ...)`, not negated, standing
alone as a conjunct of `S1`'s WHERE (cut at the ANDs of its depth), it is written as an inner join of `S1` with a table of the room, `D`, and the conjuncts that name the
frames further out take its place in `S1`'s WHERE:
- `S2`'s WHERE is cut at its ANDs. A conjunct that names only `S2`'s own tables is *kept* (it filters `D`). Every other is a *correlation*, and must be an equality
  `own = other`, `own` naming only `S2`'s tables, `other` none of them; else the subquery is left as it is (refused as before). The `in`'s item and its left side
  `e` (a column or a parameter) are one more such pair, `y = e`.
- `D` is `select distinct (own_1) as "#k", (own_2) as "#c2", ... from <S2's FROM> where <kept>` *(corrected as built: the key's column first, wherever its
  pair stands; written in the pairs' order, a key that was not the first pair was sorted and searched by the first column, a wrong answer, below)*: every column of `D` is the own side of an equality, so for one row
  of `S1` and one row of each frame further out at most one row of `D` meets them all, and the join keeps `S1`'s rows as the semi-join kept them, each at most once.
- The pairs whose `other` names only `S1`'s tables (or nothing: a constant, a parameter) are the join's ON, after `S1`'s FROM: `join "#dN" on "#dN"."#k" = (other_1)
  and ("#dN"."#c2" = (other_2)) ...`, the first of them its key: `D` sorted by it, its nulls left out, and searched by halving for each row of `S1` (keyed, not
  semi: a row of `S1` may meet several rows of `D` that differ in what the outer frames ask). With no such pair the ON is `true` and `D` is read whole for each
  row, its visits counted (a mark of its own, `vtab.counted()`, 4) *(as built: every row of `D` visited is then a row the join gives, so the bound of a
  join's rows, 262,144, is met before the visits', 1,000,000; the count is kept, and is not the bound that refuses)*.
- The pairs whose `other` names a frame further out replace `S2`'s place, `"#dN"."#cK" = (other) and ...`, conjuncts of `S1`'s WHERE: in the next round `S1` is a
  subquery correlated one level (or, two levels again, lifted again), whose correlation `"#dN"."#cK" = (x.g)` is a key, and 6do 4 takes it as it takes any.
- *Nulls and errors*: an equality is true only of two values that are not null, in `D`'s ON and WHERE as in `S2`'s WHERE; `D` is computed whole before the statement
  (6do 5: an error of a row refuses it `engine-order-dependent`); the ON must be quiet and, with the inner join, so must `S1`'s WHERE (6k): a WHERE that may raise
  is refused, as for any join.
- *Not taken* (left, and refused as before): NOT IN and NOT EXISTS of two levels (a row of `S1` with no row of `D` is what they keep, which an inner join loses); an
  `S2` under an OR or a NOT; a UNION, a GROUP BY, a HAVING, an ORDER BY, a LIMIT or an OFFSET in `S2`; a correlation that is not an equality, or one in `S2`'s FROM or
  items; a scalar `S2`; an `S1` whose FROM has a comma (6do 4).

**3. A key of an expression of the outer row: `||` is quiet (choice).** `execs.quiet` takes `||` (IR op 16) whose operands are quiet: of the evaluator's
operands (texts, a text and an integer), it raises no error, for any row. So `l.nm = o.nm || '.x'` is a key (its ON `"#dN"."#k" = (o.nm || '.x')`, searched by
halving), and `l.nm in (o.nm || '.p', ...)` a correlation that is not an equality (its room read whole for each row, up to the bound). The rule is 6k's, so a join's
ON or WHERE with `||` is quiet everywhere, not only in the room's. Arithmetic, a cast to anything but `text`, a call (but `coalesce`), LIKE and `~` stay not
quiet *(corrected after the build: a call that can raise nothing of its own for the types it takes is quiet too, 9 below)*: `= o.y + 0` may overflow, and stays refused (6do, as built).

**4. Ordered aggregates of several keys (choice).** `string_agg(x, sep order by k1 [dir], k2 [dir], ...)` and `json_agg(x order by k1, k2, ...)`.
- *Parsed*: each key of a call's ORDER BY is wrapped in a node of its own, `n_okey`, whose data is its direction (1 DESC, 2 NULLS FIRST, 4 NULLS LAST, as 6cj's),
  and the call's last field is how many arguments stand before the keys. Rendered back as `order by k1 desc, k2`.
- *Lowered*: the `Call` `string_agg(x, sep, d1, k1, d2, k2, ...)`, `json_agg(x, d1, k1, ...)`: each key after its direction, a constant (6cj's form, repeated). An ORDER
  BY of several keys in any other call is refused `cannot-lower`, as one key is (6cj): **the wrong `syntax` is gone wherever it stood**.
- *Computed*: each key is a part of kind 7 of a row's record, with its direction; a group's entry is `[agg][k1]...[kK][value][separator]`; entries are sorted by
  their keys in order, each under its direction (a stable merge sort, 6dm 5); two entries whose keys are all equal and whose values differ are an order PostgreSQL
  does not promise (`engine-order-dependent`), as for one key.
- *Bounds*: the parts of a statement, 64 (past them `engine-too-big`); the parser's stack of 64 values (past it `nested-too-deep`); a group's 32,768 entries and
  `ck`'s 262,144 bytes, and an answer's 65,535 (C258), as before.
- *The IR*: a `Call` is a name and its arguments, any number (ir.md 6); nothing of the IR, its spec or the verifiers changes.

**5. A cast of a scalar subquery, and the column's name through parentheses and casts (choice).** PostgreSQL names an item after the subquery it is when the
subquery is reached from the item's top through parentheses and `::` casts (and through `cast(... as ...)` and a CASE's ELSE, which are not taken here). The pass
and `corr.shape` find the item that holds a scalar subquery among the items: the subquery, wrapped in parentheses that are no call's and followed by `::type`
casts (a type of one word, or one word and `(n)`), up to the item's end:
- the item is that and nothing more: the subquery is computed (or joined, 6do) as before, and after the casts and parentheses ` as "<its item's name>"` is written
  (`item_name`, 6cl), so the column is named as PostgreSQL names it. This also corrects the names found above.
- the item has its own name (`as x`, or a bare alias): no name is written.
- the subquery is part of a larger expression of the item, or inside a call (`jsonb_pretty((select ...)::jsonb)`, `json_build_object('n', (select ...)::text)`):
  the item is named by that, and the subquery is computed as any value is.
- `cast((select ...) as t)` as a whole item, and a CASE whose ELSE is the subquery as a whole item: refused `subquery` as before (open).
Any cast the engine has applies to the parameter that takes the subquery's place, `($n::json)::jsonb`, with its errors as a value's.

**6. Bounds, and nothing that grows in a region (choice; 6do's "found after the build").** The UNION's rewritten text is in `Sub.ct` (16 KiB, on the heap); the
lift's pairs (at most 30, the conjuncts' bound of 6do), its edits (6do's 96) and its names are of a fixed size; `n_okey` nodes are in the parser's arena
(`too-big` past it); the multi-key sort's directions are read from the parts, never copied into a buffer sized by the statement. Every refusal has a tag.

**7. Recorded (choice: no change).** The UNION's SELECTs are run by `derived.compute` (held to the token and recorded, 6dj, 6co); `D` of 2 by `subq.scalar`,
as 6do's rooms; the aggregates are `Call`s (`call string_agg`, `call json_agg`) as before. No IR, spec or verifier change; `tests/authority.sh` as before.

**8. Room (choice).** 1 in `src/pass.cho` (`union_order`, the text written) and `src/drive.cho` (`prepare` reads the text written); 2 in `src/corr.cho` (`lift`);
3 in `src/execs.cho` (`quiet`); 4 in `src/parse.cho` (the keys, made room for by moving code of the same concern if needed: no file over 2,000 lines),
`src/lower.cho`, `src/execs.cho` (`cover`, `accumulate`) and `src/oagg.cho`; 5 in `src/pass.cho` (`wrapped`, the item's extent) and `src/corr.cho`; `src/vtab.cho`
the mark of 2. The tests' new lists in a new `tests/engine_shapes.py` (`tests/engine_check.py` is past 2,000 lines already, as `tests/engine_wire.py` is).

**9. PostgreSQL 16 and 18 (choice).** Every answer above is held to PostgreSQL 16.15. CI runs 18.7: where 18 could differ (an error's code where two apply, a
name), the gate requires agreement when `PGMAJOR[0] == 16` and writes a note otherwise, as 6dm's `JSONPINNED`.

**Gate, written before the code.**

1. *The differential* (`ENGINE_CHECK_ONLY=shapes PG_E2E_PORT=5594 python3 tests/engine_check.py build/enginecheck`; the lists in `tests/engine_shapes.py`):
   `SHAPEFIXED`, each answer PostgreSQL 16's, none refused, on tables with nulls among the keys and an empty one: 1 with `union` and `union all`, ORDER BY a
   position and a name, `desc`, LIMIT, OFFSET, a parameter's LIMIT, integers widened, branches with a left join, `in (select ...)`, scalar and correlated
   subqueries, a CASE and a coalesce, three and more branches; 2 with `in` and EXISTS, a count, a sum of two counts, four such items, a key of the middle frame
   and none, a derived table as the frame, three levels; 3 with `||` of a text and of an integer, in an EXISTS, an `in` list, under `count(distinct ...)` beside
   another EXISTS, and a join's ON; 4 with two and more keys, directions and `nulls first|last` per key, `string_agg` and `json_agg`, GROUP BY, over a derived
   table with its own ORDER BY ... LIMIT, of `json_build_object(...)`, inside a scalar subquery; 5 each cast, through parentheses, as a whole item and inside
   `json_build_object` and `jsonb_pretty`, correlated, with `as`; and compositions of them (a UNION ordered and cut, whose branches hold 2, 3 and 5, inside
   `json_build_object`). `SHAPEUNSUP`, refused on purpose with a tag, each beside PostgreSQL 16's answer: the ORDER BY forms of 1 refused, a UNION ordered inside a
   derived table, NOT IN and NOT EXISTS two levels down, a non-equality two levels down, `= o.y + 0`, an aggregate's ORDER BY of several keys in another
   aggregate (`cannot-lower`, no longer `syntax`), `cast((select ...) as text)`, a CASE's ELSE. Where PostgreSQL 18 could differ, version-aware.
2. *Long and deep* (`engine_shapes.shapes_long`, through the program in this mode and through the server in `tests/engine_corr.py`): many UNION branches (2 to
   200) ordered and cut, two-level correlations nested deep (to 14), ordered aggregates of 1 to 70 keys, casts nested (1 to 200) and parentheses deep; each
   answered or refused with a tag, the program and the server going on.
3. *Random histories*: SELECTs of 1 to 5 over the history's tables, from a stream of their own (`SEED * 827 + 59`), put after a SELECT of the history as 6dm's
   are; the histories' statements otherwise those they were (checked against 7ae28cc's, seeds 1 to 5); seeds 1 to 3 in full.
4. *Through the server* (`tests/engine_corr.py`): by the extended protocol, compositions with parameters (a UNION ordered and cut by `$1`, a two-level count by
   `$2`, a multi-key `json_agg` with a parameter, a cast of a scalar subquery with one), their RowDescription names and types.
5. *Mutants*, one or more per change, labelled `shape:` and judged by `ENGINE_CHECK_ONLY=shapes`; then every older mutant of the files touched
   (`MUTANT_FILES`), re-anchored where their text moved.
6. *Measured* (`python3 scripts/measure_key.py build/engine shapes`): a UNION ALL of two 10,000-row branches with ORDER BY and LIMIT; a two-level correlated
   count over 1,000 outer rows; a `json_agg` of several keys over 10,000 rows.

**As built** (3 Dec 2026). 1 to 9 are built. Commits: the design (42e4453), the gate before the code (4d0e488), 1, 3, 4 and 5 (7400b24), 2 (0d57c52),
the statements 6do refused that 6dp answers moved to the answered lists (56a0bd4), and what the mutants and the measures found, with this section. No IR
change and no verifier change: `docs/spec/ir.md` and the three verifiers are untouched. Measured against PostgreSQL 16.15 on port 5594.

*The five, measured again* (the forms of this repository's own, in `SHAPEFIXED`):

| | the construct | 7ae28cc | as built |
|---|---|---|---|
| 1 | a UNION or UNION ALL with ORDER BY, LIMIT and OFFSET over the whole | refused `engine-unsupported` | answered: `select * from (<the SELECTs>) "#u" <the clauses>`, prepared as any statement (1) |
| 2 | a correlation two levels down (`in` and EXISTS) | refused `subquery` | answered: the inner subquery lifted into the SELECT around it (2) |
| 3 | a key `l.nm = o.nm \|\| '.x'`, and `in (o.nm \|\| '.p', ...)` | refused `engine-unsupported` | answered: `\|\|` quiet (3); `/` and arithmetic stay refused, PostgreSQL's 22012 pinned beside them |
| 4 | `json_agg` and `string_agg` of several sort keys | refused `syntax` | answered (4); several keys in any other call `cannot-lower` |
| 5 | a cast of a scalar subquery, and parentheses around it | refused `subquery`; `((select ...))` named after the cast | answered, named as PostgreSQL names it (5) |

Of the 96 statements of `SHAPEFIXED` that are not its tables' setup, 90 are refused by a build of 7ae28cc (20 of them `syntax`) and 5 answered (one
an error, 21000, as PostgreSQL's); all 96 are answered now, each as PostgreSQL 16.15 answers it. The compositions (a UNION ordered and cut whose
branches hold 2, 3 and 5; 2 and 5 inside `json_build_object`; 4 and 5 inside `jsonb_pretty`) are among them, and by the extended protocol with parameters
through the server (`tests/engine_corr.py`).

**Built.** `src/pass.cho` (855 lines: `union_order`, `prepare_union`, `wrapped`, the pass's items through parentheses and casts), `src/drive.cho`
(`prepare` the text `union_order` wrote), `src/corr.cho` (1,515: `sides`, `lift`, `shape` through parentheses and casts), `src/execs.cho` (`quiet`,
`cover`, `accumulate`), `src/oagg.cho` (358: `key_parts`, `keys_of`, `skip`, `keys_cmp`), `src/parse.cho` (1,958: `n_okey`, `okey`; `op_text` moved to
`src/lex.cho` to make room), `src/lower.cho` (1,989), `src/subq.cho` (`in_list`), `src/vtab.cho` (`counted`). `tests/engine_shapes.py` (`SHAPEFIXED` 107
statements, `SHAPEUNSUP` 33 with a third field where the tag matters, `shapes_long` 59 forms, the stream of histories' SELECTs), `tests/engine_check.py` (the
mode `shapes`, the stream `SEED * 827 + 59`), `tests/engine_corr.py` (6 compositions by the extended protocol, the long forms through the server),
`tools/gen_parse.py` (the keys' cases), `scripts/measure_key.py shapes`.

**Decisions changed as built (corrections; each written above as designed, or found):**

- *4's encoding.* The call's frame keeps -2 less (the key's direction + 16 times the arguments before the keys); a bit of 8 says ASC or DESC was said,
  so `order by b asc desc` and `asc asc` are PostgreSQL's syntax error, which 6cj's parser accepted for one key (found by the parser's cases).
- *5's casts with `(n)`.* `(select ...)::varchar(3)` and `::numeric(5)` are taken through, but the evaluator has no cast to either of any value: refused
  `engine-unsupported` as before (in `SHAPEUNSUP`, the tag pinned); `::char(2)` is `unknown-type`.
- *2 and an aggregate of order.* A `json_agg` or `string_agg` two levels down is refused: the SELECT it is lifted into becomes a room, and a room holds no
  column of either (6dj); moved to `SHAPEUNSUP`. `max`, `count` and the rest two levels down are answered.
- *2's inner join and its WHERE.* As 2 said: the lift is an inner join, so `S1`'s WHERE must be quiet; `probe.only_marked` lets only a left join's WHERE
  past, so a lifted `S1` whose WHERE may raise is refused.
- *2's key column* is the first of `D`, wherever its pair stands (corrected above; found by the mutants, below).
- *2's count of visits* is never the bound that refuses (corrected above): the mutant that drops it is equivalent, written down.
- *1's statements that begin with a parenthesis* are refused `unsupported-statement` (corrected above; below; their common forms answered since 6dq 7).
- *6do's whole item among a call's arguments.* 6do's `shape` named a correlated subquery among a call's arguments as if it were the whole item
  (`json_build_object('n', (select count(*) ...), 'm', 1)` past the text forms was refused `syntax`, at 7ae28cc too): the item's depth is now required.
- *The refusals' tags pinned.* `SHAPEUNSUP` takes a third field, the tag the engine must refuse with, where a mutant would change only the tag (the
  arity of `json_agg` and `string_agg`, a set operation, a cast with `(n)`, `/` in an ON).

**Bugs found.** (i) An `in (... union ... order by/limit)`: each part was run alone, so the ORDER BY and LIMIT cut the last part only, a wrong count;
refused now (`subq.in_list`). (ii) `order by b asc desc` in an aggregate was accepted (above). (iii) `select ((select ...))` was named after the cast's type,
not the subquery's item (6dp's design, found while measuring 5). (iv) 6do's whole item among a call's arguments (above). (v) *A trap*: any statement that
began `(select` ended the process, the test program's and the server's (`(select 1)` from psql closed the connection and the server with it), at 7ae28cc
too: `parse.kw`, `punct` and `opr` checked a token past the last but not one before the first, and the pass asks for the token before a subquery
(`i - 1` of token 0). They answer false there now. Found by a probe of the UNION's forms while judging a mutant; nothing of the gate began with a
parenthesis. Tests that would have caught it, each ending the program before the fix: three statements in `SHAPEUNSUP` (answered since 6dq 7, which
writes them out of their parentheses first, so four that 6dq leaves as they are took their place: 6dq, found by CI), six forms in `shapes_long`
(1, 3 and 30 parentheses deep), through the program and the server, and the mutant `shape: the token before the first is read`. (vi) *A wrong answer*:
a correlation two levels down whose key was not its first pair (`exists (select 1 from a q where q.g = x.g and q.p = f.p)`, `q.g = x.g` naming the frame
further out) gave a count of 0 for every row: `D`'s columns were written in the pairs' order and sorted by the first, and `check` and the search read the
first column as the key. Found by the mutant `the lifted rows are not distinct`, whose probe found the build's answer wrong too. Fixed (the key's column
first); four statements in `SHAPEFIXED` hold it, the key in each place.

**Measured.**

1. `ENGINE_CHECK_ONLY=shapes PG_E2E_PORT=5594 python3 tests/engine_check.py build/enginecheck`: 107 statements, none refused, the same as PostgreSQL
   16.15's (agree-changes=5, agree-ddl=6, agree-error=2, agree-facts=5, agree-rows=94); 33 refused on purpose, each beside PostgreSQL's answer and, where
   written, with its tag; 59 long and deep forms, each answered (41) or refused with a tag (`engine-order-dependent` 2, `engine-too-big` 4,
   `engine-unsupported` 1, `nested-too-deep` 4: 40 and 70 keys past the parser's 64 values, `subquery` 1, `unsupported-statement` 6), the program going on.
2. `ENGINE_CHECK_ONLY=correlated`: 118 statements (6do's, three of them moved from `CORRUNSUP`: two levels down, EXISTS and NOT EXISTS of it, and a
   `json_agg` of two keys beside eight subqueries), 20 refused, 37 long forms (15 answered). The other modes: subquery, statements, functions, json, nextval, interval: passed on their own, and in the full runs of 3.
3. `PG_E2E_PORT=5594 python3 tests/engine_check.py build/enginecheck 3000 N`, N = 1, 2, 3, every mode in full (in the gate): `ok (PostgreSQL 16.15)`;
   SELECTs of the five put into the histories 53, 57, 48, of which the engine answers 51, 57, 35, each the same as PostgreSQL's (the rest refused with
   a tag); the histories' own statements the same as at 7ae28cc (seeds 1 to 5, generated and compared). Two older lists of the full run changed with
   this section: `VIAFIXED`'s `select b || 'x', a ... order by a limit 2` is read by the index now (`||` quiet, 3), and six statements of `UNSUP`
   are answered (a cast of a scalar subquery, two keys, a UNION ordered or cut, `||` in a RETURNING), moved to `UNSUPNOW`, each as PostgreSQL's.
4. `PG_E2E_PORT=5594 python3 tests/engine_corr.py build/engine build/enginecheck`: PASS, with the 6 compositions by the extended protocol (rows, types,
   names), and the 59 long forms and 6do's 37 through the server by both protocols, the server answering a new connection after them.
5. `python3 scripts/measure_key.py build/engine shapes` (through the server, three runs a statement, the mean; two passes, the second's in
   brackets; each answer the same as PostgreSQL 16.15's on the same tables):

   | statement | time | answer |
   |---|---|---|
   | `select k, s` of one 10,000-row table | 14.6 ms (14.4) | 10,000 rows |
   | UNION ALL of two 10,000-row tables, uncut | 34.0 ms (33.6) | 20,000 rows |
   | the same, `order by 1 desc limit 10` | 15.8 ms (15.7) | 10 rows |
   | the same, `order by s limit 10 offset 5` (a text) | 15.7 ms (15.8) | 10 rows |
   | UNION of the two `g`s, `order by 1 limit 10` | 12.1 ms (11.9) | 10 rows |
   | a count two levels down (`in`) for each of 1,000 outer rows, over 10,000 | 14.5 ms (14.7) | max 10 |
   | EXISTS two levels down, keyed, 1,000 outer rows, `D` of 10,000 | 45.0 ms (46.8) | 2 |
   | EXISTS two levels down, no key (`D` 2,000 rows read for each of 10,000) | 61.3 ms (61.2) | refused `engine-too-big` (PostgreSQL: 1000) |
   | `json_agg` of one key over 10,000 integers | 6.8 ms (7.9) | 38,961 bytes |
   | `json_agg` of two keys over the same | 8.6 ms (10.7) | refused `engine-too-big`: `ck`'s 262,144 bytes (PostgreSQL: 38,961) |
   | `json_agg` of one key, of two, `string_agg` of two, over 2,000 texts | 1.7, 2.0, 2.0 ms | 17,748, 17,748, 11,747 bytes |

   So a UNION ordered and cut costs less than the same UNION sent whole (the rows sent are 10, not 20,000); the lifted two-level count is linear in the
   outer rows; a multi-key `json_agg` costs about what one key does, but an entry holds a value a key, so two keys over 10,000 rows pass the 262,144 bytes
   that one key fits in (about 26 bytes an entry, 37 with a second key): refused, at a bounded cost, as 4's bounds said. The measure the gate asked for,
   a multi-key `json_agg` over 10,000 rows, is therefore a refusal (open).
6. Mutants (`MUTANT_ONLY='shape: ' PG_E2E_PORT=5594 python3 tests/mutants.py engine`), labelled `shape:` and judged by `ENGINE_CHECK_ONLY=shapes` and then
   `correlated`: 42 written (the UNION's scanner, its tail, its parameters, the `in`'s UNION, `||` both ways, the arity of each aggregate, the
   keys' parts, their count per entry, their order and directions, the lowered call, the casts and parentheses, the name, 21000 and the depth through
   them, the whole item's depth, the lift, its NOT, its key, its distinct, its nulls, its kept conjuncts, its pairs, the token before the first), and 6 of
   the parser (`MUTANT_ONLY='shape: ' python3 tests/mutants.py parse`: ASC said, a second key, a key's direction carried, ORDER BY's place, DESC written). At
   the first run 16 of 42 survived; 11 were killed by statements added to `SHAPEFIXED` (two aggregates of different keys in one SELECT, 21000 through
   parentheses and casts, the lifted rows' distinct, the key in each place) and `SHAPEUNSUP` (22012 of `/` in an ON and in an EXISTS, the arities, a set
   operation, a cast with `(n)`, a COLLATE after the casts), with their tags; 6 are equivalent (five of the engine's, one of the parser's), each built
   and run beside the build and written down in `tests/mutants.py` with its reason. At the second run: 37 killed and the 5 written down as equivalent survived. Older mutants of the files touched
   (`MUTANT_FILES=src/corr.cho,src/drive.cho,src/execs.cho,src/lex.cho,src/lower.cho,src/oagg.cho,src/parse.cho,src/pass.cho,src/subq.cho,src/vtab.cho`):
   ten re-anchored where their text moved (an item's own name, an arithmetic item, 21000 among the items, `||` and arithmetic in `quiet`, json_agg's order,
   direction and key, string_agg's direction, DESC in a call, `!~` written back, now in `src/lex.cho`, a statement's reads cleared); of the engine's 362
   (325 older and the 37), one survived, `json: arithmetic of a subquery is refused`, because 5's new condition took the arithmetic item as well:
   re-anchored to take both away, and killed. The parser's 74 and the lexer's 39: all killed. The server's (`wire`) mutants of the files touched: 39, among them one
   new, `shape: the reads of the statement before are a UNION's`, which survived at first and was killed by a check added to `tests/engine_wire.py` (an
   ordered UNION held to the token, and answered after a statement whose subquery read another table); all 39 killed.

**Open.** A statement that begins with a parenthesis (refused `unsupported-statement`; PostgreSQL answers; its common forms answered since 6dq 7). NOT IN and NOT EXISTS two levels down, a
correlation two levels down under an OR or a NOT, or two frames out in two pairs (`subquery`). A `json_agg` or `string_agg` two levels down (a room
holds no column of either). `cast((select ...) as t)`, a CASE's ELSE, and an item that goes on from the parentheses otherwise than by AS or an operator
(`((select ...)) is null`, `between`, `in (...)`, `collate`): refused `subquery` (PostgreSQL answers). A cast to `varchar(n)` or `numeric(n)` of any value.
An ordered aggregate past `ck`'s 262,144 bytes: one key over 10,000 integers is answered, two are refused `engine-too-big` (below). 6df's measure (a) of the
client's statements is the owner's to run again; its counts are not changed here. *(Corrected by 6dr: 6df's note that with 6dp built
every statement of the sibling is answered, made from a hand count, is false; the sibling's own end-to-end checks found a transaction that makes temporary
tables refused whole, and a statement refused once its tables have rows. 6df's note says so, and 6dr builds both.)*

**Found after the build.** The coordinator measured the client's statements against this build (eceaea0): 2 of 4 answered, the other 2 each refused
`engine-unsupported` by one gap, below. Both were reproduced here on statements of this repository's own (`SHAPEFIXED` and `SHAPEUNSUP`, sections 7 and 8).

7. *A UNION ordered as a whole whose first SELECT gives two items one name* (two unnamed literals, both `?column?`, or one column twice): refused, where
   PostgreSQL 16.15 answers it, while the same UNION uncut, or with one such item, was answered. The cause was 1's wrapper: `select * from (...) "#u"` is a
   derived table read by `*`, and 6dj refuses a derived table of two columns of one name under a `*`, since a column is read by its name (so does
   `select * from (select k, k from t) d`, refused on purpose in `SUBUNSUP` and not changed here). *Built:* `pass.union_head` names each item of the first
   SELECT by the rules 6cl and 6dm gave a subquery's item (`pass.named`, split out of `item_name`, unchanged: an alias, a column's or a call's name, a
   column or call cast to a type of one word, `?column?`), and where two names are one it writes
   `select "#u"."#1" as "<name>", ... from (<the SELECTs>) "#u" ("#1", ...) <the clauses>`: the derived table's columns renamed by its column list, and
   named again as PostgreSQL names them. Every other UNION is written as before. Where an item cannot be named here (a `*` or `x.*`, a CASE, `cast(`,
   another cast, a name with a quote), or there are more than 128 items, the text is the old one and the statement refused as before. A position orders as
   any; a bare name that two output columns have is refused `ambiguous-column`, where PostgreSQL says `42702` (*a choice, as everywhere in the engine*:
   the engine's server sends every refusal as `0A000` with its tag in the message, `select id from a, b` too; the proxy's guard sends `42702` for the
   same tag, `guard.sqlstate`). A name no column has is `unknown-column`, PostgreSQL's `42703`. Measured: the coordinator's two forms (`id, 'x', '-'` and
   `id, t, t`, ordered by 1) answered, each as PostgreSQL's; their names (`id`, `?column?`, `?column?`) and types the same through the server.
8. *`strpos(text, text)`* was no function of the evaluator. *Built:* `eval.scalar_fn` 23, computed by `text_fn` (two texts, an `integer`), the search in
   `bytefn.strpos`: bytes compared, the place counted in characters (`strpos('héllo', 'l')` is 3), 1 for an empty needle (`strpos('', '')` too), 0 for
   none, null if either is null; another type or count refused `engine-unsupported` (PostgreSQL's `42883`). The client's form,
   `($n = '' or strpos(lower(col), lower($n)) > 0)`, uses one parameter twice, which 6cg answered only where each use is compared with a column. Two
   places now give a parameter `text`, as PostgreSQL resolves them (measured with `prepare` and `pg_prepared_statements.parameter_types`: `$1 = ''`,
   `$1 < 'b'`, `$1 = $2`, `strpos($1, $2)`, `$1 = '' or strpos(lower(x), lower($1)) > 0`, `$1 = '5' or lower($1) = 'a'` are all `text`): the other side of
   a comparison that is a string literal (not `true` or `false`, nor a number: `ptype.expr` reads the lowering's kinds, now passed to `ptype.record`), and an
   argument of `lower`, `upper` or `strpos`. 6cg's rule is kept: every use must give one type, so `id = $1 or lower($1) = 'x'` and `$1 = true or
   lower($1) = 'a'` stay refused (PostgreSQL's `42883`). And the evaluator gives a parameter beside an unknown (`$1 = 'x'`, `$1 = $2`) the type `text` it
   gives the two (`eval.unify` counts it met); before, it was refused as a parameter that met no type. Measured: the client's form with `''`, `X` and a
   null, beside `and w = $2`, by the test program and by the extended protocol through the server: rows, types and names as PostgreSQL's.

*Tests.* `SHAPEFIXED` 130 statements (23 added: 12 of 7, 11 of 8), `SHAPEUNSUP` 45 (12 added, each with its tag: two ambiguous names, a name no
column has, `*` among the items three times, strpos of another type or count three times, a parameter of two types three times), `shapes_long` 75 forms
(16 added: 2 to 300 items of one name, ordered by a position and by the name, strpos of long texts and nested 60 deep), and in `tests/engine_corr.py` three
statements by the extended protocol with parameters and the ambiguous name refused by its tag beside PostgreSQL's `42702`. *Mutants:* 15 written, labelled `shape:` (7: the head written as before, the column list not written, only neighbours' names compared, a `*` named,
an item cut at a comma in parentheses; 8: strpos not computed, of one operand, its operands the other way, counting bytes, not looking at the last place;
two unknowns leaving a parameter untyped, a string literal giving no type, a boolean literal giving text, lower's argument giving none, any call's argument
a text). With 6dp's 37 earlier, 52 run (`MUTANT_ONLY='shape: '`): one survived, `a * among a UNION's items is named`, since `select *, nm, nm` is refused
either way; `select id, *, id ...`, which the mutant answers with three columns, was added to `SHAPEUNSUP` and kills it. Older mutants of the files
touched (`MUTANT_FILES=src/pass.cho,src/eval.cho,src/bytefn.cho,src/ptype.cho,src/drive.cho,src/subq.cho`, 298 with the new): three were stale where
`ptype.record` and `expr` take the kinds, re-anchored and killed; the rest killed. The evaluator's own (`tests/mutants.py eval`): 24, all killed. The server's of the same files (`wire`): 39, all killed.
9. *A call in the WHERE of a join.* The client's last statement (a derived table of `select distinct on (...)` over a LEFT JOIN whose WHERE holds
   `(p = '' or strpos(lower(col), lower(p)) > 0 or col2 = upper(p))` and `between`, under correlated counts) was refused `engine-unsupported`: a join's WHERE
   must be quiet (6k: the engine reads the joined rows in its own order, so an error a row raises could be another than PostgreSQL's, or none), and
   `execs.quiet` took every call but `coalesce` as one that may raise. `lower(d.t) = 'ab'` alone was answered; through a join, a left join, or a derived
   table over one, refused. *The rule (a choice, from what each call can raise for the types it takes, read from `eval.bytes_fn`, `text_fn` and
   `json.call` and measured on PostgreSQL 16.15):* a type that is not the call's is `42883`, the same for every row and raised before any (measured: the
   engine's `error 42883` over an empty join too, as PostgreSQL's), so only what a value can raise counts.
   - *Quiet:* `lower`, `upper` (6dm: a text to a text), `strpos` (8), `length` and `char_length` (a count), `octet_length`, `md5` (a text or a bytea:
     32 digits), none of which raise for any value; `left` and `right` with a count written as an integer in the statement (no count raises; a count
     of a column or an expression is not looked into, and a negative count is a minus over a constant, so not taken: refused as before, though
     PostgreSQL answers it); `split_part` with a field written as an integer over 0 (a field 0 is `22023`); `coalesce` of quiet arguments (6cy, as
     before). Each argument must itself be quiet (`quiet` reads every node).
   - *Not quiet, refused as before:* a cast from a text (`22P02`), arithmetic (overflow, `22012`), `chr` (a negative code `22023`), `substr` (a
     negative count `22011`), `encode` and `decode` (a format, a malformed text), `~` (a pattern the engine does not take), `to_char`, `timezone`,
     `json_build_object` (a null key), `greatest` and `least`, `split_part` or `left` and `right` with a field or count that is not a constant integer.
   *Built:* `execs.quiet_call`, and `quiet` takes a call it says is quiet. *Measured:* the coordinator's six forms answered as PostgreSQL's
   (`lower`, `upper`, `length`, `strpos` through a join and a left join); the client's composition, by the test program and by the extended
   protocol through the server, with `''`, `X`, `y` and a null for `p`: rows, types and names (`k`, `n`, `c1`, `c2`) as PostgreSQL's. Pinned as
   refusals beside PostgreSQL's answer: `left` by a column and by `-1` (`-1` answered since 6dq 9, a negative integer constant quiet), `split_part` of a field that is an expression and of 0 (`22023`), `chr`, a cast
   from a text (`22P02`), `substr` of a negative count (`22011`).
   *Tests:* 14 statements added to `SHAPEFIXED` (144), 7 to `SHAPEUNSUP` (52), 6 forms to `shapes_long` (81: quiet calls nested 1, 30 and 200 deep, and
   1, 30 and 200 of them joined by OR), two statements of the client's composition in `tests/engine_corr.py`. *Mutants:* 7 written, labelled `shape:`
   (no call quiet, strpos not quiet, chr quiet, a field 0 quiet, a count of a column quiet, the count read at the first argument, an argument one
   node), all killed; the older mutants of `src/execs.cho` (117 with these): two were stale where `quiet`'s line grew, re-anchored and killed, the
   rest killed; the server's (`wire`) have none of that file. The gate: all green again.

*The gate* (`sh scripts/check.sh checks`, all green): one older list changed with 8, `UNSUP`'s `select k from fz where $1 = $2` (6w: refused, a parameter
that met no type) is answered now, as PostgreSQL types both `text`, and moved to `UNSUPNOW`. The histories' SELECTs of the five, seeds 1 to 3: 51 of 53,
57 of 57, 35 of 48 answered, as before. *Seen while measuring, not changed:* an expression of more than the evaluator's 1,024 nodes (200 `strpos(lower(c), '...') > 0` joined by OR) is refused
`engine-malformed`, at eceaea0 too: a tag, no panic, but a misleading one (open; `engine-too-big` since 6dq 5). `offset n limit m` (OFFSET first) is refused `syntax` by the engine's parser in any SELECT, though 1's scanner takes
either order (answered since 6dq 6); through the test program, an empty first parameter beside a second is refused (`where nm <> $1 and id > $2` with `''` and `1`, at eceaea0 too),
which the server answers as PostgreSQL does; its cause is not traced here (open). *(Corrected by 6dq 8: it is not refused through `tests/engine_check.py`,
which writes `.` for an empty value; a `!params` line with an empty field, written by hand, stopped the test program at `err params`, its own fault, fixed.)*

*Found by CI, after the build:* the mutant `names: an item with its own name is refused` (in `src/pass.cho`, which 6dp touches; 6dp's runs of the older mutants did not
find it living, and which change of the three rounds made it so is not traced) lived in CI's `mutants-b`. It leaves a scalar subquery named with `as` out of the pass's places; the pass then refuses the SELECT
and 6do's rewrite answers it, which 6dp leaves it able to do. Built and run beside the build on 32 statements (named scalar subqueries first and
later among the items, correlated or not, under `coalesce`, in a derived table, a CTE, a join, with `distinct`, `group by` and a union, and in
INSERT ... SELECT, UPDATE and DELETE ... RETURNING), every answer and every refusal is the same: equivalent since 6dp, written down as such in
`tests/mutants.py` and not run. The lesson is 6dl's again: a slice that widens what the fallback answers must run the older mutants again after
its last change, every one whose refusal the fallback may now take over.

## 6dq. Hardening: Bind's count, the refusals of the random histories, dead code, and the leftovers of 6dl to 6dp (design, written before the code)

**Why.** 6dl to 6dp left items open or misleading (their "Open" and "Seen while measuring"), and the random histories end with PostgreSQL answering 86, 91
and 86 statements (seeds 1 to 3, 3,000 statements each) that the engine refuses. Each item below was reproduced first at 21a4ae4 with `build/enginecheck`
and `build/engine` beside PostgreSQL 16.15 (`sh scripts/pg_throwaway.sh start 5594`), then decided: built, or left refused with the reason written.

*What each is, measured at 21a4ae4:*

| | the item | PostgreSQL 16.15 | the engine at 21a4ae4 |
|---|---|---|---|
| 1 | Bind with more or fewer values than the statement's parameters | `08P01` at the Bind (`bind message supplies 2 parameters, but prepared statement "" requires 1`), no BindComplete; the rest skipped to the Sync, whose ReadyForQuery is `I` out of a transaction and `E` in one; the connection goes on | BindComplete, then `0A000` `engine-unsupported` at the Execute, more or fewer, the unnamed statement or a named one; in a transaction, failed as PostgreSQL's |
| 2a | a table whose name is 61 to 63 bytes | created, written, read | created, read; an INSERT or UPDATE refused `engine-too-big` when its catalogue entry is the first after the generated columns' prefix (the first table, or the only one) |
| 2b | `exists (<a SELECT the engine refuses>)` | answered, or its own error | refused `reserved-word` for every reason (a table unknown, a window, `1/0`), where `in (select` and `(select` say `subquery` |
| 3 | the histories' refusals | answered | 263 over three seeds, broken down below |
| 4 | 6cy's two steps of an `in` (`subq.joined`), and `pass`'s `named_item` | — | written down as dead behind 6do's fallback, four mutants and one of the pass's not run; the two steps are reached (below), `named_item` is not |
| 5 | an expression past the evaluator's 1,024 nodes | answered | refused `engine-malformed` |
| 6 | `offset n limit m` | the rows | refused `syntax` |
| 7 | a statement that begins with a parenthesis | answered (its clauses merged with the ones after it, below) | refused `unsupported-statement` |
| 8 | an empty first parameter beside a second, through the test program | answered | not reproduced through `tests/engine_check.py` (it writes an empty value `.`); `!params  31` (an empty field) ends the run with `err params` |
| 9 | `left(x, -1)`, `right(x, -1)` in a join's WHERE | answered | refused `engine-unsupported` (6dp 9: a minus over a constant not taken as quiet) |

*The histories' refusals, measured* (`ENGINE_CHECK_REFUSED=<file>`, added to `tests/engine_check.py` by this section: a line for each statement PostgreSQL answers and
the engine refuses, its tag and the stream it came from; seeds 1 to 3, 3,000 statements; the evaluator's and executor's places told apart by a build that numbers
each `unsupported()` it returns, not committed). 263 statements: 86, 91 and 86.

| tag, place | count | what it is | decided |
|---|---|---|---|
| `engine-unsupported`, `exec.ev` | 34 | a parameter that is a whole item, an ORDER BY or a GROUP BY key (`select $1, k from t`) | built (3a) |
| `engine-unsupported`, `eval` time from text | 29 | a text that is not ISO 8601 read as a time (`'Nov 27 2026'`) | left: PostgreSQL's date reading (`ParseDateTime`, its styles and words) is a design of its own |
| `engine-unsupported`, `execs.cover` | 29 | `min` or `max` of a literal alone (`max('a')`, 21), a `sum` of a `bigint` (a `numeric`, 8) | `min`/`max` built (3b); `numeric` left (the engine has no `numeric`) |
| `engine-unsupported`, a derived table read by `*` | 53 | two items of one name (`count(*), count(*)`, two literals) in `select * from (...) d` | left: 6dj's rule (a column is read by its name); 6dp 7's renaming fits a UNION's head, but a derived table's outer clauses name its columns, which a renaming would change |
| `engine-unsupported`, a writing CTE | 16 | `returning` two columns of one name read by `*` | left, as the line before |
| `engine-unsupported`, the lowering | 15 | an integer literal of 19 digits (`9223372036854775807`) | built (3c) |
| `nondeterministic` | 15 | `nextval` twice in a row of a multi-row INSERT | left: the order PostgreSQL draws in is its plan's (6dn) |
| `engine-unsupported`, a parameter that met no type | 10 + 16 | `$1 \|\| $2`, `$1 like ...`, `$1 between $1 and $2`, a parameter in an INSERT ... SELECT's `coalesce` | left: 6cg's rule (each use gives one type); PostgreSQL's resolution of `unknown` through operators is a design of its own |
| `engine-unsupported`, `execs.quiet` | 10 | a join's ON or WHERE with a minus over a constant (`c < -3`) | built (9) |
| `engine-unsupported`, RETURNING | 7 | a RETURNING item that is not quiet (arithmetic) | left: 6k |
| `engine-unsupported`, GROUP BY | 6 + 2 | a column of a key grouped by (a functional dependency), a GROUP BY of a CASE | left |
| `subquery` | 5 | a sum of two counts whose table is made later in the history, and other subqueries refused | left; see 6dm's note below |
| `engine-order-dependent` | 5 | `json_agg` of ties (4 of 6dm's stream), one in the history | left: on purpose |
| other | 10 | `alter column type` (3), a timestamp and an interval of months (2), `$1 in (k)` (2), a sequence of a table's name, `insert ... select` of a kind | left |

*6dm's "two `engine-unsupported` on a sum of two counts"*: `select (select count(*) from tb) + (select count(*) from ta)` where the history had not yet made `tb`.
PostgreSQL raises `42P01`, so it is no answer lost; at beeafc1 the engine tagged it `engine-unsupported`, now `subquery` (measured by the history run on a build of
beeafc1). 6dm's note is corrected in place.

**What the engine has to work with** (read: `src/messages.cho` `parse_message`, `bind_message`, `fails`; `src/serve.cho` `describe_statement`, the loop;
`src/layout.cho` `index_size`; `src/wire.cho` `param_count`, `rows_kind`; `src/gencol.cho` `load`; `src/parse.cho` the reserved words; `src/eval.cho` `scan`,
`eval`; `src/exec.cho` `ev`, `stat`; `src/execs.cho` `quiet`, `quiet_call`, `cover`, the items' and keys' `ev`; `src/lower.cho` `int_literal`; `src/stmt.cho` the
LIMIT and OFFSET; `src/drive.cho` `prepare`; `src/pass.cho` `union_order`, `ok`; `src/subq.cho` `part_run`, `joined`; `proxy/enginecheck.cho` `set_param`). Sizes at
21a4ae4: `src/lower.cho` 1,989 lines, `src/parse.cho` 1,958, `src/eval.cho` 1,954, `src/exec.cho` 1,943, `src/stmt.cho` 1,868, `src/serve.cho` 1,874,
`src/execs.cho` 1,860, `src/pass.cho` 1,001, `src/messages.cho` 230.

**1. Bind's count (choice: PostgreSQL's).** A statement's parameter count is the larger of the types its Parse declared (zeros counted) and the highest `$n` its
text names (`wire.param_count`), as PostgreSQL counts it; the declared count is kept at Parse beside the statement (`xi`, a place for the unnamed and one for each
named; `layout.index_size` grows by 65 ints). A Bind whose number of values is another is `08P01` with PostgreSQL's message, no BindComplete, and what follows is
skipped to the Sync, after the checks PostgreSQL makes first (a portal's name, `26000`). A text naming a parameter past 64 is refused as before. The Describe of a
statement answers that count in its ParameterDescription (a declared type the text does not use is described, `text` where it is 0).
- *An error of the extended protocol in a transaction fails it* (a bug found measuring 1): `26000`, `34000` and now `08P01` left the engine's transaction
  open (`T` at the Sync) where PostgreSQL's is failed (`E`). `messages.fails` marks an open transaction failed, as an error of a statement does.
- *The simple protocol* has no Bind: a `$1` in a Query is a parameter with no value, measured and pinned beside PostgreSQL's `42P02` (unchanged).
- *Not changed*: a portal executed twice is `34000` where PostgreSQL says `55000` (a portal the engine does not keep is not one it can call consumed).

**2a. A name of 61 to 63 bytes (choice).** `gencol.load` reads the catalogue entry after the generated columns' prefix into a 64-byte key; a table's entry is its
4-byte prefix and its name, past 64 at 61 bytes, and the read is refused `engine-too-big`. The key is made `btree.max_key()` long, as every other `next_after`'s
(`checks`, `refs`, `merge`: 128 or 256).
**2b. `exists (select ...)` refused for its SELECT (choice).** Where the word is `exists` followed by `(` and a query, the parser refuses at the query with
`subquery`, the tag `in (select` and `(select` give; `exists` elsewhere (a column named so) stays `reserved-word`.

**3. The cheap and general ones (choice), each held to PostgreSQL 16's answer.**
- *3a. A parameter that is a whole item, ORDER BY key or GROUP BY key* is a `text` (PostgreSQL resolves an `unknown` output to `text`; measured with `prepare` and
  `pg_prepared_statements`: `select $1 from t`, `order by $1`, `group by 1` over `$1` are `{text}`). Another use that gives it another type is refused as before
  (6cg; PostgreSQL's `42P08`). A bare parameter elsewhere (a WHERE that is `$1`) is refused as before (PostgreSQL's type is `boolean` there).
- *3b. `min` and `max` of a literal alone* are of `text` (PostgreSQL: `max('a')` is `text`). `sum` and `avg` of one stay refused.
- *3c. An integer literal of 19 digits* that fits a `bigint` is one (PostgreSQL's `9223372036854775807` is `bigint`, `9223372036854775808` `numeric`, refused as
  before; `-9223372036854775808` is `bigint` to PostgreSQL and stays refused here, a minus over a `numeric`).
- *Left, each with its reason in the table above.* The derived table read by `*` (53) is the largest; it is 6dj's rule, and is open.

**4. Dead code (measured).** `subq.joined` (6cy's two steps) is *reached*: a join in an `in` whose WHERE is not quiet (`where b.z + 0 = 5`) is refused by the
first try (`scalar`, any SELECT: a join's WHERE must be quiet, 6k) and answered by the two steps; with them taken out (a build where `part_run` never calls
`joined`) six such statements are refused `subquery`, which PostgreSQL answers. So 6do's "no statement found reaches the two steps" was false: the four
mutants are written back and killed by statements of that form, and the fifth, "parts of two types", is judged again (killed by a text part of numeric
strings, or written down with a reason). `pass`'s `named_item` is *redundant*: wherever it holds, `wlead` and `wgo` hold with `named` (its item is `wp..wq`, ended by
`as`), so the term is taken out of `ok` with its equivalent mutant's note. Every mutant written down as equivalent over code this section touches is run again.

**5. An expression past 1,024 nodes is `engine-too-big` (choice).** `eval.scan` answers -2 for an expression past `max_nodes()` (-1 stays a malformed IR), and
`eval.eval` a code of its own, `too_many()` (-10), for that and for its stack past 1,024; `exec.stat` maps it to `exec.too_big()`. Every caller of `scan` that
refuses a count below 0 refuses -2 as `too_big`. *Every other `engine-malformed` reachable from SQL* is looked for by the long forms (gate 2) and named in "As built".

**6. `offset n limit m` (choice).** The SELECT's clauses are read in either order, each at most once (PostgreSQL: `multiple LIMIT clauses not allowed`, `42601`),
and the IR is the same as for `limit m offset n`.

**7. A statement that begins with a parenthesis (choice: PostgreSQL's grammar).** PostgreSQL merges a parenthesised SELECT's ORDER BY, LIMIT and OFFSET with
the ones after its parentheses into one SELECT (`(select k from t limit 2) order by k` is `select k from t order by k limit 2`; one of each, else `42601`,
"multiple ORDER BY clauses not allowed"). Before `union_order`, `drive.prepare` writes such a statement again into a buffer of its own (`Sub.pp`, 16 KiB on the
heap):
- `( Q ) tail`, `tail` only ORDER BY, LIMIT, OFFSET or nothing: the parentheses taken away, `Q`'s clauses at its depth and `tail`'s merged, written in the order
  the parser reads (ORDER BY, LIMIT, OFFSET). Nested parentheses are taken in turn (to 64; past, refused as before). A clause in both is left written twice, and
  the parser refuses it `syntax` (PostgreSQL's `42601`).
- A UNION or UNION ALL whose parts are SELECTs or parenthesised SELECTs, the last part followed by a tail or not: a parenthesised part without clauses of its own
  loses its parentheses; one with an ORDER BY, LIMIT or OFFSET of its own is written `select * from (Q) "#pN"`, a derived table (its rows cut before the UNION, as
  PostgreSQL's). A part that is itself a UNION in parentheses, INTERSECT and EXCEPT anywhere, or anything else: written as it was, and refused with the tag it
  had (`unsupported-statement`, `set-operation`).
- *Where*: the plain mode, as 6dp 1 (`drive.prepare` runs only there): in a transaction such a statement is refused as before. The server's description of the
  statement's rows (`wire.rows_kind`) and `drive.reads_only` look past the leading parentheses.

**8. The empty first parameter (traced).** Through `tests/engine_check.py` the statement is answered (its `lines` writes `.` for an empty value); a run of the
program fed `!params  31` by hand stops at `err params` (an empty field is no hex), which reads as a refusal. The fault is the test program's: an empty field
is read as an empty value, as `.` is. 6dp's note ("refused through the test program") is corrected in place.

**9. A negative integer constant is quiet (choice).** `execs.quiet` takes a minus over an integer constant (IR 7, op 1, over a Const of kind 1), which the
evaluator reads as a negative literal and which raises nothing; `quiet_call` takes it as the count of `left` and `right` (a negative count is answered by
PostgreSQL); `split_part`'s field stays one over 0 (`22023`). A minus over anything else stays not quiet.

**Gate, written before the code.**
1. *The differential* (`ENGINE_CHECK_ONLY=hard PG_E2E_PORT=5594 python3 tests/engine_check.py build/enginecheck`; the lists in a new `tests/engine_hard.py`):
   `HARDFIXED`, each PostgreSQL 16's answer, none refused: 2a a 61-, 62- and 63-byte table written, updated and read, the first and the only table; 3a a bare
   parameter as an item, ORDER BY and GROUP BY key, with another item of the same parameter cast; 3b `min` and `max` of a literal alone and grouped; 3c 19 digits
   at the bound and below it, in a comparison and inserted; 4 the two steps' six statements (an inner join in an `in` with a WHERE that is not quiet, the ON's
   sides each way, NOT IN, empty, a column of the other table as the item); 6 OFFSET first, with a parameter, in a derived table, a subquery, a UNION's tail; 7
   `(select 1)`, `((select ...))`, a tail merged (ORDER BY after a LIMIT, LIMIT after an ORDER BY, OFFSET), a UNION of parenthesised parts with and without their
   own clauses and an ORDER BY over the whole; 9 `left` and `right` of `-1` and `-3` in a join's WHERE and ON, a minus over a constant in a comparison. `HARDUNSUP`,
   refused with its tag beside PostgreSQL's answer: 2b `exists` over an unknown table (`subquery`, PostgreSQL `42P01`); 3a a bare parameter in a WHERE; 3c the
   20-digit literal and `-9223372036854775808`; 5 an expression of 2,000 nodes (`engine-too-big`); 6 two LIMITs (PostgreSQL `42601`); 7 a clause twice
   (`syntax`, `42601`), INTERSECT of parenthesised parts, a parenthesised UNION as a part; 9 `split_part` of a field `-1`, a minus over a column.
2. *Long and deep* (`engine_hard.hard_long`, through the program and through the server): parentheses 1 to 200 deep with and without tails, UNIONs of 2 to 200
   parenthesised parts, OFFSET and LIMIT nested in derived tables 1 to 30 deep, expressions of 100 to 5,000 nodes (each answered or refused with a tag; none
   `engine-malformed`), the program and the server going on.
3. *Through the server* (`tests/engine_corr.py`): 1 by the extended protocol, with more and fewer values, the unnamed and a named statement, out of and in a
   transaction: the error's code (`08P01`), no BindComplete, the ReadyForQuery's status, and a statement answered after it on the same connection, each beside
   PostgreSQL 16's; a declared type the text does not use, its ParameterDescription. 7 by the simple and the extended protocol: rows, names and types beside
   PostgreSQL's. The simple protocol's `select $1` beside `42P02`.
4. *The histories*: unchanged statements (checked against 21a4ae4's, seeds 1 to 3); the refusals counted again and the table above written again as built.
5. *Mutants*, one or more per change, labelled `hard:` and judged by `ENGINE_CHECK_ONLY=hard` (the server's by `tests/engine_corr.py`); the four of 4 back under
   their 6cy labels; then every older mutant of the files touched (`MUTANT_FILES`), and every one whose refusal 6do's fallback may take over.

**As built.** Built in one commit after the gate (0c3fadd), on the design above with the departures below; every count measured with the commands of the gate.
Sizes: `src/lower.cho` 1,989 lines, `src/exec.cho` 1,972, `src/eval.cho` 1,968, `src/parse.cho` 1,961, `src/execs.cho` 1,884, `src/serve.cho` 1,880,
`src/stmt.cho` 1,877, `src/drive.cho` 1,829, `src/subq.cho` 1,506, `src/pass.cho` 1,298 (`parens`, new), `src/messages.cho` 294; no file over 2,000.

*Each item, as built.*

| | the item | the engine now |
|---|---|---|
| 1 | Bind with more or fewer values | `08P01` at the Bind with PostgreSQL's message, no BindComplete, skipped to the Sync, `I` or `E` as PostgreSQL's, the connection kept: unnamed and named, more and fewer, a type declared and not used counted (an unnamed statement declaring two, bound with one, `08P01`) and described (`text` for a 0); measured beside PostgreSQL 16.15 in `tests/engine_corr.py` (18 exchanges) |
| 2a | a name of 61 to 63 bytes | created, inserted, updated, read and dropped, the first table and the only one (`HARDFIXED`) |
| 2b | `exists` over a SELECT refused | `subquery` (an unknown table, a window); `exists` elsewhere `reserved-word` |
| 3 | the histories' refusals | 195 over three seeds (60, 72 and 63, from 86, 91 and 86): `engine-unsupported` 237 to 169, the others unchanged (`nondeterministic` 15, `subquery` 5, `engine-order-dependent` 5, `insert-select` 1). 3a, 3b, 3c and 9 were 80 of the 263; 68 are answered, the 12 left refused for a second reason in the same statement (`min($1)` beside `min('')`, `9223372036854775807 + 0`, a derived table read by `*`) |
| 4 | the two steps of an `in` | reached and kept: six statements of `HARDFIXED`; the four 6cy mutants written back and killed, "parts of two types" killed by a UNION of a `bigint` and a `text` of digits (`42804`, `subquery`) |
| 5 | an expression past 1,024 nodes | `engine-too-big` (`exec.scanned` at 18 places); a SELECT with no FROM past the 4,096 bytes it is lowered into or its 256-deep walk `engine-too-big` too (`exec.lowered`), where it was `engine-unsupported`; no `engine-malformed` among the long forms of 6dp (one at 21a4ae4) and 6dq, nor in the histories |
| 6 | `offset n limit m` | answered, as `limit m offset n` (rendered so by `parse.render`); a clause twice `syntax` |
| 7 | a statement that begins with a parenthesis | the forms of 7 answered (`(Q)`, nested, a tail merged, a UNION of parenthesised parts with and without clauses); a clause twice `syntax`; a parenthesised UNION as a part, INTERSECT, `(with ...)`, and anything but a SELECT inside the parentheses `unsupported-statement` (PostgreSQL's `42601` for `(insert ...)`) |
| 8 | the empty first parameter | the test program reads an empty field as an empty value; `!params  31` answers as PostgreSQL does (`engine_hard.empty_field`, 4 rows) |
| 9 | `left(x, -1)`, `right(x, -1)` in a join's WHERE | answered; `split_part(x, '.', -1)` and a minus over a column stay `engine-unsupported` |

*Departures from the design, decided while building.*
- *7: a parenthesised part of a UNION* with clauses of its own is written `select * from (Q) cdb_partN`, not `"#pN"`: `derived.spells_derived` refuses a quoted
  name that begins with `#`, the engine's mark of a stored table. A statement in parentheses that is not a SELECT (`with`, `insert`, `delete`, `values`, `table`)
  is left as it was and refused `unsupported-statement`: `(with ...)` written out through the force path was refused anyway, so the design's WITH is not built.
- *1: a value bound to a declared parameter the text does not use* (two declared, two bound, the text naming `$1`) is refused `engine-unsupported` by 6w's rule
  (the statement names every value it is given), where PostgreSQL ignores it; pinned beside PostgreSQL's answer in `tests/engine_corr.py`, open.
- *5: the lowering of a SELECT with no FROM* fails past its buffers before the evaluator sees the expression, so `exec.lowered` maps that failure (`e_too_big`,
  `e_nested_too_deep`) to `engine-too-big` at `nofrom.calls`, which runs first for every such SELECT. The evaluator's own `too_many()` and `exec.stat`'s mapping of it
  are kept as guards and are unreachable: every place that evaluates over rows scans first, and no SELECT with no FROM reaches 1,024 nodes in 4,096 bytes.
- *6: the parser's cases* (`tools/gen_stmt.py`) refused `offset 1 limit 2` `syntax`; the case is now answered, rendered `limit 2 offset 1`, and two refusals added
  (`offset limit offset`, `limit offset limit`): 464 cases.

*Bugs found while building, each fixed with a test.*
- *19 digits made the program trap* (`int_literal`'s `v * 10 + ch - '0'` overflows before the subtraction at the bound): `v * 10 + (ch - '0')` and a guard
  against the bound; two mutants.
- *A Describe of a named statement read past a shorter name* (`same_word` before the length): the length first.
- *An error of the extended protocol in a transaction* (`26000`, `34000`, `08P01`) left the transaction open (`T`), where PostgreSQL fails it (`E`): `messages.fails`
  fails it (1 above).

*Seen while measuring, not changed (open).* A SELECT with no FROM and an ORDER BY (`select 1 as a order by 1 desc`, and so `(select 1 as a) order by 1`) is
refused `cannot-lower`, as at 21a4ae4; PostgreSQL answers. A statement in parentheses that does not close (`(select 1`) is `unsupported-statement`, where
PostgreSQL says `42601`.

*Tests.* `ENGINE_CHECK_ONLY=hard`: 75 statements none refused (agree-changes 17, ddl 12, facts 17, rows 49), 21 refused on purpose each with its tag beside
PostgreSQL's answer, 50 long and deep forms (23 answered, 8 `engine-too-big`, 7 `nested-too-deep`, 4 `syntax`, 8 `unsupported-statement`, none
`engine-malformed`), the empty field. `tests/engine_corr.py`: the Bind exchanges, the Describe of a declared type and of a statement in parentheses, the simple
protocol's `select $1`, 15 statements in parentheses by both protocols, the 50 long forms through the server, which answers a new connection after them. Moved
by the build: three statements in parentheses and `left(b.nm, -1)` from `SHAPEUNSUP` to `SHAPEFIXED`. Changed by the build, found by the gate: `tests/engine_wire.py`'s
`too-many-values` bound 65 values to a statement of no parameter, which is now PostgreSQL's `08P01`; its statement declares 65 types, so the 65 values are as many
as its parameters and the engine's own limit (64) is what refuses them. The histories (`tests/engine_check.py build/enginecheck 3000
SEED`, seeds 1 to 3, every mode): passing; 3,375, 3,369 and 3,375 statements, as at 21a4ae4, with as many SELECTs put in by each stream (the generator draws from its seeds alone; the
outputs compared line by line with 21a4ae4's).

*Mutants.* New: 23 of the engine labelled `hard:` (judged by `ENGINE_CHECK_ONLY=hard`), all killed; 9 of the server's labelled `bind:` (judged by
`tests/engine_corr.py`), all killed, three of them after the build by two exchanges added (an unnamed statement declaring two types bound with one value; the
Describe of a statement in parentheses); one of the parser's (`stmt: the OFFSET written before the LIMIT`, killed by `tools/gen_stmt.py`'s case, moved there from
`hard:` where it lived). Two written down as equivalent with their reason and not run: `exec.stat`'s mapping of `too_many()` and `eval.eval`'s (5, departures
above). 4: the four 6cy mutants and "parts of two types" written back (`in:`), judged by the histories' run, killed; with the other `in:` and `join:` mutants,
25 killed. Older mutants run again after the last change: every mutant's text found in its file (2,724; eight stale where this section's code moved:
`stmt: LIMIT is an OFFSET`, `quiet: a cast to text is not quiet`, `json: arithmetic of a subquery is refused`, two `shape:`, `drivers: only a select may answer
rows`, `beside: a statement that is no select reads`, `serve: a portal outlives the unnamed statement it was bound to`; re-anchored, each run and killed); of
the engine, those of `src/pass.cho`, `src/subq.cho` and `src/nofrom.cho` (115, every one whose refusal 6do's fallback may take over among them), all killed;
those of `src/execs.cho`, `src/exec.cho`, `src/eval.cho`, `src/lower.cho`, `src/ptype.cho`, `src/gencol.cho` and
`src/oagg.cho` (325), all killed; of the server, those of `src/messages.cho` and `src/wire.cho` (47), all killed; of the parser, those of `src/stmt.cho` (108), all killed. *Not run again* (each anchor found, none changed but the eight above): the
older mutants of `src/drive.cho`, `src/execd.cho`, `src/execw.cho`, `src/parse.cho`, `src/serve.cho` and `src/via.cho`, where this section changed a few lines each.

*Found by CI, after the build:* the mutant `shape: the token before the first is read` (in `src/parse.cho`, one of the files whose older mutants
were not re-run above) survived on mutants-g at dfd12ed: every statement 6dp gave it that began with a parenthesis is written out of its parentheses by
7 before the pass asks for the token before the first, so none reached `parse.kw` at -1. The forms that 7 leaves as they are still reach it, and ended
the program with the mutant (measured, a statement each: an INTERSECT of two parts in parentheses, a UNION in parentheses as a part, an `in` inside
such a part, an unclosed `(select`); gate 7's hard part sends the first, but the `shape:` mutants are judged by the shapes and correlated parts only.
Four such forms are in 6dp's refused list now (`tests/engine_shapes.py`), and the mutant is killed by them
(`MUTANT_ONLY='shape: the token before the first' python3 tests/mutants.py engine`).

## 6dr. What the private sibling's own end-to-end checks found: temporary tables made by a SELECT, a correlated aggregate inside an aggregate, PostgreSQL's messages for a constraint, and three small refusals (design, written before the code)

**Why.** 6dp's note in 6df says that every statement of the private sibling is answered, from a hand count. That is false (corrected in place there): the
sibling's own end-to-end checks, run with its database on the engine's server, failed where a transaction makes a temporary table and the statements after it
read it (the whole transaction refused), and where a statement holds a correlated subquery inside an aggregate's argument (refused once the tables have rows).
Its tests also match PostgreSQL's text for a broken constraint, which the engine does not send. Four smaller refusals were measured beside them. The
sibling's statements are not here (6bx); each construct is written again below over tables of this repository's own (`own`, `itm`, `tg`, `doc`, `note`),
and measured with `build/enginecheck` at 1952aa0 beside PostgreSQL 16.15 (`sh scripts/pg_throwaway.sh start 5594`).

*What each is, measured at 1952aa0:*

| | the construct | PostgreSQL 16.15 | the engine at 1952aa0 |
|---|---|---|---|
| 1a | `create temp table gone on commit drop as select o.id from own o where ... and not exists (select 1 from own p where ...)` in a transaction | `SELECT 2` (the tag of CREATE TABLE AS) | refused `unsupported-statement`; the transaction failed (`E`), so the statements after it are `25P02` and its COMMIT a ROLLBACK |
| 1b | after it, `select * from gone`, `delete from itm where own_id in (select id from gone)`, `delete from tg t where exists (select 1 from gone g where g.id = t.own_id)` | answered | with no such table, in a transaction: the SELECT refused `unknown-table`, the two DELETEs `subquery` |
| 1c | `create temp table t1 as select ...` (no ON COMMIT), `create temporary table ...`, `create temp table t3 (a integer)` | `SELECT n`, `SELECT n`, `CREATE TABLE` | each `unsupported-statement` |
| 2 | `select d.id, (select coalesce(json_agg(n.body order by n.seq, n.id), '[]'::json) from note n where n.doc = d.id) from doc d`, and the same inside `json_agg(json_build_object('id', d.id, 'notes', ...) order by d.id)` under a scalar subquery | answered | answered over 3 rows of `doc`, refused `subquery` over 120 (below); `count(...)` of a correlated `string_agg` too |
| 3 | an INSERT or UPDATE that breaks a CHECK, a UNIQUE or primary key, a REFERENCES, a NOT NULL | `23514` `new row for relation "ck" violates check constraint "ck_code_check"`, and the three others below | the code, and the message `cancho-db: error 23514` |
| 4a | `select 'club:' \|\| false`, `true \|\| 'x'`, `'n' \|\| null::boolean`, `'a' \|\| now()` | `club:false`, `truex`, null, the time's text | each refused `engine-unsupported` (`'a' \|\| 1` is answered, 6dl 5) |
| 4b | `select count(*) filter (where region = 7), sum(id) filter (where region > 7) from own` | `2`, `7` | refused `syntax` |
| 4c | `select * from generate_series(1, 3)`, `select g from generate_series(1, 3) g`, `insert into own select g, 1, 'x' from generate_series(10, 12) g` | the rows; `INSERT 0 3` | refused `unknown-construct`, `unknown-construct`, `engine-unsupported` |

*Item 2, bisected* (`doc` of 120 rows, `note` of 300): a correlated scalar subquery whose item is `coalesce(json_agg(...), '[]'::json)` or `string_agg(...)`
is refused `subquery` wherever it stands, alone among the items too; its item over 3 rows was answered, by 6cl's keyed CASE written into the text, which
over 120 keys passes the text's bound, so 6do's room is tried and refuses it: (a) `corr.aggregate` knows `count`, `sum`, `min`, `max`, `avg`, `bool_and`,
`bool_or` and `every` and nothing else, so a `string_agg` or `json_agg` item, or one under `coalesce`, is taken for a value, and a key with two rows refuses
it; (b) a room's column cannot be `json` (measured: `select count(*) from (select n.doc, json_agg(n.body order by n.seq) from note n group by n.doc) x` is
refused `engine-unsupported`, 6dm 1: no column is `json`); (c) a frame with a GROUP BY or a HAVING takes no room in its items (6do 4). Answered over 120:
`count((select max(n.seq) ...))`, `min`, `max`, `string_agg((select min(n.body) ...))`, `json_agg(json_build_object('n', (select count(*) ...)))`.
Refused and left: `sum((select count(*) ...))` (`sum` of a `bigint` is a `numeric`, 6dq 3), `count((select 1 ... limit 1))` (a value with LIMIT and no
ORDER BY, 6do 4).

*Measured on PostgreSQL 16.15 here* (each a statement of the gate below):

- *Temporary tables.* `create temp table N as select` answers `SELECT n` and no rows; the columns are named as the SELECT's items are (`select 1` gives
  `?column?`); two items of one name are `42701`. A temporary table of one name as a permanent one hides it from that connection (`select * from N` reads the
  temporary one; `public.N` the other). `on commit drop`: gone at the end of the transaction, committed or rolled back; out of a transaction, at the end of
  the statement's own. With no ON COMMIT the table lives as long as the connection, but one made in a transaction that is rolled back is gone. A second of
  one name is `42P07`. Another connection does not see it (`42P01`). `insert into` a temporary table writes to it; `on commit delete rows` empties it at
  every commit; `create temp table N (a, b) as select` names its columns.
- *Constraint messages* (the primary message, `M`; PostgreSQL also sends DETAIL and the fields naming the schema, table, column and constraint):
  `null value in column "n" of relation "a1" violates not-null constraint`; `new row for relation "a1" violates check constraint "a1_code_check"`;
  `duplicate key value violates unique constraint "a1_pkey"`; `insert or update on table "a6" violates foreign key constraint "a6_p_fkey"`; and for a
  row referenced that is deleted or has its key changed `update or delete on table "a4" violates foreign key constraint "a6_p_fkey" on table "a6"`.
  Default names: `<table>_pkey`; `<table>_<col>[_<col>...]_key` for UNIQUE; `<table>_<col>_check` for a CHECK whose expression names one column, else
  `<table>_check`, a second of one name numbered (`a7_x_check1`), cut to 63 bytes by `makeObjectName` (`bbb..b_ccc..c_check`, each part shortened in
  turn); `<table>_<col>_fkey`; a named constraint or a unique index keeps its name. Which one, when several fail: NOT NULL before CHECK, the columns in
  order; the CHECKs by their names in byte order (`a3_z_check` before `aa` before `zz`, measured with all three failing); a row's unique indexes in the order
  they were made (the key first); the rows of a multi-row INSERT in their order (`values (2, 1), (1, 3)` with `1` taken in `u` names `a4_u_key`).
- *`||`*: `'club:' || false` is `club:false` (`anytextcat`, the operand's cast to text, not its output: a boolean is `true`/`false`); `'x' || now()`, an
  interval and a `json` the same (`'a' || interval '1 day'` is `a1 day`); `null || true` is a null `text`; `true || false` and `1 || 2` are `42883`;
  beside a `bytea` or a `jsonb` an untyped literal takes that type and their own operator (`'a' || '\x01'::bytea` is a `bytea`, `'j' || '{}'::jsonb` is
  `22P02`), while a `text` is joined to their text (`'x'::text || '\x01'::bytea` is `x\x01`).
- *FILTER*: `count(*) filter (where x > 1)`, `sum`, `min`, `string_agg(... order by ...)`, `count(distinct ...)` each over the rows the condition keeps;
  `json_agg(x) filter (where false)` is null where `json_agg(case when false then x end)` is `[null, ...]`; a condition that is no boolean is `42804`.
- *`generate_series`*: `select * from generate_series(1, 3)` names its column `generate_series`; with an alias `g` the column is `g` (`g.g` too), with
  `h(x)` it is `x`; of two `integer`s it is `integer`, of a `bigint` (`3000000000`) `bigint`; `(5, 1)` is no row, `(5, 1, -2)` is 5, 3, 1, a step of 0 is
  `22023`, a null bound no row; `generate_series($1, $2)` with untyped parameters is `42725` at Parse; `generate_series(1::smallint, 3::smallint)` is
  `42725`; `insert into gg select g, 'v' || g from generate_series(1, 4) g` is `INSERT 0 4`.

**What the engine has to work with** (read: `src/drive.cho` `prepare`, `run`, `settle`, `refuse`, `returned_table`, `permitted_read`, `keep_stmt`,
`as_of_view`; `src/pass.cho` `prepare`, `prepared`; `src/vtab.cho`; `src/derived.cho` `compute`, `spells_derived`; `src/corr.cho` `candidate`, `shape`,
`room`, `aggregate`; `src/serve.cho` `answer`; `proxy/enginecheck.cho` `run`, `run_sql`; `src/execw.cho` `store_rows`, the update's notes; `src/checks.cho`
`verdict`, `hold`; `src/uniq.cho` `constraints`, `taken`; `src/refs.cho` `row_stored`, `gone`, `scan`; `src/eval.cho` op 16; `src/codes.cho`; `src/wire.cho`
`error`):

- The room (6dj) is the statement's: up to 16 tables named `"#dN"`, which the lowering reads as tables (`vtab.lines`), the executor binds before the tree's
  (`exec.bind_table`), and which the token and the record never see (`vtab.shape`: a read of the room is no read of a stored table; what filled it was held to
  the token and recorded when it ran, 6co). It is emptied at the start of every `prepare` and after every statement (`vtab.clear`, eight places).
- One `exec.Work` and one `subq.Sub` serve every connection of the server (`serve.run`); what is a connection's own is in its `st` ints. A statement runs
  whole before another starts.
- `prepare` runs only out of AS OF and out of a failed transaction (mode 0), in the server and in the test program alike, and writes the statement again
  (`b.text`, a part text: `drive.run(..., part = true)` keeps the room); -3 is a statement it refused or that raised, put in the run by `drive.refuse`.
- An error is a code (`exec.note`, `verdict`); the server sends `cancho-db: error <code>` as its message (`serve.answer`), the test program `error <code>`.

**1. Temporary tables (choice: a table of the connection, held in memory, put in the room of each of its statements).**

- *Built*: `create temp[orary] table N [on commit drop | on commit preserve rows] as <SELECT>` (the SELECT anything the engine answers, its subqueries, a
  UNION, a WITH). Its answer is `SELECT n`, no rows. Its columns and their types are the answer's, named as the answer's are (as 6dk 3's returned table:
  two of one name refused, PostgreSQL's `42701`; a `json` column refused, 6dm 1). A second temporary table of the connection with that name is `42P07`.
- *Where it lives*: the store, `Sub.tm` and `Sub.tmi` (a new file `src/temp.cho`): up to 16 tables over every connection, 8 of one connection, 4 MiB of
  rows and 65,536 rows in all; each its owner (the connection's slot), its name, its definition (as a table's, `src/row.cho`), its rows (stored rows, as the
  room's), whether it goes at the end of the transaction, and whether it was made in the open transaction. Past those bounds the CREATE is refused
  `engine-too-big`. Nothing of it is in the page file, the tree, the log or a commit.
- *How it is read*: before each statement of a connection (`drive.temps_load`, called by the server's `answer` and by the test program), the room is
  emptied whole and the connection's temporary tables are copied into it first, as `"#d1"` to `"#dT"`; `vtab.clear` then keeps those (a kept prefix,
  `vti[137]` to `vti[139]`), and a statement's own derived tables come after them. In `prepare`, each name of the statement that is one of the connection's
  temporary tables is written `"#dK"`, where it stands as a table (after `from`, `join`, or a comma of a FROM list) or as a qualifier (`gone.id`); the
  text is then prepared as a text the driver wrote (6dq's forced form: `pass.prepare` with `force`, its room names allowed). So a temporary table is read as
  a derived table is: in FROM, joins, `in (select ...)`, EXISTS, scalar subqueries, the WHERE of a DELETE or UPDATE through those, `insert ... select`.
  A temporary table hides a permanent one of its name (PostgreSQL's), `public.N` reading the permanent one.
- *Lifetime*: `drive.temps_end(sub, slot, committed)`, called when a statement leaves the connection out of a transaction: the connection's ON COMMIT DROP
  tables go; if the transaction was rolled back (or failed), the tables it made go too; the others are kept, marked as no longer new. Out of a transaction,
  a CREATE with ON COMMIT DROP is gone when the statement ends (PostgreSQL's). When a connection ends (`serve`), its tables go.
- *The log, `changes`, `state`, AS OF, fork, erase (choice)*: a temporary table makes no commit, no fact and no history. Its CREATE is recorded as the
  SELECT it ran (a read, held to the token: what a token may not read it cannot copy); a statement that reads it is recorded and held to the token as one that
  reads a derived table (6dj: what it read of the stored tables). A statement that reads a temporary table AS OF a commit is refused `temp-table`: no past of
  it is kept. A fork makes a branch of the tree, which holds none (and a connection is not carried over). An erase (`cancho_erase`) is refused
  `erase-beside-temporary` while any connection holds a temporary table, since a copy of the row in one would outlive the erase in memory (6bf: what is
  erased is gone when the client is answered).
- *Refused `temp-table` (a tag of this section)*: `create temp table N (...)` with columns (and so no `insert into` one), `on commit delete rows`,
  `create temp table N (a, b) as ...` (a column list), `create global|local temp`, `create unlogged`; an INSERT, UPDATE, DELETE, TRUNCATE, ALTER or DROP
  whose table is a temporary table; a temporary table's name standing anywhere but as a table or a qualifier (an alias, a column, a CTE's name), or after
  another qualifier (`pg_temp.N`); a temporary table read AS OF. And as before: a statement naming it in a failed transaction is `25P02`; in a transaction
  read AS OF, refused as any (`prepare` does not run there).
- *Not built (open)*: a temporary table joined with itself (`from gone a join gone b`: a room table is named once, 6dl 1, `engine-unsupported`); a statement
  that begins with a parenthesis or a UNION ordered as a whole that names one (6dq 7 and 6dp 1 read the client's text, and a text naming the room is
  refused there, `engine-unsupported`).

**2. A correlated subquery whose item is an aggregate of texts or JSON, inside an aggregate (choice).**

- *(a) The items 6do's room takes as aggregates* (`corr.aggregate`): also `string_agg` and `json_agg` (with their own ORDER BY), and `coalesce(<an
  aggregate>, <a constant>)` (a literal, cast or not). The room is grouped by the key as for `sum`; the place is `coalesce("#dN"."#v", 0)` for a count (as
  before), `coalesce("#dN"."#v", <the constant>)` for an aggregate under `coalesce` (over no row the aggregate is null, so the constant), `("#dN"."#v")`
  otherwise.
- *(b) A `json` value in the room*: where the aggregate is `json_agg`, the room's column is its text (`(<item>)::text`) and the place casts it back
  (`("#dN"."#v")::json`), which gives the same text (a `json` keeps its text as written). `jsonb_agg` is not an aggregate the engine has.
- *(c) A frame with a GROUP BY or HAVING* takes a room for a subquery that stands inside an aggregate's argument among its items (`count`, `sum`, `min`, `max`,
  `avg`, `string_agg`, `json_agg`, `bool_and`, `bool_or`, `every` around it, at any depth of parentheses): the room is joined semi by the key, so each row of
  the frame meets at most one row of it, and the groups are those of the frame's rows. Anywhere else in such a frame it is refused as before.
- What 6do 4 says otherwise holds (an error computing the room is `engine-order-dependent`; the bounds).

**3. PostgreSQL's message for a broken constraint (choice).** For `23502`, `23503`, `23505` and `23514`, the statement's error carries the message
PostgreSQL 16 writes (above), with PostgreSQL's names: the check's name as 6bz keeps it; `<table>_pkey`; a unique index's name (a UNIQUE constraint's, 6bo,
`uniq.constraints`; an index made by CREATE UNIQUE INDEX, its own); `<table>_<col>_fkey`, cut as `makeObjectName` cuts it; the table and column names as
written. The message is written where the error is found (`exec.note_msg`, a buffer of `exec.Work`) and sent by the server in place of
`cancho-db: error <code>` (`serve.answer`), and by the test program after `!messages` as a line `M <hex>` after `error <code>`. Every other error keeps
its message.
- *Which one, when several could be*: what the engine already decides (the first row of an INSERT's VALUES that fails; NOT NULL before the checks, the checks
  by name, the key before the unique indexes) names the constraint. Where a statement's rows are noted in the engine's own order (an UPDATE, a DELETE, an
  `insert ... select`) and two rows would name two constraints of one code, the statement is refused `engine-order-dependent` (PostgreSQL names the first
  row its plan meets). Where every row would name the same constraint, the message is sent.
- *DETAIL* (the failing row, the key) and the fields naming the schema, table, column and constraint are not sent (open; the primary message is what
  clients match).
- *Names this does not reproduce (open)*: PostgreSQL numbers a default name that another constraint of the schema already has (`t_pkey1`); the engine names
  it as if it were free. A named constraint (`constraint n check (...)`) keeps its name where the engine keeps names (6bz's checks); a constraint form the
  engine does not take is refused at its CREATE as before.

**4. Three small refusals (choice).**

- *4a. `||` with a non-text operand*: a text or an untyped literal beside a `boolean`, an integer (6dl 5, unchanged), a `timestamp`, a `timestamptz`, an
  `interval` or a `json` is the text of the other operand's cast to `text`, then joined; null if either is null. `bytea` and `jsonb` beside a text stay
  refused (other operators); two operands neither of which is a text stay refused (`42883`).
- *4b. FILTER*: `agg(...) filter (where c)` is written, before the statement is read, as `agg(case when (c) then <its first argument> end, <the rest>)`, and
  `count(*) filter (where c)` as `count(case when (c) then 1 end)`, for `count`, `sum`, `min`, `max`, `avg`, `string_agg`, `bool_and`, `bool_or` and `every`,
  DISTINCT and the aggregate's own ORDER BY kept: each ignores nulls, so the case's null is the row left out. The IR is the CASE (no new node); the record and
  the token see the CASE. `json_agg` (which keeps nulls) and any other call with FILTER are refused `engine-unsupported`. A condition that is no boolean is the
  CASE's `42804`, PostgreSQL's code.
- *4c. `generate_series(a, b [, s])` in a FROM*: computed before the statement into a table of the room of one column, written `"#dN" <alias>(<column>)` in
  its place: the column named by the column list, else by the alias, else `generate_series`; of type `integer` if every argument is an integer literal that
  fits one or a parameter cast to `integer`, `bigint` if one is a `bigint` literal or a parameter cast to `bigint`. Each argument is an integer literal (a
  minus before it allowed) or a parameter cast to `integer` or `bigint`; anything else (a column: `lateral`; a parameter not cast, PostgreSQL's `42725`; a
  `smallint`, `numeric` or time) refused `engine-unsupported`. A step of 0 is `22023`; a null bound gives no row; more than the room's 262,144 rows,
  `engine-too-big`. It is read wherever a derived table is (SELECT, a join, `insert ... select`, a subquery).
- *Where 4b and 4c are written*: in `prepare` (a new file, `src/front.cho`, with 1's renaming), so not in a transaction read AS OF nor in a failed one (where
  the statement is refused, or `25P02`, as before).

**Gate, written before the code.**
1. *The differential* (`ENGINE_CHECK_ONLY=sibling PG_E2E_PORT=5594 python3 tests/engine_check.py build/enginecheck`; the lists in a new `tests/engine_sibling.py`):
   `SIBFIXED`, each PostgreSQL 16's answer, none refused: 1 the transaction of 1a/1b (the temporary table made, read in FROM, `in (select ...)`, EXISTS and
   a join, two DELETEs that use it, committed; read again after the COMMIT: `42P01`), the same rolled back, a session table read in two transactions, one made
   in a transaction rolled back (`42P01` after), a name that hides a permanent table and `public.<name>`, `42P07` for a second, `insert ... select` from one,
   a UNION of two, an aggregate over one, out of a transaction with and without ON COMMIT DROP; 2 the forms of item 2 over 120 and 3 rows of `doc`, alone,
   inside `json_agg(json_build_object(...))`, under a scalar subquery, under `count`, `string_agg`, `min`, `max`, `sum` of a count's `coalesce`, grouped by a
   column, a key with no row, an empty table; 3 each of the four codes on a single-row and a multi-row INSERT and an UPDATE, a default name and a named one, a
   long table name, a unique index, a key of two columns, a DELETE of a referenced row, with `!messages`, the message compared with PostgreSQL's `M`; 4 `||`
   of each type above each way and with nulls, FILTER on each aggregate named with a condition true, false and null, with DISTINCT and ORDER BY, in a
   subquery and grouped, `generate_series` with an alias, a column list, none, a step, backwards, empty, a `bigint`, in a join, in `insert ... select`, in
   a subquery, with parameters cast. `SIBUNSUP`, refused with its tag beside PostgreSQL's answer: every `temp-table` form of 1; `json_agg ... filter`;
   `generate_series` of a column, of untyped parameters, of `smallint`s; `'a' || '\x01'::bytea`; `true || false`; an UPDATE whose rows break two checks.
2. *Long and deep* (`engine_sibling.sib_long`, through the program and through the server): 8 temporary tables and a ninth, 16 connections' worth over the
   store's bound, a temporary table of 10,000 rows read by a DELETE's `in` and EXISTS, FILTER nested 1 to 200 deep and on 1 to 300 aggregates of one SELECT,
   `||` chains of 2 to 2,000 booleans, `generate_series` of 0, 1 and 262,145 rows and 1 to 16 of them in one FROM, a correlated aggregate inside 1 to 30
   nested aggregates; each answered or refused with a tag (none `engine-malformed`), the program and the server going on.
3. *Through the server* (`tests/engine_corr.py`): the transaction of 1a/1b by the simple protocol (one Query of several statements too) and by the extended
   protocol, beside PostgreSQL's answers and rows; a second connection does not see the first's table (`42P01`, the engine's `unknown-table` refusal, a
   choice: the name is no table it has), and its own of the same name is another; a connection that ends holding one, then another that makes one of that
   name; `cancho_erase` refused while one is held; the four codes' messages through the wire (`tests/engine_wire.py`'s way: the `M` field of the
   ErrorResponse) beside PostgreSQL's, single-row and multi-row.
4. *The histories*: unchanged statements (seeds 1 to 3); any statement whose outcome moves is written down.
5. *Mutants*, one or more per change, labelled `sib:` and judged by `ENGINE_CHECK_ONLY=sibling` (the server's by `tests/engine_corr.py`); then every older
   mutant of the files touched (`MUTANT_FILES`) and of the files whose paths the changes reach (`src/corr.cho` and `src/derived.cho` for 2; `src/pass.cho`
   and `src/vtab.cho` for 1 and 4), each judged by its own group's part.

**As built** (4 Dec 2026). 1 to 4 are built. Commits: the design (0470609), the gate before the code (ace0c33), the code with this section. Every count
below is measured with the commands of the gate, against PostgreSQL 16.15 (`sh scripts/pg_throwaway.sh start 5594`). Sizes: `src/exec.cho` 1,980 lines,
`src/eval.cho` 1,974, `src/serve.cho` 1,898, `src/drive.cho` 1,878, `src/corr.cho` 1,612, `src/execw.cho` 1,422, `src/pass.cho` 1,333; the three new
files `src/front.cho` 716, `src/temp.cho` 379, `src/cmsg.cho` 320; no source file over 2,000.

*Each item, as built.*

| | the item | the engine now |
|---|---|---|
| 1a, 1b | the transaction that makes a temporary table and reads it | answered: the CREATE (`SELECT n`), the table read in FROM, a join, `in`, EXISTS, a UNION and an aggregate, two DELETEs that use it, the COMMIT; after it `unknown-table` where PostgreSQL says `42P01`; the same rolled back; by the test program and by the server (simple protocol, one Query of several statements, extended protocol: `tests/engine_corr.py`) |
| 1c | `create temp table N as`, `create temporary table`, a session's table | answered and kept for the connection; a table made in a transaction rolled back is gone; `on commit drop` out of a transaction is gone at the statement's end; a second of one name `42P07`; two columns of one name `42701`; a name that hides a permanent table, `public.N` the permanent one; another connection does not see it (`unknown-table`) and makes its own; a connection that ends drops its tables; `cancho_erase` refused `erase-beside-temporary` (`55000`) while any connection holds one |
| 1, refused | the forms of 1 that are not built | `temp-table`: columns written (`create temp table N (a integer)`), `on commit delete rows`, a column list, `global` and `local`, `unlogged`, an INSERT, UPDATE, DELETE, TRUNCATE, ALTER or DROP of one, its name used as an alias or a CTE's, `pg_temp.N`; a temporary table joined with itself `engine-unsupported` |
| 2 | a correlated aggregate inside an aggregate | answered over 120 and 3 rows of `doc`: `coalesce(json_agg(... order by ...), '[]'::json)` and `string_agg` as a subquery's item, alone, inside `json_agg(json_build_object(...))`, under `count`, `min`, `max`, `string_agg`, `sum` of a count's `coalesce`, grouped and with HAVING; over a table with no row `max` is answered, `string_agg` and `json_agg` refused `subquery` |
| 3 | the four codes' messages | PostgreSQL 16's primary message, through the server (the `M` field, 13 writes in `tests/engine_corr.py`) and the test program (`!messages`, 31 statements of `SIBFIXED`): NOT NULL, a CHECK with its default and its own name, the key (one and two columns), a UNIQUE constraint, a unique index, a reference written and one deleted or whose key changed, a 61-byte table name (cut as `makeObjectName` cuts it), single-row and multi-row INSERT and UPDATE; an UPDATE whose two rows break two checks refused `engine-order-dependent` |
| 4a | `\|\|` with an operand that is no text | answered for a boolean, an integer, a `timestamp`, a `timestamptz`, an `interval` and a `json` beside a text or a literal, either way, with nulls and a parameter; `bytea` (`unknown-type`, the literal's cast), `jsonb` and two operands neither a text (`42883`) `engine-unsupported` |
| 4b | FILTER | answered on `count(*)`, `count`, `count(distinct ...)`, `sum`, `min`, `max`, `string_agg` with its ORDER BY, grouped, with HAVING, in a subquery and correlated, with a parameter; a condition that is no boolean `42804`; `json_agg ... filter` and `bool_and ... filter` `engine-unsupported` |
| 4c | `generate_series` in a FROM | answered: with no alias, an alias, `h(x)`, a step, backwards, empty, a `bigint` bound, in a join, an `in`, `insert ... select`, a temporary table made of it, with parameters cast; a step of 0 `22023`; a column's bound (`lateral`), untyped parameters (`42725`), `smallint` `engine-unsupported`; 262,145 rows `engine-too-big` |

*Departures from the design, decided while building.*
- *1: where the store lives.* In `exec.Work` (`tm`, 4 MiB and 16 KiB of bytes; `tmi`, 256 + 65,537 ints), not in `subq.Sub`: the CREATE is made of the
  answer the SELECT left in `Work`, and `temp.load` writes the room, which is `Work`'s. One `Work` serves every connection, as the design says of `Sub`.
  The functions are `temp.load`, `temp.ended` and `temp.gone` (not `drive.temps_load` and `temps_end`); `ended` is called by the server and the test program
  whenever a statement leaves the connection out of a transaction, with "rolled back" when the session says it rolled back (`session.said` 3) or refused a
  commit too large (5), and, in the server, for a transaction that lost (`40001`).
- *1: a temporary table read AS OF* is refused `unknown-table`, not `temp-table`: `prepare` does not run there, so its name is no table the tree has
  (measured: `!asof 1` then `select count(*) from x` with `x` a temporary table). Nothing of it is read in the past.
- *1: a statement that only names the room* (a quoted `"#dN"` written by a client) is refused `engine-unsupported` while the connection holds a temporary
  table, as before.
- *2: an empty table.* A `string_agg` or `json_agg` correlated over a table with no row is refused `subquery`: the room computed of no row is refused by
  6dj's rule (a `string_agg` or `json_agg` over no row is `engine-unsupported`), and the statement is refused, not answered otherwise. `max`, `count` and the
  others are answered.
- *3: where the message is written.* In a new file, `src/cmsg.cho`, into `exec.Work`'s `emsg` (4,608 bytes: the message, and the names of the table's
  checks, which `checks.load` reads beside their values), not `exec.note_msg`. The message has a state: none, one, two that differ (two rows of one
  statement: refused `engine-order-dependent`), and "none to send", for which the server sends `cancho-db: error <code>` as before. No message is written,
  and the code is sent as before (measured, `engine_sibling.NOMSG`, 6 statements, each PostgreSQL's code), for: a range of 6x (its name is not kept), an
  `insert ... select` of more than one row (its rows are met in the engine's order, and the first that fails ends it, so two rows' messages are never
  compared), a row whose values two unique indexes hold (PostgreSQL names the one made first; the engine keeps the order of their names), two rows whose
  references find nothing by two columns, a DELETE whose rows are referenced by two references or that `cascade`s first, and a `set null` that breaks a NOT
  NULL. The design's refusal for two rows is kept where the engine meets both: an UPDATE.
- *4a: a `json`* beside a text was refused by 6dm (`JSONUNSUP`: `json_build_object('a', 1) || 'x'`), and a `timestamptz` column beside a text by 6bp
  (`UNSUP`: `at || 'x'`); both are answered now and moved to the statements compared (`SIBFIXED`).
- *2: a json_agg two levels down* (6dp's `SHAPEUNSUP`, `(select json_agg(...) from shb f where f.p in (select ... where q.g = a.g))::text`) is answered
  now, the room holding the json_agg's text; moved to `SHAPEFIXED`.

*Bugs found while building, each fixed with a test.*
- An UPDATE whose one row two unique indexes reject (`fuh` of 6bo) was refused `engine-order-dependent` by the first build of 3 (two messages, one row):
  one row's two indexes write no message (above).

*The long and deep forms* (gate 2): 40 through the test program (23 answered, 14 `engine-too-big`, 3 `subquery`) and 40 through the server by both
protocols; none `engine-malformed`, the program and the server going on; the eighth temporary table of a connection made, the ninth `engine-too-big`.

*Open.* DETAIL and the fields naming the constraint are not sent; PostgreSQL's numbered default names (`t_pkey1`) are not reproduced; a temporary table
with columns written, `on commit delete rows`, written to, joined with itself, or read by a statement that begins with a parenthesis; `jsonb_agg`;
FILTER on `json_agg` and the boolean aggregates; `generate_series` of a column (`lateral`), of times, of `smallint`s. Found by the sibling's checks
run again with 6dr built (6df above): a correlated EXISTS whose correlation is not an equality (a column of the outer row inside a function compared
with the inner row's), refused `subquery`; a regular expression in the WHERE of a join, refused `engine-unsupported`; `repeat`.

*Mutants.* New: 46 of the engine labelled `sib:` (judged by `ENGINE_CHECK_ONLY=sibling`), all killed; 4 of the server's labelled `sibw:` (judged by
`tests/engine_corr.py`), all killed. *(Corrected, found by CI: "all killed" was false. `sibw: a transaction's end keeps its temporary tables`
survived in the gate's shard: no check made a temporary table that is not `on commit drop` in a transaction rolled back, and the kills seen here came
from the four mutants run at once sharing PostgreSQL's databases `cdb_sib` and `cdb_corr`. Now each run has its own (`E2E_DB`), and the first check
makes such a table, rolls back and reads it (PostgreSQL's 42P01); run again, the 4 `sibw:` and the 9 `bind:` mutants each killed by its own check.)* Older engine mutants run
again: 591, thirteen of them stale where this section's code moved, re-anchored, each run and killed. The rest of the server's mutants are judged by
the gate's three shards of them.

## 6ds. What the sibling's checks found after 6dr: a correlated EXISTS or `in` whose correlation is no equality of columns, a pattern in a join, `~*` and `repeat` (design, written before the code)

**Why.** 6dr's "Open" lists three refusals found by the sibling's end-to-end checks run again with 6dr built: a correlated EXISTS whose correlation
compares a function of the outer row with a function of the inner row (refused `subquery`), a regular expression in the WHERE of a join (refused
`engine-unsupported`), and `repeat`. The sibling's statements are not here (6bx); each construct is written again below over tables of this
repository's own (`node`, `pfx`, `emp0`, `ta`, `tb`), and measured with `build/enginecheck` at c9ef243 beside PostgreSQL 16.15 (`sh
scripts/pg_throwaway.sh start 5594`, a database `encoding 'UTF8' lc_collate 'C' lc_ctype 'C'` as the tests make).

*What each is, measured at c9ef243* (`node` of 8 rows with a null `path`, `pfx` of 4 with a null `name`, `emp0` empty, `ta` and `tb` of 4):

| | the construct | PostgreSQL 16.15 | the engine at c9ef243 |
|---|---|---|---|
| 1a | `begin; create temp table tk on commit drop as select name as k from pfx where len = 2; delete from node n where substr(n.path, 1, length('box_77.')) = 'box_77.' or exists (select 1 from tk t where substr(n.path, 1, length(t.k) + 1) = t.k \|\| '.'); commit` | `DELETE 4`, committed | the DELETE refused `subquery`; the transaction failed, its COMMIT a ROLLBACK |
| 1b | the same EXISTS in a SELECT's WHERE, over an ordinary table: `select id from node n where exists (select 1 from pfx t where substr(n.path, 1, length(t.name) + 1) = t.name \|\| '.')` | the rows 2, 3, 4 | refused `engine-unsupported` (6do's room joined with that ON, which is not quiet, 6k) |
| 1c | `not exists (... where n.path like t.name \|\| '.%')` in a SELECT | 5 rows | refused `engine-unsupported` |
| 1d | `update node n set kind = kind + 10 where exists (select 1 from pfx t where substr(n.path, 1, t.len) = t.name)`; a DELETE of the same over the empty `emp0` | `UPDATE 5`; `DELETE 0` | each refused `subquery` (6do 9: a write keeps 6ci's text forms, which need `inner = outer`) |
| 1e | `exists (... where n.path < t.name and t.len > 1)`, `exists (... where n.path <> t.name and t.id = 4)` among the items, `n.path in (select t.name \|\| '.a' from pfx t where t.len < length(n.path))`, in a SELECT | answered | answered (6do's room: each ON is quiet) |
| 2a | `select count(*) from ta a join tb b on b.x = a.x where a.t !~ '^1 [0-9]+ 0 '`; `~` in an ON | `1`, `1` | each refused `engine-unsupported` (6k: a call of `textregexeq` is not quiet) |
| 2b | `like 'a%'` in a left join's WHERE, `ilike 'A%'` in a comma join's, `substr(a.t, 1, 1) = 'a'` in a join's WHERE | `1`, `1`, `1` | each refused `engine-unsupported` |
| 2c | `a.t like b.u` (a pattern that is a column) in a join | `0` | refused `engine-unsupported` |
| 3 | `select t ~* 'ab', t !~* 'ab' from ta` | `f t`, `t f`, nulls, `t f` (`AB` matches) | refused `unsupported-operator` (the parser has no `~*`) |
| 4 | `select repeat('ab', 3), repeat('x', 0), repeat('x', -1), repeat(null, 2), repeat('x', null)` | `ababab`, the empty text twice, two nulls | refused `engine-unsupported` |

*Measured on PostgreSQL 16.15 here* (each a statement of the gate below):

- *An invalid regular expression* in a join's WHERE is `2201B` over two empty tables (the planner reads a constant pattern while it plans); a LIKE
  pattern that ends in a lone backslash (`'%\'`) is answered `0` over empty tables and is `22025` only at a row it is computed for.
- *`~*` in a database of `lc_ctype 'C'`*: ASCII letters only are folded (`'É' ~* 'é'` is false, `'abC' ~* 'ABC'` true); a bracket matches a letter
  of either case (`'abC' ~* '[a-c]+$'` true; `'abC' !~* '[^A-Z]'` true: no character outside the letters); `[[:lower:]]{3}` and `[[:upper:]]{3}`
  both match `abC` (PostgreSQL makes either class `alpha` when the case is ignored).
- *`repeat(text, integer)`*: a count of 0 or less is the empty text; a null of either is null; `repeat('x', 3::bigint)` and `repeat(1, 2)` are
  `42883` (no such function: a `bigint` is not cast to `integer` implicitly); `repeat('x', 300000)` is answered; `repeat('x', 2147483647)` and
  `repeat('xy', 1073741823)` are `54000` (`requested length too large`, past 1 GB).

**What the engine has to work with** (read: `src/pass.cho` `pass`, its EXISTS and `in` branches; `src/subq.cho` `keyed`, `keyed_list`, `sub_run_by`,
`scalar`, `put_const`, `type_name`, `in_list`; `src/corr.cho` `rewrite`, `candidate`; `src/drive.cho` `prepare_text`; `src/execs.cho` `quiet`,
`quiet_call`, `join_load`; `src/eval.cho` `scalar_fn`, `text_fn`, `bytes_fn`; `src/regex.cho`; `src/parse.cho` the operators and their
precedence; `src/lower.cho` the `~` call). Sizes at c9ef243: `src/lower.cho` 1,989 lines, `src/exec.cho` 1,980, `src/eval.cho` 1,974,
`src/parse.cho` 1,961, `src/execs.cho` 1,884, `src/pass.cho` 1,333, `src/subq.cho` 1,514, `src/regex.cho` 425.

- A subquery is computed before its statement and written into the statement's text (6ci, 6ck, 6cl), or joined to a SELECT as a table of the
  room (6do), where `src/pass.cho` refuses. 6ci takes an EXISTS whose correlations are `inner column = outer column`; anything else in a write is
  refused `subquery`; in a SELECT it goes to 6do's room, joined with the correlation as its ON, which must be quiet (6k).
- A statement of one table is not held to 6k's rule: every row of it is computed, as PostgreSQL's scan computes it.

**1. A correlated EXISTS or `in` whose correlation is no equality of columns: its inner rows written into the statement, after a nested loop
that finds any error (choice).** Where 6ci does not take an `exists (...)` and 6ck does not take an `x [not] in (select ...)`:

- *The shape taken.* The subquery is `select <items> from T [[as] a] where C`: one table `T` (stored, a temporary table, or another of the room),
  nothing after its WHERE (no GROUP BY, HAVING, ORDER BY, LIMIT, UNION); for `in`, one item `y` that names `T` alone, and `x` a column. It stands in
  a *frame*, the SELECT, UPDATE or DELETE whose clause holds it (the statement, a subquery's SELECT, a derived table's, an `insert ... select`'s
  SELECT), whose FROM (the table of an UPDATE or a DELETE) is **one table** with or without an alias.
- *Its parts.* `C` is cut at its ANDs; a conjunct that lowers over `T` alone is *own*, every other a *correlation* (at least one). In a correlation,
  each name of a column that lowers over `T` alone (`t.k`, or a bare name `T` has: the nearest scope first, as SQL's) is an *inner column*; at most 16.
- *The rows.* `R` = `select distinct <the inner columns> from T` (every row of `T`); `D` = the same with `where <the own conjuncts>` (and `y` among
  its items, for `in`). Each at most **64 rows**; past that a write is refused `engine-too-big`, and a SELECT is left to 6do's room as before.
- *The nested loop (the probe).* Each correlation, its inner columns written as each row of `R`'s values (`('v'::type)`, `null::type` for a null),
  is computed over **every row of the frame's table** by the engine's own statements, `select count((c')), count((c'')), ... from <the frame's
  FROM>`, in parts of at most 4 KiB and 200 items. An error among them refuses the statement `engine-order-dependent`. Why: PostgreSQL computes a
  correlation only for an outer row that reaches the subquery (after the conjuncts its planner puts first) and only for the inner rows its scan
  meets before one matches, in an order that is its plan's; every such pair is a row of the frame's table and a row of `T`, and the probe computes
  them all. If none raises, no order of PostgreSQL's raises there; if one does, which statement raises is PostgreSQL's plan's (6do 5's rule).
- *The place.* For EXISTS, `(<d1> or <d2> or ...)` over the rows of `D`, each `<dj>` = `(coalesce((c1j), false) and coalesce((c2j), false) ...)`,
  the correlations with the inner columns written as row `j`'s values; `(false)` if `D` has no row. A NOT before it stays. For `x in (...)`,
  `(<d1> or ...)` with `<dj>` = `(coalesce((c1j), false) and ... and (x) = <yj>)`, `(false)` for no row, and `not` before it for NOT IN.
- *Why it is exact.* EXISTS is true if a row of `T` meets every conjunct, never null; `D` holds every row that meets the own conjuncts, as the
  values the correlations read (rows that read alike give one disjunct: an OR does not count); a correlation is a function of the outer row and
  of those values. `in` is PostgreSQL's three values: true if a row of the subquery equals `x`, else null if one compares as null, else false;
  `coalesce(c, false) and x = yj` is false for a row the subquery does not give, and `x = yj` for one it gives.
- *Where it may stand.* Anywhere a value stands in its frame (WHERE, an item, ORDER BY, a SET, a RETURNING): it is an expression of the frame's
  row. A frame of a join or a comma is not taken (the probe would have to follow PostgreSQL's pushing down of conditions; 6do's room stays).
- *Order of the forms.* 6ci first (keyed), then this, then 6do's room (a SELECT). So what 6ci answers is unchanged; a SELECT 6do answered with a
  quiet ON and an inner table of at most 64 rows is answered by this form now, with the same rows.
- *Errors computing `R` or `D`* (an own conjunct that raises): refused `engine-order-dependent` (6do 5).
- *Recorded and held to the token as 6ci's* (6co): `R`, `D` and the probes are reads of `T` and of the frame's table, kept as the statement's reads;
  the statement is recorded as written again. No IR, spec or verifier change.
- *Cost, said plainly.* The probe computes each correlation for every row of the frame's table and of `R` (at most 64 times the table's rows),
  whatever the statement's own WHERE would keep; `T` is read twice and the frame's table once for each part of the probe.
- *Not built (open).* A correlated scalar subquery whose correlation is no key (6do 9, `subquery` as before); a subquery over a join, or with
  GROUP BY, ORDER BY, LIMIT or UNION; a frame of more than one table; an `in` whose left side is no column; an inner column of a type no constant
  is written for (`subq.type_name`).

**2. A pattern, a `substr` and a `repeat` in a join's conditions are quiet (choice).** 6k's list gains:

- `~`, `!~`, `~*`, `!~*` whose pattern is a string literal that the engine's subset compiles (6by): it raises nothing for any row (the pattern is
  read before a row, and a text past the matcher's 65,535 characters is refused, never an error). A pattern outside the subset stays refused.
- `like`, `ilike`, `not like`, `not ilike` whose pattern is a string literal that does not end in a lone backslash (the one error of a pattern).
- `substr(x, <integer literal>)` and `substr(x, <integer literal>, <integer literal not negative>)` (its one error is a negative length, 22011).
  *(Widened while building, see "As built": a start of any quiet expression, since no start raises; the count still a literal not below 0.)*
- `repeat(x, n)`: PostgreSQL raises only past 1 GB (54000); the engine refuses long before (4 below).
- A pattern that is a column, a parameter, a cast or an expression, and `substr` of anything else, stay not quiet: refused `engine-unsupported` in a
  join, as before (a column's pattern may be one PostgreSQL rejects, for rows the engine's plan does not meet).
- *Siblings left (open), each refused as before in a join:* a cast from a text, `chr`, `decode`, `to_char`, `split_part` with a field that is no
  literal, arithmetic (overflow).

**3. `~*` and `!~*` (choice).** PostgreSQL's `texticregexeq` and `texticregexne`: the parser reads them as `~` (the same precedence), the lowering
writes the call. The pattern is 6by's subset; a character, and a bracket expression, take a character if they take it or the same ASCII letter in
the other case (PostgreSQL's in `lc_ctype 'C'`: letters beyond ASCII keep their case). In a SELECT, a WHERE, a join (2) and anywhere `~` is.

**4. `repeat(text, integer)` (choice).** PostgreSQL's: a count of 0 or less is the empty text; a null is null; a count that is a `bigint`, or a first
argument that is no text, is `42883`. A result past the room the evaluator has for a value (the arena of 256 KiB, less what the statement uses)
is refused `engine-too-big` (PostgreSQL answers up to 1 GB, and raises `54000` past it).

**Gate, written before the code.**
1. *The differential* (`ENGINE_CHECK_ONLY=nested PG_E2E_PORT=5594 python3 tests/engine_check.py build/enginecheck`; the lists in a new
   `tests/engine_nested.py`). `NESTFIXED`, each PostgreSQL 16's answer, none refused: the transaction of 1a with a temporary table (and two
   EXISTS over two temporary tables, OR'd with a plain conjunct, then the rows left read; committed), the same over ordinary tables; SELECT, UPDATE
   and DELETE with a correlation by `=` of expressions, `<`, `<>`, `like`, `ilike`, `~`, `is not distinct from`; nulls in the inner and the outer
   columns; an empty inner table; NOT EXISTS; own conjuncts beside; a parameter in a correlation; among the items and in ORDER BY; in a scalar
   subquery's frame and a derived table's; `in` and `not in` with nulls on each side; 2's forms in a join's WHERE, an ON, a left and a comma join;
   `~*` and `!~*` over letters, brackets, classes and letters beyond ASCII; `repeat` with each count, nulls, a parameter, in a WHERE and an UPDATE,
   `42883` for a `bigint` count and an integer text. `NESTUNSUP`, refused with its tag beside PostgreSQL's answer: an inner table past 64 rows in
   a DELETE (`engine-too-big`); a correlation that raises for a pair PostgreSQL does not reach (`engine-order-dependent`); a frame of a join with a
   correlation that is not quiet (`engine-unsupported`); a correlated scalar subquery (`subquery`); a pattern that is a column, a parameter, or a
   LIKE pattern ending in a backslash, in a join (`engine-unsupported`; `22025` for the last); `repeat` past the arena (`engine-too-big`).
2. *Random patterns* (`tests/regex_check.py`): every pattern with `~*` and `!~*` too, over the same texts, and the fixed ones in a join's WHERE.
3. *Long and deep* (`engine_nested.nest_long`): an inner table of 1, 2, 32, 64 and 65 rows; 1 to 16 inner columns and a 17th; 1 to 30 correlated
   EXISTS OR'd in one WHERE; an EXISTS of this form inside 1 to 8 nested frames; `repeat` up to the arena and past it; a pattern of 64 atoms under
   `~*`; each answered or refused with a tag (none `engine-malformed`), the program going on.
4. *Through the server* (`tests/engine_corr.py`): the transaction of 1a by the simple protocol (one Query of several statements too) and by the
   extended protocol, beside PostgreSQL's answers and rows.
5. *The histories*: seeds 1 to 3, the refused counts against the gate before; any statement whose outcome moves is written down.
6. *Mutants*, one or more per change, labelled `nest:` and judged by `ENGINE_CHECK_ONLY=nested`; then the older mutants of the files touched
   (`src/pass.cho`, `src/subq.cho`, `src/execs.cho`, `src/eval.cho`, `src/regex.cho`, `src/parse.cho`, `src/lower.cho`) and `corr:` (1 moves
   statements from 6do's room), each judged by its own part.

**As built** (5 Dec 2026). 1 to 4 are built. Commits: the design (881fe4d), the gate before the code (0f9c444, which fails at c9ef243), the code with
this section. Every count below is measured with the commands of the gate, against PostgreSQL 16.15 (`sh scripts/pg_throwaway.sh start 5594`). Sizes:
`src/eval.cho` 1,993 lines, `src/lower.cho` 1,993, `src/parse.cho` 1,976, `src/execs.cho` 1,950, `src/corr.cho` 1,616, `src/subq.cho` 1,547,
`src/pass.cho` 1,364, `src/bytefn.cho` 888, `src/regex.cho` 449; the new file `src/spell.cho` 558; no source file over 2,000.

*Each item, as built.*

| | the item | the engine now |
|---|---|---|
| 1 | a correlated EXISTS, NOT EXISTS, `x [not] in` whose correlation is no equality of columns | answered in a SELECT, an UPDATE and a DELETE of one table (the transaction of 1a with two temporary tables OR'd, committed; by the test program and the server, both protocols), with `=` of expressions, `<`, `<>`, `like`, `ilike`, `~`, nulls on either side, an empty inner table, own conjuncts, a parameter cast, among the items and in ORDER BY, in a scalar subquery's and a derived table's frame; an inner table past 64 rows in a write `engine-too-big`; a correlation that raises for a pair `engine-order-dependent` |
| 2 | a pattern, `substr` and `repeat` in a join | answered in a WHERE, an ON, a left and a comma join: `~`, `!~`, `~*`, `!~*` of a literal of the subset (56 patterns of `tests/regex_check.py` in a WHERE and in a left join's ON), `like`, `ilike` and their NOT of a literal, `substr` with a literal count not below 0, `repeat`; a pattern that is a column or a parameter, a LIKE pattern ending in a backslash, a count that is a column, refused `engine-unsupported` as before |
| 3 | `~*`, `!~*` | answered wherever `~` is: ASCII letters folded, letters beyond ASCII kept, a bracket and a class of either case; 456 patterns of `tests/regex_check.py` with all four operators |
| 4 | `repeat(text, integer)` | answered; a count of 0 or less the empty text, nulls null, a `bigint` count and an integer first argument `42883`; past the arena `engine-too-big` |

*Departures from the design, decided while building.*
- *1: what is left to the forms after it.* `spell` declines (the statement goes on to 6do's room for a SELECT, `subquery` for a write, as before) for a
  subquery with another SELECT inside it, for a parameter with no cast (`$1` alone: its type is the frame's to infer, and the probe would give it
  another; corr answers the one in the gate), and for an inner table past 64 rows in a SELECT. A frame of a comma (`from nu n, tq a`) is refused
  `subquery` (6do's room does not take it either).
- *1: ORDER BY is a place of a value* for every text form (`subq.value_place` reads `by`), so 6ci's and this form's EXISTS in an ORDER BY are written
  there; one statement of the seed-2 history moves with it (below).
- *2: `substr`'s start* is quiet whatever it is (the walker still holds the expression to 6k's rule): no start raises in PostgreSQL 16.15, one past
  the text, before it, or with a count past the integers being the empty text or the rest (measured, `engine_nested`'s `substr(path, -2147483647, 2)`,
  `substr(path, 2147483647, 2147483647)`; a `bigint` start `42883` on both sides). The count is still a literal not below 0.
- *The gate, adjusted where it was wrong, each said beside it in `tests/engine_nested.py`:* the engine's parser does not read `is not distinct from`,
  so the gate writes `a = b or a is null and b is null`; its tables are named `nta`, `ntb`, `ntk`, `ntg` (the histories' `ta` and `tb` met them in one
  database) and no column is named `x` (the harness reads PostgreSQL's written rows as `to_jsonb(x)`); three statements of an aggregate's EXISTS and one
  of an untyped parameter moved to the refusals (bugs, below); an OR'd form, a frame of a comma, an inner table of 70 rows in a SELECT, two `in`s over a
  join and the `substr` of a column's start added.

*Bugs found while building, each fixed with a test.*
- *An OR cut at its ANDs* (6do, C265): a subquery's WHERE `a or b and c` was cut into the conjuncts `a or b` and `c`, and `c` kept as a filter of
  the room: `select id from node n where exists (select 1 from pbig t where n.path = t.name or n.path is null and t.name is null)` answered 1 row
  of PostgreSQL's 2 at c9ef243. `subq.conjuncts` takes a WHERE with an OR at its own depth as one conjunct now.
- *An EXISTS of an aggregate* (6ci, C234; 6do, C265): `exists (select count(*) from pfq t where t.name = n.path)` is true for every row (an
  aggregate gives a row over none), and 6ci wrote it as `n.path in (values ...)`: `UPDATE 1` where PostgreSQL says `UPDATE 3`, and 6do's room
  `1` where PostgreSQL counts `3`. Each now asks `subq.no_row_over_none` (the items computed over `where false` give no row) and refuses `subquery`
  where they give one.
- *`substr` with an end before the first character* (6cc, C228): `substr('xyz', -3, 2)` was all of the text, PostgreSQL's the empty text (the
  end, `from + count`, was read as "to the end" when below 0). `bytefn.substr_at` returns the empty text for any end at or before 1, and
  `tests/bytefn_check.py` has three such expressions (34 disagreements at c9ef243).

- *`~*` written back as `not in`* (found by the gate's parser cases, in this build before its commit): `lex.op_text` had no text for the parser's
  new codes 28 and 29, and `parse.render`, by which the proxy's guard writes the statements it sends on, wrote `a ~* b` as `a not in b`. Both
  are written now; `tools/gen_parse.py`'s cases `a ~* b` and `a !~* b`, refused `unsupported-operator` before, are four cases parsed and
  rendered (with `||`, `+` and `=` around them).

*Older checks moved, each answered now and agreeing with PostgreSQL:* `md5(repeat('a', 3))` from `FUNCUNSUP` to `FUNCFIXED` and two EXISTS of
`UNSUP` to `UNSUPNOW` (`tests/engine_check.py`); `l.p = o.p + 0` from 6dp's refusals to its answers (`tests/engine_shapes.py`).

*The differential* (`ENGINE_CHECK_ONLY=nested`): 93 statements as PostgreSQL 16.15 answers them (61 of rows, 18 of changes, 16 of facts, 12 of DDL,
2 errors); 16 refused on purpose, each beside PostgreSQL's answer. *The long and deep forms* (gate 3): 37, 25 answered, 5 `engine-too-big`, 3
`engine-unsupported`, 4 `subquery`; none `engine-malformed`, the program going on. *Through the server* (gate 4): `tests/engine_corr.py` passes.
*The histories* (gate 5): PostgreSQL answers 60, 71 and 63 that the engine refuses (60, 72 and 63 before); the one that moves, in seed 2, is
`select (select count(*) from ta), ... group by (select count(*) from ta), ...`, answered now that `by` is a place of a value, as PostgreSQL answers it.

*Mutants.* New: 39 of the engine labelled `nest:` (judged by `ENGINE_CHECK_ONLY=nested`) and 3 labelled `nestrx:` (judged by
`tests/regex_check.py`), all 42 killed (`MUTANT_ONLY=nest`, each by a statement of the part it breaks). Two of the parser labelled `parse:` (`~*` and `!~*` written back otherwise), judged by
its cases: the `parse` group, 76, all killed. No server code changed, so no `wire` mutant.
Older mutants whose text this section moved, re-anchored and killed: 12 (`in:` 2, `regex:` 1, `join:` 1, `shape:` 5, `parse:` 3); `nest: an OR is
cut at its ANDs` points at `subq.conjuncts`. The rest are run by the gate (`scripts/check.sh checks`).

*Open.* A correlated scalar subquery whose correlation is no key; a subquery over a join, or with GROUP BY, ORDER BY, LIMIT or UNION; a frame of more
than one table; an `in` whose left side is no column; an inner table past 64 rows in a write; an EXISTS of an aggregate; `is [not] distinct from`;
in a join, a cast from a text, `chr`, `decode`, `to_char`, `split_part` with a field that is no literal, arithmetic, a pattern or a `substr` count
that is a column or a parameter.

## 6dt. A read-only catalogue: `information_schema.tables` and `information_schema.columns` (design, written before the code)

**Why.** A client's test suite asks the database about its own schema: whether a table is there, which columns it has, of which types, which may
be null. On PostgreSQL that is `information_schema`; on the engine at 2417f2c each such statement is refused, so the checks that ask it fail.
Every name below is this repository's own invention (`gadget`, `widget_part`), and each construct is measured with `build/enginecheck` at 2417f2c
beside PostgreSQL 16.15 (`sh scripts/pg_throwaway.sh start 5594`, a database `encoding 'UTF8' lc_collate 'C' lc_ctype 'C'`, as superuser).

*What each is, measured at 2417f2c:*

| | the construct | PostgreSQL 16.15 | the engine at 2417f2c |
|---|---|---|---|
| 1 | `select count(*) from information_schema.tables where table_schema = 'public' and table_name like '%widget%'` | the count | refused `unknown-construct` (a schema before a table's name) |
| 2 | `select count(*) from information_schema.columns where column_name like '%widget%'`; `... where table_name = 'gadget' and column_name ~ 'size\|weight\|count'` | the counts | refused `unknown-construct` |
| 3 | `select column_name, data_type, is_nullable from information_schema.columns where table_name = 'gadget' order by ordinal_position` | the rows | refused `unknown-construct` |
| 4 | `select table_name from information_schema.tables where table_schema = 'public' order by 1` | the rows | refused `unknown-construct` |
| 5 | `select exists (select 1 from information_schema.tables where table_name = 'gadget')` | `t` | refused `subquery` |
| 6 | `select count(*) from pg_class`; `pg_catalog.pg_class`; `information_schema.schemata` | counts | `unknown-table`; `unknown-construct`; `unknown-construct` |
| 7 | `insert into information_schema.tables ...`, `update ... columns`, `delete from ... tables`; `truncate`, `drop table`, `alter table` of one | `55000` (a view that is not automatically updatable); `42809` | `unknown-construct` |

*Measured on PostgreSQL 16.15 here* (each a statement of the gate below):

- *The rows.* `information_schema.tables` lists every relation the role may see: the 4 tables of `public` and 209 of PostgreSQL's own (140 in
  `pg_catalog`, 69 in `information_schema`, as superuser; a role that is not sees fewer); `select count(*) from information_schema.tables` is 213,
  `... columns` 2,084 (2,055 of PostgreSQL's own, of 1,166 distinct names). No sequence and no index is a row. A temporary table is a row of the schema
  `pg_temp_N` (N the backend's: `pg_temp_3` here), `table_type` `LOCAL TEMPORARY`, its columns rows of `columns`.
- *`tables`, for a table of `public`*: `table_catalog` the database's name, `table_schema` `public`, `table_name`, `table_type` `BASE TABLE`,
  `self_referencing_column_name`, `reference_generation`, `user_defined_type_catalog`, `_schema`, `_name` null, `is_insertable_into` `YES`,
  `is_typed` `NO`, `commit_action` null.
- *`columns`, for a column of the engine's types*: `ordinal_position` from 1; `is_nullable` `NO` for NOT NULL, a key's column (also after its
  constraint is dropped), a `serial` and an identity column, else `YES`; `data_type` `bigint`, `integer`, `smallint`, `boolean`, `text`, `bytea`,
  `timestamp without time zone`, `timestamp with time zone`, `udt_name` `int8`, `int4`, `int2`, `bool`, `text`, `bytea`, `timestamp`,
  `timestamptz`, `udt_schema` `pg_catalog`; `character_maximum_length` null; `character_octet_length` 1073741824 for a `text`, else null;
  `numeric_precision` 64, 32, 16, `numeric_precision_radix` 2, `numeric_scale` 0 for the integers, else null; `datetime_precision` 6 for the times;
  `interval_type`, `interval_precision`, the character set's, collation's, domain's and scope's columns and `maximum_cardinality` null;
  `dtd_identifier` the position as text; `is_self_referencing` `NO`; `is_updatable` `YES`; `is_generated` `ALWAYS` for a generated column, else
  `NEVER`; `identity_cycle` `NO`; `is_identity` `YES` for `generated always as identity` (and `identity_generation` `ALWAYS`, `identity_start` `1`,
  `identity_increment` `1`, `identity_maximum` the type's largest, `identity_minimum` `1`), `NO` for a `serial` and every other column (the identity's
  columns null).
- *`column_default`* is the default as PostgreSQL writes its stored expression (`pg_get_expr`), so it depends on how the default was written,
  not only on its value: none, null; `now()`; an `integer` column's `5` or `'5'` is `5`, `-1` is `'-1'::integer`; a `bigint` or `smallint`
  column's `5` is `5` but its `'5'` is `'5'::bigint` (`'5'::smallint`), `3000000000` is `'3000000000'::bigint`; a `text` column's `'x'` is `'x'::text`
  (a quote doubled, a backslash as it is) but its `5` is `5` and its `true` `true`; a boolean's `true`, `'yes'` are `true`; a time's literal is the
  value's text as a literal of its type (`'2020-01-01 00:00:00'::timestamp without time zone`; a `timestamptz` in the session's zone, `+00` in UTC); a
  `serial` is `nextval('<table>_<column>_seq'::regclass)`; an identity and a generated column null.
- *Types*: the columns are of PostgreSQL's domains, sent as their base types: `sql_identifier` as `name` (19: `table_schema`, `table_name`,
  `column_name`, `udt_schema`, `udt_name`, `dtd_identifier`, and the others named `..._schema`, `..._name`), `character_data` and `yes_or_no` as
  `character varying` (1043), `cardinal_number` as `integer` (23). `coalesce(table_name, 'x')`, `nullif`, `greatest`, a CASE that gives one, a
  scalar subquery whose item is one, a derived table's column and a UNION with `'b'` are `name` too; `table_name || ''`, `upper`, `min`, `max`,
  `string_agg` and `::text` are `text`. `table_name = $1` types `$1` `name`. A `name` compares and sorts as the bytes (collation `C`).
- *Writes*: INSERT, UPDATE and DELETE are `55000`; TRUNCATE, DROP TABLE and ALTER TABLE `42809`.

**What the engine has to work with** (read: `src/front.cho` `rewrite`, `names`, `series`; `src/vtab.cho`; `src/tables.cho` `schema_text`,
`entry_ok`, the marks; `src/execc.cho` `column_defs`; `src/eval.cho` `step` tag 0; `src/execs.cho` and `src/execd.cho` where an item's type is
set; `src/answer.cho` `oid`; `src/subq.cho` `scalar`, `type_name`; `src/spell.cho` `probe`). Sizes at 2417f2c: `src/eval.cho` 1,993 lines,
`src/front.cho` 716, `src/row.cho` 593, `src/answer.cho` 270.

- 6dr's `generate_series` is computed in `prepare` into a table of the room and written `"#dN" alias` where it stands; a catalogue is the same
  shape: a table computed before the statement, read wherever a table is.
- A table's entry holds its definition (names, types, the key) and each column's marks: NOT NULL, a default (its value, after the column's
  type took it: not how it was written), a range, an identity (`serial` and `generated always as identity` give one mark), `now()`, generated.
- The room's column types are the stored tables' (1 to 8); an answer's type is its first value's type in the evaluator (`p_itype`), and
  `answer.oid` sends it.

**1. Two views, computed into the room (choice).** `information_schema.tables` and `information_schema.columns` (the schema and the view's name
in any case, quoted or not) where a table is read (after FROM, JOIN, a comma of a FROM): computed in `prepare` (a new file, `src/isch.cho`) into a
table of the room, and written `"#dN" <alias>` (the view's name when it has none). So they are read wherever 6dr's series is: a SELECT, a join with
a table or with each other, a derived table, `in`, EXISTS, a scalar subquery, a CTE, a UNION's part, a temporary table made by a SELECT.
- *Rows*: one for each table of the branch, and one for each column of it; `table_schema` `public`, the rest as measured above.
- *Columns built*: every column above but the database's name, which the engine does not have (`current_database()` is refused): `table_catalog`,
  `user_defined_type_catalog` and, of `columns`, `udt_catalog`, `character_set_catalog`, `collation_catalog`, `domain_catalog`, `scope_catalog`
  (also: a definition of the room holds 800 bytes, and the 44 columns' names need 835).
- *A value the engine cannot know*: `column_default` of an identity column (it cannot tell `serial` from an identity), of a `bigint` or
  `smallint` column whose default is an integer of `integer`'s range, of a `text` column whose default could be the text of a number or a boolean
  written bare; `is_identity` and `identity_*` of an identity column; `generation_expression` of a generated column. The room holds a null there,
  and the view is marked as not knowing that column.
- *Refused `catalog-column`*: a statement that names (anywhere, as a word) a column not built, or one the view does not know for a row it holds;
  a `*` or `alias.*` among the items of a frame that reads a view directly.

**2. PostgreSQL's own rows (choice: answered only where no such row can reach the answer).** The engine has PostgreSQL 16.15's own relations and
columns as a superuser sees them (209 and 2,055, measured; a new file of names, `src/pgnames.cho`). For each view a statement reads, in its frame
(the SELECT whose FROM holds it):
- the frame's WHERE is cut at its ANDs; a conjunct is *usable* if every column it names is the view's `table_schema`, `table_name` or (for
  `columns`) `column_name` (bare where the frame reads one table, else by the view's alias), with no subquery in it;
- *the probe*: `select count(*) from "#dP" <alias> where (<the usable conjuncts>)`, `"#dP"` a table of the room holding PostgreSQL's own rows of
  that view (those three columns, of the view's types), computed by the engine's own statement and dropped after it;
- answered if the count is 0 (each of PostgreSQL's rows fails a conjunct of the WHERE, so none is in the frame's rows); refused
  `catalog-system` if it is not, if no conjunct is usable, or if the probe raises.
- *Also `catalog-system`*: a view in a frame with an outer join (`left`, `right`, `full`: a row of PostgreSQL's matched in the ON would take away
  the null-extended row the engine would give), or where no SELECT holds it.
- So `table_schema = 'public'` answers anything; `table_name = 'gadget'` answers unless PostgreSQL has a relation of that name; `column_name like
  '%widget%'` answers unless one of its 1,166 column names matches. A role that sees fewer of PostgreSQL's rows sees no row of them pass either.

**3. Types (choice).** Two types of the room only, `name` (18, sent as 19) and `character varying` (19, sent as 1043), never a stored table's
(`tables.entry_ok` refuses them); `cardinal_number` columns are `integer`. A value of either is a text to every operator and function (the
evaluator reads the column as a `text`). An item that is the column itself is answered with the column's type, and a derived table or a
temporary table made of it keeps it. An item whose PostgreSQL type follows such a column's (`coalesce`, `nullif`, `greatest`, `least`, a CASE)
is refused `catalog-type`. A scalar subquery, an `in`'s list and `insert ... select` write values as constants of their type (6ci, 6dk) and have
none for these (refused as they refuse an unknown type) *(corrected in place when built: an `in`'s list of one is answered, its values compared as
texts, as PostgreSQL compares a `name` with a `text`, PostgreSQL's rows on 2 statements of the gate; the scalar subquery is refused `subquery`,
`insert ... select` `engine-unsupported`)*; a UNION of one with a text is refused (6dj: its parts' columns of one type; the tag is `cannot-lower`,
measured). `||`, a function, a comparison and an aggregate give their own types, PostgreSQL's (`text`, `boolean`, `bigint`). *(A Describe of a
statement says `text` (25) for a parameter compared with such a column, as for every parameter whose type the statement does not write (6dq 1);
PostgreSQL says `name` (19). Found by gate 3, which expected 19, and written down there.)*

**4. A connection's temporary tables (choice).** While the connection holds one, a statement that reads a view is refused `catalog-temporary`:
PostgreSQL lists it under a schema whose number is its backend's.

**5. Everything else of the catalogue (choice).** Refused `catalog-relation`: any other relation of `information_schema` (67 of the 69 that
PostgreSQL 16 lists: `schemata`, `views`, `table_constraints`, `key_column_usage`, `referential_constraints`, `check_constraints`, `sequences`,
`routines`, ...), any of `pg_catalog` qualified, and any of the 140 names of `pg_catalog`'s relations bare where a table is read (PostgreSQL's
search path reads `pg_class` as `pg_catalog.pg_class` before a table of `public`). Refused `catalog-write`: an INSERT, UPDATE, DELETE, TRUNCATE,
DROP TABLE or ALTER TABLE of a relation of either schema, or of a bare name of `pg_catalog` (PostgreSQL: `55000`, `42809`).

**6. Where, and what is recorded (choice).** In `prepare` (so not in a transaction read AS OF, nor in a failed one, refused or `25P02` as
before). A view is no stored table: a statement that reads only views is held to the token and recorded as one that reads no stored table (6dj's
`vtab.shape`); one that also reads tables, as what it reads of them. *Open*: a token that may read only some tables does not hide the others'
names and columns from the catalogue.

**7. A pattern of branches (choice, written when the build found it).** The typical use `column_name ~ 'size|weight|count'` is an
alternation, which 6by's subset refuses (`select 'size' ~ 'size\|weight'` is refused `engine-unsupported` at 2417f2c, over any row); so
the probe of it, and the statement, would be refused. An alternation at the top of a pattern (not in a group, which stays refused) is read as
PostgreSQL reads it, binding least: the text matches if any branch does, each branch a pattern of the subset with its own anchors, every branch
compiled whatever the row (src/regex.cho `search`); `|` inside a bracket expression or after `\` is a character; an empty branch is refused.
Held to PostgreSQL by tests/regex_check.py (a quarter of its random patterns of branches, ten fixed ones, and `a|`, `|a`, `a||b`, `a|(b)`
refused).

**8. The work of a join's nested loop (choice, written when the build found it).** Gate 3 found the server answering nothing for more than its
client's 20 seconds: by the extended protocol, after the long forms' 300 tables, `select count(*) from information_schema.tables t0, ... t3 where
t0.table_schema = 'public' and t0.table_name = 'wide' and ...` (four views of 303 rows) is 6k's nested loop over 303^4 sets of rows, its WHERE
computed for each. It is no fault of the views: at 2417f2c's loop, three derived tables of 303 rows each joined by a comma (`(select id from m) a0,
(select id from m) a1, (select id from m) a2 where a0.id = 1 and ...`) took 15.3 s to answer, four more than 20 s (measured through the server). So
the loop counts its work, from 0 for each statement: for each row it binds of a table after the first, 2 and a quarter of the row's bytes; for each
set of rows the statement's WHERE is computed over, half the statement's bytes (the WHERE's cost is the loop's cost where a comma joins, and grows
with the WHERE). Past 2^28 the statement is refused `engine-too-big` (`src/execs.cho` `max_work`), which every client of the engine already handles.
What it costs: a join a client used to wait for is now refused; measured below (as built).

**Bounds.** A view's table takes one of the room's 16 tables and a row a table or a column; the probe's table (209 or 2,055 rows) is made and
dropped for each view. Past the room: `engine-too-big`.

**Not built (open).** `table_catalog` and the other `..._catalog` columns; `column_default` where it depends on how a default was written, and the
identity's columns of an identity; `generation_expression`; a temporary table's rows; PostgreSQL's own rows (a statement they could reach is
refused); every other view and table of the catalogue; `current_database()`, `current_schema()`, `pg_typeof`.

**Gate, written before the code.**
1. *The differential* (`ENGINE_CHECK_ONLY=catalog PG_E2E_PORT=5594 python3 tests/engine_check.py build/enginecheck`; the lists in a new
   `tests/engine_catalog.py`, PostgreSQL's side in a database of its own whose `public` holds the engine's tables). `CATFIXED`, each PostgreSQL 16's
   answer with its column types, none refused: the typical uses above; each column built, over a table of each type with each kind of default and
   of NOT NULL, a key of two columns, a `serial`, a table renamed, a column added, a table dropped; the views joined with each other and with a
   table; in a derived table, an `in`, EXISTS, a scalar subquery of a count, a CTE, a UNION's part; GROUP BY and ORDER BY; `upper`, `||`, `min`,
   `string_agg`, `::text`; the names written in capitals and quoted; a parameter (`$1` typed as `name`). `CATUNSUP`, each refused with its tag
   beside PostgreSQL's answer: no usable conjunct, `table_schema <> 'public'`, `table_name like 'pg_%'`, `column_name = 'oid'`, a left join
   (`catalog-system`); `*`, `table_catalog`, `column_default` of a `bigint` default, `is_identity` beside an identity, `generation_expression`
   (`catalog-column`); `coalesce(table_name, 'x')`, a CASE (`catalog-type`); a view read while a temporary table is held (`catalog-temporary`);
   `pg_class`, `pg_catalog.pg_class`, `information_schema.schemata` (`catalog-relation`); the six writes (`catalog-write`). And the file of names
   is PostgreSQL 16's: its rows equal what `information_schema` lists of `pg_catalog` and `information_schema` (on 16; a note on another version).
2. *Long and deep* (`engine_catalog.cat_long`): 0, 1, 300 tables; a table of 64 columns; a view read 1 to 16 times in one statement; 1 to 40
   conjuncts; a view 1 to 8 frames down; each answered or refused with a tag (none `engine-malformed`), the program going on.
3. *Through the server* (`tests/engine_corr.py`): typical uses by the simple and the extended protocol, the RowDescription's types (19, 1043,
   23, 20) beside PostgreSQL's, a parameter's described type.
4. *The histories*: seeds 1 to 3, the refused counts against the gate before; any statement whose outcome moves is written down.
5. *Mutants*, one or more per change, labelled `cat:` and judged by `ENGINE_CHECK_ONLY=catalog` (the server's by `tests/engine_corr.py`); then the
   older mutants of the files touched, each judged by its own part.

**As built** (5 Dec 2026). 1 to 8 are built. Commits: the design (d517aea), the gate before the code (f575bda, which fails at 2417f2c), the code with
this section. Every count below is measured with the commands of the gate, against PostgreSQL 16.15 (`sh scripts/pg_throwaway.sh start 5594`). Sizes:
`src/eval.cho` 1,988 lines, `src/execs.cho` 1,970, `src/front.cho` 730, `src/row.cho` 618, `src/regex.cho` 552, `src/answer.cho` 284; the new files
`src/isch.cho` 1,314, `src/otype.cho` 109 and `src/pgnames.cho` 11 (one line of PostgreSQL's names, written by `tools/gen_pgnames.py`, which
`--check` holds to a server); no source file over 2,000.

*Each item, as built.*

| | the item | the engine now |
|---|---|---|
| 1 | `information_schema.tables`, `information_schema.columns` | answered wherever a table is read: a SELECT, a join with a table and with each other, a derived table, `in`, EXISTS, a CTE, a temporary table made by a SELECT; 38 columns of `columns` (a definition of 722 bytes), 10 of `tables` |
| 2 | PostgreSQL's own rows | the probe over 209 relations and 2,055 columns (`src/pgnames.cho`, equal to what PostgreSQL 16.15 lists); refused `catalog-system` where a row of them could reach the answer, an outer join, no WHERE |
| 3 | the types | `name` (19, `typlen` 64) and `character varying` (1043) in the RowDescription, as PostgreSQL's; `coalesce`, `nullif`, `greatest`, `least`, a CASE of one refused `catalog-type` |
| 4 | a temporary table held | `catalog-temporary` |
| 5 | the rest of the catalogue, writes | `catalog-relation`; `catalog-write` (PostgreSQL's `55000`, `42809`) |
| 6 | where | in `front.body`, after FILTER and before the names; a write in `front.rewrite` |
| 7 | a pattern of branches | answered (`regex.search`, `regex.check`) |
| 8 | the nested loop's work | `engine-too-big` past 2^28 (`execs.max_work`) |

*Departures from the design, decided while building.*
- *3, an `in`'s list* is answered (corrected in place above); a scalar subquery is refused `subquery`, `insert ... select` `engine-unsupported`, a
  UNION with a text `cannot-lower`.
- *3, Describe*: a parameter compared with a view's column is described as `text` (25), PostgreSQL's `name` (19), as for every parameter the statement
  does not type (6dq 1); the gate expected 19 and now says 25 beside PostgreSQL's 19 (`tests/engine_corr.py`).
- *7 and 8* were not in the design: each was found by the gate and written above before its code.
- *What a refusal names*: a statement that names a column of a view the row does not know (a `serial`'s `column_default`) is refused
  `catalog-column` whichever view comes after it in the statement (the marks of every view read are joined).
- *Retired as written*: the design's 6dt 3 kept `storage_tag` for the two types; no stored table can have one (`tables.entry_ok`), so `row.storage_tag`
  is as it was, and its mutant (`a view's value is stored as an integer`, which survived) is gone with it.

*Bugs found while building, each fixed with a test.*
- *The server stopped answering* (gate 3): four views of 301 rows joined by a comma, after 300 tables, ran past the client's 20 s; three derived tables of
  303 rows took 15.3 s at 2417f2c, four more than 20 s. Decision 8, measured through the server now: three or four derived tables of 303 rows refused
  in 2.2 and 2.7 s; 3, 4 and 8 views of 301 rows in 3.3 to 4.8 s; two stored tables joined by `on b.id = a.id` answered at 7,300 rows each (6.6 s),
  refused at 7,400 (8.6 s). The test program holds the long forms to 120 seconds, so a loop past its work fails the gate rather than stalling it.

*The differential* (`ENGINE_CHECK_ONLY=catalog`): main 100 statements (35 refused on purpose, each beside PostgreSQL's answer), marks 11 (6), known 2,
bigd 3 (1), worded 2 (1), empty 3: 18 `agree-ddl`, 58 `agree-rows`, 5 `agree-changes`, 3 `agree-facts`; the 44 refusals 13 `catalog-column`, 10
`catalog-system`, 7 `catalog-write`, 5 `catalog-relation`, 4 `catalog-type`, 1 `catalog-temporary`, 1 `subquery`, 1 `cannot-lower`, 1 `unknown-column`. *The long and deep forms* (gate 2): 350, 338
answered, 7 `engine-too-big` (the three past the nested loop's work among them), 2 `cannot-lower`, 2 `subquery`, 1 `catalog-system`; none
`engine-malformed`, the program going on. *Through the server* (gate 3): 16 statements answered with PostgreSQL's rows and types, 6 refused with their
tags, the Describe, and the 350 long forms by both protocols; `tests/engine_corr.py` passes. *Patterns* (`tests/regex_check.py`, seeds 1 and 2):
266 patterns, a quarter of them branches, each PostgreSQL's rows (466 in the gate's run of 400); 36 outside the subset refused (`a|`, `|a`, `a||b`, `a|(b)` among them, and
`a|(b)` in a join's WHERE over no row). *The histories* (gate 4): PostgreSQL answers 60, 71 and 63 that the engine refuses, as before: no
statement moves.

*Mutants.* New: 62 of the engine labelled `cat:` (judged by `ENGINE_CHECK_ONLY=catalog`), 6 labelled `regex:` for 7 (judged by
`tests/regex_check.py`), 1 of the server labelled `catw:` (judged by `tests/engine_corr.py`); all killed. Of the first run's 61 `cat:`, six survived and one did
not build: four were killed by statements added to `tests/engine_catalog.py` (a column of PostgreSQL's that is not the first of its relation,
`relname`; a second view probed as its own kind, not the first's; `tables` asked for `column_name`, PostgreSQL's 42703 beside the engine's
`unknown-column`; a `serial`'s `column_default` read beside a second view), one was retired with the code it judged (above), `no WHERE is answered`
was retired as equivalent (the probe of no condition is refused all the same), and the one that did not build (`the views are not computed`) now
mutates `src/isch.cho`. For 8, three more, killed by the long forms' last three statements and the 120 seconds. One more is not a mutant: without `join_load`'s 0 the count of work is found at 0 at the start of
each statement all the same, by a path this build did not find (the 24 joins of a tenth of the work each are answered under it); the 0 is kept as the
statement of the rule. Older mutants of the files this section touched, run again: 34 of the engine within 15 lines of a change, the 34 older
`regex:`, 4 of `row:` and 3 of the server's; all killed. Re-anchored: `select: a literal's type is unknown` (the item's type now passes `otype.item`)
and `regex: a group is read as its characters`; retired: `regex: an alternation is read as its characters` (a branch holds no `|` for `compile`
since 7, and the test of it is gone from `compile`). The rest are run by the mutant shards of `scripts/check.sh`.

*Open.* The `..._catalog` columns, `current_database()`; `column_default` where it depends on how a default was written; an identity's columns;
`generation_expression`; a temporary table's rows; PostgreSQL's own rows; every other view and relation of the catalogue; the type of an uncast
parameter compared with a view's column; a join method other than the nested loop (a hash join would answer what 8 refuses); where the count of 8
is otherwise set to 0 between statements.

## 6du. Erasure a client can rely on: a server whose DELETEs and UPDATEs erase (design, written before the code)

**Why.** A client erases a person as **one transaction of ordinary statements**: DELETEs across several tables, and UPDATEs that set columns to
null, committed as a unit. On the engine a value deleted or written over stays readable in the page file. Measured here at 68b0e33 with invented
names (`shelf`, `crate`, values such as `box_77_owner_qzx`), through `build/engine` with a key, one client: `begin; delete from crate where shelf =
1; update shelf set owner = null, note = null where k = 1; commit`; the page file then holds the deleted key `crate_77_key_pq` 19 times, the
deleted `label_77_secret_mn` 4 times, each overwritten value 5 times; after 30 more commits 169, 34 and 35 times (each commit copies pages that
hold the past); after `cancho_erase` of the two keys, none. `cancho_erase` cannot serve this client: it is a statement of its own outside a
transaction (`erase-in-transaction`) and names one row by a key of one column, while the client's erasure is one transaction whose rows are chosen
by conditions.

**Where a deleted or overwritten value is, after its commit** (read: `src/exec.cho` `remember`, `src/execw.cho` `erase`, `src/pstore.cho`
`sweep` and `purge`, `src/largex.cho`, `src/temp.cho`, `src/facts.cho`, `proxy/engine.cho`):

1. *The history* (6n): the value before each write is kept as an entry under the transaction's number, and by its key (6bi). That is the
   product: `AS OF`, a merge's base and replay read it (6o: "a delete is not an erasure"). This is where most copies are.
2. *Old pages*: every commit writes new pages and leaves the old ones (D-M3-1); they hold the value until a sweep or a purge zeroes them (6aw, 6bh).
3. *The older superblock*: a sweep keeps what either of the file's two last states names (6bf), so the state before the commit is kept with it.
4. *Bounds in internal pages* (6bc): a key deleted from a leaf may stay as the bound of a child, whole or its first bytes: the row's key, the
   keys of its history entries, and the **entries of its table's indexes**, which hold up to 24 bytes of each indexed value (6bo).
5. *Large values* (6dh): parts of their own, kept while any version of the key names them.
6. *Free pages*: the free list holds page numbers only; a page is zeroed when it is made free by a sweep or a purge, and a page a read of the past gave
   back is zeroed by the next erase (6bh).
7. *A temporary table made by a SELECT* (6dr 1): in the server's memory only, never in the page file, the tree, the log or a commit (read: `src/temp.cho`).
8. *The commit's record and facts* (6as, 6ag): the record names statements and effects; a fact is a commitment to the key and salted hashes of the
   images. The salts live with the row and its past and go with them, so the hashes say nothing after. *The statements' records* (6au) hold the shape
   and a hash of the constants, never the constants, nor the salt of that hash (`build.stmt3` with `erased`).
9. *What the engine writes elsewhere*: nothing but the page file. The export tool (`logexport`, 6av, 6bn) writes what it is asked to its output: the log,
   the facts and the statements as in 8, the tokens, a dump of the rows there are, a copy of the page file. Each reflects the file when it is run.
10. *A crash* between the two commits of an erase: the older superblock names the state before; the sweep a start makes keeps it (read: `proxy/engine.cho`,
    `serve.reclaim`), so a crash there leaves the value in the file after the start, for `cancho_erase` too. *(Read, not measured; closed by design point
    6 and measured as closed, as built, below.)*

**What was weighed** (each a choice).

- *(a) as the default*, every DELETE and UPDATE erasing: refused. It removes the history of every row, which `AS OF`, a merge's base and replay
  are made of (D-M3-2, 6n); a database that keeps its past is the engine's point.
- *(a) as a mode of the server*: **built.** `deletes=erase` on the server's command line: every statement that writes over or removes a row erases
  that row's past, and every commit that did so is made twice and purged before it is answered. **No client change**: the client's transaction runs
  as written. Its cost is paid by the commits that delete or update, and measured below; what it gives up is the past of those rows.
- *(b) an `erase` form inside a transaction*: not built. The client chooses its rows by conditions over several tables; naming each by its key is a
  rewrite of the client, and the form would be the engine's own syntax, which PostgreSQL refuses.
- *(c) a statement that marks one transaction*, `set local cancho.erase = on`: not built, **the next step if the mode's cost or its loss of the
  past is too much for a database**. PostgreSQL 16 takes it unchanged (a placeholder variable, one statement more in the client's transaction), and
  the engine would run that transaction as the mode runs every one: the mechanism below is the same, only the switch differs.

**Design.**

1. *Noted when written* (choice). In the mode, each row `exec.row_put` writes over (an UPDATE, an `on conflict do update`, a cascade's `set null`)
   and each row `exec.row_del` removes (a DELETE, a cascade, TRUNCATE, DROP TABLE) is noted: its table, its tree key, and the entry each of its
   table's built indexes had of it as it was (`index.note`, into a room of the `Work`). An insert is not noted (its history entry holds no value),
   nor a row an `alter table ... add column` writes again (the values are the same).
2. *Erased when the statement ends* (choice; `src/wipe.cho`, called by `drive.run` before `largex.settle`). For each note, on the tree the statement
   left: the noted index entries are scrubbed from the internal pages; every history entry of the key (found by its key, 6bi), **the transaction's own
   included**, is removed with its by-key entry, each scrubbed, with the index entries of the version it held scrubbed and its large values noted
   (`exec.lose_row`), so that `largex.settle` takes out their parts; and the key is scrubbed if the row is gone. The table's indexes are those of the
   tree the statement began on, where a table the statement dropped is still found. *Why per statement and not at the commit:* a row written twice in
   one transaction has its middle version in no history entry at the commit; erased after each statement, each version has been the transaction's
   entry, or was noted, when it is overwritten. *Rollback:* nothing of this is committed; the transaction's tree is thrown away and the rows and
   their past are as they were.
3. *What `AS OF` then reads*: a row deleted is in no earlier state; a row updated is, as of any earlier commit, as it is now (its earlier versions
   are gone). That is what `cancho_erase` already does to a row's past (6o).
4. *Committed as an erase is* (6bf, 6bh): a transaction that noted a row, or a statement outside one, commits twice so that both superblocks name
   the state without the values, and the garbage is purged (or the file swept when there is no base) **before the client is answered**. A
   transaction that noted nothing (inserts, reads, definitions) commits as before.
5. *Refused, each with its tag*, as for `cancho_erase` and for the same reasons: the commit of such a transaction, or such a statement outside one,
   while the file has more than one branch (`erase-branches`, 55000: a fork shares the pages); while a transaction beside the others is open, or
   when it is one (`erase-beside-transaction`, 25001: its tree is pages no committed tree names, and a purge would free them). The transaction is
   rolled back and the client told at its COMMIT. A tree whose history is not all findable by key (a file from before 6bi) refuses the statement,
   `erase-unindexed`: its past could not be found without reading all of it (bring it over with a trim, 6bi). More notes in one statement than the
   room holds: `engine-too-big`, the statement not run.
6. *A start* (choice, for every server, not only the mode): before the start's sweep both superblocks are made to name the current tree (one commit
   of the page file more), so the sweep keeps nothing of the state before a crash. This closes 10 for `cancho_erase` too. *(Corrected as built: the
   commit before the sweep failed on a full disk, `tests/engine_wire.py` `disk_full`, the server not starting where it must: its catalog page needs
   room the sweep has not yet taken back. A start now sweeps, commits once more, and sweeps again. The second sweep's time at a start is not
   measured.)*

**What it does not do, and says.** A copy of the page file made before the erasure (`cp`, `logexport ... pages`, a backup, a snapshot of the disk)
still holds the values: what is erased is erased in this file. The disk under the file system (a journal, a drive that remaps a sector written
again) is not this program's. The server's memory (a temporary table made by a SELECT before, the buffers of a statement) holds a copy until it is
dropped or written over: it is in no file. A merge's own writes keep their past (a merge needs two branches, under which an erasing commit is
refused anyway). Without the mode nothing changes.

**Gates, written before the code** (`tests/engine_wipe.py`, through `build/engine` started with `deletes=erase`, beside PostgreSQL 16).

1. *The differential*: random erasing transactions over three tables (a key of text, one of an integer with an index on a text column, a reference
   with `on delete cascade`): DELETEs by conditions, UPDATEs that set columns to null or to other values, `on conflict do update`, rows inserted and
   then deleted in the same transaction, some rolled back; every statement's answer and every table after each transaction equal to PostgreSQL's.
2. *The file, after each commit*: the page file, and every output of the export tool (`log`, `facts`, `tokens`, `stmts`, `live`, `pages`), searched
   for every value a committed statement deleted or wrote over, whole and its first 12 bytes (each value invented and distinct): none. Every value
   still in a row is found where a row has it.
3. *Rollback*: the same transaction rolled back leaves its values in the file and the rows as they were.
4. *Large values*: texts of 20 to 60 kB deleted and written over: no byte of them (their first 12 bytes and a middle piece) in the file.
5. *A crash*: the fsync shim of 6bm fails each sync of an erasing transaction's commit and purge in turn; after a start without it, if the
   transaction is there no value of it is in the file, and if it is not, the rows are as before it.
6. *The refusals*: a fork, then an erasing transaction's COMMIT (`erase-branches`); a transaction beside the others open meanwhile
   (`erase-beside-transaction`); each rolled back, the values still there.
7. *`AS OF`* a commit before the erasure: the deleted rows are not there, the updated ones are as they are now.
8. *Without the mode*: the same transaction leaves the values (the server's default is unchanged).
9. *Mutants*, labelled `erase2:`, judged by this test.
10. *The cost*, `scripts/measure_wipe.py`: one-row UPDATEs, each its own commit, with and without the mode; the erasure transaction alone; the file's size.

### 6du, as built

`src/wipe.cho` (the pass), `index.note` and `exec.wipe_note` (the notes), `drive.run` (the pass after each statement), `serve.wipe_bar`,
`serve.start_clean` and `st[30]` (the commit and its refusals), `deletes=erase` in `proxy/engine.cho`.

**Measured** (`PG_E2E_PORT=5541 python3 tests/engine_wipe.py build/engine build/enginecheck 600 SEED`, seeds 1 to 6, beside PostgreSQL 16.15):

- *The differential*: per seed 50 to 56 erasing transactions committed and 12 to 14 rolled back, 988 to 1,052 statements, every answer and every
  table after each transaction PostgreSQL's. Rows chosen by conditions, a cascade (`on delete cascade`) and a `set null`, `on conflict do update`,
  rows put in and removed in one transaction, a third of the transactions sent as one Query of several statements.
- *The file*: after each committed erasure the page file was searched for every value the test had written that no row holds (13,899 to 16,747
  searches a seed, whole or the first 12 bytes, and a piece of the middle of each of the texts of 20 to 60 kB): none found; every value a row holds was
  found. At the end the same of the six outputs of the export tool (`log`, `facts`, `tokens`, `stmts`, `live`, `pages`; a row's values are searched
  for in hexadecimal too, as `live` writes them): none, and `live` has every value a row holds.
- *Indexes, internal pages included*: 1,500 rows of a table of two indexes, written over by a server without the mode and then by one with it, and
  1,500 put in and written over in one transaction (their first values in no history entry, only in the notes), and half of 1,500 rows of a table
  of text keys deleted: none of the 11,250 earlier values and deleted keys in the file, and each key kept found. Each value is written over by one
  that keeps its place in the index, and only every other row is deleted, so that the leaves stay and the bound a deleted first entry of a leaf
  leaves in the internal page above stays with them: with the index entries of the past versions not scrubbed (a mutant) 62 values are found, 31 in
  each index; with the history's keys not scrubbed once deleted, 115.
- *Rollback*: the values stay and the rows are as they were. **A correction to "nothing of this is committed" (design 2):** that is so, but the
  pages a rolled-back transaction wrote are free and not zeroed until the next commit that erases: 15 to 31 values a seed that only the rolled-back
  transactions had written (inserted, never committed) were still in the file after the rollback, and none after the next erasing commit. Stated as a limit below.
- *`AS OF`* a commit before the erasure: the crate and the box deleted are in no earlier state; the shelf updated is as it is now.
- *TRUNCATE, DROP TABLE*, a DELETE of its own outside a transaction: none of their values.
- *The refusals*: a fork: `erase-branches` (55000) at the COMMIT, and for a DELETE of its own; a transaction beside the others open meanwhile, or the
  erasure itself one: `erase-beside-transaction` (25001); a tree from before 6bi: `erase-unindexed` (0A000) for the DELETE. Each leaves the rows and
  their values; once nothing bars it the same erasure commits and leaves none. A rolled-back erasure does not bar the next transaction; a merge that
  writes over a row is not refused (its writes are its own).
- *Without the mode*: the same erasure leaves all six of its values in the file (the gate can fail).
- *A crash*: the shim of 6bm failed each of 16 syncs of a run that erases in turn (7 during the erasure or after it); after a start without the fault,
  either the erasure is there and none of its values is in the file, or it is not and the rows are as before. Point 10 is closed (design 6).

**The cost** (`python3 scripts/measure_wipe.py build/engine 300 ROWS`, one machine of 4 processors, three runs of 2,000 rows and two of 20,000, each
its own commit, the server without `check-purge`): an insert, 1.3 to 1.6 ms either way (the mode has nothing to do); an UPDATE of one row, 1.2 to 1.6
ms without the mode and 2.6 to 3.4 ms with it; an erasure as a client makes one (BEGIN, a DELETE, an UPDATE to null, COMMIT), 2.5 to 2.9 ms
without and 3.6 to 4.4 ms with. The same at 2,000 rows and at 20,000: the purge works from the base (6bh), not the file. The file is smaller with
the mode (11.5 MB against 13.7 MB, 34 MB against 38.7 MB): the past of the rows written over is not kept. **That cost is the choice's ground:**
about twice an UPDATE's commit, one and a half times an erasure's, nothing for an insert or a read, so the mode is offered to a database that is
written over mostly to erase; (c) remains the next step for one that is not.

**Mutants** (`MUTANT_ONLY=erase2: python3 tests/mutants.py wire ...`, judged by `tests/engine_wipe.py`): 25; 24 killed, one standing, explained
below *(corrected in place: that one is retired as equivalent, below, so 24, all killed)*. The first runs left more standing, each a hole in the test, closed: the index entries of the row as the statement found it, of the past
versions, of a second index, and the history's keys not scrubbed once deleted (the test's tables had one index and few rows, so whether an entry was
a leaf's bound was chance: one run killed the last of these and the next did not; the test of 1,500 rows above makes the bounds); the mark outliving
a rolled-back transaction (the check of the transaction after a rollback); and the server's own side transaction (`st[23]`), which `g_sides`
counts already, so the bar is `g_sides` alone (two mutants made one). One mutant was not built (an effect row is exact): it is written so that it
builds.

*Standing:* `erase2: an erase notes its own rows` (the notes kept on for `cancho_erase` and `cancho_merge` too). Neither is run by the statement
pass that reads the notes: an erase removes the row's past itself, and a merge is run by `branches`, so its notes are never read and the next
statement forgets them (measured: a merge that writes over a row, under the mode, is answered as without it). The two differ only where a merge
writes over more rows than the notes' room holds (2 MiB, some 20,000 rows of one index), which the mutant would refuse `engine-too-big`; the test
does not make a merge that large. The condition is kept so that a merge is never refused for the mode. *(Corrected in place, after CI's
`mutants-j` reported it as surviving: no merge that large can be made. A merge of 4,000 rows of a table and its index commits; one of 6,000,
8,000, 10,000 or more is refused `commit-too-large` (`54000`) first, with the mode or without it (measured with `tests/engine_wipe.py`'s
`bigmerge` at each size). An erase is by key, a row a call. So the mutant is equivalent, and it is retired; `bigmerge`, a merge of 4,000 rows
under the mode, is in the test.)*

*The older mutants of the files this touched*: every mutant of `src/exec.cho`, `src/serve.cho`, `src/drive.cho`, `src/index.cho`,
`src/layout.cho`, `src/codes.cho` and `proxy/engine.cho` still finds its text once (399); the 42 of the server's group in `src/drive.cho`,
`src/exec.cho` and `src/index.cho` were run again (`MUTANT_FILES=...`): all killed. The 204 of `src/serve.cho` and those of the engine's group were
not run again here: that is open, for CI's shards.

**What it still does not do** (limits, beside those above). Values that a transaction rolled back had written stay in free pages until the next
commit that erases (above). A backup or any copy of the file made before the erasure holds the values. The server's memory is not wiped. A merge
keeps the past of what it writes. A file with a fork refuses every erasure until the branch is gone.

**Measured with the sibling** (its own check of a person's erasure, run against this build; counts only, its repository being private): its
end-to-end check passes 1,599 of 1,599 with `deletes=erase`, and its feature scripts give the same counts as without the mode. After its
erasure check, 4 distinctive values of the accounts it erases are found **0 times** in the page file with `deletes=erase` and **135 times**
without it (`grep -a -c -F` on the file kept at the server's end); a value of an account it does not erase is found in both, as it should be.

## 6dv. Real root keys and login tokens: `build/keys` (design, written before the code)

*Design, written before the code. Each statement is a choice (marked), a read (with the file), or measured (with its command), or open.*

**Why.** The server takes a root's public key in a file and lets in a connection whose password is a token signed under that root (6at), and it reads
the root's list of revoked tokens (6bd). The only thing that makes a root, a token or a revocation is `tools/mint.py`, whose keys are derived from fixed
strings (read: `tools/gen_login.py` `seed`, "for testing only"): every key it makes is known to anyone who reads this repository. So no one can set up a
login that is not a test's. An operator needs to make a root from the system's randomness, mint a token for a principal with its grants, branch and expiry,
and revoke one, with nothing but the programs this repository builds.

**What the server takes, read.**

- *The root's public key*: a file of 64 lowercase hexadecimal digits and at most a newline (read: `proxy/engine.cho` `hex_file`, the server's ROOTFILE). The
  log's signing seed (KEYFILE) is the same form.
- *The password*: `base64url(token || seed of the token's last key)`, RFC 4648 section 5 with no padding (read: `src/login.cho` `decode_b64url`, `check`).
  The token is `u32 count` and its blocks; a block is `principal (32) || branch (u16 length, bytes) || effects (u32 count, each kind u8 and target u16
  length, bytes, strictly ascending by kind and then target as bytes) || expiry (u64 ms, 2^64-1 none) || next_key (32) || signature (64)`, the signature
  Ed25519 by the previous block's `next_key` (the root for the first) over `"cancho-db/token-block/v1" || 0x00 || payload || next_key` (read:
  `docs/spec/token.md` section 1, `src/token.cho` `chain_ok`). The kinds are `0` read, `1` write, `2` ddl, `3` call, `4` nondet (read:
  `docs/spec/commit.md` section 2).
- *The revocation list*: `CHODBRV1`, then entries of 104 bytes, a token's id (`SHA-256("cancho-db/token/v1" || 0x00 || u32(k) || the first k blocks)`), a
  `since` (u64 ms) and the root's signature over `"cancho-db/revoke/v1" || 0x00 || id || since`; at most 256; a list that does not check under the root
  stops every login (read: `src/revoke.cho` `load`, `docs/spec/token.md` section 3). The server reads it again whenever its size changes, through the file
  it opened when it started (read: `proxy/engine.cho` `revoked_file`), so a list is **added to in place**, never replaced by a rename.

**The tool (choice: a program in cancho, `proxy/keys.cho`, built by `scripts/check.sh` as `build/keys` beside `build/engine`, from `src/commit.cho`,
`src/build.cho`, `src/token.cho`, `src/login.cho` and `src/revoke.cho`: the token is made by the same modules that check it, and its signatures by
`std.ed25519`, its ids by `std.crypto`; no Python).** It holds no network; it reads `/dev/urandom`, the files it is named, the clock, and writes the
files it is named and the console.

```
keys root PRIVATE PUBLIC
keys mint (--key PRIVATE | --from PASSWORDFILE) --grants KIND:TARGET[,KIND:TARGET...] (--expires-in SECONDS | --expires-at MS | --no-expiry)
          [--database PATTERN] [--principal HEX] [--out FILE]
keys revoke --key PRIVATE --list FILE (--id HEX | --password-file FILE) [--since MS]
```

1. *`root`*: 32 bytes from `/dev/urandom` are the root's seed. PRIVATE is made with the seed in 64 hexadecimal digits and a newline, **created with mode
   0600** and never over a file that exists (choice: `dir_open_new_mode`, `O_CREAT|O_EXCL|O_NOFOLLOW`, the mode given at creation, so there is no moment
   with other bits and no file is replaced). PUBLIC is made the same way, 0644, with the public key in the server's form. Both are synced, and their
   directories. The seed is written nowhere else and to neither stream.
2. *Reading a private key* (every command that signs): the file's permission bits are read first (`dir_mode`, which does not follow a link). Any bit
   for the group or for others (`0o077`) is a refusal, `keys-key-mode`, and the file is not opened (choice: as `ssh` refuses a loose key; a link reads
   as `0o777` and is refused too). Then it must be 64 lowercase hexadecimal digits and at most a newline (`keys-key-unreadable`).
3. *`mint`*: a fresh 32-byte seed from `/dev/urandom` is the token's last key; its public key is the block's `next_key`, and the seed is the last 32
   bytes of the password, so whoever holds the password holds the key (the presentation the server takes, 6at). One block, signed by the root's seed.
   - *Grants* (choice of spelling): `read`, `write`, `ddl`, `call`, `nondet`, or `mint.py`'s letters `r`, `w`, `d`, `c`, `n`, a colon, and a pattern
     (`*`, `orders`, `orders.*`, `orders.total`; `docs/spec/token.md` section 2). The tool sorts them into the order the specification requires; one
     given twice, an unknown kind, an empty or over-long target (1 to 127 bytes), more than 32, is `keys-bad-grant`. "Create" is `ddl` (a table
     made, dropped, renamed or given a column, an index, a sequence: 6at).
   - *Expiry* (choice: **one of the three must be given**, so that a token that never expires is asked for by name): `--expires-in` from the
     machine's clock, `--expires-at` in ms since the epoch, `--no-expiry`. An expiry that is not after now is `keys-expiry-past` (a token no server
     would take is not made).
   - *Database* (choice: `main` if not given, the one name a server without branches takes): a pattern of 1 to 63 bytes (`*`, `agent/*`).
   - *Principal* (choice): 64 hexadecimal digits, an Ed25519 public key as `docs/design.md` names it, which the server records in each commit made
     under the token; none given is 32 zero bytes, any principal (a bearer's token, as `mint.py` makes). A principal that is not 64 hex digits is
     `keys-bad-principal`. The tool does not check that it is a point of the curve: the specification compares bytes.
   - *Out*: the password and a newline to standard output, or with `--out` to a file **made new with mode 0600** (refused over one that exists, as 1).
     The newline is what `mint.py` prints and what the sidecar strips (read: `proxy/sidecar.cho`); `$(...)` strips it too.
   - The token's id, in hexadecimal, goes to standard error (`keys: token ID`): it is what `revoke --id` takes, and it is no secret (the log records it).
4. *`mint --from PASSWORDFILE`* (choice): the token of that password is extended by one block signed by its last key, as `docs/spec/token.md` section
   5 allows anyone holding that key to do: the new token can only narrow (every block must allow what is done). PASSWORDFILE is held to 2 (it holds a
   key). It does not need the root's key, so the root can be kept offline: an operator mints one broad token for an *issuing key*, keeps the root's
   file elsewhere, and mints every day's tokens `--from` it. A password that does not decode, or whose seed is not its last key's, is
   `keys-bad-password`.
5. *`revoke`*: the list is read and **every entry checked under the root's public key** (derived from PRIVATE) with the server's own `revoke.load`;
   one that does not check is `keys-revocations-unreadable` and nothing is written (choice: adding to a list the server will refuse would lock out
   everyone; so would adding a list of another root). A list of 256 entries is `keys-revocations-full`: a 257th would make the server refuse the whole
   list. The entry is the id given (`--id`, 64 hex digits: any prefix's id, as mint printed it) or the whole token's id of a password file; `since` is
   now by the machine's clock unless given. It is appended with one write (an empty or absent file gets the magic in the same write) and synced. An id
   of an issuing token (4) revokes every token minted from it: that is the specification's prefix rule (`revoke.hit`), not something the tool adds.
6. *Refusals*: each is one line on standard error, `keys: refused <tag>: <why>`, and status 1; a command line it does not take is `keys-usage` and
   status 2. Nothing is written by a command that is refused, and no input reaches a panic (buffers are bounded: a password file of 8 KiB, a list of
   256 entries).

**Rotation.** *Read:* the server takes one root key, read once when it starts (`proxy/engine.cho`), and a token's chain begins at it; there is no second
root nor a root signed by the one before. So **a root cannot be rotated without a restart that makes every token it signed useless**: make a new root,
mint new tokens, restart the server with the new PUBLIC. That is open: a server that trusts two roots at once, or a root chain, is a change to the
server and to `docs/spec/token.md`, not to this tool. What the existing chain *does* give is 4: the issuing key below the root is rotated by revoking
its token (every token minted from it goes with it) and minting a new one, with the server running and the root's file untouched.

**Length** (to be measured, `build/keys` with typical grants): `mint.py`'s three grants `r:*,w:*,c:*` on branch `*` make a password of exactly 255
characters (6at), the most `cancho-hooks` takes. A block is 142 bytes and its branch and grants (`3 + len(target)` each); the password is
`4 + blocks + 32` bytes, four characters for every three. Tokens for a branch of four letters and table names will pass 255; the measure says which.

**Tests, written before the code** (`tests/engine_keys.py BUILD/ENGINE KEYS`, through `build/engine`, no Python key material: every key is the tool's):

1. *A root*: two runs make different seeds and different public keys; PRIVATE is 0600, PUBLIC 0644; a second `root` over existing files is refused and
   leaves them as they were.
2. *A token logs in*: through the test's client, through psql, through psycopg (when the venv of `scripts/drivers_setup.sh` is there), through TLS
   (Python's `ssl` and psql with `verify-full`), and through the sidecar (its password file is `--out`'s). A read-only token is refused a write
   `42501 effect-denied`; a token for one table writes it and is refused another; one with `ddl` makes a table, one without is refused.
3. *Refused at the login, each with its tag*: an expired token (`--expires-in 1`, after it passes: `login-expired`); a token of another root
   (`login-bad-signature`); a byte of a token changed (`login-bad-signature` or `login-bad-token`); a revoked token, at its login and on a connection
   that was in (`login-revoked`, `token-revoked`); every token minted from a revoked issuing token; another database (`login-branch-denied`).
4. *Refused by the tool, each with its tag and nothing written*: a private key of mode 0640, 0604 and a link to one (`keys-key-mode`); a key that is
   not hex; grants that are not grants; an expiry passed; no expiry said; `--out` over a file; a list of another root (`keys-revocations-unreadable`);
   a list that is full; a password file that is not one; a command line it does not take.
5. *The private key is nowhere else*: its 64 digits, and its 32 bytes raw, searched for in everything each command wrote to standard output and error,
   in every other file the test made (the public key, the passwords, the list, the page file, every export of `logexport`): none.
6. *The verifiers*: the log of a session under a minted token, its tokens and the tool's list given to the three L2 verifiers (`tools/verify.py`,
   `build/verify`, `build/verify-go`) with `--root` the tool's PUBLIC: `ok ... level=2`; under another root's key, refused.
7. *Lengths*: the password for typical grants, measured and printed.
8. *Mutants*, labelled `keys:`, judged by this test, each killed or retired with its reason.

### 6dv, as built

`proxy/keys.cho` (946 lines), built by `scripts/check.sh` as `build/keys` (128,064 bytes) from `src/commit.cho`, `src/build.cho`, `src/token.cho`,
`src/login.cho` and `src/revoke.cho`; `tests/engine_keys.py`; the tool's authority pinned in `tests/authority.sh` (`args clock dir_read dir_write err_write
file_read file_write fs_read("") io_write`: no network, no heap, no signal, no program, no foreign code).

*Corrected as built:* a list that is not there is made by the append itself (`dir_open_append` creates it, with the bits of any new file), not by a
separate creation: the two were the same file, and a branch no test could tell from the other was taken out.

**Measured** (`python3 tests/engine_keys.py build/engine build/enginecheck`, 29 checks, about 10 s; 364 runs of the tool, 74 of them refused: 54 with a tag and status 1, 20 `keys-usage` with status 2):

- *Roots*: two runs, two seeds and two public keys, each the other's derivation (Python's `cryptography` derives the public key of each seed); 0600 and
  0644; a second `root` over either file refused `keys-exists` and nothing made or changed; seven command lines refused `keys-usage`, status 2.
- *Logins*: a token with every grant makes tables and rows; `read:*,read:t1` reads and is refused an insert `42501 effect-denied`; `w:t1,r:t1x,r:t1` (given
  out of order) writes `t1` and is refused `t2`; `read:*,write:*` writes and is refused a table made. psql 16 (in clear, and with `sslmode=verify-full`
  through TLS), psycopg 3 and psycopg2 (from `build/venv`), the test's own client in clear and through Python's `ssl`, and the sidecar with the file of
  `mint --out` as its password file: each logs in and is held to the grants.
- *Refused at the login*: `--expires-in 1`, let in at once and `28P01 login-expired` 1.6 s later; another root's token, a byte of the principal and a
  byte of the signature changed, `login-bad-signature`; a byte of the seed, `login-bad-proof`; another database and a pattern `agent/*` on `main`,
  `3D000 login-branch-denied`. Revoked by `--id` (the id `mint` printed): the connection that was in is told `28P01 token-revoked` and ended, and the
  token is not let in again (`login-revoked`); revoked by `--password-file` of an issuing token: the token minted `--from` it (two blocks, the root's
  key not read) is refused too, and the others go on.
- *Refused by the tool*: a key of mode 0640, 0604, 0660 and 0602, a link to a key, and a `--from` password of 0644, each `keys-key-mode`, for `mint` and
  `revoke`, and no list made; six keys that are none, `keys-key-unreadable`; ten grant lists, `keys-bad-grant` (31 tables and a target of 127 bytes are
  taken); expiries past, `keys-expiry-past`, not numbers or past 100 years, `keys-bad-expiry`, none said or two, `keys-usage`; principals, databases,
  ids, times and password files that are none, each with its tag; `--out` over a file, `keys-exists`, the file as it was, and a file made by `--out` 0600
  with one newline; a list of another root, one cut short, one of another magic, `keys-revocations-unreadable` and each as it was; an empty list takes 256
  entries with the magic once, then `keys-revocations-full`, and a server given that list lets in a token not on it.
- *The private keys* (64 hex digits, in upper case too, the 32 bytes raw, and their base64url) are in none of the 57 other files the test leaves (the
  passwords, the lists, four page files and five exports of each) and none of the 374 outputs of the tool, psql, psycopg and the sidecar.
- *The verifiers*: the log of the served session, its tokens and statements and the tool's list: `ok ... level=2+ir` for `tools/verify.py`,
  `build/verify` and `build/verify-go` under the tool's PUBLIC (9 commits), and `reject rule=token-bad-signature` under the other root's. The golden vectors are not changed: their tokens
  are made by `tools/gen_vectors.py` from fixed keys, and a vector of the tool's would be a different file at each run.
- *Cost*: 50 `mint`s take 0.08 to 0.1 s (one process each, one signature each; one machine).

**Lengths** (the password, without its newline; `tests/engine_keys.py` prints them, and they follow from the encoding, so they are the same each run):

| grants | database | characters | fits `cancho-hooks`' 255 |
|---|---|---|---|
| `read:*` | `main` | 248 | yes |
| `read:*,write:*` | `main` | 254 | yes |
| `read:*,write:*,call:*` | `main` | 259 | no |
| `read:*,write:*,call:*` | `*` | 255 | yes (6at's case) |
| `read:*,write:*,ddl:*,nondet:*` | `main` | 264 | no |
| all five kinds, `*` | `main` | 270 | no |
| read and write two tables by name | `main` | 296 | no |
| `read:*,write:*` `--from` an issuing token of all five kinds | `main` | 475 | no |

A block costs 142 bytes and its database and grants (three bytes and the target each); the password is four characters for every three bytes of the
token and its 32-byte seed. So a token for `main` fits 255 with two grants of `*` and no more, and a token from an issuing key never does. That is
6at's finding, measured for the tokens an operator would make: a limit for `cancho-hooks` to raise, or a shorter presentation of a token, which is a change to the server and is not made here.

**Mutants** (`python3 tests/mutants.py keys $(which cancho)`, group `keys`, shard `mutants-k`, judged by `tests/engine_keys.py`, four at once): 63, all
killed. The first run left one standing, `keys: a prefix sorts last`: no grant list of the test put a target before a longer one that begins with it;
the token of the decoding check now does (`r:orders,r:orders.total`). One written at first was not kept: the reading of a file longer than its room
stopped instead of refused would read 8 KiB of a 9 KiB key and refuse it `keys-key-unreadable` all the same, so it measures nothing.

*Found while testing.* The server takes an empty list of revocations (none) and the verifiers refuse it (`revocations-truncated`: `docs/spec/token.md`
section 4 asks for the magic). The tool writes the magic with the first entry of an empty list, so its lists are read alike by both; the README makes a
list with the magic (`printf CHODBRV1 > revoked`). The difference between the server and the specification is left as it is, and said here.

**Open.**

- *Rotating the root.* The server takes one root, read once when it starts; there is no second root and no root signed by the one before. A new root means
  a restart and new tokens. What rotates with the server running is an issuing key below the root (`--from`, revoked by its token's id).
- *A login by challenge with a key the agent made*: `mint` makes the token's last key itself and puts its seed in the password (the presentation of
  6at). A token naming a public key the agent made and kept (`--holder`, so that the seed never exists outside the agent, 6de) is not built.
- *A shorter presentation of a token* for clients that take 255 characters (above).
- *The principal as a name*: `--principal` takes a public key, as the specification says; a name for it is the operator's to keep.
- *Memory*: the root's seed is in the tool's memory until it ends (a few milliseconds); it is not overwritten first.

**Measured with the sibling** (counts only, its repository being private): a root made by `keys root` and a token minted with all five kinds
on `*` and the database `main` (270 characters) log the sibling's own client in; its end-to-end check passes **1,599 of 1,599** through that
login. A token of `read:*,write:*,ddl:*,nondet:*` (264) is refused `effect-denied` at its first migration: the sibling's schema needs `call`.
Its client takes the 270 characters; the 255-character limit above is `cancho-hooks`'s.


## 6dw. An `in` subquery of more than a few dozen rows: a UNION in the room, and a join's first table filtered first (design, written before the code)

*Design, written before the code. Each statement is a choice (marked), a read (with the file), or measured (with its command), or open.*

**Why.** A client's SELECT of the shape below is answered while its subquery gives 48 values or fewer, and refused `0A000 cancho-db: refused
subquery` past them, where PostgreSQL answers it. The client's statement is not here (6bx); the shape is written again over tables of this
repository's own (`pal`, `crew`, `seat`, `mute`):

```
create table pal (id bigint primary key, nick text);
create table crew (team text, id bigint, primary key (team, id));
create table seat (box bigint, id bigint, primary key (box, id));
create table mute (a bigint, b bigint, primary key (a, b));
select p.id from pal p
 where (p.id = 1 or p.id in (select m2.id from crew m1 join crew m2 on m1.team = m2.team where m1.id = 1
                             union select a2.id from seat a1 join seat a2 on a1.box = a2.box where a1.id = 1))
 order by p.id limit 200;
```

*Measured at 5551029* (`build/enginecheck` over a page file of its own; `pal` of ids 1 to N, `crew` of `('t', 1..N)`, `seat` empty; the shapes
one at a time):

| the shape | N = 48 | N = 49 | N = 70 | N = 2,000 | N = 20,000 |
|---|---|---|---|---|---|
| the statement above | answered | **refused `subquery`** | refused `subquery` | refused `subquery` | refused `subquery` |
| `p.id in (select id from crew union select id from seat)`, and with `union all`, `not in`, under `count(*)` | answered | refused `subquery` | refused `subquery` | refused `subquery` | refused `subquery` |
| `p.id in (select m2.id from crew m1 join crew m2 on m1.team = m2.team where m1.id = 1)`, no UNION, with the OR and without | answered | answered | answered | **refused `engine-too-big`** (1,500 answered in 2.1 s; 2,000 refused after 2.6 s) | refused `engine-too-big` |
| `p.id in (select id from crew)` | answered | answered | answered | answered | answered (80 ms) |
| a correlated `not exists (select 1 from mute b where (b.a = 1 and b.b = p.id) or (b.a = p.id and b.b = 1))` beside the first | as the first alone | | | | |
| `delete from pal where id in (select id from crew)`, and an UPDATE by a UNION | answered | answered | **refused `nested-too-deep`** (63 answered, 64 refused) | refused `subquery` (600: `nested-too-deep`) | refused `subquery` |

**So there are two bounds, and a third for writes** (read: `src/subq.cho` `text_values`, `in_list`; `src/pass.cho` the `in (select` branch;
`src/corr.cho` `shape`, `room`; `src/execs.cho` `join_load`, `rows_next`, `max_work`):

1. *48 values, then a UNION has nowhere to go.* An uncorrelated `in`'s values are computed by the pass and written into the statement as constants
   (6ck, 6cy). A SELECT's list takes at most 48 (`text_values`, 6do 3: the parser's value stack is 64). Past 48 the pass refuses, and 6do's rewrite
   joins the subquery to the frame as two tables of the room (`DA` keyed by the item, `DB` saying whether a null is there). But `corr.shape` takes a
   UNION only in an EXISTS: for an `in` whose subquery has a UNION at its own depth it leaves the subquery as it is (`pz < c && kind != k_exists()`),
   and the pass's refusal stands, tagged `subquery`. So the bound is **48 non-null values of the union's parts together, counted before any
   duplicate is removed** (`in_list` writes each part's rows; an `in` of 49 rows that are 49 copies of one value is refused too), and it is the union,
   not the join and not the OR: the same subquery without the UNION is answered past 48 by the room, and so is the OR.
2. *The join inside a part, quadratic.* The room computes a part as any SELECT, and a join is 6k's nested loop in the order the FROM is written: every
   row of `m1` with every row of `m2`, and only then the WHERE (`m1.id = 1`). Every pair counts against 6dt's 2^28 (`max_work`), so a self-join of N
   rows of one team is refused `engine-too-big` from about 1,750 rows (measured: 1,500 answered in 2.1 s, 2,000 refused after 2.6 s). PostgreSQL
   scans `m1` with its filter, one row, and joins `m2` to it.
3. *A write has no room* (6do 3): its list is the parser's, 63 values, past which `nested-too-deep`; past the 16 KiB of the list's text, `subquery`.

**1. An `in` of a UNION, not correlated, joined as two rooms (choice).** In `corr.shape`, an `x [not] in (S1 union [all] S2 ...)` (up to 16 parts,
`in_list`'s number) whose parts name nothing of the statement around them is joined as 6do joins an `in` of one SELECT: `DA` and `DB`, the same ON,
the same place `(case when "#dA"."#m" is not null then true when "#dB"."#m" is not null then null::boolean else false end)`, `not` before it for NOT
IN. Each room is computed from **one** SELECT that is the parts written again and joined by UNION:

- `DA`: `select distinct (y1) as "#k", true as "#m" from <F1> where (<W1>) and (y1) is not null union select distinct (y2) as "#k", ... from <F2> ...`
- `DB`: `select distinct ((y1) is null) as "#n", true as "#m" from <F1> where (<W1>) union select distinct ((y2) is null) ... from <F2> ...`

Exact for the same reason as 6cy (b): `in` asks only whether a value is among the parts' values, and whether a null is; UNION and UNION ALL give the
same answer to both, so the rooms always use UNION. The room's UNION is `derived.compute`'s (6dj): each part run as any SELECT, integers of two widths
widened, and after each part one row of each (`one_of_each`), which sorts the rows; so `DA` comes out sorted by `"#k"` and is keyed (`check`), searched
by halving for each row of the frame. A part is taken only in the form 6do takes one SELECT of an `in`: one item, DISTINCT or not, no aggregate, a FROM
`from_names` reads (no comma), a WHERE, and nothing after it (no GROUP BY, HAVING, ORDER BY, LIMIT or OFFSET); a part not of this form leaves the
subquery as before. A correlated part is left as before (open). An error computing a room is 6do 5's: `engine-order-dependent`. *(Corrected
when built: no such error reaches the room. The pass's `in_list` runs every part first, and a part that raises is refused `subquery`, as an `in` of
one SELECT that raises is (measured: `10 / (id - 5)` in a part, PostgreSQL's 22012); the branch that would say `engine-order-dependent` is not reached.)*

**2. A join's first table filtered by its own conditions first (choice).** In 6k's nested loop (`rows_next`), a row of the first table is dropped at
once when a conjunct of the WHERE (the operands of its top-level ANDs, `where_static`'s list) that names columns of the first table only is not true
for it, before any row of the tables after it is bound. Taken only where the whole WHERE is quiet (6k: no row can raise an error), so computing those
conjuncts first can neither find an error PostgreSQL would not nor miss one; and only for the first table, which no join of the engine's (inner, left)
fills with nulls, so a row dropped there is a row the WHERE drops after any join. At most 5 such conjuncts are kept (in `pos`, the first table's free
slots of `p_tab`); the rest are computed with the WHERE as before. The WHERE is still computed whole for each set of rows, as now. A row dropped this way
costs the loop no work (2^28 counts the rows bound after the first table), so the self-join above is linear: `m1`'s one row, then `m2`'s N.

**3. Past the bounds: `engine-too-big`, not `subquery` (choice).** Where the pass's values are past the text's bound (48 for a SELECT, 63 for any other
statement) or past the 16 KiB of the list, or a part is too big to run (`exec.too_big`), the pass refuses `engine-too-big` (`derived.refuse`), not
`subquery`; for a SELECT the rewrite of 6do is still tried first and answers where it can, and its own bounds (the room's 262,144 rows and 16 MiB,
1,000,000 rows visited, 2^28 of a join's work) are `engine-too-big` already. *A narrowing, stated:* none; a write's 64 to 600 values said
`nested-too-deep` and say `engine-too-big`.

**Not built (open).** A write's `in` past 63 values (a write still has no room: lifting it means a write that reads a table of the room, or a
semi-join in the write's executor); a correlated part of an `in`'s UNION; a part with GROUP BY, an aggregate, ORDER BY or LIMIT, or a FROM with a comma,
past 48 values; a condition of a table after the first computed before the tables after it.

**Gate, written before the code.**

1. *The differential* (`ENGINE_CHECK_ONLY=insub PG_E2E_PORT=5594 python3 tests/engine_check.py build/enginecheck`, its lists in a new
   `tests/engine_insub.py`), each answer PostgreSQL 16's, none refused, over tables of 0, 1, 48, 49, 50, 70, 130, 500 and 3,000 rows with nulls and
   duplicates: the shape above with and without the correlated `not exists`; `in` and `not in` of `union` and `union all`, of two and three parts, a
   join inside each part, a null in a part (on either side of `not in`), duplicates within a part and across parts, an empty part, all parts empty,
   integers of two widths; under an OR, under a NOT, under `count(*)`, among the items, in a derived table; a join's WHERE with conjuncts of the first
   table, of the second, of both, under a left join, with an OR, with a parameter; by the extended protocol with parameters (`$1` in a part's WHERE
   and as the left side). UPDATE and DELETE by `in (select ... union ...)` at 48 and 63 values answered, and past 63 refused `engine-too-big`.
2. *Refused on purpose*, each beside PostgreSQL's answer: a part with GROUP BY or LIMIT past 48 values, a correlated part, a write past 63 values;
   each with its tag, none `subquery` where the cause is a size.
3. *Through the server* (`tests/engine_corr.py`): the shape at 70 and 3,000 rows by the simple and the extended protocol, against PostgreSQL.
4. *The cost* (`python3 scripts/measure_insub.py build/enginecheck`): the shape at 50, 500, 5,000 and 20,000 rows, the engine beside PostgreSQL 16.
5. *Mutants* labelled `insub:`: every change above, each killed by 1 to 3, or measured as equivalent and retired with its reason.


**As built.** `src/corr.cho` `in_union` (1); `left_side`, the left side of an `in` (1, found while testing: in `$1::bigint in (...)` the type
`bigint` was read as a column, and the ON compared it); `src/via.cho` `lead_calm`, `lead_list`, `first_only`, `lead_pass` and `src/execs.cho`
`join_load`, `rows_next` (2), in `pos`'s first-table slots `p_tab() + 2` (how many) and `+ 3` to `+ 7` (where in `p_conj`); `src/subq.cho` `in_list`
and `src/pass.cho` the `in (select` branch (3); `src/execs.cho` `quiet`, which takes a CASE (4, built after the rest). Three things differ from the design:

- *A write past 16 KiB of its list* said `subquery`, not `nested-too-deep` as the table above has it only for 64 to 600 values; both say
  `engine-too-big` now (measured: `delete from longs where t in (select t from longs ...)` over 300 texts of 81 to 83 bytes).
- *A cast left side of a column* (`p.id::bigint in (...)`) is read now, but the ON it makes, `"#dA"."#k" = (p.id::bigint)`, is not quiet (6k: a cast
  may raise), so the statement is refused `engine-unsupported` as a join's ON that can raise is; a parameter cast (`$1::bigint`) is answered.
- *The NOT EXISTS of the shape* is 6do's unkeyed room (its correlation is an OR, 6do 6): every row of `pal` that the rest keeps visits every row of
  `mute`, so at 20,000 rows a `mute` of 50 pairs passes the 1,000,000 visits and the shape is refused `engine-too-big`; with 20 pairs it is answered.
  That bound is 6do's, not this section's (open).

**Measured.** `ENGINE_CHECK_ONLY=insub PG_E2E_PORT=5594 python3 tests/engine_check.py build/enginecheck`: 218 statements as PostgreSQL 16.15
answers them (rows 173, changes 18, facts 18, DDL 9). *Corrected in place:* this said 164 until 4 was built; the 164 were 108 refused at 5551029 (90
`subquery`, 16 `engine-too-big`, 2 `engine-unsupported`), and the 54 added for 4 (the shape beside a LEFT JOIN at every size, by parameters, a CASE in a
join's WHERE) give 27 disagreements at 1c6d8ae, every one `engine-unsupported`. 18 refused on purpose, each beside PostgreSQL's answer (two added for 4: a
WHERE that can raise beside a LEFT JOIN, a CASE with a division in it); 5 forms past the room (a part of 200,000 rows answered, 270,003 refused `engine-too-big`).
`tests/engine_corr.py`: the shape at 70 and 3,000 rows by the simple and the extended protocol, beside a LEFT JOIN by the extended protocol
with the literals as parameters (4), a `not in` with parameters, a DELETE past 63 values
refused `engine-too-big`, the server going on.

The cost (`python3 scripts/measure_insub.py build/enginecheck`, best of three, the engine's process time less an empty run's; PostgreSQL 16 over one
connection; every row the same as PostgreSQL's; one machine of 4 processors):

| N | shape (ms, engine / PostgreSQL) | count | plain (6do's room, as before) | join (the self-join alone) |
|---|---|---|---|---|
| 50 | 2.2 / 0.6 | 1.5 / 0.4 | 0.2 / 0.2 | 0.0 / 0.2 |
| 500 | 21.6 / 1.2 | 12.4 / 0.5 | 1.5 / 0.3 | 1.7 / 0.2 |
| 5,000 | 204.9 / 3.4 | 147.2 / 5.2 | 18.5 / 1.6 | 27.0 / 0.8 |
| 20,000 | 805.0 / 12.4 | 598.9 / 13.4 | 76.8 / 3.4 | 110.2 / 2.7 |

Beside a LEFT JOIN (4; `left` in the same script, `look` of the odd ids, half of N, measured after 4 was built; the shape's own column measured again then
gave 2.4, 18.7, 218.0 and 835.4 ms):

| N | left (ms, engine / PostgreSQL) |
|---|---|
| 50 | 2.8 / 0.5 |
| 500 | 34.6 / 1.5 |
| 5,000 | 1,841.6 / 3.3 |
| 7,000 | 3,514.3 / 3.9 |
| 20,000 | refused `engine-too-big` / 18.0 |

The LEFT JOIN is the cost: the nested loop reads `look` whole for each row of `pal`, quadratic, and past 6dt's 2^28 of a join's work (between 7,000 and
10,000 rows here) the statement is refused `engine-too-big`; every answer was PostgreSQL's.

So the bound of 48 values is gone for an `in` of a UNION of parts of 6do's form: the shape is answered to 20,000 rows and more, linear in N (about
40 microseconds a row, 16 to 65 times PostgreSQL's time), up to the room's 262,144 rows a part; the self-join that was refused from 1,750 rows costs
110 ms at 20,000.

**Mutants.** 32 written for 1 to 3, labelled `insub:` (`MUTANT_ONLY=insub: python3 tests/mutants.py engine`, judged by `ENGINE_CHECK_ONLY=insub`): 26 killed
and kept; 6 measured as equivalent and retired, each with its reason in `tests/mutants.py` (two guards of `in_union` that the room's own SELECT
repeats, two refusals passed on that the pass gives with the same tag, the error branch no error reaches, and a sixth first-table condition that
costs a room's search but not its rows). One survived at first and was killed by a test added: past the 16 KiB of a write's list (`longs`). The 14
older mutants within 15 lines of a change were run again: 13 killed; `corr: integers of two widths are not widened` survived, since a SELECT whose
parts the pass cannot widen now goes to the room, which widens them, and is killed by a write added to `ENGINE_CHECK_ONLY=correlated` (an UPDATE by
an `in` of an `integer` part and a `bigint` part). Four older mutants whose anchors the change moved were anchored again, and two whose anchors
`in_union` repeats were made unique.

For 4, two more: `insub: a CASE is not quiet` and `insub: a CASE is quiet whatever its parts`, both killed; the 11 older mutants of `quiet`
(labelled `quiet:`, `join:`, `shape:`, `hard:`, `nest:`) run again, all killed. *(Corrected in place, found by CI: three of them, `quiet: coalesce is not
quiet`, `quiet: a cast to text is not quiet` and `shape: no call is quiet`, were stale, their text gone where `quiet`'s line took `|| tag == 9`, so they had
not run; re-anchored on the new line with the same change and run, all three killed. A whole-table check of every mutant's text found no other.)*

**Open.** A LEFT JOIN's (or any join's) table searched by its key, not read whole for each row (4: quadratic, refused past 2^28 of work); a write's `in` past 63 values; a correlated part, or a part with GROUP BY, HAVING, an aggregate, ORDER BY or LIMIT, past 48 values; a column
cast on the left side (its ON is not quiet); a condition of a later table computed before the tables after it; the NOT EXISTS of the shape past 6do's
1,000,000 visits (a room unkeyed by its OR); a join method but the nested loop. *(Corrected in place: a frame with a LEFT JOIN beside the rooms was
not listed here, and was refused `engine-unsupported` past 48 values until 4.)*

**4. A frame with a LEFT JOIN (design, written after the rest of 6dw was built and before this code; a gap the coordinator measured).** *Measured at
1c6d8ae* (`build/enginecheck`; `pal` and `crew` of N rows, `look (id bigint primary key, tone bigint)` empty): the shape with `pal p left join look v on
v.id = p.id`, `coalesce(v.tone, -1)` among its items and the NOT EXISTS inside the OR, is answered at N = 40 and refused `engine-unsupported` at 60 and
300; without the LEFT JOIN it is answered at both. So is an `in` of one SELECT (`p.id in (select id from crew)`, 6do's room) beside the same LEFT JOIN:
refused at 60. It is not the UNION. *Read* (`src/execs.cho` `join_load`, `quiet`): past 48 values the subquery's place in the WHERE is 6do's `(case when
"#dA"."#m" is not null then true when "#dB"."#m" is not null then null::boolean else false end)`, and `quiet` takes no CASE (node 9), so the WHERE is not
quiet; a WHERE that is not quiet is let through only where every table after the first is a room (`probe.only_marked`, 6do 5), and `look` is not one.
At 48 values or fewer the pass writes constants and no CASE, so the WHERE is quiet and the join is taken.

*Choice:* a CASE raises nothing of its own: it chooses among its conditions and results, and `quiet` walks every node of the expression, those included, so a
CASE whose parts are quiet is quiet; one with a part that can raise is not, as before. (A CASE's type is PostgreSQL's to fix before any row: `42804` comes
when it plans.) With it, the WHERE of a frame joined to the rooms is quiet wherever its own conditions are, the LEFT JOIN is taken as any join (6k), and a
CASE in any join's WHERE or ON is taken too. Nothing else changes: the rows are bound by the nested loop as before, so a LEFT JOIN of a table of M rows
costs N x M of 6dt's 2^28 of a join's work, past which `engine-too-big` (a join's table searched by its key is open). *Gate:* the shape beside a LEFT JOIN,
matched and unmatched rows, a null under coalesce, at every size of 6dw's list, by the extended protocol with the literals as parameters (the differential
and `tests/engine_corr.py`); a CASE in a join's WHERE, quiet and not; a WHERE that can raise beside a LEFT JOIN still refused `engine-unsupported`; the cost
measured as `left` in `scripts/measure_insub.py`; mutants labelled `insub:`.

**Measured with the sibling** (by the coordinator, on 89fe80f; counts only, 6bx): of the five checks of one of the sibling's feature scripts that failed on
5551029, four pass and one fails, the one this slice did not aim at (162 pass, 1 fails; it was 158 and 5). Its engine check is unchanged at 1599 of 1599.

## 6dx. A joined table searched by its key (design, written before the code)

*Design, written before the code. Each statement is a choice (marked), a read (with the file), or measured (with its command), or open.*

**Why.** 6dw 4 left the LEFT JOIN beside the rooms quadratic: the nested loop reads the joined table whole for each row of the first, and past 6dt's 2^28
of a join's work the statement is refused `engine-too-big`. It is not the subquery. *Measured at 2737659* (`PG_E2E_PORT=5595 python3 scripts/measure_keyjoin.py
build/enginecheck`, a new script; `pal` of ids 1 to N, `look` of the odd ids, half of N, keyed by `id`; `crew` of `('t', 1..N)` keyed by both its columns;
`seat (id, box)` with a plain index on `box`, `id % 1000`; best of three, the engine's process time less an empty run's; PostgreSQL 16.15 over one connection;
every answer the engine gave was PostgreSQL's; one machine of 4 processors):

| N | left | lplain | inner | comma | three | plainix | noindex |
|---|---|---|---|---|---|---|---|
| 50 | 2.7 / 0.5 | 0.6 / 0.2 | 0.5 / 0.2 | 0.6 / 0.2 | 1.0 / 0.3 | 1.1 / 0.2 | 1.2 / 0.1 |
| 500 | 35.3 / 1.9 | 17.2 / 0.2 | 17.0 / 0.4 | 18.7 / 0.2 | 51.5 / 0.3 | 33.6 / 0.2 | 18.0 / 0.4 |
| 5,000 | 1,769.8 / 3.3 | 1,506.4 / 0.9 | 1,509.2 / 0.8 | **refused** / 0.7 | 4,674.6 / 1.5 | 3,156.6 / 0.7 | 1,697.1 / 0.6 |
| 7,000 | 3,371.8 / 4.6 | 3,031.8 / 1.2 | 3,000.0 / 1.0 | **refused** / 1.0 | **refused** / 1.9 | **refused** / 0.6 | 3,289.9 / 1.0 |
| 10,000 | **refused** / 7.1 | **refused** / 1.5 | **refused** / 2.0 | **refused** / 1.1 | **refused** / 2.6 | **refused** / 0.8 | **refused** / 1.1 |
| 20,000 | **refused** / 11.9 | **refused** / 3.0 | **refused** / 2.6 | **refused** / 2.4 | **refused** / 5.1 | **refused** / 2.3 | **refused** / 2.2 |
| 100,000 | **refused** / 73.2 | **refused** / 16.7 | **refused** / 14.1 | **refused** / 12.9 | **refused** / 33.8 | **refused** / 5.3 | **refused** / 18.1 |

(ms, engine / PostgreSQL; **refused** is `engine-too-big`.)

`left` is 6dw's (the shape beside `pal p left join look v on v.id = p.id`); `lplain` that LEFT JOIN alone, counted; `inner` the inner join; `comma`
`from pal p, look v where v.id = p.id`; `three` `pal`, `look` by its key and `crew` left joined by both columns of its key; `plainix` `seat` by its plain
index (`box`, each value held by N / 1,000 rows); `noindex` `look` by `tone`, a column of no index. `comma` is refused sooner than `inner` because each
set of rows its WHERE is computed over counts half the statement's bytes (6dt 8), and with a comma every pair of rows is such a set.

*Read* (`src/execs.cho` `join_load`, `rows_next`; `src/probe.cho` `enter`): every table after the first is read into memory once (`jbuf`, `jix`: 16 MiB,
262,144 rows, past which `engine-too-big`), in the order of its key in the tree; for each set of rows bound before it, the loop binds each of its rows in
turn, counts its work (2 and a quarter of its bytes, 6dt 8) and computes its ON. Only a table of the room (6do 6) is searched: `probe.enter` halves over its
rows sorted by its first column. A stored table never is, whatever its ON says, so a join of N rows to M costs N x M.

**1. Which tables, by which key (choice).** For each table *j* after the first that is a stored table (not a derived table nor a table of the room, which
6dj and 6do read as before), a *key* is up to 4 conjuncts `c = x` (either way round) where `c` is a column of table *j* and `x` an expression whose every
column is of a table before *j* (none: a constant or a parameter):

- from the conjuncts of *j*'s own ON (the operands of its top-level ANDs), always: 6k already requires every ON to be quiet;
- from the conjuncts of the WHERE (`exec.where_static`'s list), only where the WHERE is quiet (`calm`, 6dw 2: no row can raise) and *j* is not left
  joined (a row of nulls is the left join's answer when no row matches, and a WHERE's equality does not say which rows match the ON).

A column is taken only if its type is an integer of any width (`bigint`, `integer`, `smallint`, all three one 64-bit value in a row, D-M3-5) or `text`
(compared byte by byte: the C collation, D-M3-5, Q4); another (`boolean`, the times) is left to the loop as before. A column named twice keeps its
first conjunct. Any column of these types is taken, whether a key or an index of the table covers it or not (2 says why).

**Why this changes no answer (read, `src/execs.cho` `rows_next`).** The loop binds a row of *j* only when its ON is true (`ws[b + 1] == 0 && ws[b + 2] == 1`,
neither null nor an error value), and the ON is a conjunction holding `c = x`: a row whose `c` is not `x` (or is null, or `x` null) makes the ON false or null,
and it is not bound. So the rows tried by the search are a superset of the rows bound, tried in the same order (2), and the sets of rows the loop makes, the
WHERE's sets, the rows of nulls of a left join (made when none was bound), and so the answer and its order, are the same. The ON being quiet, no row
left untried hides an error. For the WHERE's conjunct the same holds of the sets of rows reaching the WHERE, which is why it is taken only where the WHERE
is quiet; for a left-joined *j* it is not taken.

**2. The method: the rows in memory sorted by the key, searched by halving (choice), not the B-tree, not a hash join.** After the rows are read and the
WHERE's conjuncts listed (`via.where_static`), each table with a key has its part of `jix` sorted by the key's columns, a merge sort, so rows of equal
keys keep the order of the table's key they were read in; nulls last. A first pass checks whether they are already in that order (they are where the key
is the primary key or its first columns: the tree's order is the key's, row.cho, for integers and for texts byte by byte) and then sorts nothing. Each time
the loop comes to table *j* (`probe.enter`, after the tables before it are bound) the expressions `x` are computed, their values encoded as a row stores
them (`exec.enc`), and two halvings find the first row whose key is not below the value and the first above it; the loop is given those rows only
(`pos[p_tab() + 8 j + 1, + 2]`, as 6do gives a room's). Against the other two:

- *The B-tree, an index nested loop.* The rows are in memory already (6k reads them whole before the first row), so a search of the tree would walk pages
  for rows the statement holds; it would need a built index for a column that is no key's first, and an index has no history (6bo: a statement that reads
  the past reads no index), so an AS OF read could not use one; and the rows it found would still have to be found in memory, or bound otherwise than the
  loop binds them. Halving over the rows in memory is the index nested loop's search, over a copy sorted once: for the primary key, with nothing to sort.
- *A hash join.* It answers a lookup in constant time instead of log M, but needs a table of hashes beside the rows (memory the 16 MiB bound would have to
  count), a hash of a text and its collisions, and code of its own; halving is 6do 6's method (`probe.enter`), it keeps the loop's order without more work,
  and it is the same code whether an index covers the column or not. At the sizes the room allows (262,144 rows) log M is at most 18 halvings.

The cost is M log M once (nothing for a primary key), and then N log M for the searches and one bound row per match, where it was N x M.

**3. What stays as it was (read).** Nulls never match: a null value of `x` gives no rows (6k's `=` is null), a null `c` sorts last and equals no value.
Integers of the three widths compare as one 64-bit value, as `eval.unify` widens them; a `text` compares byte by byte, as `eval.compare` does,
so `'n1'` and `'n1 '` and `'N1'` are three keys. A literal or a parameter of no type takes the column's type, as `=` gives it one (`eval.unify`); if it is not
one (`'x'` for an integer), the value is an error value and no row is tried, as none would be bound. A value of a type `=` does not compare with the column
(42883) leaves no answer: the loop's first ON would refuse, and so does the search, `engine-unsupported`, where there is a row to try. The order of rows
without ORDER BY is the loop's, unchanged. Quiet and not quiet (6k, 6dp, 6dw 4): unchanged, a join whose ON or WHERE can raise is refused as before, and a
WHERE that is not quiet gives no key.

**4. The work (choice).** 6dt 8's count stays (2 and a quarter of a row's bytes for each row bound, half the statement's bytes for each set the WHERE is
computed over), now for the rows tried, not the table; and each search counts 2 and 2 a halving step. Past 2^28 the statement is refused `engine-too-big`,
as before. The limit moves to `src/keyjoin.cho` `max_work`, with the search that counts against it.

**5. Where.** A new file, `src/keyjoin.cho` (`src/execs.cho` is at 1,977 lines): `plan` (1 and 2's sort, from `via.where_static`), `enter` (2's search, from
`probe.enter` for a stored table), `reset` (from `via.lead_calm`, before the rows of every join). Its plans are in `pos` from 3700, 16 ints a table.

**Not built (open).** A derived table, a CTE's or a temporary table's rows searched by a key (they are read whole as before); a key of `boolean` or of a time;
an equality inside an OR, or a range (`<`, `between`) used to search; a join order other than the one written (a large first table and a small later one
cost N log M, where PostgreSQL may start from the small one); the 16 MiB and 262,144 rows of the tables after the first.

**Gate, written before the code.**

1. *The differential* (`ENGINE_CHECK_ONLY=keyjoin PG_E2E_PORT=5595 python3 tests/engine_check.py build/enginecheck`, its lists in a new
   `tests/engine_keyjoin.py`, run by `scripts/check.sh` on its own line), each answer PostgreSQL 16's, none refused, the first table cut at 0, 1, 2, 50,
   1,000, 12,000 and 100,000 rows: inner and left joins of two and three tables by a primary key, either side of the `=`, by a comma and the WHERE, with
   more conditions beside the key; a key of two columns from two tables before it; a plain index of repeated values; a column of no index; nulls on both
   sides; `smallint`, `integer` and `bigint` against each other; text keys that differ by a space, a capital, a letter beyond ASCII; GROUP BY over the
   joined rows; the shape of 6dw beside a LEFT JOIN by the key. Beside them: the key a constant, `null`, an untyped literal; parameters by the
   extended protocol (`$1` untyped, cast, null, in the shape); equalities that are no key (an OR, a column twice, the WHERE beside a left join); an empty
   table either way.
2. *Refused on purpose*, each beside PostgreSQL's answer: an ON or a WHERE that can raise (`engine-unsupported`); a join with no key past 2^28 at 100,000
   rows (`engine-too-big`). And `text = bigint` in an ON answered with PostgreSQL's 42883, as before.
3. *The cost* (`python3 scripts/measure_keyjoin.py build/enginecheck`): the seven statements above at 50 to 100,000 rows, before and after.
4. *Mutants* labelled `keyjoin:`, each killed by the differential or retired as equivalent with its reason; the older mutants of `rows_next`,
   `probe.enter`, `via.where_static` and `lead_calm` run again; and every mutant's original text checked to occur exactly once in its file.

## 7. Taking over, safely

The risk table of `design.md` says the largest risk is losing data, and the mitigation is staying on PostgreSQL storage until the crash tests pass. So:

* **The default is PostgreSQL** until gates 1 to 5 pass; the engine is built behind a **per-database option**, off.
* **Shadow mode** runs each statement on the engine as well as on PostgreSQL and compares the answer and the `changes` root; a difference is an error in the log (`engine-divergence`), and the PostgreSQL answer is the one served. It is the differential suite run on real workloads, for as long as it takes.
* **Serving from the engine** is a second option, on only for a database whose shadow run has been clean, and the log says which engine made each commit through the commit's `code` field (the hash of the code that ran, `spec/commit.md`), not through a new commit format.

## 8. Open questions, answered at a default (the owner's to overturn)

* **Q1. B+tree or LSM?** *COW B+tree* (D-M3-1). An LSM is reconsidered only if the write amplification of the tree is measured to matter, which it cannot be while the signature costs 6 times the storage.
* **Q2. History as deltas or as page versions?** *Deltas* (D-M3-2): it is what erasure and replay already expect.
* **Q3. Which types first?** *bigint, integer, smallint, boolean, text, varchar, bytea* (D-M3-5); the rest when a client on the list needs them.
* **Q4. Collation.** *C*, byte order, stated (D-M3-5). PostgreSQL's locale ordering is not claimed.
* **Q5. Row image.** *The capture's `to_jsonb` text*, so shadow mode compares hashes (D-M3-6).
* **Q6. Platforms.** *Durability claims for Linux only*, as the language's own documents say.
* **Q7. Directory layout.** *One directory* beside the log directory: `pages`, `super`, `deltas/`; opened and locked as the log directory is (`flock` on `super`).
* **Q8. Can PostgreSQL and the engine run together?** *Yes, in shadow mode* (section 7); that is how the engine is trusted.
* **Q9. A page size.** *4 KiB*; a row or key that does not fit one page is refused (`engine-row-too-large`) until overflow pages are designed, which is not in M3.

## 9. What this page does not show

* **No engine exists.** Every number above is a measurement of the disk or of the proxy, not of the engine.
* The 0.6 ms is for one disk in a sandbox. It is not a claim about production hardware.
* Section 5's gates are a plan. A gate that is not run is not a claim.
* That the declared subset is *enough* for any client is M4's question; M3 only makes the subset real and checked.
