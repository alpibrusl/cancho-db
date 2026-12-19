# M3, the engine

Status: built and served: a page file, an executor of the SQL subset and a server of PostgreSQL's protocol (`build/engine`), with no PostgreSQL
behind it. What is left of M3 is taking over a database PostgreSQL holds (the shadow run, 6dy); what the engine does not do yet is listed in the
README. Claims are measured, each with its command, and say what they leave out. Open questions are answered at a default in section 8.

M3 in [`design.md`](design.md): *cancho storage and an executor for the SQL subset. Exit: the differential suite passes on the declared subset;
crash and fsync-fault tests pass.*

## 1. What changes and what does not

Behind the proxy, the executor (layer 4) and storage (layer 6) are PostgreSQL, and capture triggers produce the row changes. The engine replaces
both with code in this repository and reuses the rest unchanged: the lexer, parser and lowering, the token check (`ir.infer`,
`token.effect_denied`), the commit builder, the three verifiers and the L3a replay verifier. A commit's `changes` and `state` are still defined by
`state.md`; the engine produces them instead of the triggers. It is a server of its own, `build/engine` (6al), not an option of the proxy: which
serves a database is which program its clients are given (section 7).

The engine runs the IR (`spec/ir.md`) with what the lowering knew and did not write (6e), and its own forms that have no IR (`truncate`, a rename,
`create sequence` and others, given their effects by the server, 6at). Anything else is refused with a rule tag before it runs.

## 2. What the language gives, and what it does not

Read from the compiler's `docs/file-writes.md` and builtins:

* **Files:** `file_pwrite`/`file_pread` at an offset, `file_sync` (`fsync(2)`), `file_truncate`, `file_size`, `file_lock` (`flock`), `dir_rename`
  (atomic in one directory), `dir_sync`, `dir_open_new`, `dir_remove`. No `fdatasync`; an append handle's `pwrite` still appends.
* **A failed sync is fatal.** After `EIO` the kernel may have dropped the dirty pages and cleared the error, so a second `fsync` can say `Ok` for
  data that is gone. The engine ends the process on any failed write or sync and never retries (6ay, 6bm).
* **Durability claims are for Linux only**: on macOS `fsync` does not flush the drive's cache.
* **No ordered container** in the standard library: the engine brings its own pages, tree and sort.
* **Memory** is regions of 64 KiB and heap boxes; everything a connection holds is allocated once when the server starts.
* **A path a capability would not take is a trap, not an error.** `open_read`, `open_new`, `open_rw`, `open_dir` and the other operations of an
  `Fs` end the process with `SIGILL` on a path with two dots in a row anywhere in it (`a/../b`, and `x..y` too) or of 4,096 bytes or more; the
  compiler's `docs/filesystem.md` 1.1 and `docs/processes.md` 4.13 state the rule, and `fs_covers` asks it first. So every program here asks
  `fs_covers` of each path its command line names before it opens anything, and refuses one it would trap on (6eo).

## 3. Decisions

**D-M3-1. The state of a branch is a copy-on-write B+tree** of 4 KiB pages, each with a CRC-32. A write never changes a page a root names
(D-M3-10 aside): it writes new pages along the path and a new root. A **branch is a root slot**, so a fork is O(1) and branches share unwritten pages
(6o, 6dc). An LSM is rejected: a consistent branch would need a manifest as complicated as the tree, and point reads suit a B+tree.

**D-M3-2. History is entries in the branch's own tree** (D-M3-9), not old page versions (which would keep erased rows inside them) and not a separate
store (which would need its own torn-tail repair and its own order against the superblock). **A page no root names is overwritten with zeros when
it is freed** (a sweep, 6c, or a purge, 6bh), since it may hold an erased row.

**D-M3-3. The superblock is the commit point, and the log is in the tree.** A commit writes its pages (rows, history, index entries, the log's
record, facts and statements, 6as, 6au) and the catalog page, `fsync`, then the new root into the **superblock** slot that is not current (pages 1
and 2, alternating, each with a CRC and a sequence number), `fsync`; the valid one with the larger sequence is current. A record and its rows are
durable together; there is no second file to order and no separate WAL. A commit is acknowledged only after the superblock's `fsync` (6al).

**D-M3-4. The executor interprets the IR**, with the side information of 6e; no second parser. There are no per-feature flags: a statement the engine
cannot answer as PostgreSQL does is refused with a rule tag (`engine-unsupported`, `engine-order-dependent`, `engine-ambiguous-error`,
`engine-too-big` and the rest of `src/codes.cho`) before anything runs.

**D-M3-5. Types.** Columns are `bigint`, `integer`, `smallint`, `boolean`, `text`, `timestamp`, `timestamptz` (6bp) and `json` (6ec); an interval,
`jsonb` and `numeric` are types of values only (6di, 6dm, 6ew); `numeric`, `varchar` and `bytea` columns are refused (6cz). **Text compares as bytes** (`C` collation; the differential
database is made with `LC_COLLATE=C`; locale ordering is not claimed). NULL follows three-valued logic and sorts last ascending, first descending.

**D-M3-6. The row image is the capture's**, `to_jsonb(row)::text`, reproduced byte for byte (6d) and equal to PostgreSQL's (C150). Each side salts
every row version with random bytes of its own (6ag), so their `changes` roots differ; the shadow run compares a root of the unsalted images (6dy 3).

**D-M3-7. Everything below the executor goes through one pager** with a numbered *crash point* at each write and sync; the test program stops at point
*n*, a write torn at 0 or 100 bytes. A failing `fsync` is made by a shim in the server (6bm), a failing write by a file-size limit (6ay).

D-M3-8 (a branch is one tree) is in 6g, D-M3-9 (the history) in 6n, D-M3-10 (a statement's own pages written in place) in 6p.

## 4. What was measured

`scripts/measure_fsync.py` (kernel calls from Python, an ext4 virtual disk in the sandbox, 300 repeats; two runs agree):

| what | median |
|---|---|
| `pwrite` of 4 KiB, no sync | 0.5 µs |
| `pwrite` of 4 KiB and `fsync` | 107 to 115 µs |
| deltas, 3 pages and a superblock, three fsyncs | 530 to 580 µs (95th percentile 0.8 to 1.0 ms) |
| the same without the superblock, two fsyncs | 230 to 310 µs |

A commit through the server: 2.10 to 2.36 ms with its log signed and recorded, 1.41 to 1.48 ms without (`python3 scripts/measure_commit.py ENGINE
300`, 6dg). M3 is not a speed project: its gain is no PostgreSQL round trips, and cheap fork and `AS OF`. The timings are for **this disk**: a virtual
disk may not honour a flush, an SSD with a volatile cache may be faster or slower, a spinning disk is two orders of magnitude slower. The crash test,
not this table, is what matters.

## 5. Gates

All run by `scripts/check.sh checks`, which CI runs with the mutant shards; a surviving mutant fails CI.

1. **Model test of the tree** (`tests/btree_check.py`, `tests/pstore_check.py`): random operations against a Python model, with restarts; a flipped
   bit in any page is refused by its CRC.
2. **Crash points** (`tests/engine_crash.py`, 6m): stopped at every durable step, the engine restarts with exactly the last commit whose superblock was
   written whole, and takes writes.
3. **Faults** (`tests/engine_wire.py` `disk_full`, `sync_failing`; 6ay, 6bm): a failed write or sync stops the server with no retry and no
   acknowledgement; after a start every acknowledged row is there and the log verifies.
4. **Differential against PostgreSQL** (`LC_COLLATE=C`; 16 here, 18 in CI): `tests/eval_check.py` (expressions) and `tests/engine_check.py` (random
   histories), compared on SQLSTATE, names, types, rows (as sets, or lists where `order by` decides), tags and every write's changes; fixed statements
   the engine must answer; refusals made on purpose, pinned with PostgreSQL's outcome beside them.
5. **Shadow run** over the end-to-end suites with no divergence; what it compares and measures is 6dy.
6. **The declared subset is what these hold**: the engine answers what the differential holds to PostgreSQL and refuses the rest with a tag.

## 6. Slices

- **M3a** (6b): page file, superblocks, copy-on-write B+tree, fork.
- **M3b** (6c): the sweep, freed pages reused.
- **M3c** (6d, 6g): tables, the row and its image, the catalog in the tree, `create table`, `drop table`.
- **M3d** (6e to 6h): the evaluator; `insert`, `update`, `delete`, `select` by key, with `changes`.
- **M3e** (6g, 6h): predicates, range scans on the key, `order by`, `limit`, `offset`, `distinct`, `in`, `case`, `cast`, `like`.
- **M3f** (6i, 6j): aggregates, `group by`, `having`.
- **M3g** (6k, 6l): joins.
- **M3h** (6q, 6r; indexes 6bo): `add column`, `create index`, `drop index`.
- **M3i** (6n, 6o; on the server 6be, 6bf, 6dc, 6dd): history, `AS OF`, fork, erase, merge.
- **M3j** (6s): J1 and J2 (6v), J3 (6am, 6cz, 6da), J4 (6af to 6ah), J5 (6dy), J6 (6al and after), J7 (6cz, 6da, 6dt). A sibling's workload has not
  been followed for 24 hours.

## 6b. M3a

`src/pager.cho` (pages by number, a CRC each, the crash hook), `src/btree.cho` (get, put, delete, ordered scans; no recursion), `src/pstore.cho`
(superblocks, catalog page, commit), `proxy/btcheck.cho` (a harness), `tests/btree_check.py`, `tests/pstore_check.py`.

* **The superblocks are pages 1 and 2 of the page file**: one handle, one `fsync` target, and a superblock protected by its CRC, not a sector's
  atomicity. The first page handed out is 3.
* **A torn superblock write can be whole**: the rest of its page is zeros, so a write cut at 100 bytes makes the commit visible and one of 1 byte does not.
* **The catalog is 16 root slots.**
* **A crashed creation is refused, not repaired**: a file that is not empty and holds no valid superblock is refused (`err 102`), so a flipped bit in
  the only superblock cannot lose a database silently. Such a file holds no commit and is removed by hand.
* **Thin pages are not merged**: a delete that empties a leaf drops it.

The tests build 40,000 100-byte keys (three levels, internal splits) and delete them in key order and in reverse.

## 6c. M3b: the sweep

`pstore.sweep`: a page is *named* if reached from the trees as they are now or from the catalog of **either** superblock on disk (the older is the
fallback for a damaged current one). Every other page is zeroed, put on the free list (65,536 pages) and handed out before the file grows; the sweep
ends with an `fsync`. A crash mid-sweep leaves only pages nothing names: nothing to repair. It is mark and sweep, its cost the file's size. The server
runs it when the file has grown (6aw) and at start (6ay); an erase purges instead where it can (6bh). What a `delete` removed stays in the history
(6o); only an erase removes it from the file. `tests/pstore_check.py`: a file rewritten for 60 commits stays 5 times smaller; uncommitted work
survives; the fallback works; the `fsync` is seen with `strace`.

## 6d. M3c, part 1: the row, its image and its keys

`src/row.cho`: a table definition, the stored row, and its **image** (`to_jsonb(row)::text` byte for byte: shorter names first, `", "` and `": "`,
jsonb's escapes), **plain key** (`jsonb_build_array(<key columns>)::text`) and **stored key** (integers big-endian with the sign bit flipped, text
with a terminator, so stored keys sort as the columns do). `tests/row_check.py`: 1,051 random rows of 40 random tables, all three equal to
PostgreSQL's. Text must be valid UTF-8 with no zero byte; what does not fit is refused, never cut.

## 6e. What the IR does not carry, and the executor needs

The IR was made for effect inference and omits the kind of a literal (`true`, `1.5` and `'x'` are all `Const bytes`), a table's columns (`Ddl` is a
kind and a name) and a select's output names. So the lowering writes beside the IR each `Const`'s kind (integer, other number, string, `true`,
`false`, `null`), a `create table`'s column definitions, and the output names (`lower.output_names`, 6s). The IR stays what the log commits to; the
executor refuses a statement whose side information does not match its IR. Replaying statements from the log (L3b) would need this recorded: open.

## 6f. M3d, part 1: the expression evaluator, against PostgreSQL

`src/eval.cho`: comparisons, three-valued `AND`/`OR`/`NOT`, integer arithmetic at PostgreSQL's widths with its range and division errors,
`[NOT] [I]LIKE`, `||`, `IS [NOT] NULL`, `IN`, `CASE`, `CAST` between integers, booleans and text.

**It may refuse; when it answers, the answer is PostgreSQL's (C149).** `tests/eval_check.py` runs random expressions as `select <e> from t` over rows
with nulls and each type's limits, comparing `pg_typeof`, values or SQLSTATE: six seeds of 4,000, no disagreement, about 9 % of PostgreSQL's answers
refused. Refused on purpose: non-integer numbers, `varchar` as a cast target, a literal beside a non-integer in arithmetic, `IN` over mixed types or
with a failing member, a cast between `bytea` and an integer (6j), and **any error computed from constants alone**.

Reproduced: the **leftmost** type error, with `CASE`, `AND`, `OR` checking a condition is boolean before reading on; an operator given a **constant
NULL** folded at plan time (so the other side's error never happens), likewise a constant `false` in `AND` and a `CASE` of constant conditions;
**`- 2147483648` is an `integer`**; `x IN (...)` as an array of the column-free members at one type plus separate comparisons; `varchar` as a type of
its own; reading an integer from text stops at "out of range" (`22003`) before what follows the digits, so digits then other text are answered
(`22P02`) only below five digits (6z).

## 6g, 6h. M3d, part 2, and M3e: the statements

`src/tables.cho` (the catalog), `src/exec.cho`, `src/execs.cho` (SELECT), `src/execw.cho` (writes and DDL), `proxy/enginecheck.cho` (the test
program: statements on standard input over a page file), `tests/engine_check.py`.

**D-M3-8. A branch is one tree.** A key is a table's number (`u32`) then the row's stored key; table 0 is the catalog, keyed by table name, holding
the table's number, its definition and each column's marks (`not null`, a default, a range, an identity). So a fork is one copied slot and the
sweep knows nothing of tables. *Cost:* `drop table` deletes rows one by one. A key or row past the tree's limits is refused `engine-too-big`; a text
over 512 bytes is stored out of line (6dh).

**A statement is a new root, or nothing**: it writes into a copy-on-write descendant of the tree it read, dropped if it fails. An `update` reads the
rows as they were before it; a failed statement changes nothing, with no undo code.

**Which error.** PostgreSQL's first error depends on its row order and its cost-ordered conditions, neither reproduced. So the engine finds **every
error the statement could raise**: one SQLSTATE is the answer, several are `engine-ambiguous-error`. Where whether there is an error depends on order,
`engine-order-dependent`: an `AND` where one condition errs and another is false or null for that row; an `update` moving a key onto one another row
vacates (`set id = id + 1`; a key meeting a row that stays, or two rows taking one key, are a certain `23505`); a `limit` or `offset` over a row that
errs. Six such statements are pinned (with rows stored 3, 2, 1, PostgreSQL answers `where k > 2 and 10 / (k - 2) > 0` written either way round, and fails
`update t set k = k - 1` but not `k + 1`), so a planner that changes them is noticed. An `insert` stores its rows in order, so its first error is exact; its constants' errors come first, as at plan time.

**Assignment** is PostgreSQL's: a string literal read as the column's type, an integer into another width with a range check (`22003`), anything into
`text`; any other pair `42804`.

**`changes`**: per row the table, plain key, image before and after; an unchanged row left out, a changed key a delete and an insert. The oracle is
PostgreSQL's table read before and after.

**Order.** Integers as numbers, false first, text as bytes, nulls last ascending; ties in key order, compared as sets. An unaliased output column is
named as PostgreSQL names it (a cast after what is cast, a CASE after its ELSE), and a bare name in `order by` is an output column first, so `select
cast(k as text) from t order by k` orders by the text. `null / 0` is null.

**Lookup and range scan by key** (`bounds`). When the key is one integer or text column and a top-level condition compares it with a constant or a
bound parameter (a string or parameter against an integer key read as that integer), only those keys are read, provided no condition of the `where`
can err (each made of columns, constants, comparisons, `AND`, `OR`, `NOT`, `IS NULL`, `IN`: a *quiet* condition), since a row not read is an error not
found. `where k = $1` on 100,000 rows: 0.11 ms (200 lookups, by hand, 6bo).

**The test** (C150): a random history run by the engine in two processes with a commit and a sweep between, then by PostgreSQL, a refused statement
rolled back there; fixed statements the engine must answer, so that refusing more cannot pass as "never wrong".

## 6i, 6j. M3f: aggregates, `group by`, `having`

`src/execs.cho`; the evaluator's slots in `src/eval.cho`.

**Answered:** `count(*)`, `count(x)`, `sum` of `smallint` and `integer` (a `bigint`), `min`, `max`; `group by` (an integer constant is an item's place);
`having`; `order by`, `distinct`, `limit` over groups. Later: `string_agg` (6cj), `distinct` inside an aggregate (6dl), `json_agg` (6dm). **Refused**
(`engine-unsupported`): `sum` of `bigint` and `avg` (a `numeric`, which the engine does not compute by an aggregate, 6ew), an aggregate directly inside one, in a `where` or a `group by`.

**How.** Rows the `where` lets through give their group values and aggregate arguments; without `group by` they are accumulated as read, with one they
are kept, sorted and accumulated by run (262,144 rows or 16 MiB, else `engine-too-big`). `having`, items and `order by` are computed once a group over
*slots* (one per aggregate and per `group by` occurrence), so the group phase cannot read an ungrouped column.

**`42803`**: a named column must be inside an aggregate or a `group by` expression, compared as IR bytes. Where PostgreSQL frees more (the key among
the `group by`; a cast to the column's own type), the engine refuses.

**Errors** as 6g, and order-dependent also under `select distinct` (over items that cannot differ it is a `limit 1`) and for a `sum` that could leave
`bigint` in some row order (untested). **A `having` with no aggregate is a condition on rows**: PostgreSQL moves it into the `where`, and `having false`
reads nothing; so in such a query any row's or group's error is `engine-order-dependent`. `group by - 1` is a place (`42P10`); a constant under any
number of minus signs is refused there and in `order by`.

**Two PostgreSQL versions.** The tests print the server's version. 16.15 has no cast between `bytea` and an integer (`42846`); the CI runner's newer
version has one, so it is refused. A refused statement's PostgreSQL outcome is held on version 16 and printed as a note otherwise. **The engine answers
only where the versions it is tested on agree**, or as the newer minor release of 16 where that corrected an error of the older (`right`, 6dl 3).

## 6k, 6l. M3g: joins

`rows_next`, `join_load` (`src/execs.cho`), `bind_join` (`src/exec.cho`).

**Answered:** `from a, b`, `join ... on`, `left join ... on`, up to eight tables, a table joined with itself by aliases (6dl). An `on` sees only its own
join's tables (`42P01` otherwise; a comma binds looser than `join`).

**How.** A nested loop in written order: the first table from the tree, the others read once into memory (16 MiB, 262,144 rows), each `on` computed as
soon as its table is bound, a `left join` with no match binding nulls once. The first table is filtered by its own conditions first (6dt, 6dw), and a
later stored table is searched by the columns its `on` equates to earlier values (6dx); otherwise a table is read whole per row. No hash join.

**Conditions must be quiet.** PostgreSQL pushes conditions down and picks order and method, so whether an erring condition errs is its planner's. With
`fw` = (1, 5), (9, 0) and `fz` = 1..3, `select fz.k from fz, fw where fz.k = fw.wk and 10 / fw.m > 0` divides by zero in PostgreSQL (the `fw`
condition is computed for (9, 0), which joins nothing), while `... join fw on fz.k = fw.wk and 10 / fw.m > fz.k` answers `1`. So with a join every
`where` and `on` condition must be quiet (6h; a parameter is quiet, 6cs), else `engine-unsupported` before a row is read; then the joined rows are the
same for every plan. Grouping by a joined table's key is refused, not decided.

**Not built:** `right` and `full` joins, `using`, `natural`.

## 6m. Gate 2 with statements: a crash at every durable step

`tests/engine_crash.py`: six commits (creates, multi-row inserts, key-changing updates, deletes, a dropped table, three sweeps), 94 writes and syncs,
stopped at each with the write torn at 0 and 100 bytes; a new process reads every table. It always finds **exactly the commit expected** (C156): the
last whose superblock was written whole before the step; every state is reached. A third process then creates, commits and reads a table: the file
takes writes. The step count is held under 1,200, so a statement that stops writing its own pages in place (6p) is seen. Every run gets the same seed
of salts (`!seed`), since salts decide which pages a commit takes. A torn superblock write may be whole, and the test allows either answer for that
step only; a crash while a new file's superblocks are first written leaves a file that is refused (6b). It is not a power failure test: only a failing
`fsync` (6bm) and real power loss would show what a machine loses unsynced.

## 6n, 6o. The history inside the tree: AS OF, a fork, an erase

`remember`, `put_key`, `del_key`, `as_of`, `last_txn`, `mark_txn` (`src/exec.cho`); `erase` (`src/execw.cho`); `!txn`, `!asof`, `!fork`, `!branch`,
`!erase` in the test program.

**D-M3-9. The history is undo entries in the branch's own tree:**

    0xFFFFFFFF, then (2^63 - 1 - t) as 8 bytes, then a key K of the tree   ->   what K held before transaction t first wrote it: `0` (nothing), or `1` and the value

*t* counts the branch's transactions from 1. Every write of a key outside the history (row, catalog entry, counter) first records this, unless *t*
already has an entry for K. The last transaction's number is kept by itself, never derived from the newest entry (erasing entries would reuse a number).
Each entry is also findable by key (6bi).

* **`AS OF t` is the tip with the entries after *t* applied**, newest first (hence the inverted number), onto a throwaway root: an ordinary tree, read by
  every statement unchanged, dropped tables included. A write meanwhile is `engine-as-of-write`; a trimmed past `history-trimmed` (6bb).
* **A fork carries its history**, shared page for page. **A commit is atomic with its history.** **Erasing a row is deleting its entries** and the row.

**A `delete` is not an erasure** (C158): an updated and a deleted row are in the file two commits and a sweep later and read `AS OF`. After `!erase
delete from T where KEY = CONSTANT`, two commits and a sweep, no byte of either is in the file and no earlier `AS OF` has them; a third row keeps its
past. On the server: `cancho_erase` (6bf).

**Tested**: a random history of some 300 writes cut at 11 points, each read again later (another process, after sweeps, on a fork, on its source): all
equal on 16 seeds. *Cost:* each write records an entry and its by-key entry; `AS OF` costs about 7 µs an entry
undone (6bj); the history grows until trimmed (6bb).

## 6p. A statement writes its own pages again in place

**D-M3-10. A page handed out since the statement began is no root's yet, so it may be written again where it is.** The pager marks pages handed out in
a *window* (`pager.begin`, per statement); when the tree replaces a marked page it writes over it (`new_page`). A page from before the window is never
touched, so a statement is still a new root or nothing, `AS OF` a throwaway tree, a fork free. *The bargain:* within a window the caller uses only the
newest tree; `btcheck`, which reads old roots at will, opens no window.

**Measured** (`enginecheck`, one process, no `fsync` between statements, 20,000 rows of an integer key, an integer and a short text): 324 MiB after
inserts one a statement (16 KiB a row), 69 MiB at 100 a statement; an update of every row grows the file by 3.7 MiB. Four mutants (overwriting a named
page, keeping old marks, overwriting the wrong page of the path) are killed by wrong answers; reuse switched off is caught by 6m's step count.

## 6t. Speed: a cache of checked pages, a scan that stays on a leaf, a statement's pages written once

1. **A page cache** (8,192 slots, 32 MiB): a page is read and CRC-checked once; one written, zeroed or damaged is dropped first.
2. **A scan stays on a leaf** (`btree.scan_step`), walking from the root only when the leaf is used up.
3. **A statement's own pages are written once**, when its window closes or at a `sync` (or when their slot is wanted), all before the `fsync` that
   precedes the superblock.
4. **Nothing above a page written in place is written again**; the walk down reads upper pages in the cache.

`tests/engine_big.py`: 30,000 rows rewritten five times after sweeps scattered the free pages, so a statement's pages compete for slots; the sums a model
predicts are read back from a new process and `AS OF` the first load.

## 6u. What PostgreSQL does on a write, and what was taken from it

Profiled (`valgrind --tool=callgrind`, an update of every row) beside PostgreSQL's source (`heapam.c`, `bufpage.c`, `nbtinsert.c`, `xlog.c`), which
changes a page where it is in its buffer pool and is durable by a log of changes.

**Taken:** (1) a leaf of the open window already marked to be written is changed in place (`put_in_place`, `del_in_place`, `pager.own`); (2) the
history entry is written from what is in hand (the old row of an update or delete; the key an insert just found absent: `remember_known`), except inside
a transaction of several statements (`set_once`); (3) a lookup reads the leaf where it is (`leaf_get`).

**Measured** (C162; `enginecheck`, no `fsync` between statements; PostgreSQL 16.15 over a socket, durable at every statement; same machine and statements):

| | PostgreSQL | the engine |
|---|---|---|
| 20,000 inserts, one a statement | 1.6 s | 2.4 s |
| the same, 100 a statement | | 0.73 s |
| a select with a predicate on a column not the key | 3.5 ms | 6 ms |
| `count(*), sum(a)` | 1.4 to 20 ms | 7 ms |
| an update of every row | 0.09 s | 0.14 s |
| a delete of half the rows | | 0.12 s |
| a row by its key | 0.08 ms | 0.03 ms |

A many-row statement is within a factor of two of PostgreSQL; a one-row one copies a path of pages and writes it at the end, which is D-M3-3 (no log of
changes), not a slow loop. **Not built:** slotted pages and binary search (a page format change); the last leaf remembered; a log of changes with pages
written later, which would cut a one-row commit from sixteen thousand bytes to a hundred but turns D-M3-3 round and touches every crash test.

## 6q, 6r. M3h: `alter table ... add column`, `create index`, `drop index`

`alter_add`, `create_index`, `drop_index` (`src/execw.cho`).

**`add column`** writes every row again with the default or null (PostgreSQL keeps the default beside the definition: same answers, other cost). A `not
null` column with no default is `23502` on a table with rows, taken on an empty one; a name there is `42701`; a second key `42P16`. `AS OF` before it
reads the old shape; each row's change is a fact (6ai).

**Indexes** are in the catalog under `0x00000000, 0x01, <name>` (a table name cannot begin with byte 1), valued with the table's name and, for an index
built, its number, columns and condition (6bo). Tables and indexes share one namespace (`42P07`); `drop table` takes its indexes; `drop index` of a
non-index is refused by the lowering. Indexes, unique ones too, are built and used (6bo).

`tests/engine_check.py`, 8 seeds of 3,000 statements with these: no disagreement.

## 6s. M3j: what stands between the engine and a client

- **J1. The answer as a client sees it** (6v): names (`lower.output_names`: an alias or PostgreSQL's made-up name, a `*` expanded; held to
  PostgreSQL's row description), types, text values, tags; constraint messages are 6dr's (`src/cmsg.cho`).
- **J2. Transactions** (6v).
- **J3. Parameters and the extended protocol** (6w, 6am, 6cz, 6da). *Gate:* `tests/ext_e2e.py`'s statements on the engine.
- **J4. The facts of a commit** (6af to 6ah). *Gate:* the three L3a verifiers accept the engine's log; its images equal the capture's (C150).
- **J5. The shadow run** (6dy): the proxy copies its traffic to a comparator that replays it to the engine's server and compares answers and committed
  rows. *Gate 5:* a workload long enough to matter with no disagreement, measured by how much the engine answered.
- **J6. Serving**: the engine's server (6al on), `AS OF` (6be), `cancho_erase` (6bf, 6du), `cancho_fork`, `cancho_merge` (6dc, 6dd). *Gate:* the
  proxy's end-to-end suites with the engine in PostgreSQL's place.
- **J7. What clients ask beside statements**: psql, psycopg 3, psycopg2, pg8000 and asyncpg run on the engine alone (6cz, 6da, 6ey);
  `information_schema.tables` and `columns` are answered (6dt), and of `pg_catalog` what psql's `\d`, `\dt`, `\dn`, `\l` (6ee) and `\d TABLE`
  (6ef, 6eg) read, no more.

M3's exit is met for the engine and its server, a failing `fsync` included (6bm). M4's ("one cancho product runs on it in daily use") cannot be met
from inside this repository.

## 6v. J1 and J2: the answer as a client is sent it, and transactions

**J1.** `src/answer.cho`: PostgreSQL's type identifiers, values as its text (`t`/`f`, signed digits, text as is, `\x` hex for `bytea`, nothing for
null), tags (`INSERT 0 3`, `SELECT 2`, `CREATE TABLE`), compared with **the bytes of PostgreSQL's** `CommandComplete`, `RowDescription` and `DataRow`
(C164).

**J2.** A transaction is a tree of its own its statements build on; `commit` makes it the branch's under one history number, `rollback` drops it. As
PostgreSQL (C165): a failed or refused statement fails the transaction (then `25P02` to the end, and `commit` answers `ROLLBACK`); `begin` inside one
is taken, but `25P02` in a failed one; `commit` and `rollback` outside one are taken; DDL is transactional. The state reported (`I`, `T`, `E`) is
compared after every statement. A key written twice keeps its first history value, tested with `AS OF` before transactions of several statements.

`tests/engine_check.py`, 20 seeds of 3,000 statements with transactions: no disagreement; 880 of the 37,627 statements PostgreSQL answers refused
(2.3 %). A plain `begin` has the database to itself (6aq); one naming its isolation level runs beside others (6bv, 6bw). Savepoints are refused by the
parser.

## 6w. The first user: `cancho-hooks`, and parameters

`cancho-hooks` (webhook delivery) keeps three tables and sixteen queries (copies in `tests/hooks/`), all of types the engine has; its database is not its
source of truth; it is a product somebody runs. Its needs set the order of 6w to 6ar.

**Parameters.** A parameter is, to PostgreSQL, nearly a string literal: untyped until it meets a type (a comparison, a cast, a column), then read as
that type. So the evaluator gives a `Param` its bound text as an untyped literal, or null (since 6ey a Parse that declares no type has the type
PostgreSQL infers written as a cast, and what follows holds where it does not). Where it differs, the engine refuses: (1) *a parameter has
one type per statement* (its first use's: `n > $1 or s = $1` errs where literals would not), so the engine answers one used once, one cast the same
at every use, or one whose bare uses all meet one column type (6cg); `between` and `in` are several uses; (2) *one that meets no type is `42P18`*
(`$1 is null`), and the engine refuses more than PostgreSQL here (`$1 = $2`); (3) *the statement must name every bound parameter and no other*
(`params_fit`). A string or parameter in an `in` among integers of several widths is refused.

`tests/engine_check.py`, 20 seeds of 3,000 statements, three in ten with literals made parameters, by the extended protocol: no disagreement; 7,140 of
13,355 with parameters answered (C166).

**The checklist** (`tests/hooks_check.py`, C167): schema and 54 calls on both, answers and tables compared after each: **15 of 15 schema statements
and 14 of 16 queries**, the test's floors. The two left are 6ad's.

## 6x. The schema of hooks

| in the schema | in the engine |
|---|---|
| `... if not exists` (table, index, column) | the name there: nothing changes, the statement's own tag. As PostgreSQL (`indexcmds.c`): a table or column name is tested first; an index's condition and columns are read first |
| `primary key (endpoint, event, replay, attempt)` | a key of several columns |
| `check (id between 0 and 999999)` | a check of any expression the engine computes (6bz); a row it is false for is `23514` |
| `alter column endpoint type bigint` | nothing if that is its type; any change refused |
| `create index ... where enabled` | a partial index on a boolean column; any other condition refused |
| identity column, `create sequence` | 6y, 6ad |

`23514` joins `23502` and `23505` as a row's errors; several different ones are `engine-ambiguous-error`.

**Not for the proxy.** The guard (`src/guard.cho`) shares the parser, and these forms were not examined for what the proxy promises. So the parser marks
them (`st[12]`, `engine_form` in `src/stmt.cho`, carrying the refusal the guard gives) and the guard refuses them; only the engine reads past the mark.
`proxy/stmtcheck.cho` and `proxy/lowercheck.cho` do the same. `tests/engine_check.py`, 20 seeds with these forms: no disagreement.

## 6y. An identity column: the one thing a rollback does not take back

**PostgreSQL:** each row an insert reaches draws before it is tested; a draw is never given back, by a failed statement or a rollback; a value given to
the column is `428C9`. A counter in the tree alone would be given back, so:
- it is in the catalog (`0x00000000 0x02` and the table's number), which a commit keeps, a fork copies and a crash leaves as of a commit;
- every draw is also noted outside the tree (`exec.seq_note`); the session writes the notes into the surviving tree when the drawing tree is thrown away
  (`exec.seq_replay`, after a failure or at a rollback), or drops them (`seq_forget`);
- an insert failing before any row is stored drew nothing; one failing at row r drew r + 1;
- the counter is not in the history: `AS OF` never draws.

*Refused:* a value given to it (but to one declared `generated by default`, 6es), one added to a table, a second one, a non-integer one. `serial`
uses the same counter (6bx). Each branch has its own
counter from the fork, so branches give the same ids; a merge does not merge counters. `tests/engine_check.py`, 20 seeds, three tables in ten with one:
no disagreement; a refused statement is taken back in PostgreSQL with its sequences set back (`take_back`).

## 6z. `on conflict do nothing`

A row whose key is there, or was stored earlier in the statement, is left out with no error, after its nulls and ranges are tested; it has still drawn
from an identity column. The tag counts rows stored. A target and `do update` are 6ce. An engine form. 20 seeds: no disagreement. The rule of 6f for
digits followed by text came from here (`cast('3000000000 7abc' as integer)` is PostgreSQL's `22003`); C149 holds for it by refusing.

## 6aa. `returning`

The parser builds beside the statement a `select <items> from <the table>`; the engine runs it over no rows before the statement (types, names, errors
raised before anything is written or drawn) and over the rows the statement kept after (`exec.ret_row`, `exec.scan_next`). *Refused:* an item that can
err for a row (arithmetic, a cast other than to `text`, 6cd), since PostgreSQL would err with earlier rows written; an aggregate. Rows are compared as a
set. 20 seeds with `returning` on two in ten writes: no disagreement.

## 6ab. `coalesce`, `greatest`, `least`

The parser reads the three reserved words as calls before `(`; they lower to `Call` like any function and the proxy passes them. The type is the
arguments' one type. `coalesce` returns the first non-null and does not compute the rest (an error later is none: the evaluator carries errors as
values); `greatest`/`least` compute all, skip nulls, are null only if all are. Refused: a constant argument that errs. Reproduced from PostgreSQL's
planner: *`coalesce` of a constant is that constant* (`coalesce(null, 3000000000, x)` into a smaller column is `22003` whatever the rows; a parameter is
a constant here), and *an aggregate under an operator folded to null is never computed*, so a grouped expression that is constant and holds an aggregate
is refused. `nullif` is 6ch. `tests/eval_check.py` four seeds of 4,000 and `tests/engine_check.py` 20 seeds: no disagreement.

## 6ac. A scalar subquery, and `insert ... select` with no table

**An uncorrelated subquery** is computed once: the driver (`drive.prepare`, 6ae) runs it and puts a cast parameter in its place (`($3::bigint) < 64`).
Parser, lowering and IR are unchanged; its SELECT is held to the token and recorded (6co). Its value is no plan-time constant, so an error made of it is a
row's; but a condition with no column is computed once before any row, and an error there is `engine-order-dependent`. PostgreSQL computes a subquery
only if reached, the engine always: one that errs or is refused refuses the statement; more than one row is `21000` where that is certain (6dj). A
subquery among output columns names its column; subqueries among items are 6cl; correlated ones 6ci, 6cl.

**`insert ... select` with no `from`** is a `values` row with a condition kept as a SELECT, computed first. An engine form. With `from`: 6dk.
20 seeds with scalar subqueries and these inserts: no disagreement.

## 6ad. A sequence, where its value is drawn once for certain

`create sequence [if not exists] name [minvalue n] [start [with] n]` is 6y's counter under its own name (among tables' and indexes'; never below 0).
`nextval` has an effect and the evaluator computes expressions more than once, so the driver puts the next value in place of `nextval('name')` and the
insert draws when its row is reached. Answered only where PostgreSQL computes it once for certain: **in an insert, once, in the first row, with nothing
before it that may leave it uncomputed** (`case`, `coalesce`, `and`, `or`, `in`) and no row condition; an error before any row is stored in a statement
that draws is refused (before or after the draw cannot be told), as for an identity beside a subquery. Elsewhere `nondeterministic`; a SELECT with no FROM
that draws is 6dn. `setval`, `currval`, `lastval`, `drop sequence` and options other than `minvalue`, `start` and `maxvalue` (6dn) are refused. 40 seeds:
every value PostgreSQL's, through failures and rollbacks.

**Hooks' two queries not answered, left to hooks:** `delete_endpoint` uses `setval` to protect only the largest id, deleted, which `create_endpoint`
already skips; `prune_attempts` chooses rows by `ctid`, a place in PostgreSQL's file the engine will not invent (by key it is `order by at_ms, endpoint,
event, replay, attempt limit $2`).

## 6ae. The text pass is the engine's, and tested as it is

Finding subqueries and `nextval` in the text and rewriting the statement is `src/drive.cho` (`prepare`), with 13 mutants (subqueries of several rows or
columns, failing, after `in`, among outputs, of no row; `nextval` in a later row, under `case`, after `coalesce`, twice, outside an insert, the value
drawn; the parameters named). 40 seeds: no disagreement.

## 6af. J4, first part: the facts of a commit, from the engine

`changes` is a hash over a commit's **facts** (`docs/spec/state.md`): per row changed, net, the table, the key and the hashes of the image before and
after, in `(table, key)` order. After each successful statement, `exec.facts_take` folds its changes into the transaction's facts, a tree in the page file
keyed by table, a zero byte and the key's commitment (6ag), holding the hash as first touched and as now; a row inserted and deleted is no fact. At commit
`exec.facts_changes` computes `changes` with `src/state.cho`, the proxy's and verifiers' code.

**Test** (C175): `tools/state.py` and `tools/l3a.py`, a second implementation, are fed what **PostgreSQL's** tables show changed, netted per transaction,
and their hash is held to the engine's at every commit, DDL included. 20 seeds of 3,000: equal throughout.

## 6ag. J4, second part: salts, so that what is erased cannot be guessed back

A row's hash is over a 16-byte **salt** and the image; a fact's key is a **commitment** over the key's salt and the key; erasing destroys the salts
(`docs/spec/l3a.md` section 9), so a guessable image cannot be found by hashing guesses (C135).

- A row's value is `key salt (16) || row salt (16) || row`. The key salt is made at insert and kept while the row is there; the row salt is new at every
  write that changes the row; a row put back under a deleted key is new, with a new key salt.
- The history keeps salts with values, so `AS OF` and a fork carry them and an erase removes every one.
- An update that changes nothing writes nothing; a key move is a delete and an insert.

*Where salts come from.* cancho has no randomness, and a salt that could be recomputed would survive its erasure. The driver reads 32 bytes from
`/dev/urandom` at start; each salt is the first 16 bytes of `SHA-256(seed || counter)`; the seed is never stored. A write of a row with no seed is
`engine-no-entropy`; a test may give one (`!seed`).

**Test** (C176): the commitment and hashes recomputed **in Python from the specification's formulas** and netted, held to `tools/state.py`; every row
followed through the history (each salt the one the previous write gave, key salts stable, none given twice). After an erase, two commits and a sweep, no
salt the row ever had is in the file.

## 6ah. J4, third part: a commit from the engine, read by the verifiers

- *The head of the log is in the branch's tree* (`0x00000000 0x04`, `tables.head_key`: the last commit's number, id and `state`). `facts.seal` makes the
  next commit and writes the new head into the transaction's tree, so both are durable or neither. The first commit is number 0, with no parent.
- *Made with the proxy's code* (`build.encode`, `build.id`, `build.sign`, `state.state`): `changes` from the facts, `state` from the parent's, effects
  from the statements (6au), the schema (6bc, 6bl), token, principal and time (6at). The signing key is the server's (6as), or given to the test program
  (`!log`).
- **A commit that cannot be recorded is not made**: the statement is an error and its rows are not there.

**Test** (`tests/engine_log.py`, no PostgreSQL; C177): fixed and random histories in two processes on one page file; the log, facts and row dump pass
`tools/verify.py` and **the three L3a verifiers** (`tools/l3a.py`, `build/l3averify`, `tests/third/l3a_third.py`) with `ok ... final`; tampered files are
refused (`changes-mismatch`, `facts-image`, `replay-final`, a record cut out). 12 mutants, killed by `seq-gap`, `parent-count`, `bad-signature`,
`state-mismatch`, `store-foreign-row` or a commit no longer made.

## 6ai. A column added and a table dropped are changes of rows

PostgreSQL's capture fires no row trigger for either; the engine reports them. `add column` is an update of every row (key salt kept, **row salt new**),
reported from the image under the old definition to the new (`exec.change_def`); with no seed, adding a column to a table with rows is
`engine-no-entropy`. `drop table` reports each row deleted, as do `truncate` (6ao) and a rename (rows leaving one name and entering another, 6ar). A table
made again under a dropped name has new key salts. Cost: a fact a row, within a statement's 16 MiB of changes. The differential reads PostgreSQL's table
before and after; `tests/engine_log.py` has both, verifying `ok ... final`.

## 6aj. The session is the engine's, and tested as it is

`src/session.cho` holds a session's state (idle, in a transaction, failed; the transaction's tree and facts). `open` gives the tree a statement runs on, the
number its writes take, and whether a twice-written key keeps its first record. `close`, given the outcome: outside a transaction a writing statement is a
commit (facts taken, number marked, commit sealed); inside, its tree and facts become the transaction's; `commit` seals and hands the tree to the branch;
`rollback`, or `commit` of a failed transaction, gives back counter draws (6y). 20 mutants judged by the differential, 1 by the verifiers.

## 6ak. Running a statement is the engine's too

`drive.run` (`src/drive.cho`) runs one statement over one tree and leaves a `Run`: the outcome (answered; refused when read, lowered or by the engine,
with its tag; an error with its SQLSTATE; or `begin`/`commit`/`rollback` for the session), the kind, whether it has rows, and column names. The test
program writes lines from it; the server writes PostgreSQL's messages from it (`src/answer.cho`, C164). A parameter in a non-query is refused where read
or lowered (`unknown-construct`, `syntax`), in an index condition (`engine-unsupported`), or unnamed by `params_fit`; the tags are pinned. 13 mutants.

## 6al. A server: PostgreSQL's protocol in front of the engine

`build/engine PAGEFILE PORT ...` (`proxy/engine.cho`, `src/enginerun.cho`), `src/wire.cho` (messages, pure), `src/serve.cho` (connections).

- *Who.* A client from this machine may come in clear; one from elsewhere only with a certificate and a login (6br). With no root key file there is no
  login, said at start (6at).
- *Startup.* `SSLRequest` is answered `N`, or `S` with a certificate (6bq); `GSSENCRequest` `N`. Protocol 3.0 gets (after the login) `AuthenticationOk`,
  `server_version`, `server_encoding` and `client_encoding` `UTF8`, `DateStyle`, `integer_datetimes`, `standard_conforming_strings`, `BackendKeyData`
  (zeros: nothing to cancel), `ReadyForQuery`. A cancel request is closed. Bytes sent after the startup before its answer are kept.
- *A query* (`Q`), of one statement or several (6cm, one implicit transaction): `session.open`, `drive.prepare`, `drive.run`, `session.close`;
  `RowDescription` (no table or column numbers), `DataRow`s in text (by the extended protocol, binary where `Bind` asks it: 6ei 4), `CommandComplete`, or `ErrorResponse`; then `ReadyForQuery` with `I`/`T`/`E`. An empty
  query is `EmptyQueryResponse`.
- *A refusal* is `0A000` with `cancho-db: refused <tag>`; in a transaction it fails it.
- *Durable before acknowledged*: a commit's `pstore.commit` precedes `CommandComplete`; if it fails, `58030` and the server stops.
- *A connection that ends in a transaction* rolls it back; a rollback that cannot be done stops the server.
- *Messages* are at most 1 MiB; a longer one is read past and refused (`54000`, `statement-too-long`); a length under 4 or an unknown type ends the
  connection after `08P01`.
- *An answer is written in as few writes as the buffer allows* (three small writes cost 44 ms a select, waiting on the client's acknowledgement): 500
  selects take 0.07 s, 30,000 rows (2.4 MB) arrive in 0.05 s. Disabling the socket's delay changed nothing measurable.

**Test** (`tests/engine_wire.py`, C179): a generated history through the test program and, by socket, the server, agreeing on every outcome, name,
type, row and state, and on the page file left; `SIGKILL` after an acknowledged commit loses nothing; `psql` 16 prints the same 54 lines for 15
statements against the server and PostgreSQL 16.15; 54 kinds of garbage never stop it.

## 6am. The server, second part: the extended protocol

`cancho-pg` (`src/pg.cho` there) sends `Parse` (unnamed, no types), `Bind` (text), `Describe` of the portal, `Execute`, `Sync` for a statement with
values (PostgreSQL answers `1 2 T D.. C Z`), prepares and runs by name, and describes a statement.

- *`Parse`* stores the text under its name (unnamed replaced by the next; a name twice `42P05`) and reads none of it: **what PostgreSQL finds at `Parse`
  the engine finds when it runs the statement**, since 6ae's text pass needs the values. Declared types are casts (6cz).
- *`Bind`* keeps values for the unnamed portal (named portal `named-portal`; an unreadable binary format `binary-format`, 6cz; more than 64 values or
  65,280 bytes `too-many-values`), and its result formats (6ei 4). An unprepared statement is `26000`.
- *`Execute`* runs it as a simple query is run (`serve.answer`) and then sends the portal's description if asked (`RowDescription` or `NoData`), the rows
  and `CommandComplete`: PostgreSQL's order for a statement that succeeds; for one that fails, PostgreSQL has already sent the description and the engine
  has not. A `Flush` between `Describe` and `Execute` would hang the client: `describe-before-execute`.
- *One `Execute` to a `Sync` outside a transaction*, since PostgreSQL runs to a `Sync` as one transaction and the engine commits each statement: a second
  is `pipeline`. A row limit stops the rows of a statement that answers rows and suspends the portal, which is not gone on with (a second `Execute`
  is `row-limit`, 6fe 7); one that answers none runs whole (6et 4).
- *`Describe` of a statement* is answered for a read by running it once with null parameters, `NoData` for a write with no rows; one that may write and
  answers rows is `describe-statement` (6da).
- *`Close`* forgets; *`Sync`* answers `ReadyForQuery` and ends an error's skipping. A simple query drops the unnamed statement and portal. Answers leave
  when the server next waits for the client.

A connection holds at most 64 named statements and 1 MiB of their text, each at most 1 MiB; more is `53200`, `54000`, never truncated. A closed
statement's place is reused.

**Test** (`tests/engine_wire.py`, C180): a third of the differential by the first shape, answers and message order held to the test program's;
each refusal pinned. `cancho-pg`'s example client (`examples/psql.cho` at `2068e4e`) prints the same 34 lines for 13 statements against the server
and PostgreSQL 16.15, on a developer's machine (the gate lacks that repository).

## 6an. `cancho-hooks`, the program, on the engine

`tests/hooks_server.py`: `cancho-hooks` at `40b2ce0`, built with its `scripts/build.sh --pure` and this compiler, pointed with `--pg-host` at
`build/engine`, schema applied with `psql`, 12 events posted to one endpoint. With no PostgreSQL running it delivered them, wrote 12 attempt rows
(`hooks_history_rows_total{result="written"} 12`), served them through its API, and `psql` read them after; both its connections are live (6aq). The two
queries the engine refuses (6ad) are prepared at connect and would be refused when run. The gate skips this test: it needs `HOOKS_BIN`.

## 6ao. `truncate`

`truncate [table] NAME`, one table (several, `restart identity`, `cascade`: `unsupported-statement`). Every row is a row deleted and a fact (6ai); the
table keeps its indexes and definition and **its counter goes on** (`continue identity`); a rollback takes it back. An engine form, refused `AS OF` and
with parameters. `tests/engine_check.py` (20 seeds) holds its rows to PostgreSQL's table before and after; `tests/engine_log.py` has it.

## 6ap. An insert with fewer values than the table has columns

With no columns listed, a row's values go to the first columns and the rest take defaults, as if listed (the IR lists them); more values than columns
or rows of different lengths are `syntax` (PostgreSQL `42601`); a missing `not null` column with no default is `23502`. The proxy's lowering does the same.

## 6aq. The server, third part: more than one connection

One process, one thread, one statement at a time: the server polls the listener and every connection and runs a statement when its message is whole.

- *Connections*: 16 by default, up to 128 with `places=` (6bt), each with a 1 MiB buffer, its session and prepared statements; one more is `53300`. An
  address from another machine may hold a quarter of the places (6bt).
- *Statements outside a transaction* run in order of their last byte, each its own commit on disk before its answer.
- **A plain transaction has the database to itself**: two transactions from one tree would let the second commit undo the first. So while one is open
  the others' statements wait, except reads, answered from the committed tree (6bs); transactions naming an isolation level run side by side (6bv,
  6bw). A transaction idle 30 s while someone waits is ended `25P03` (PostgreSQL's `idle_in_transaction_session_timeout`), closed and rolled back; with
  nobody waiting it may idle.
- *Fairness*: each pass runs at most one statement per connection, starting one later each time (by construction, not measured).
- *Writing an answer* waits on one client; one that takes nothing for 10 s is closed.
- A connection that ends gives back its transaction, the others' wait and its place.

**Test** (`tests/engine_wire.py`, limits of 1.5 s given on the command line): each rule above, and 8 clients of 161 statements each answered as the
test program answers each alone. That a full buffer is not read (the loop sleeps, not spins) no test can see.

## 6ar. A table renamed, and `cancho-hooks`' own test of its history

`alter table NAME rename to NEW`: the table keeps its number and rows; its catalog entry and indexes move to the new name (the old stays in the history,
as a dropped table's). The new name must be free (`42P07`), the old a table (`42P01`). *For the log a row is a row of the table named*: each leaves the
old name and enters the new with new salts, two facts a row, so a replay ends at the rows under their names. Cost: a write of every row. Renaming a
column or constraint is refused.

**Hooks' own test** (`tests/hooks_server.py` with `HOOKS_REPO`; its `tests/history_test.py` at `40b2ce0`): unchanged it passes 24 checks and stops at
scenario 9, which creates a PostgreSQL role and reads `pg_stat_activity`. **With those seven statements and one check cut from a copy, all 43 checks of
its 11 scenarios pass** (a database absent, silent, cut or erring; a table renamed away and back). One check of scenario 11 failed (`503`) in one of three
runs on a heavily loaded machine, cause unknown. The gate cannot run this test.

## 6as. The log is in the page file

A commit's record and facts are written **into the branch's tree** in the same commit as its rows and the head:

- `0xFFFFFFFE 0x05`, number, part: the record (`build.log_record`) in parts of at most 700 bytes;
- `0xFFFFFFFE 0x06`, number, table, a zero byte, the key's commitment: the two hashes (was, is), each after a presence byte.

So no crash parts a record from its rows, and the crash test (C156) covers the log. The log is under a number of its own, not in the catalog every
statement reads. A verifier reads an **export** (6av). *The store has no images*: only hashes, the form of an erased line, so the verifiers check `changes`,
`state` and the replay against the live dump, and **erasure has nothing to do in the store**. The server reads its signing key's seed from a file named on
its command line and logs every commit that changed rows or defines (6bc); with none it logs nothing, and says so.

**Test** (C186): `tests/engine_log.py`, 3 seeds of 2,000: the log read out by another process is byte for byte what was made; the four verifiers say `ok
... final`; a fact removed or a hash changed is `changes-mismatch`; still `final` after a delete, an erase and a sweep; a 40-table record kept in two parts.
`tests/engine_wire.py`: the log of 929 statements over a socket (225 commits, 1,859 facts) and of 8 clients at once verify. A commit signed under another
key is refused. Its cost is section 4's.

## 6at. A login, what a token allows, and who and when in the log

The proxy's model and code (`docs/spec/token.md`):

- *Login.* Given the root's public key in a file, the server asks for a password: `base64url(token || seed of the token's last key)`. `login.check`
  verifies the chain from the root, possession of the last key, expiry by the server's clock, the branch (the database named, 6dc), one principal at most.
  A refusal is `FATAL` with the proxy's SQLSTATE and rule, nothing served. Login by challenge: 6de; revocation: 6bd.
- *Effects.* Before a statement runs, `ir.infer` gives its effects and each is held against every block of the token (`token.effect_denied`): `42501`,
  `effect-denied`, nothing run. The engine's forms get effects here (`create sequence` defines its name, `truncate` writes, a rename defines both names);
  a `returning` adds its select's. The guard is not used, since it refuses the engine's forms (6x).
- *Who and when.* A record carries the token's id, its principal (zeros if none) and the server's clock in ms; the token is kept under its id
  (`0xFFFFFFFE 0x07`) by the commit that first uses it.
- *A verifier asks* (`tools/verify.py LOG --root KEY --tokens FILE`, L2): each commit's token is in the file, chains to the root, was unexpired, fits
  principal and branch, and allows every recorded effect. A statement outside a transaction that changes nothing makes no commit, so such reads are
  enforced and not recorded.

**Measured** (`tests/engine_wire.py`, `logins`): a query for a password `08P01`; a bad, foreign, seedless or expired token `28P01`; another branch or an
unknown database `3D000`; a read-only token `42501 effect-denied` for every write; `--root --tokens` says `ok ... level=2`, another root
`token-bad-signature`.

*Limits.* A token is a bearer's. **`cancho-hooks` takes a password of at most 255 characters**: a three-grant token (`r:*,w:*,c:*`) is exactly 255 from
`mint.py`, five grants 266, a second block does not fit. `cancho-log` would not replace the log in the page file (kept there so commit and record cannot
part); it fits the copy that leaves the machine.

## 6au. What ran: the statements in the log

- Every statement that ran to an answer in a committing transaction, reads included, in order: a commit's `statements` are their ids.
- Recorded as the IR in the store's third form: the **shape** (constants as typed holes) and a salted hash of the constants. A `returning` is two
  statements; `truncate` is a `Delete` with no condition, a rename a `Ddl` alter of each name, `create sequence` a definition, `on conflict do nothing` an
  `Insert`.
- **Constants are never written**: every record is in the erased form, so a client's values are in no byte of the page file because of the log, and
  **the log cannot show the values a statement carried**.
- A commit's effects are **exactly** the union of its statements' `ir.infer` effects (equality, as the specification asks).
- Kept under the statement's id (`0xFFFFFFFE 0x08`) by the commit naming it.
- At most 500 statements and 8 KiB of effects a commit; more is refused at commit (`54000`, `commit-too-large`) and rolled back.

**Measured** (`tests/engine_log.py`, 3 seeds of 2,000; 1,191 to 1,268 statements in 937 to 1,029 commits): each commit's count exact; log, tokens and
statements verify at `level=2+ir` with `tools/verify.py`, `build/verify` and `build/verify-go`, before and after an erase; `stmt-missing` and a changed
table name refused. An erased value that came in an insert, a condition and an update is in no byte of the file. 300 one-row commits: 1.75 s with
statements, 1.78 s without; the file 15 % larger.

## 6av. The log out of the page file, for someone else to keep

A log its keeper can rewrite proves nothing until a copy or its head's id is beyond the keeper's reach. All three verifiers already check that a log
holds a given commit (`--expect ID`, `expected-missing`; `docs/spec/commit.md` section 6), so an *anchor* is a commit's number and id.

- `build/logexport PAGEFILE WHAT [UPTO [FROM]]` (`proxy/logexport.cho`) writes one thing to standard output: `anchor` (`anchor N ID`, `anchor 0 -` for
  none, from the head), `log` (`CHODBLG1`), `facts` (hashes only), `tokens` (`CHODBTK1`), `stmts` (`CHODBST3`), `live` (every row), `usage`, `floor`,
  `sweeps` (6az, 6ba), `pages` (6bn). Authority (`tests/authority.sh`): `args err_write file_read fs_read("") heap io_write`; no `file_write`, network,
  signals or other programs.
- *Parts.* `UPTO` stops `log` and `facts` at a commit count; `FROM` writes only what a copy holding `FROM` commits lacks, with no header (a store line is
  numbered commit × 10,000,000 plus its place). `live` with `UPTO` refuses if the head has moved.
- *Beside a running server.* A page is rewritten only from the free list, which only a sweep fills (and the never-named pages of a read of the past,
  6be). So the server **writes in the tree that a sweep is coming** (`tables.sweeps_key`, raised by the commit before each sweep and by a run's first
  commit); if it moved while the tool read, the tool says `refused export-raced` (status 1). A read spanning a restart before any commit may say
  `export-damaged` of a zeroed page; it never believes a wrong page.
- Other refusals: `export-usage` (status 2), `export-no-file`, `export-no-database`, `export-no-log`, `export-damaged`, `export-behind`,
  `export-archived` (6ba).

**Measured.** `tests/engine_log.py`: outputs byte for byte the test's own; `--expect` of a mid-history anchor `ok`, of another history's
`expected-missing`; 5 parts equal the whole. `tests/engine_wire.py` (`raced`): the tool held mid-log verifies through 20 commits and says
`export-raced` through a sweep. For 1,000 commits (37.5 MB file): `anchor` 9 ms, `log` 14 ms, `facts` 20
ms, `stmts` 17 ms, `live` 26 ms. *Limits:* nothing carries the output away; one branch; the tool's authority bounds what it does, not what it can read.

## 6aw. The server takes back the pages its commits leave behind

Without sweeps a server fills its disk (2,000 inserts and 1,000 updates as single commits: 147 MB, 97 % unnamed). `serve.reclaim`, after a durable commit
with no transaction open, sweeps when the last sweep's free pages are used up **and** the file has reached twice the pages then in use and 8 MiB (2,048
pages), or its size then if more: the file stays near twice what is in use, each sweep paid for by as many pages written. The server also sweeps at start
(6ay). A sweep keeps what a tree names (rows, indexes, history until trimmed or erased, the log until archived) and the previous superblock's trees. A
failed sweep stops the server (`58030`).

`tests/engine_wire.py` (`reclaiming`): 3,000 commits with 5 `SIGKILL`s and restarts: the file ends at 14.4 to 14.5 MiB, never over 20 (140.7 MiB with the
sweep removed by the mutant), every acknowledged row there, the log verifying. A 159 MiB file (36,294 of 40,676 pages free) sweeps in 0.33 s, 0.23 s if
already zeroed. *Limits:* **the server answers nobody while it sweeps** (seconds for gigabytes); the file never shrinks; the free list holds 65,536 pages
(256 MiB); a failing sweep was not provoked.

## 6ax. The head of the log, given to a client

`docs/spec/commit.md` section 5 names `cancho_last_commit()`; the engine answers it, the proxy does not.

- `select cancho_last_commit()`: `commits` (the log's count) and `id` (64 hex digits), or `0` and null; the key `anchor` reads.
- It is the log's head, not "my last commit": asked after an acknowledged commit it is that or a later one.
- In a transaction it is the head the transaction began on, and a statement of it: its effect `call cancho_last_commit` is in the commit.
- A token must allow the call by name or all calls (a choice). Only that name, unquoted, no argument; other unbuilt calls are `engine-unsupported`.

`tests/engine_log.py` and `tests/engine_wire.py`: answers equal the records so far; `--expect` of a head taken mid-run accepts the export; `c:cancho_last_commit`
is answered and reads no table, `r:*` is `42501`. A client that never asks holds nothing.

## 6ay. A disk that fills under the server

The test sets `RLIMIT_FSIZE` on the server (its signal ignored): a write past the limit is cut short or refused (`EFBIG`), as on a full disk. The commit
that meets it is answered `58030` and the server stops (status 7); every earlier acknowledged commit is in the file. **The server sweeps before it serves**,
so restarted on the same full disk it frees unnamed pages and serves (without that, at 9 MiB: 660 commits, then 0 in each later life).

`tests/engine_wire.py` (`disk_full`), at four limits (3 MiB; 3 MiB + 1,500 bytes; 5 MiB + 7 pages + 100 bytes; 9 MiB), three lives each: commits
95+80+77, 97+80+76, 153+134+128, 665+186+180, each life ending `58030` and status 7 under the limit; with room the rows are exactly the acknowledged ones and
the log verifies. *Limits:* someone must restart it; a disk under twice the data and 8 MiB stops at intervals (sweeps follow file size, not free room); a
write failing inside the file was not provoked; connected clients are cut off, only the failing one told why.

## 6az. The server under load for a while

`tests/engine_soak.py SECONDS SEED [archive,mixed]` (the gate runs `60 1 archive,mixed`): money moved among 200 accounts is never made or lost (two readers
sum throughout); a journal has exactly the acknowledged transfers; the export tool keeps a copy of the log in parts; a client's head must reach the copy;
a kill every 20 to 40 s; at the end everything exported at one anchor verifies to `final`.

**Ten minutes** (4 writers, 2 readers, the exporter, seed 2, by hand): 52,292 commits, 18 kills; the sum read 26,490 times, always 200,000; the journal
has the 52,287 acknowledged transfers and 1 of 15 sent and never answered; 413 exports whole, 1 raced; 206 parts, the copy byte for byte the start of the
final export; replay in 5 s; 2,870 commits in the first 30 s, 2,758 in the last 34. Without archive and trim the file grows 5.5 KiB a commit (283 MiB at
the end; 6ba, 6bb). *Limits:* ten minutes, one machine, one disk, loopback, one load shape.

## 6ba. What the page file grows by, and the log's oldest part taken out of it

`logexport PAGEFILE usage`, 5,000 transfers of 6az's load, swept (C194):

| what | bytes a commit | share |
|---|---|---|
| log records | 497 | 31% |
| statements' records (6au) | 500 | 31% |
| facts (6as) | 355 | 22% |
| history of the rows (6n) | 176 | 11% |
| rows (data) | 82 | 5% |

**The log's place is the copy.** `select cancho_log_archive(N)` removes the record, facts and statements of each commit before `N` and writes the
**floor** (`tables.floor_key`); answers `floor` and `commits`; the head stays and the next commit chains to it. The caller vouches that a copy exists:
a token must name the call, and **nothing is dropped automatically**. At most 128 commits a call (`facts.archive_step`); beyond the log `archive-ahead`.
The tool's `floor`; `log`, `facts`, `stmts` before it are `export-archived`; `stmts UPTO FROM` writes the statements those commits name. A call that took
something is a commit (6bk).

`tests/engine_log.py` (`archiving`): the copy plus the rest is the log as it was, `level=2+ir` and `final`. Ten minutes of 6az archiving (seed 2, 18 kills):
65,542 commits, the file 79.4 MiB against 283 (1.2 KiB a commit). *Limits:* **calling it without a copy loses that part of the log**, undetectably; a
commit's `AS OF` handle goes with its record (6be); the file does not shrink.

## 6bb. What the rows were before, taken out of the page file

`select cancho_history_trim()` removes history entries up to the tree's last transaction, with their by-key entries and both keys scrubbed from internal
pages (6bc, 6bi), at most 256 a call (`facts.trim_step`); answers `removed` (0 when done) and `transaction`. A token must name it; **nothing does it
unasked**; one that took something is a commit (6bk). An open transaction's entries (the next number) stay for its commit. The last transaction trimmed
is kept (`tables.trim_key`), and `AS OF` before it is `history-trimmed`, never the present passed off as the past. It is itself a transaction of the tree.

`tests/engine_log.py` (`trimming`), 3 seeds: 2,489 to 2,962 entries out in 11 to 13 calls, the open transaction's 3 kept, the copy continuing at
`level=2+ir`. Ten minutes of 6az archiving and trimming (seed 2, 16 kills): 67,652 commits, the file **48.1 MiB** (0.7 KiB a commit): rows 5.4 MB, the
uncopied log 2.5 MB, history 0.2 MB. *Limits:* trimmed history is gone for anyone; no trim up to a chosen transaction, none per branch.

## 6bc. The schema a commit began with, definitions as commits, and what an erase had left behind

- *`schema`* is the SHA-256 of the schema text of the tree the transaction began on (`session.schema_hash`; the text is 6bl's), as the proxy's is of the
  snapshot read before the first statement (`docs/m1-proxy.md`).
- *A definition is a commit* (`exec.stmts_define`): a `Ddl` (and the engine forms told as one) makes a commit with no fact, its statements, effects, who
  and when. Rolled-back definitions, selects and read-only transactions make none. A change of `schema` between commits shows a definition between them.

**An erase scrubs internal pages** (`btree.scrub`, from `execw.erase` for the row's and each history entry's key; also from the trim). An internal page's
key is a bound copied from a leaf at a split and kept when the entry goes, so erased keys could stay there (`tests/engine_erase.py`: 26 to 32 of 300 on
each of 3 seeds; C197). On the path to the key, every bound that **begins with** the erased key is replaced by the beginning of the child's least key, cut
to the erased key's length; it stays if that least key begins with it too (bytes of a live row). After: none.

`tests/engine_log.py`: each commit's `schema` is the hash of the text printed before its transaction (`!schema`); `definitions`: five definitions are five
commits with exactly their effects, and reads and rollbacks none. *Limits:* a fork sharing a scrubbed page keeps it until swept; an ordinary delete leaves
its key as a bound, as it leaves the row in the history: only an erase, or 6du's mode, promises otherwise.

## 6bd. A token that ends while its connection is open: the root's list of revoked tokens, and expiry

The specification's list (`docs/spec/token.md` section 3: `CHODBRV1`, entries of a token id, a `since` and the root's signature), given as `engine ...
IDLE_MS WRITE_MS REVOKEDFILE` with a root key, read at start and whenever its size changes (checked each loop turn, at least once a second; it is only
appended to).

- **A list that does not check is no list to go by** (cut short, wrong magic, an unsigned entry, over 256 entries): nobody is let in
  (`login-revocations-unreadable`) and nobody runs anything (`revocations-unreadable`) until it checks; trusting the last good list would let whoever
  damages the file undo a revocation.
- A token is revoked if it or any token it was made from is listed with a `since` that has come.
- At login `28P01 login-revoked`; after, the next message gets `28P01 token-revoked`, the connection ended and its transaction rolled back.

**An expiry holds the same way**, with no file: a token is expired if any of its blocks is (so one made from it ends with it), by the clock the loop read at
its turn, which is the time a commit made in that turn carries; so the log has no commit a verifier would refuse `token-expired`. At login `login-expired`;
after, the next message gets `28P01 token-expired`, the connection ended and its transaction rolled back; a statement that waited for another connection is
looked at when its turn comes. One message is still taken: the attestation (6de) of a commit made while the token was good. A connection that says nothing
stays open, its transaction with it, until its next message or its idle time.

`tests/engine_wire.py` (`expiry`; `revocations`, with `tools/mint.py revoke`) and `tests/engine_attest.py` (`expiring`): each rule above; `tools/verify.py --revoked` accepts the log; effect within the
1.3 s the test waits. A `since` before commits already made makes the verifier refuse them: that is its meaning. *Limits:* up to a second's window; a
damaged list stops everyone, by design; 256 entries; the server's clock.

## 6be. A table read as it was at a commit, through the server

`select ... from t as of '<commit id>'` (the proxy's form, `docs/m2-branches.md` D8):

- The client's handle is a commit id (6ax); each commit records under its id which transaction it was (`tables.asof_key`), and `AS OF` is `exec.as_of`
  of that transaction.
- *One tree a statement*: every table at the same commit; mixing commits or past with present is `engine-unsupported`, as is a self-join `AS OF`.
- Names are found in the past tree (a dropped table is there, a later column is not).
- The IR kept for token and log names `t@<commit>` (`docs/spec/ir.md` section 6.1); the one run names `t`. So `r:t` does not reach the past nor `r:t@*`
  the present.
- The tree is forgotten at the statement's end; in a transaction the past is the past.
- Refused: an unknown or archived commit `asof-unknown-commit`; a trimmed past `history-trimmed`; a write `AS OF`, by the lowering.
- The pages a statement built its view in are given back at its end (`pager.recycle`); no root named them.

`tests/engine_log.py` (`as_of`), `tests/engine_wire.py` (`history`). 200 rows as of 2,000 transactions back: 10.6 ms through the server; 800 such reads leave the file the same size.
*Limits:* **a read of the past costs what happened since** (about 7 µs an entry, 6bj) and holds the server; no `AS OF` a time.

## 6bf. A row erased, through the server

`select cancho_erase('<table>', '<key>')` (the proxy's form, `docs/m2g-erasure.md` 6d):

- The key is a JSON array of one whole number or string, for a table keyed by one such column; else `erase-malformed`. A statement of its own, outside a
  transaction (`25001 erase-in-transaction`), no parameters; refused with more than one branch (`erase-branches`, 6dc).
- A token needs `cancho_erase` and what the row's DELETE needs; else `42501`.
- The row is **deleted first**, with its fact, then its key erased: history entries, index entries (6bo) and its bounds in internal pages (6bc).
- The log: one statement, the call, constants left out, effect `call cancho_erase`; it says **that** an erase was done, by whom and when, and that a row
  left that table, not which key. Removing only a past is a commit; finding nothing is none.
- **Gone when answered**: it commits **twice**, so both superblocks name the state without the row, then zeroes what nothing names (a purge, 6bh, else a
  sweep) before answering `row` (1 if it was there) and `past` (entries removed).

A client erasing by conditions inside a transaction uses a server whose DELETEs and UPDATEs erase (6du).

`tests/engine_wire.py` (`erasing`): ten of 40 people in two tables erased; with the server running, after the last answer, no erased key, value,
earlier value or indexed value is in the file (whole or first 10 bytes), after a kill still none, and the log verifies. *Limits:* one key column; the log does not
name the key (the proof is the commit, its time, its token and the row's absence); copies, backups and the disk beneath are not this program's; the log's
copy elsewhere holds the facts as hashes whose salts are gone.

## 6bg. What was built one at a time, held together under load

`tests/engine_soak.py ... mixed` (or `archive,mixed`) adds to 6az: *a definer* (a table made, filled, given a column and an index, updated and read by it,
dropped: seven commits a round, six definitions); *people* (inserted with a secret of their number and 80 random bits, the secret changed, one in three
erased; the file searched after every fifth erase with the server running and at the end: **no byte of either secret of anyone erased**, whole or first
14 bytes, and everyone else there with their last secret); *the past* (a mark set and the head taken; `AS OF` that head, and an earlier one, shows the
mark as written then; the accounts' sum `AS OF` any head is the first sum; refusals only `history-trimmed` or `asof-unknown-commit`, and none without
`archive`).

Each check fails against the mutant it is for, but one: a past one commit early (`AS OF t` undoing `t`) passes the soak, since under load a client's
head is never its own commit; `tests/engine_wire.py` catches it.

**Measured** (by hand; C201):

| run | commits | kills | erased (searched at once) | tables made and dropped | past reads (mark) | file at the end |
|---|---|---|---|---|---|---|
| 60 min, `archive,mixed` | 291,097 | 81 | 4,364 (873) | 6,918 | 2,161 (3,577) | 71.5 MiB |
| 30 min, `mixed`, seed 3 | 86,571 | 51 | 1,527 | | | 332 MiB |

Every check passed; in the hour 1,965 past reads were refused, all trimmed or archived, and the whole log replayed in 28 s. Commits a second in the soak
measure its own growing load (6bj), not the engine's throughput. *Not held:* an erased person's absence from the export's copy (it has the insert's facts as
hashes); two definers at once.

## 6bh. An erase that costs what was written since the last one, not the file

Zeroing only the pages an erase replaced does not work: older commits left copies, and nothing says where. `pstore.purge` instead works from a *base*, a
point where the file was one tree and zeroed pages (`pager.alloc` lists pages handed out since; `pager.rebase`):

- *Born*: handed out since the base. An unborn page in today's tree, and everything under it, is the base's (named pages never change).
- *Live and new*: from today's root through born pages only; an unborn page reached is *kept*, not read.
- *Dead and old*: from the base's root, stopping at kept pages.
- *Garbage*: dead and old, plus born pages not live (failed or rolled-back statements, reads of the past, catalog pages since), less the two catalog pages
  the superblocks name. Zeroed, freed, synced; today's tree becomes the base. A crash midway leaves only zeroed unnamed pages.

A list of replaced pages was rejected: failures, rollbacks and reads of the past would each have to take entries back, and one missed path zeroes a page
in use. *Used when* there is a base (a sweep makes one if both superblocks named its tree, as an erase's own sweep does and start and size sweeps usually do
not), both superblocks name today's tree and it is the only one, and the born list (262,144 pages, 1 GiB) did not overflow; otherwise the erase sweeps.
Pages a past read gave back (`pager.recycle`) are marked and zeroed by the next erase. In tests (`!purge`, and servers started with `check-purge`) the old
walk runs beside: a page the purge would zero that the walk reaches is `purge-unsafe`, an unreached unzeroed page it would leave is `purge-incomplete`,
both before a byte is written.

`tests/engine_erase.py`, 3 seeds: 126 purges each among about 100 erases, rollbacks, half-failed statements and past reads: never unsafe or incomplete,
no fallback after the first sweep, no erased value in the file; `tests/engine_wire.py` (`erasing_after_the_past`). Erase times are 6bi's. *Limits:* size sweeps still hold the server (6aw); the first erase after a start or
a size sweep sweeps.

## 6bi. The history of one row, found without reading everyone's

- Wherever a history entry is written (`exec.remember`, `exec.remember_known`), `exec.by_key` writes one more key: the log space, kind 13, the tree key,
  and the transaction's number as the history has it; one byte of value. One key's entries are adjacent.
- An erase reads the entries that begin with the row's key and are exactly that much longer, removes each with the history entry it names, and scrubs
  both keys (6bc). A trim removes and scrubs both. A read of the past ignores them.
- A tree whose history is all findable by key has a mark (kind 14, `tables.indexed_key`), written at a new tree's first transaction or by a trim that
  leaves no history. **Without it an erase reads all the history**; an old file is brought over by trimming. An older engine must not be run on a file
  this one wrote (nothing stops it).

Cost (the soak, 60 s, twice each, on a prototype): 4,920 and 4,716 commits without, 4,860 and 4,535 with; 7.1 and 7.2 KiB a commit against 7.3 and 7.5;
within run-to-run noise.

**An erase's time** (a 104 MiB file, 400,000 rows of history untrimmed, 40 erases, one client, no check):

| | full history read and a sweep | with this and 6bh |
|---|---|---|
| first erase after a start (it sweeps) | 1.3 s | 343 ms |
| next 39, median | 1,373 ms | **9.5 ms** |
| next 39, slowest | 1,838 ms | 15 ms |

`tests/engine_erase.py` (seeded with `!seed`, since salts decide the tree; 3 seeds): each erase answers the row and one entry per writing transaction,
and the file holds nothing of it, also without the mark (`!unindex`, even seeds), after a partial trim, with keys of 14 to 65 bytes and beside an index
(C195, C197). An ordinary
DELETE or UPDATE leaves a bound a later erase removes; archived keys are numbers and ids; DROP TABLE and TRUNCATE remove no bounds and no erase can follow,
so **a dropped table's keys may stay in the file until those pages are rewritten**, unless the server erases deletes (6du).

## 6bj. Why the soak slows as it runs, each thing measured by itself

`tests/engine_grow.py`, by hand, one client alone:

| the file | transfers a second | 200 rows as of ~250 commits back | start after a kill |
|---|---|---|---|
| 48 MiB | 87 | 12.5 ms | 142 ms |
| 137 MiB | 77 | 8.0 ms | 416 ms |
| 286 MiB | 80 | 8.7 ms | 927 ms |
| 469 MiB | 68 | 11.8 ms | 1,413 ms |

| one row as of | 0 commits back | 100 | 500 | 2,000 | 7,900 |
|---|---|---|---|---|---|
| | 0.2 ms | 1.7 ms | 6.8 ms | 13.4 ms | 51.6 ms |

| count and sum over | 5,000 rows | 20,000 | 60,000 |
|---|---|---|---|
| now | 3.3 ms | 12.6 ms | 45.0 ms |
| as of the head | 3.3 ms | 12.6 ms | 47.2 ms |

Commits fall little as the file grows tenfold (a deeper tree, less of it in the 32 MiB cache); a past read costs about 7 µs an entry undone whatever the
file; a scan costs its rows; **the start after a kill costs the file**, 3 ms a MiB of sweep (about half a minute at 10 GiB), the one cost here that is the
engine's and grows regardless of the clients. The soak's fall is mostly its own questions growing with what it wrote, plus a sweep per kill. Whether a
server may serve before sweeping is open (6ay).

## 6bk. Who took the log's oldest part out, and who trimmed the history: commits of the log

A `cancho_log_archive(n)` or `cancho_history_trim()` call that changed the tree is a commit (`exec.stmts_define`), as an erase is: no changes, one
statement (the call, constant left out), its name the effect. One that changed nothing is none. An archive's own record follows what it took; how much a
call took is not recorded (the floor is in the tree); the head moves with each.

`tests/engine_log.py`: two archiving calls give two records with `cancho_log_archive` as only effect, a third with nothing to take none; a trim likewise; a
trim in a transaction is among its commit's effects; `level=2+ir` and replay hold. The soak (`60 1 archive,mixed`): 5,761 commits, 4,321 archived, 27,175
entries trimmed, every check passing.

## 6bl. The schema a commit began with: the types and the keys too

The schema text hashed (`tables.schema_text` with `typed`, used by `session.schema_hash` and `!schema`) is the snapshot of names with, after each
column, `/T/K/M` (its type's number, its place in the key or 0, its marks) and `=` with a default's stored bytes: `v/3/0/3=03000178` is a text column, not
of the key, not null, default `x`; `t: k/5/1 v/3/0` is another line. The lowering still reads names only (`exec.schema`), as the proxy's. A sequence is in
no snapshot. The specification sets no rule for the field (`docs/spec/commit.md`); the engine's and proxy's hashes are not meant to agree.

`tests/engine_log.py`: every commit's field is the hash of the typed text printed before it; `v text`, `v integer` and a key on `v` give three schemas
with equal names. 3 mutants (names alone; type left out; key left out).

## 6bm. A sync that fails, provoked

`tests/shim/fsync_fail.c`, by `LD_PRELOAD`: the n-th `fsync` returns -1 with `EIO` and **every later call succeeds**, so a retrying server would be told
all is well; it counts the calls. `tests/engine_wire.py` (`sync_failing`) runs a server for each n with a client that makes a table, inserts five rows,
erases one and inserts another, and holds: exactly n calls; the statement refused `58030`, the connection ended, the server gone (status 7), or not
started if before serving (status 5); after a clean start every acknowledged row there, none but those and the one in flight, the log verifying.

A commit syncs twice (pages and catalog, then superblock). **When the second fails the client is told the commit failed, yet the row may be there after a
start**: `58030` does not mean "not done". **A new file whose first sync failed is no database**: catalog page, no superblock, refused at every start
(status 5) rather than read as empty; it never held a commit and is removed by hand. A failure at a new file's second or third sync leaves one that starts.

In the gate: 22 places (a new file, the start, each commit, the erase's two commits and its zeroing, the next insert), each holding the above (the one in
flight present in 10, the second sync of a commit); one mutant (a failed sync taken as done) killed. *Not shown:* the shim fails a call but loses no pages,
so a retry's blindness is the kernel's documented behaviour, not this test's finding. A failing `pwrite` is 6ay's.

## 6bn. A copy of the page file that can be started from, taken while the server runs

The log is not a backup: its facts are salted hashes of the rows (6ag), so nothing can be rebuilt from it, by design. **A backup is a copy of the
page file.** A `cp` while the server runs is not one: a commit writes pages and then the superblock naming them, so a copy can name pages it lacks,
or pages a sweep or an erase has since reused. Measured by hand (a 202 MiB file, three writers rewriting rows, an erase every 50 ms, a copy every
half second, each opened and counted): **32 of 82 copies were not a database**.

`logexport PAGEFILE pages` writes the page file as one state of the database, or refuses `export-raced` (the output is not to be kept; the caller
runs it again). It reads the two superblocks, loads the database as for any export, and reads them again (a difference means a commit came between);
then writes every other page to the end of the file (pages no superblock names are swept by the server that starts on the copy, 6ay); then reads
again the count of sweeps announced (6az), and refuses if it moved. The copy has **one superblock**, the loaded state's, and zeros where the other
is: an erase commits twice and then zeroes what only the state before it named (6bh), so an older superblock beside the copied one may name pages
already reused, and a server's start sweeps what either names. The tool writes to its output only and opens the page file to read (C189); code:
`pager.raw`, `pages` in `proxy/logexport.cho`. *To restore* is to put the copy where a page file is wanted and start the server.

**Test** (`tests/engine_wire.py`, `copying`, a 24 MiB file): under writers, an eraser and a reader of the past, every copy the tool calls whole is
started as a server and must have the accounts' sum, each writer's journal without a gap, every transfer acknowledged before the copy began, one
superblock and one page of zeros; a log of one verifies and replays to its rows. Under an erase every 20 ms 7 of 8 runs raced; under one a second 4
of 6 gave a copy. 4 mutants, killed. By hand on the 202 MiB load: 55 of 55 runs raced (1.1 s each); with an erase every 3 s, 37 of 49 gave a copy,
every one whole.

**Limits.** Under steady erases no copy gets through (a way to hold sweeps off is not designed). 1.1 s for 200 MiB: the tool writes a byte at a
time. Two refusals are not shown to refuse (a commit between the first read and the load; a torn superblock). A restore is a start, which sweeps
(6bj). The tool does not say which commit the copy is of (`logexport COPY anchor` does). A copy with both superblocks, from a build before the
one-superblock rule, can be refused at start; copying it again with the tool repairs it.

## 6bo. Indexes that are built

**In the tree.** An index's catalog entry has its name, its table's, a number of its own (from the tables' counter), its columns in order, the
boolean column of its condition if partial (6x), and flags (unique; made by a constraint). One without a number is from before indexes were built:
a name, never built behind anyone's back. Its entries are keys under its number: for each column a byte (0 null; else a value, the byte saying where
the row's key begins) and the value as a key stores it (`row.index_part`), then the row's key. **A text is in an entry by its first 24 bytes** (a
key is at most 200 bytes), so a reader by value looks at the row; an entry still too long refuses the statement. Entries are kept by `exec.row_put`,
`exec.row_del` and `exec.put_key` (an update moving rows to other keys), removed with the rows by `truncate` and `drop table`, alone by `drop index`
(`index.clear`), and built for a table's rows by `create index` (`execw.create_index`). Code: `src/index.cho`, `src/via.cho`, `src/uniq.cho`.

**An entry has no history**: **a statement that reads the past reads no index**, it reads the table; entries are written and removed plainly and a
rollback drops them with their tree. **An erase knows them**: it removes the entries of the row and of every earlier form its history holds, and
takes their keys out of the internal pages (6bc).

**The check.** The test program's `!indexes` says whether each built index's entries are exactly those its rows say (`indexes N ok`, or the first
difference), and holds every number with keys in the tree to the tables and indexes there are (`indexes bad nobody N`). It is asked at the end of
every seed of the random history (`tests/engine_check.py`, which makes indexes of every kind), after every crash point (6m), after rollbacks and
failed statements, and after every statement with `INDEX_EVERY=1`; the erase test with an indexed column of 14 to 65 bytes finds no erased value in
the file. *A limit:* the expected entry is computed by `index.entry`, which writes it; a fault there that loses a row is seen by PostgreSQL's answer,
one that only lengthens entries is not.

**Cost of keeping them** (by hand, the test program, no sync; four columns, 4,000 inserts, 4,000 updates of an indexed column, 2,000 deletes, each
committed, twice): 0.22 and 0.23 ms a statement and 257 MiB written with no index, 0.30 and 0.29 ms and 312 MiB with one, 0.40 and 0.42 ms
and 396 MiB with three.

**Reads by an index.** A `select` of one table reads an index when its `where` has, at the top level, `c = constant` or a range (`>`, `>=`, `<`,
`<=`, one or two, `between`) on the first column of a built index; every row read is still judged by the whole `where`. Not when a condition can
raise (a row not read is an error not found, 6b); not when the key bounds the scan (by its first column, 6cu: the key's run is preferred); not under
a join, for the past, for a partial index, a null constant, or a boolean or bytea column. The constant is a number, a string, or a parameter or
string read as the column's type, or a parameter the client bound under a cast that reads its value with no error (`$1::integer`, as a Parse writes
the type declared or inferred: 6cz, 6ey); a minus sign directly over an integer literal is a constant (it cannot overflow), over anything else not. An
equality is preferred to a range. A range's bounds are wide (`>` read as `>=`, a text cut to 24 bytes), and a null is in no range. **A range is read
by the index only if it is a quarter of the index or less**: the engine has no statistics and counts (`via.worth`): the range's entries, then the
index's others until there are three times as many. The first index by name with a bound on its first column is the one asked. An equality is not
counted. `update` and `delete` find their rows the same way. Measured by hand (the test program):

| | no index | by the index |
|---|---|---|
| `= value`, 10,000 rows (600 selects, 10 rows a value) | 5.8 ms | 0.09 ms |
| `= value`, 100,000 rows | 68 ms | 0.16 ms |
| a range of 1 % of 100,000 rows (`count(*)`) | 84 ms | 5.2 ms |
| a range of 10 % | 88 ms | 35 ms |
| a range of 50 % (counted, read by the table) | 86 ms | 101 ms (151 ms if read by the index) |
| `update ... where a = N`, 100,000 rows, committed | 53 ms | 2.2 ms |
| `delete ... where a = N` | 54 ms | 1.7 ms |

**`order by c limit n`.** A `select` of one table, not grouped or `distinct`, with no `where`, ordered by one item that is the first column of a
non-partial index of an integer type, `asc` or `desc` with PostgreSQL's default nulls, with a `limit` (and an `offset`) of at most 1,024 rows, reads
the rows by the index and stops (`via.ordered`, `step`; `btree.prev_before` reads backwards, from the root each time). Not a text column (24 bytes);
not when an item can raise (6g). Where rows tie, `desc` gives those with the greatest keys, an answer PostgreSQL may give too. Measured by hand
(100,000 rows): `order by a limit 10` 115 ms sorted, 0.06 ms by the index; `desc limit 10` 0.12 ms; `desc limit 100 offset 900` 91 ms and 9.1 ms;
`limit 1025` reads the table (99 ms).

**Unique indexes.** `create unique index` (`23505` over duplicates, nothing made); a null equals nothing; a partial one holds only its rows. A value
is looked up by its entries and each row compared (`index.holder`). An `insert` checks each row against the tree as the statement has made it
(`23505`, or left out by `on conflict do nothing`). An `update` (`uniq.changed`) answers only what does not depend on PostgreSQL's order of visiting
rows: a new value held by a row the statement does not change, or by one that keeps or takes it, is `23505`; a new value that is another changed
row's *old* value (`set u = u + 1`) is refused `engine-order-dependent`, as for the key (6g); whether values changed is asked of the values
(`index.stays`), not the entries. An update that moves a row to another key is made if the row keeps its unique values, else refused
`engine-unsupported`. Uniqueness is in the schema hash (6bl). In `create table`, a column's `unique` makes a unique index `<table>_<column>_key` and
`unique (a, b)` one named `<table>_<a>_<b>_key`, marked as a constraint's (`uniq.constraints`); `drop index` of it is refused (PostgreSQL's `2BP01`).
Refused: such a name already taken or over 63 bytes; `add column ... unique`; a table constraint before a column definition; a column twice in one
list; `constraint <name> unique (...)`; more than eight unique columns.

**Tests.** `tests/engine_check.py` holds every answer to PostgreSQL. Its list of reads marks which must go by an index, and the count of reads by an
index (`!via`) must equal the marked ones exactly; `first_rows` holds the rows an index gave to the rows asked for; the past by value
(`past_by_value`, and `as of` in `tests/engine_log.py`) is held to what the table had, with a count of 0. Statements whose unique outcome depends on
the order are listed with PostgreSQL 16's (`DEP`). Mutants of each part, all killed; `prev_before` also against a model (`tests/btree_check.py`).

*Not in the plan:* an index on an expression; `include`; another order; choosing between indexes by more than "the first that fits"; statistics.

## 6bp. Times: `timestamp` and `timestamptz`

**What a time is.** `timestamp` (no zone) and `timestamptz` (a moment), both microseconds since 2000-01-01 00:00:00, PostgreSQL's measure, stored
as an integer (types 7 and 8 in `src/row.cho`): a key, an indexed and an ordered value with nothing new. **The zone is UTC and cannot be set** (`set
time zone` is refused): a `timestamptz` is written with `+00`, read as UTC without an offset, and a `timestamp` beside one is that moment in UTC; the
differential runs PostgreSQL with `TimeZone = UTC`, `DateStyle = ISO`. Read (`src/time.cho`): `YYYY-MM-DD`, then optionally a space or `T`, `HH:MM`,
`:SS`, up to six fractional digits, an offset (`Z`, `+HH`, `+HH:MM`, `+HHMM`; dropped for a `timestamp`); years 0001 to 9999. Anything else
PostgreSQL reads (`Nov 27 2026`, `infinity`, `now`, `24:00`, a second of 60, `BC`, a named zone) is refused `engine-unsupported`; a field out of
range is `22008`, a text that is no date `22007`. Written: `2026-11-27 10:00:00`, a fraction without trailing zeros, `+00` for a `timestamptz`; in
the row image `"2026-11-27T10:00:00"` and `"...+00:00"`; to a client types 1114 and 1184 in text (`src/answer.cho` takes the column's type).

**What can be done.** Columns of either type, in keys and indexes; literals and parameters; comparisons, `between`, `in`, `is null`; `order by`,
`distinct`, `group by`, `min`, `max`, `count`; casts between the two and to and from text. Intervals, `to_char` and `at time zone` are 6di's.
Refused: `extract`, `date_trunc`, `date` and `time` as types, a precision.

**`now()`** is the time the transaction began, a `timestamptz`, from the server's clock in milliseconds; outside a transaction, the statement's. The
clock is each connection's (6bs), set before a statement in no transaction (`exec.clock`); the test program has `!clock MICROSECONDS`, and without it
`now()` is refused. `default now()` on a time column is a mark of the column (16). The IR says `nondet now`; the rows hold the time and nothing is
replayed. Refused: `now()` as a key's or an index's constant (the table is read); `current_timestamp`; `clock_timestamp()`, `statement_timestamp()`;
`default now()` on a column added to a table with rows; `select now()` with no `from`.

**Tests.** `tests/engine_check.py`: 78 statements (`TIMEFIXED`) each PostgreSQL's in UTC, 18 refused on purpose beside PostgreSQL 16's outcome, and
time columns in the random history's tables (2 in 9, in keys too); `tests/time_check.py` holds `src/time.cho` to Python's `datetime`; `clocked`: 22
answers held to the set clock and 13 no clock changes held to PostgreSQL's. `tests/engine_wire.py` (`clock`): the server's time within 5 s of the
test's, one time across a transaction. `tests/engine_log.py`: the log verifies. Mutants, all killed.

## 6bq. TLS: the server ends it itself

**A choice:** a proxy in front would see the token and every row in clear, and be a second program to trust. The server uses `packages/tls` of the
compiler's repository (*read*, at the revision `cancho.toml` names): TLS 1.3, holding no socket and no capability. **It has not been reviewed by
anyone outside** (its issue 209), and TLS here is no claim that the cryptography was. The key is ECDSA P-256 only (`tls-server-key-type`).

**Use.** `tls=<directory>` holds `chain.pem` (the server's certificate first) and `key.pem` (PKCS#8 or SEC 1, unencrypted); files that cannot be read
or that the package refuses stop the start (status 2, the package's tag on the error stream). Renewal: 6bu. `SSLRequest` is answered `N` without
`tls=`, `S` with it, and the connection is TLS from the next byte (*read*: PostgreSQL's `protocol-flow`). Bytes that came with the `SSLRequest` end
the connection (PostgreSQL's CVE-2021-23214); an `SSLRequest` inside TLS ends it; `GSSENCRequest` is `N`; a failed handshake ends it after the
package's alert. A client of this machine may begin in clear; one from another may not (6br). *Not built:* client certificates; ALPN; direct TLS;
channel binding.

**How the bytes move.** Ciphertext goes into the connection's room (17 KiB, one record) and is fed to the package (`src/tlsio.cho`, `absorb`); clear
bytes go into the connection's buffer. While the room is full the socket is not read; what the package wants sent is written at once; `push` gives
an answer to the package a piece at a time (`src/serve.cho`: `receive_tls`, `flush`, `push`). Each pass over the connections moves what the package
and the room still hold. At the end `close_notify` is queued and the slot dropped, overwriting its keys. The seventeenth connection's `53300` is
written in clear. The package's 32 random bytes come from `/dev/urandom`, apart from the salts' seed (6ag).

**Cost** (`python3 scripts/measure_tls.py build/engine build/enginecheck 2000`, medians, two runs): connect to `ReadyForQuery` 0.05 to 0.06 ms in
clear, 1.07 to 1.10 ms through TLS; a select by key 71 to 86 µs and 78 to 88 µs; an update committed and synced 540 to 624 µs and 571 to 660 µs;
1,000 rows 3.1 ms and 2.0 ms. The binary is 1,267,200 bytes (739,080 without the package); resident memory 14.5 MB with a certificate. The test's
client sets `TCP_NODELAY`, as libpq does; on the server it changed nothing and is not set. The one build with the server takes 24 s (12 without).

**Test** (`tests/engine_tls.py`, three seeds in the gate): the differential of 6al through TLS; psql with `verify-full`, refusing an untrusted
server; `sslmode` `disable`, `require` and `prefer` without `tls=`; a row of 24,000 bytes; sixty queries in a record and a query a byte a record;
bytes after `SSLRequest`; `close_notify`; 24 garbled handshakes; a token login; six certificates and keys that stop the start. The bytes crossing the
buffer's end are sent as one record, so some are left in the package with the socket empty, where only the pass reaches them. **19 mutants, all
killed** (`MUTANT_ONLY=tls python3 tests/mutants.py wire`). Not tested: a revoked token's connection ended through TLS.

## 6br. Clients from other machines

**The rule (a choice).** A client from another machine gets a place only from a server with **both** a certificate (6bq) and a login (6at);
otherwise it is closed unread. Its first packet must be the `SSLRequest`: a startup in clear is `28000`, `cancho-db: refused tls-required`, ended
**before a password is asked for**. After the handshake it logs in by token. A client of this machine may come in clear. *Read (`src/login.cho`):*
the listener binds every address; who is served is decided by the peer's address at `accept` (`st[18]`).

**A startup time limit (a choice).** A connection whose startup (handshake, startup packet, password) is not done within `WRITE_MS` of `accept`
(default 10 s) is ended unanswered; the server looks once a turn, so to within a second.

**Limits.** A client that cannot log in can come back (6bt bounds an address). No client certificates. Being on a network rests on the unreviewed
package (6bq).

**Test** (`tests/engine_tls.py`, from the host's address that is not loopback; skipped, saying so, without one): closed unread without a certificate
or a login; with both, `28000` in clear with no password asked, a token through TLS let in and held to it, a wrong one refused; silent, half-done and
passwordless startups ended at the limit and not before; an idle logged-in connection kept. **10 mutants, all killed** (`MUTANT_ONLY="tls: far"`,
`"tls: limit"`).

## 6bs. Reads beside a transaction

The tree is copy-on-write (D-M3-1): the branch's root does not move until a transaction's `commit`, so a read on it sees none of an open transaction's
writes, the read PostgreSQL gives at `read committed` for a statement begun before the commit.

**The rule.** While another connection is in a transaction, a statement of a connection in none runs on the branch's tree if it **only reads**
(`drive.reads_only`, from its tokens): its first word is `select`, it has no `;` token, none of the words `nextval`, `setval`, `into`, and no word
beginning `cancho_`. `pg_advisory_xact_lock` waits (6cp); a session's lock and an unlock wait only for their key (6cx). Everything else waits:
writes, definitions, `begin`, a message of several statements (6cm). The rule errs towards waiting. An Execute is judged by the text its portal was
bound to (`reads_portal`); Parse, Bind and Describe never wait.

**A net.** A statement let through whose ending would write anything is discarded as a failed one, `0A000`, `cancho-db: refused
read-beside-wrote`. No statement is known to reach it, and it is not tested.

**What the transaction must not notice.** A read beside runs between two of its statements, in the same working memory. The clock (`st[20]`) and
the draws from counters (6bv) are each connection's own, given to the working memory before each statement; a statement's window is flushed when the
next begins (6p) and a read hands back its pages (6be). A reader sees the committed state statement by statement; one that needs two statements to
agree uses `begin`, which waits.

**Test** (`tests/engine_wire.py`, `beside_reads`; three seeds in the gate). One connection runs a generated history in transactions; a second reads
between every two statements, by both protocols. The first's answers, page file and log are the test program's for the history alone; each read
inside a transaction equals the read before its `begin`; `now()` does not move across a read beside; writes, a drawing `select`, `cancho_` calls,
`begin` and two statements in one query wait. **15 mutants, all killed** (`MUTANT_ONLY=beside python3 tests/mutants.py wire`).

## 6bt. More places, and a bound for an address

**Places (a choice).** `places=N`, 1 to 128, 16 without it (with `tls=` in any order, `src/enginerun.cho`); anything else stops the start (status 2).
Everything a connection holds is one allocation at start, sliced by its number, so the server never allocates while it serves. Measured
(`/proc/<pid>/status` at start, one run each): 166 MB of address space and 3.6 MB resident at 16 places, 331 MB and 3.7 MB at 64, 550 MB and 3.4 MB
at 128: a place is 3.4 MB of address space, and of memory only what its connection writes.

**A bound for an address (a choice).** A client not of this machine gets a place only while its address holds fewer than a quarter of the places
(at least one); one more is told `53300`, `cancho-db: too many connections from this address`, in clear, and closed unread. The address is the peer's
IPv4 address (*read*: the compiler's `docs/conn-peer.md`), checked at `accept`. Clients of this machine are not bounded. Many addresses still fill the
places; clients behind one address share its quarter; there is no operator's bound or address list.

**Test** (`tests/engine_tls.py`): `places=8`: two from the other address served, the third `53300`, six local ones served, one let in when another
ends; `places=40`: forty served and the forty-first refused; `places=0`, `129`, `x` do not start. **5 mutants, all killed** (`MUTANT_ONLY="tls:
places"`). Not tested: two addresses counted apart.

## 6bu. A certificate renewed while the server runs

**It looks (a choice).** Every two seconds the server reads and hashes `chain.pem` and `key.pem`, and if either differs gives the pair to the
package (`tls.replace_identity`); not a signal (the server has none, `tests/authority.sh`), not file times (two files change one at a time). Half a
renewal is refused by the package (`tls-server-key-mismatch`) and the old identity stays (*read*: `packages/tls/tls.cho`); so is anything else it
refuses. The server says why on standard error once a reason, and says when a pair is taken. Connections keep their keys.

**No path.** The directory is opened once (`open_dir`) and read beneath the handle (`src/tlsid.cho`), so the loop facing the network can name no
other file. **A symbolic link in it is refused** (certbot's `live/` is links: a deploy hook copies the files in).

**Measured.** A renewed pair is served 1.5 s after the second file is moved in (one run). The cost of reading some 800 bytes every two seconds is
not measured. **Test** (`tests/engine_tls.py`, `renewed`): a key alone leaves the old certificate served; the pair is served within eight seconds while
an older connection still writes; an RSA pair is not taken; the messages on standard error. **6 mutants, all killed** (`MUTANT_ONLY="tls: renew"`).
*Not built:* a chain that changes its names; SNI.

## 6bv. Transactions side by side: the first part

**Who asks.** `begin isolation level serializable` (or `repeatable read`, 6bw; `start transaction ...`, `begin transaction ...`) begins a transaction
**beside** the others (the owner's choice). A plain `begin` has the database to itself (6aq), and is never refused for what another did, so existing
clients see nothing change. `read committed` and `read uncommitted` in a `begin` are refused: a plain `begin` is stronger. The server reads the level
(`drive.side_begin`); the parser is not touched.

**What it is.** It runs on the branch's tree as it began (its snapshot) and builds its own (6v); nobody waits for it and it waits for nobody until it
ends. **`serializable`: the first committer wins, the database being one thing.** One that wrote nothing commits; one that wrote commits if the branch
has not moved since it began, else `40001`, `cancho-db: refused serialization-failure`, rolled back. That is serializable, with no write skew, and
**of two that write at the same time one is refused even if they touch different rows.** A plain transaction still has the database to itself: a
transaction beside it works on its own tree, but its `commit` or `rollback` waits. A statement outside a transaction commits at once.

**What they must not notice.** Draws from counters are each connection's (`exec.seq_give`, `seq_take`). **A draw is a write**: the counter is in the
tree, so two transactions beside each other can draw the same number, and only one commits; PostgreSQL never gives a number twice. A draw stays drawn
after a rollback or refusal (6y); a `select nextval(...)` draws as an insert does (6dn). A sweep frees what no committed tree names (6aw), which an
open transaction's tree is, so **no sweep and no purge while one is open**; an erase then is `25001`, `cancho-db: refused erase-beside-transaction`;
one idle past the limit (30 s) while a sweep is due is ended `25P03`. The log is unchanged: such a commit is the one a plain transaction would make.
Code: `drive.side_begin`, `drive.ends_txn`, `lost` and `nothing` in `answer`, `aside` in `step`, `g_sides`, `st[23]`.

*Not built:* `read only`, `deferrable`, savepoints, `set transaction`, PostgreSQL's own `serializable` (which looks at reads and refuses fewer).

**Test** (`tests/engine_sidebyside.py`; `python3 tests/engine_sidebyside.py build/engine build/enginecheck 300 1`, three seeds in the gate). Every
history must be one a single client could have produced: four connections run random transactions on a seeded schedule; the committed ones, run
again in commit order by one client on a fresh server, give the same answers and tables; of two overlapping writers at most one commits; every
refusal is `40001`; the log verifies (L1 to L3a). Fixed cases for each rule above. **15 mutants, all killed** (`MUTANT_ONLY="side: "`). Not shown:
speed; every interleaving; definitions inside such transactions; a connection ending inside one while a plain one is open loses its draws (said in the
code, not tested).

## 6bw. Transactions side by side: the second part, rows

The owner's choice: `repeatable read` takes this rule, `serializable` keeps 6bv's. Neither sibling that speaks to a database names a level or handles
`40001`.

**The rule.** At commit, if the branch has moved since the transaction began, a conflict (`40001`) is: a key it wrote whose bytes on the branch are
not what they were when it began; a counter it drew from that another drew from since; a definition by it or by anyone since (the schema's text
differs, 6bc); a row whose unique values another has since taken. Otherwise **its rows are put on the branch as it is now** and that tree is
committed. That is snapshot isolation with the first writer of a row winning, PostgreSQL's `repeatable read`; **write skew commits**.

**How** (`src/merge.cho`, `onto`). Every key written goes through `exec.remember`, where it is noted in a tree of the transaction's (`exec.track`).
At commit: the counters (6y's replay), then every key held to the rule, then every key put, its stored bytes (salts included, 6ag) copied, so its
facts stay true; each copy keeps the history (6n) and the index entries (6bo). Keys are put in key order, so a unique value handed between two of
the transaction's own rows can be seen taken and the transaction refused: said, not solved or tested. Then an ordinary commit (`session.close`). An
identity column's counter is noted under the table's number (`exec.seq_note`), so the counter rule covers it. The log has one commit, its facts
against the commit before it.

**Test** (`tests/engine_sidebyside.py ... 300 <seed>`, three seeds). A single client on a fresh server begins where a transaction began, checks each
answer, keeps the effects and rolls back, and applies them where it committed; tables and each level's rule must agree. At seed 1: at `repeatable
read` 29 committed having written and 5 refused, at `serializable` 16 and 22; the log verified with 82 commits. Fixed cases: different rows both
commit; the same row, one refused; write skew; a unique value; a shared counter; definitions; indexes after a merge; a large transaction. **17
mutants, all killed** (`MUTANT_ONLY="side: rows"`). Measured: 3,000 rows with an index put on a moved branch commit in 136 ms (one run, signed and
synced). A row rewritten by another with the same values is a conflict (its bytes differ). *Not built:* finer `serializable`; savepoints; `select
... for update`.

## 6bx. What a sibling's own SQL asks of the engine: the measure, and the order

The sibling that uses PostgreSQL broadly is private; only counts by refusal tag are here.

**The first measure** (`python3 scripts/measure_client.py build/engine build/enginecheck <its migrations> <its store's source>`, the engine at
a92ea11): of 49 migration statements **2 ran** (17 for a table an earlier refusal did not make, 13 `syntax`, 6 `unsupported-operator`, 5
`unknown-type`, 3 `reserved-word`, 2 `engine-unsupported`, 1 `unsupported-statement`). With CHECK and REFERENCES taken out and `bigserial` written as
an identity column, **45 of 49** ran, and 64 of its 134 queries (30 `engine-unsupported`, 12 `syntax`, 10 `subquery`, 7 `reserved-word`, 4 missing
table, 2 `on-conflict`, 2 `unsupported-statement`, one each of `cannot-lower`, `nondeterministic`, `insert-select`). Taken out alone or in pairs
(`soften`), none gets past 13, any two 34: **the three are needed together**: 50 `check` constraints (17 with `~`, 12 `length`, 6 `in`), 19
`references` (`on delete cascade`, `set null`), 5 `bigserial`.

**The order (a choice).** The schema (6by, 6bz, 6ca, then 6cb, 6cc), then the queries on the real schema, then the sibling's own tools and checks
against the engine's server (step 4, which found 6cm onward). "N of 134 run" says a statement was answered; each feature is held to PostgreSQL by the
differential. The latest counts are 6df's.

**`bigserial`, `serial`, `smallserial`** (`src/stmt.cho`, `coldef`): an integer of that size with the table's counter (6x), held to PostgreSQL by
the differential. A value given to such a column, and several in a table, are refused (`engine-unsupported`, `UNSUP`), where PostgreSQL takes both.

## 6by. The pattern operators and the lengths of a text

`a ~ b`, `a !~ b` (and `~*`, `!~*`, 6ds); `length(t)`, `char_length(t)` (characters), `octet_length(t)` (bytes). A null on either side is null.

**The pattern is a subset of PostgreSQL's; what is outside it is refused `engine-unsupported`, never read otherwise (a choice).** In: a character;
`.`; `\` before a non-alphanumeric; a bracket expression (characters, ranges, `^`, the classes `alpha digit alnum upper lower space punct xdigit cntrl
blank`); `*`, `+`, `?`, `{m}`, `{m,}`, `{m,n}` (to 255) after one of those; `^` first and `$` last; an alternation at the top, of branches of this
subset with their own anchors (6dt 7). Out: `\` before a letter or digit; `[.x.]`, `[=x=]`, `print`, `graph`; a quantifier after a quantifier; a
group; an anchor elsewhere; `(?i)` and other openings; an empty branch. The classes are ASCII's, the collation being C (D-M3-5).

**Matching** (`src/regex.cho`). `compile` reads at most 64 atoms (more: refused). `matches` keeps the places where the atoms so far may end, two bytes
a character, and moves them for an atom in one pass over the text: atoms by characters for any pattern, no step limit. A text over 65,535 characters
is refused. The lowering writes `textregexeq(a, b)`, `textregexne(a, b)` (the IR's operator codes are a closed list, 0 to 17). A constant pattern
outside the subset refuses the statement; a column's at the first row whose pattern is.

**Measured.** `tests/regex_check.py` against PostgreSQL 16 (`lc_collate 'C' lc_ctype 'C'`): 56 fixed and 400 random patterns over 53 texts choose
PostgreSQL's rows on seeds 1 to 5; the lengths agree; 32 patterns outside the subset are refused. The sibling's 14 patterns are all read. Cost (200
statements through `build/enginecheck`): 66 µs a statement for 500 characters against `a*a*a*a*a*a*a*a*b`, 61 µs for `^[a-z0-9_-]{1,40}$`.
*Not here:* `similar to`, `regexp_replace`, the lengths of a `bytea`.

## 6bz. A check that is an expression

**What PostgreSQL does** (*read*: `heap.c` `AddRelationNewConstraints`, `execMain.c` `ExecRelCheck`, version 16). A check on a column or on the
table is a boolean expression of the row; a row passes if it is true or null. An unnamed check is named table, column (if it names exactly one) and
`check`, joined by `_`, then numbered if taken. A row is tested for nulls (`23502`), then the checks **in the order of their names** (`23514`, or the
error one raises), then its key (`23505`). No subquery, aggregate, parameter or other table.

**How.** Kept under the catalog at `0x00000000 0x09`, table number, name (one walk, in test order), as its IR with its constants' notes (6e). The
schema hash (6bl) has a line for each (table, name, SHA-256 of the value). `insert` and `update` load the checks once and hold each row after its
nulls and range, before its key; `on conflict do nothing` too (6z). Code: `src/stmt.cho` (the chain of checks), `src/checks.cho` (`prepare`, `store`,
`load`, `hold`), `tables.schema_text`. A range of 6x (`c between lo and hi`, integer literals) stays two integers beside the column and takes
PostgreSQL's name; a row outside it whose check raises another error is `engine-ambiguous-error`. **Refused** (`engine-unsupported` unless said): what
the evaluator does not compute; a parameter, `now()`, a subquery; a type not known to be boolean (`42804` where PostgreSQL also rejects); a name over
63 bytes; a name given twice (PostgreSQL's `42710`); renaming such a table; `add column` with such a check. `42703` for an unknown column.

**Measured.** `tests/engine_check.py`: 36 seeds of 3,000 statements with checks from 37 forms, no disagreement with PostgreSQL 16.15; 92 fixed
statements and 23 refused on purpose; `tests/engine_log.py` holds the schema lines. **38 mutants, all killed.** None of the sibling's 50 checks is
refused.

## 6ca. A column that references another table's key

**What PostgreSQL does** (16.15). At `create table`: `42P01`, `42703`, `42830` (not all of a key or unique constraint), `42804`. A stored value must
find its key **at the end of the statement** (`23503`; a null passes, a later row's `23505` comes first). A referenced row deleted, or its key
changed: `23503` with no `on delete`, deleted with `cascade`, nulled with `set null`, all one statement. The referenced table cannot be dropped
(`2BP01`) or truncated (`0A000`).

**How** (`src/refs.cho`). Kept under the catalog twice, by the referencing table (`0x0a`) and by the referenced (`0x0b`) (`tables.ref_key`,
`refd_key`), with a schema line. A referencing row is looked up when stored (the referenced table is not written by the statement), and only the
error waits to the end. After a `delete` or a key change, each referencing table is walked once (`gone`): the whole table, as there is no index on
the referencing column. `cascade` and `set null` are changes of the same statement, followed table by table with a list (`child_pass`); a nulled row
is held to its nulls and checks; a final walk (`scan`) finds what references nothing. A row held by one reference and taken by another is refused
(PostgreSQL's answer depends on its order). Side by side (6bw), a transaction that stores a reference or removes a referenced row is held to
`serializable`'s rule (a key of no table among its noted keys, `src/merge.cho`): more refusals than PostgreSQL's row lock, stated.

**Refused:** several columns; not the whole primary key; its own table; a second reference on a column; `on update` other than nothing; `restrict`
(PostgreSQL 16 says `23503`, 18.7 `23001`); types not the same; an added column; renaming either table; `drop table` and `truncate` of a referenced
table.

**Measured.** `tests/engine_check.py` against PostgreSQL 16.15, comparing every table a statement may write: 109 fixed statements, 16 refused on
purpose; `tests/engine_sidebyside.py`: a reference stored while its row is deleted beside it, the second to commit is `40001`; `tests/engine_log.py`:
the schema lines. **43 mutants, all killed.** Not measured: the walk's cost on a large table; references in the random history.

## 6cb. A check added to a table, and one dropped by its name

`alter table t add [constraint NAME] check (EXPR)` (`execc.alter_add`): the name made against the stored names (`checks.preload`), as PostgreSQL makes
it (`t_n_check1` beside `t_n_check`); every row held first, in key order (`23514`, or the error raised; failing one way and raising another is
`engine-ambiguous-error`). `alter table t drop constraint [if exists] NAME` drops a stored check by its name. **Refused** (`engine-unsupported`): a
name that is no stored check (a key, a unique constraint, a range of 6x, none: PostgreSQL's `42704`); a check added to a table with a range of 6x; a
name the table has (`42710`); `not valid`; other forms of add and drop. Parsed in `alter_table` (`src/stmt.cho`).

**Measured.** `tests/engine_check.py`: 42 fixed statements against PostgreSQL 16.15, no disagreement on seeds 1 to 3; 12 refused on purpose. **16
mutants, all killed.**

## 6cc. A generated column, and the functions of its expression

**The functions** (`src/bytefn.cho`, each held to PostgreSQL 16): `substr(text, from [, count])` in UTF-8 characters (`substr('abcdef', 0, 3)` is
`ab`; an end before the first character is the empty text, C274; a negative count `22011`); `encode(bytea, hex|base64)` (base64 broken every 76
characters; another format `22023`, `escape` included); `decode(text, hex|base64)` (whitespace skipped; malformed `22023`); `sha256(bytea)` (of a
text column `42883`). A null argument is null.

**The column.** `generated always as (EXPR) stored` is computed for each row written, after the defaults and before nulls, ranges and checks; a value
given to it is `428C9` (`default` is taken); it may not name another generated column (`42P17`) or anything not immutable. Kept as a check is, at
`0x0c` (`tables.gen_key`), with a mark on the column and a schema line; its type is the column's (or `42804`). Code: `src/gencol.cho`. **Refused:**
no `stored`; added to a table with rows; the key or a referenced column; `default` for it in an `insert` with no column list; what the evaluator does
not compute.

**Measured.** `tests/bytefn_check.py` (a gate step, two seeds): 126 expressions over 36 texts, each row alone: about 3,000 values and 1,300 errors a
seed are PostgreSQL's, about 250 refused (`escape`, constants that alone raise). `tests/engine_check.py`: 46 fixed statements, 11 refused on purpose,
seeds 1 to 3. **44 mutants, all killed.**

## 6cd. A cast to `text` is quiet

A `returning` item, a join's condition and the items of an `order by ... limit` read by an index must be *quiet*, unable to raise for a row (6aa, 6k,
6bo). A cast to `text` raises for no value of any type the engine has, so it is quiet when its operand is. Other casts are not (`'x'::integer`,
`bigint` to `smallint`). **Measured:** 9 fixed statements against PostgreSQL 16.15 and 4 refused on purpose, seeds 1 to 3; 2 mutants, killed.

## 6ce. `on conflict` with a target, and `do update`

**What PostgreSQL does** (16.15). The target names the key's or a non-partial unique index's columns (else `42P10`) and is looked at first; a
conflict elsewhere is `23505`. `do update` makes the existing row what the assignments say (`excluded` is the proposed row with its defaults), held
as an update's row (`23514`, `23505`, `23503`, generated columns made again); a row met twice is `21000`.

**What the engine takes (a choice).** `do nothing` with the key or a unique index as target; `do update` with the key as target, one proposed row,
each assignment `c = excluded.c` (same type) or `c = now()` on a time column. Refused (`on-conflict` or `engine-unsupported`): a constraint's name;
`do update` with no target or an index target; its `where`; any other value; an assignment to a key, generated or identity column; a column twice
(`42601`); another type; several proposed rows. Code: one parser node (kind 57); `src/upsert.cho` (`prepare`, `updated`); the insert path asks the
target, then the key, then the other unique indexes (`uniq.taken_by_other`). Recorded as the insert it is (6z).

**Measured.** 27 fixed statements against PostgreSQL 16.15, 8 refused on purpose, 13 parser cases, seeds 1 to 3. **12 mutants, all killed.**

## 6cf. `exists (...)` with nothing of the statement around it

PostgreSQL computes it once (an initplan) and throws its items away (`simplify_EXISTS_query`): `exists (select 1 / 0 from t)` is true over a row.
The driver runs the subquery first, as 6ac, and puts `($N::boolean)` in its place (`not ($N::boolean)` for `not exists`), wherever a value stands
(`subq.value_place`). **Refused:** a subquery whose items raise or are refused, or that raises anywhere, since the engine computes items and
subqueries PostgreSQL's plan would not. **Measured:** 17 fixed statements against PostgreSQL 16.15 and the refused cases, seeds 1 to 3; 4 mutants,
killed.

## 6cg. A parameter used twice with no cast

**What PostgreSQL 16.15 does** (`prepare` and `pg_prepared_statements.parameter_types`, `k bigint`, `e text`): a parameter takes the type of the
first use that gives one, in its order of analysis, and later uses are values of it: `where k = $1 or $1 is null` is `{bigint}`, `where $1 is null or
k = $1` is `42P08`, `where k = $1 and $1 = 'x'` is `22P02`, `where $1 = 'x' and k = $1` is `42883`, `select $1 from t where k = $1` is `42P08`.

**The rule (a choice).** Allowed only where every use gives the same type, so the order cannot matter: a column on the other side of a comparison,
the column of an inserted or assigned value, and (`text`) a string literal on the other side of a comparison or an argument of `lower`, `upper`,
`strpos` (6dp 8). Any other use refuses the statement. The check is a pass over the lowered statement and its tables before anything runs
(`src/ptype.cho`, `params_fit`), over the statement, the driver's subqueries and a `returning` together: a marked parameter meets one type, no use
without one, and as many typed uses as the text names (`between` makes two). `text` and `varchar` are one type. Where a Parse declares no type, the
server writes the type PostgreSQL infers as a cast at every use (6ey), so the order is PostgreSQL's (these five are its answers, the `22P02` at the
Bind); the rule holds for a statement the server does not type (6ey 2).

**Measured.** `tests/engine_check.py`: 17 fixed statements against PostgreSQL 16.15 and 13 refused on purpose; seeds 1 to 3 (654 to 673 of 3,000
statements with parameters, 323 to 353 answered). **10 mutants, all killed.**

## 6ch. `nullif`

`nullif(a, b)` is PostgreSQL's `case when a = b then null else a end`. The parser reads it as a call; the lowering writes that `Case`, so its
comparison, errors and type are the evaluator's; its column is `nullif`; the IR has no call, so a token grants nothing new. Its null is written
under a cast to `nullif`, which tells it from a CASE written so; where `a` has no type of its own (a string, a parameter, a null) its type is
`b`'s, and an integer compared with a `numeric` is one (6ex 4). One argument is `42601`. **Measured:** 16 fixed
statements against PostgreSQL 16.15 and 6 refused on purpose, seeds 1 to 3; 5 mutants, killed.

## 6ci. A subquery that names the statement around it

**What PostgreSQL does** (16.15): a correlated `exists` is true or false, never null (false where the outer value is null); a correlated `count` is 0
where nothing matches, another aggregate null; a correlated value is null where none matches and `21000` at a row two match, only there; `y in (select
...)` is null where nothing matches and the subquery has a null.

**A keyed subquery (a choice).** Where the subquery names the statement only in conjuncts `inner = outer` of its `where` (`outer` a column of the
statement or a parameter), its value depends on a row only through `outer`: it is computed once, grouped by `inner`, and written as an expression of
`outer` over constants. For `exists`: `coalesce(outer in ('v'::t, ...), false)` (values in the inner column's type, a quote doubled, nulls left out;
with none `outer in (null::t)`, so a type pair with no operator is still `42883`). Each conjunct `a = b` is classified alone (a side that lowers over
the subquery's tables with `where false` is its own); several correlations are `coalesce((o1 = 'v'::t and o2 = ...) or ..., false)`. A `where` that
is a disjunction is the `or` of an `exists` for each disjunct (one naming nothing around is a constant); a disjunction among the conjuncts is 6cr's.
A whole `exists` among the items is named `exists`, as PostgreSQL names it. Code: `subq.keyed`, `keyed_list`. The scalar form is 6cl's, `in` 6ck's.

An `exists` of an aggregate is refused `subquery` (6ds, C274). In a SELECT, a correlation that is no equality, a `limit`, and more than 48 values are
6do's (a join against the room). A correlation in a join's `on`, and integer = text, are refused.

**Measured.** `tests/engine_check.py`: 41 fixed statements against PostgreSQL 16.15 and the refused ones beside PostgreSQL's outcome, seeds 1 to 3.
19 mutants, all killed.

## 6cj. `string_agg` with an `order by`, and `chr`

**What PostgreSQL does** (16.15): `string_agg(s, ',' order by s)` joins the values in order, leaving nulls out (no separator for them); null over no
row or only nulls; a null separator joins with nothing; `string_agg(k, ...)` of an integer is `42883`. `chr(65)` is `A`, `chr(233)` `é` (UTF-8);
`chr(0)` and `chr(1114112)` are `54000`, `chr(-1)` `22023`.

**How.** The parser reads `order by` with `asc`, `desc`, `nulls first|last` before a call's `)` (several keys: 6dp 4); the lowering writes the `Call`
`string_agg(x, sep, dir, key)` (the IR needs no clause: `call string_agg`); an `order by` in another call but `json_agg` is `cannot-lower`. The
grouped executor (6l) keeps each row's key, value and separator in the statement's room (`w.ck`), sorts a group when it is complete and joins it
(bounds: 6dp 4). Equal keys of different values, and no `order by` over more than one value, are refused `engine-order-dependent`. `chr` is the
evaluator's for 1 to U+D7FF, `22023` below 0; 0, surrogates and the code points after them are refused (the differential's database is UTF8).
**Measured:** 22 fixed statements against PostgreSQL 16.15 and 8 refused on purpose, seeds 1 to 3; 10 mutants, killed.

## 6ck. `in (select ...)` with nothing of the statement around it

PostgreSQL: `y in (select x ...)` is true where it matches, else null if the subquery has a null, else false; `not in` the converse; an empty
subquery makes `in` false and `not in` true for every row, a null `y` too; two columns are `42601`. The engine computes it once and writes a list of
constants of the column's type (`y in ('1'::integer, ...)`, plus `null::type` if a null was among them). An empty one is `(false and y in
(null::type))` (its negation for `not in`) where `y` is a column, and refused otherwise; two columns are refused. A correlated `in`, one of more than 48
values in a SELECT, and any SELECT in an `in` are 6do's. **Measured:** 17 fixed statements against PostgreSQL 16.15 and 5 refused on purpose, seeds 1
to 3; 5 mutants, killed.

## 6cl. A scalar subquery that names the statement around it, and a subquery among the items

**How.** As 6ci: conjuncts `inner = outer` are the correlations. The item over no row (`where false`) says what it is: an aggregate (one row, whose
value is the default where nothing matches) is computed `group by` the inner sides; a value (no row, default null) is computed with them, and a key
two rows have (PostgreSQL's `21000` at the rows that reach it) is refused. The place is `(case outer when k1 then v1 ... else default end)` (several
correlations: `case when o1 = k and o2 = ... then`; no key: `case when outer = null::type then default else default end`). Code:
`subq.keyed_scalar`, `keyed_value`. Among the items, a subquery that is the whole item, correlated or not, is named as PostgreSQL names it (` as
"count"`: its alias, column, call folded to lower case, or `?column?`); under casts, 6dp 5. **Refused:** an expression of the outer row; the
correlation under an `or`; `cast(... as ...)` or a CASE's ELSE as a whole item; DISTINCT; a key two rows have; a LIMIT (in a SELECT, a value with
`order by ... limit 1` is 6do's).

**Measured.** 20 fixed statements against PostgreSQL 16.15 and 7 refused on purpose, seeds 1 to 3; 10 mutants, killed.

## 6cm. A Query message of several statements

**What PostgreSQL does** (16.15, over the protocol). Each statement is answered in turn, one ReadyForQuery after the last. Outside a transaction the
statements of a message are one implicit transaction: after `insert (3); insert (3); insert (4)` the third is not run and **the first is rolled
back**. A BEGIN in it makes it the client's (`insert (7); begin; insert (8); commit; insert (9)` keeps all three; `insert; begin; insert` leaves it
open, `T`); a COMMIT or ROLLBACK ends it (with a warning) and what follows begins another; a failure inside the client's transaction leaves it failed
(`E`); a BEGIN with a level after a statement is `25001`. Empty statements are none (`;;` alone is EmptyQueryResponse). No cut inside a string, a quoted
name, a line comment or a (nested) comment.

**How.** The server cuts the text at each `;` outside those, dropping pieces of blanks and comments (`cut.statement_end`, `cut.no_statement`), and
runs the pieces in order (`serve.queries`), the first failure ending the message. A statement other than a BEGIN (or `start transaction`) in no
transaction first begins an implicit one quietly (`serve.quiet`: answered only if it fails), committed after the last statement or rolled back after
a failure. A BEGIN with a level there is refused `level-after-statement`. A COMMIT or ROLLBACK with no transaction is run in one begun for it (the
engine sends no warning). The cut ignores dollar quotes because the lexer refuses them, so nothing after one runs (*a choice*: when the lexer takes
them, the cut must, and the test's two checks fail first). An escape string is a plain string by the time the cut reads the text (6eu), so a `;` in
one cuts nothing. A message of several waits (6bs). One between an extended protocol
error and its Sync is answered, and what follows stays skipped.

**Measured.** `tests/engine_multi.py`: 36 messages to the engine's server and to PostgreSQL 16.15 (42 with 6eu's), tables read back after each: tags,
SQLSTATEs, names, rows and transaction states the same (notices not compared); then the engine's own refusals. **20 mutants, all killed.** The sibling's
migration tool applies its 17 migrations to the engine's server.

## 6cn. A SELECT with no FROM, of constants

PostgreSQL (16.15): one row; an integer literal is `integer` if it fits, else `bigint`; an untyped string or null is `text`; an item is `?column?`
unless an alias, cast or call names it; errors of constants (`22012`, `22003`, `22P02`) are raised when it plans; `select *` is `42601`. The IR's
`Select2` needs a table (`docs/spec/ir.md` 6), so the driver takes such a SELECT before the lowering (`src/nofrom.cho`, 6dk 2): each item lowered as a
default is (`lower.literal`), computed over no row (`eval.eval`), named by `lower.output_names`; an error of constants is refused (6e). **A SELECT of
constants alone reads nothing and is in no record** (6au), and asks nothing of the token (*a choice*: no verifier reads a statement with no IR). A
WHERE, a cast parameter, a call and a subquery are 6dk 2's; `now()`, which is no call, is refused.

**Measured.** `tests/engine_check.py`: 9 fixed statements against PostgreSQL 16.15 (rows, types, names), two in a committed transaction whose log the
verifiers read (`tests/engine_wire.py`), and refused cases beside PostgreSQL's outcome (errors of constants, `select *`, `now()`, a non-integer
number); seeds 1 to 3. 8 mutants, killed.

## 6co. What a subquery reads, the statement reads: the token, and the record

Every SELECT the driver runs for a statement's subqueries (6ac, 6cf, 6ci, 6ck, 6cl, probes over no row included) is a statement run for it.
`subq.scalar` keeps the IR of each (`Sub.rd`, `keep_read`); `drive.run` is given them (`subq.reads`; `reads_clear` empties them), holds each to the
token before anything runs (`42501`, `effect-denied`), and records each after the statement, as a RETURNING's SELECT is (6au). A subquery whose IR
does not fit what is kept refuses the statement. *A choice:* the record lists the statement before its subqueries; the effects are their union. This
is what makes C187 (a statement runs only if the token allows every effect its IR infers) and C188 (a commit's effects are exactly its statements')
hold for statements with subqueries.

**Measured.** `tests/engine_wire.py` (`logins`): a token for one table is refused six statements that read another only through a subquery, and a
token for both is answered; a commit that read another table only through a subquery records that read, and its log verifies at L2.
`tests/engine_check.py` seeds 1 to 3. 5 mutants, killed.

## 6cp. `pg_advisory_xact_lock`

PostgreSQL (16.15): one row, a column `pg_advisory_xact_lock` of type `void` (oid 2278, size 4), value an empty text; held until the transaction ends
(outside one, the statement); strict, so a null key (`null`, `hashtext(null)`, a null parameter) answers null and locks nothing. One key is a
`bigint` (or `hashtext` of a text), two are `integer`s; `'x'` is `22P02`; `1.5`, three keys, mixed types and a text are `42883`.

The call is the IR's statement `Call`, so a token is asked for it (and `hashtext`) and it is recorded as any statement. Its keys are computed over no
row (`execd.advisory_key`): a bigint or `hashtext` of a text, two integers, a parameter of the key's type; anything else is refused. The type is
`row.t_void`. **Holding and waiting are 6cw's** (a table of keys; a held key waits; `40P01` `deadlock`; `55P03` `lock-busy` inside a Query of several;
every transaction takes keys). It is not a read (`drive.reads_only`), so it waits beside a plain transaction (6bs). Session locks are 6cx's;
`pg_try_advisory_xact_lock` and `pg_try_advisory_lock` are refused.

**Measured.** `tests/engine_check.py`: 8 fixed statements against PostgreSQL 16.15 (rows, types, names, nulls) and refused cases (`22P02`, `42883`,
the forms that try, a lock over a table's rows), seeds 1 to 3; `tests/engine_beside.py`: a lock waits beside another connection's transaction, by
either protocol. Mutants, killed.

## 6cq. `split_part`

PostgreSQL (16.15): `split_part(text, delimiter, n)` is the n-th field, the delimiter's places found from the left without overlap
(`split_part('aaa', 'aa', 2)` is `a`); a negative n counts from the end; past the last field is the empty text; an empty delimiter makes one field;
null in, null out; n 0 is `22023`; n not an integer `42883`. It works on bytes. The evaluator's text function 13 (`bytes_fn`), found by
`bytefn.split_at` and `cut_at` with nothing copied; an error of constants alone is refused. **Measured:** `tests/engine_check.py`, 18 rows of cases,
a WHERE, a cast, `42883` and `22023` at a row against PostgreSQL 16.15, 2 refused on purpose, seeds 1 to 3; 7 mutants, killed.

## 6cr. An `exists` with a disjunction among its conjuncts

AND distributes over OR in SQL's three-valued logic as in two, and a WHERE keeps only rows where it is true, so `exists (... where k and (d1 or d2))`
is `exists (... where k and d1) or exists (... where k and d2)`. So a WHERE with one conjunct that is a disjunction in parentheses is spread: each
disjunct, cut at its own ANDs, beside the other conjuncts, keyed as 6ci keys one or computed once as a constant, the results or'd (`conjuncts`,
`keyed_list`, `keyed_spread`, `or_at`; `src/subq.cho`). Of two disjunctions the last is spread and the other kept as a conjunct, which must name
nothing around; a disjunction inside a disjunct is refused. **Measured:** `tests/engine_check.py`, 10 fixed statements against PostgreSQL 16.15 and 2
refused on purpose, seeds 1 to 3; 6 mutants, killed.

## 6cs. A parameter in a join's condition

A join's conditions must be quiet (6k), since PostgreSQL computes them only for the rows its plan chooses. A parameter's value is converted when the
statement is bound, before any row (`'abc'` for an integer is `22P02` whatever the rows), so **a parameter is quiet** (`execs.quiet`). The engine
finds a wrong value before any row, as on one table: a WHERE by `via.where_static`, an ON by `join_load`, an item for its type (*read*:
`src/execs.cho`, `execs.select`). **Measured:** `tests/engine_check.py`, 6 fixed statements against PostgreSQL 16.15 and 3 refused on purpose (a wrong
value in a WHERE, an ON, a join with no pair of rows), seeds 1 to 3; 1 mutant, killed.

## 6ct. SELECTs joined by UNION and UNION ALL

**What PostgreSQL 16 does:** the rows put together from the left; after a UNION one of each row (nulls equal), after a UNION ALL all; the first
SELECT's names; each column of one type, or integers of several (the widest); `integer` beside `text` is 42804, a different number of columns 42601; an
ORDER BY, LIMIT or OFFSET at the statement's own depth is the whole result's.

**What the engine does.** The IR has no set operation (`docs/spec/ir.md` 6), so the driver runs each SELECT as a statement of its own, as it runs a
subquery's (6ac), and puts their rows together. `drive.run` looks for a UNION at the statement's own depth before it parses; `union_run` then, for each
SELECT, parses, lowers, holds it to the token, runs it, records it (each SELECT is a statement of the commit, 6co) and appends its rows; after a UNION the
rows so far are made one of each by `execs.distinct_rows` (the stored bytes compared: equal values of the integer types are stored alike). The columns are
the first's, named by the lowering; their types are checked against each SELECT's, integers widened, any other mix refused. The rows so far are on the heap
(16 MiB, as the answer's). `union_run` refuses an ORDER BY, a LIMIT or an OFFSET at the statement's depth; such a statement, out of a transaction, is
answered because 6dp 1 writes it as a derived table first. Refused: the other set operations, a SELECT with no table, and a UNION read in any mode but the
plain one.
Code: `union_at`, `union_run`, `to_answer`, `from_answer`, `is_integer`, `widest` (`src/drive.cho`); `execs.distinct_rows`.

**Measured.** `tests/engine_check.py`: 13 fixed statements against PostgreSQL 16.15, rows (as sets), types and names the same, and refused ones with
PostgreSQL's outcome beside each (a different number of columns, integer and text, SELECTs of no table, EXCEPT); seeds 1 to 3. `tests/engine_wire.py`: a
token for one table is refused a UNION that reads another, and a UNION's read is in its commit's record. 9 mutants, all killed.

## 6cu. A key of several columns read by its first

**What the stored key is** (*a read*, `src/row.cho` `stored_key`): the key's columns one after the other, each stored as a key of one column is (an integer
in 8 bytes with its sign bit flipped; a text with each zero byte doubled and two zero bytes after it). So the rows whose first key column has one value
are the keys that begin with that value's bytes, one run of the tree, and a range of the first column is one run too.

**What the engine does.** `via.bounds` takes the key's first column whatever the number of columns, and sets the first key to read (`lo`) and the last
(`hi`) from it. The scan stops after `hi` (`exec.after_key`): a key that begins with all of `hi` is within it (what follows is the key's later columns).
Every row read is judged by the whole WHERE, so the bounds may read too many, never too few; a condition on a later key column narrows nothing. As for a
key of one (6bo), the key's run is read in preference to an index. An UPDATE or a DELETE reads by the same bounds.

**Measured.** `python3 scripts/measure_key.py build/engine`, a table of 20,000 rows keyed by a text of 200 values and an integer, means of 20 runs:

| statement | time |
|---|---|
| `where g = 'g5' order by n` | 0.17 ms |
| `where g = 'g5' and n = 205` (the whole key) | 0.15 ms |
| `where g > 'g98'` | 0.20 ms |
| a key of one column, `where k = 77` | 0.07 ms |
| `count(*)`, the whole table | 6.12 ms |

`tests/engine_check.py`: 20 fixed statements against PostgreSQL 16.15 over two
tables keyed by two columns (a text first and an integer first; values that are prefixes of each other, an empty text; `=`, `<`, `<=`, `>`, `>=`, a range,
the whole key, no row, a parameter; an UPDATE and a DELETE by the first column), seeds 1 to 3 of 3,000. 2 mutants (a key of several read whole, a key that
begins with the bound after it), killed. A bound that is a beginning without its end reads the keys that begin with the value's bytes too, more rows and
never fewer, so 6bo's mutant dropping that end is equivalent and not run.

*Not built:* a parameter cast (`$1::text`) is not a constant to `bounds` (a cast is not among what cannot raise there), so such a condition does not bound
the read.

## 6cv. Writers that wait for each other: what more concurrency would buy

A plain `begin` has the database to itself (6aq): while its transaction is open every other connection's write waits, and only a read may go beside it
(6bs). Transactions that name `serializable` or `repeatable read` run beside the others on their own trees and are merged at their commits, the first
committer of a row winning (6bv, 6bw); a plain `begin` is kept so by the owner's choice, so that a client written for one writer at a time is never
refused `40001`. The engine runs one statement at a time (one thread, one page file) and one plain transaction at a time (C184).

**Measured** (the sibling's own server checks against the engine's server, every message timed through a local proxy, 6bx step 4; the proxy's sockets
`TCP_NODELAY`, and the messages up to a Sync written at once): 2,034 transactions open 17.6 s in all, 17.2 s of it (98 %) in their own statements, 0.4 s
waiting on the client, the median open 2.7 ms; 60 writers at once all answered within their client's 20 seconds, with plain transactions. With a level
named, the same 60 answered and were no faster (the fastest 30 writes in 0.47 s against 0.39 s). One client sending a prepared insert 40 times: 0.7 ms an
answer straight to the engine, 1.1 ms through the proxy. So the engine is not idle while a transaction is open, and this load needs no more concurrency.

**The three ways.** (a) *Keep it*: one plain writer at a time; a client that wants more names a level (6bv). This is the engine. (b) *Locks for the
transactions beside the others*: built, 6cw, as a lock by key, not for a gain measured here. (c) *Not built:* a plain `begin` beside the others at `read
committed` (each statement re-run when a key it writes is held); it is large, and it would change what every existing client sees, which 6aq promises and
6bv kept. In none of them: more than one statement at a time, or PostgreSQL's `serializable` for a plain `begin`.

## 6cw. Advisory locks for every transaction, and their waits

`pg_advisory_xact_lock` is a lock by key that a transaction holds until it ends, in a plain transaction and in one beside the others (6bv, 6bw). So a
client that names `repeatable read` and runs a transaction again on `40001` can order its own writers by a key while writers of other keys run beside each
other.

**The key** (*a choice*): `pg_advisory_xact_lock(k)` locks the bigint `k`; `(k1, k2)` locks the pair, a key of another kind (PostgreSQL keeps the two apart
too); `(hashtext(t))` locks the text `t` by a 64-bit hash of its bytes the engine computes, not PostgreSQL's `hashtext`: so a text and the integer
PostgreSQL's `hashtext` gives for it are two locks here and one there, and two texts whose hashes meet are one lock here (more exclusion, never less). A
null key locks nothing (6cp).

**Holding and waiting.** The server keeps a table of the keys held (`g_locks`, 256 keys), each with the connection that holds it. A statement that takes a key:

- held by no one, or by its own transaction: it runs; in a transaction (plain, beside the others, or the implicit one of a Query of several, 6cm) the key is
  its transaction's; outside one it is held only while the statement runs;
- held by another connection's open transaction: **it does not run, and waits**: its message stays where it is, as a write waits for a plain transaction
  (6aq), and it is run again when the holder ends. Nothing of it was done, so nothing is undone;
- held by a transaction that waits, through others' waits, for a key this one holds: PostgreSQL's `40P01`, refused `deadlock`, and the transaction that
  would close the circle fails;
- in a Query of several (6cm), a key that would wait is refused instead, PostgreSQL's `55P03`, `lock-busy`: the statements before it have run, and running
  the message again would run them twice.

A transaction's keys are released when it ends: commit, rollback, the end of its connection, or its being ended for idling. A transaction that idles while
someone waits for one of its keys is ended after the limit, `25P03`, as 6aq ends a plain one.

**Code.** `src/serve.cho` (`lock_holder`, `lock_take`, `locks_free`, `deadlock`; `g_waits`, one a connection; a waiting message kept by `step`, its
portal put back by `execute_message`); `drive.lock_key`; `execd.advisory_key`, `text_hash`.

**Measured.** `tests/engine_sidebyside.py`: a held key waited for until the holder commits; a circle refused `40P01`, its rollback letting the other on;
a plain transaction's key waited for by one beside it; `55P03` in a Query of several; a key given when its holder's connection closes; a holder idling 1.5
s (the limit given) ended `25P03`. `tests/engine_check.py` seeds 1 to 3 and the other server tests pass. 10 mutants, all killed.

**Not in it:** `pg_try_advisory_xact_lock`, and PostgreSQL's `hashtext` value. The session's locks are 6cx.

## 6cx. The session's advisory locks

`pg_advisory_lock(k)` and `(k1, k2)`, `pg_advisory_unlock` of the same keys, and `pg_advisory_unlock_all()` are answered as PostgreSQL 16 answers them
(measured there, `psql` against the throwaway server):

- `pg_advisory_lock` holds its key **for the connection**, across commits and rollbacks (one taken in a transaction that rolls back is still held), until
  it is unlocked or the connection ends. It answers one row, a `void`. It counts: a key locked twice is held until it is unlocked twice.
- `pg_advisory_unlock` answers a `boolean`: true if the connection held the key at the session's level (one count is given up), false if not, a key held
  only by its transaction included. PostgreSQL also sends a WARNING with the false; the engine sends no notices (*a difference, stated*).
- `pg_advisory_unlock_all()` gives up every key the connection holds at the session's level and answers a `void`; its transaction's keys stay.
- A null key: the functions are strict, so null is answered and nothing is locked or unlocked.
- The key is 6cw's. A key is one key whatever level holds it: a session's key is waited for by another connection's transaction lock and the other way round.

**Waiting** is 6cw's: a `pg_advisory_lock` asking for a key another connection holds, at either level, waits (its message kept), in a transaction or out of
one; a circle is `40P01`; in a Query of several it is `55P03`. An unlock never waits, and a session's lock waits only for its key, never for a plain
transaction (`drive.reads_only`).

**Holding.** Each entry of 6cw's table has a level (0: the transaction's; `n` > 0: the session's, `n` times). A transaction's end gives up its level-0
entries only; the connection's end gives up all of them. 6cw's rule that ends a holder idling while another waits ends it only in a transaction (`25P03`):
a connection that holds a session's key between transactions is not idling in one, and PostgreSQL does not end it either. A waiter then waits until the
key is unlocked or its holder's connection ends. The server takes or gives up the key before the statement runs, and tells the run what an unlock answers
in the slot of the evaluation's context after the clock's (6bp; `execd.unlock_answer`). Code: `session_entry`, `lock_take`, `lock_give`, `locks_free`
(`src/serve.cho`); `advisory_op`, `lock_word` (`src/drive.cho`); `advisory` (`src/execd.cho`).

**Measured.** `tests/engine_sidebyside.py`, all as PostgreSQL 16.15 answered in `psql`: lock, lock, unlock, unlock, unlock answer void, void, true, true,
false; false for a transaction's key; true after a rollback; void for `unlock_all`, then false; null for a null key; the waits both ways; a holder idling
3 s past a 1.5 s limit outside a transaction kept. `tests/engine_check.py` seeds 1 to 3, 8 fixed statements and 5 refused beside PostgreSQL's outcome. 10
mutants, all killed.

**Not in it:** `pg_try_advisory_lock`, `pg_try_advisory_xact_lock`, the shared forms (`_shared`), PostgreSQL's WARNING, and `pg_locks`.

## 6cy. A join in a subquery, a UNION in an `in`, and a subquery in a join's WHERE

**(a) What names no column is quiet in a join.** 6k runs a join only if every condition is *quiet*, so that no error comes from a row PostgreSQL would not
have reached. A part of a condition that names no column (`execs.constant_end`) is quiet
whatever it is, because its value is the same for every row and an error of constants alone is refused already (PostgreSQL folds constants when it plans);
and `coalesce(...)` is quiet when what it is given is. So the driver's computed subqueries (`'7'::bigint`, 6ck; `coalesce((y) in (...), false)`, 6ci) stand
in a join's WHERE: an `in (select ...)` and a correlated `not exists (...)` there are answered, and so are an EXISTS among a RETURNING's items and a
RETURNING's scalar subquery (computed before the statement, as PostgreSQL's sees the table before it).

**(b) An `in` of SELECTs joined by UNION.** `y in (S1 union S2 ...)`, `union all` too, no `Si` naming the statement around it: `subq.in_list` cuts the text
at each UNION of its own depth, computes each part as 6ck computes one (`part_run`), and puts the lists together. Exact: `in` asks whether a value is among
them, so duplicates change nothing, and a null in any part is a null in the list. Each part has one column, all of one type; integers of two widths are
widened to `bigint`, as PostgreSQL widens them (6do). An empty part adds nothing; all empty is 6ck's empty subquery.

**(c) A join in an `in`.** Each part of an `in` is run first as the engine runs any SELECT (6do 1), self-joins included (6dl). After it, for what it alone
answers, a two-step form is tried (`join_plan`, `joined`; reached, 6dq 4): `y in (select a.c from t a join v b on a.x = b.z where ...)`, the item naming one
table, the ON one equality of a column of each, each conjunct of the WHERE naming one table: `select distinct b.z from v b where <b's conjuncts>`, then
`select a.c from t a where <a's conjuncts> and a.x in (<those values>)`. Exact because the outer `in` asks only membership; a null `a.x` or `b.z` meets
nothing either way, and a null among `b`'s values makes the inner `in` null where it would be false, which a WHERE drops as it drops false.

**Measured.** `tests/engine_check.py`, seeds 1 to 3: 24 statements beside PostgreSQL 16.15 (8 of (c), 7 of (b), 4 of (a), 3 of RETURNING, the three in one
statement twice with ORDER BY, LIMIT and a parameter), and refused ones with PostgreSQL's outcome beside each. 13 mutants, all killed.

## 6cz. Drivers on the engine: declared parameter types and binary parameters

What each Python driver sends (seen at a relay in front of PostgreSQL 16) and what the engine alone answers:

| driver | what it sends | the engine |
|---|---|---|
| psycopg2 | text it has filled in itself: simple queries | answered |
| psycopg 3 | `Parse` declaring each parameter's type; `Bind` with an integer in binary | answered (this section) |
| pg8000 | `Parse` with no types, `Describe` of the statement, text values | answered (6da) |
| asyncpg | `Parse` with no types, `Describe` of the statement, binary values and binary results | answered (6ey: the parameters' types PostgreSQL infers); binary results are written for the types of 6ei 4 alone |

**Declared types are casts.** PostgreSQL gives a parameter whose type `Parse` declares that type, exactly as `$n::type` would. So the server writes the
declaration into the statement's text when it keeps it: each `$n` outside a string, a quoted name or a comment, whose declared type is one of the engine's
(16 `boolean`, 20 `bigint`, 21 `smallint`, 23 `integer`, 25 `text`, 1114 `timestamp`, 1184 `timestamptz`), is followed by `::` and the type's name. A type
of 0 (and 705, unknown) declares nothing. `varchar` (1043) is written `::varchar`, read as `text` (6et 2; 6ei's metadata
statements keep theirs uncast, 6ei 2); `numeric` (1700) is written `::numeric` (6ew). Any other type (`bytea`, `json`, `interval`) is refused `parameter-types`. A `$` after a
name is not looked for apart: the engine's lexer refuses a name with a `$` in it.

**Binary values are turned into text.** A value `Bind` sends in binary is read by its parameter's declared type and written in the form the engine reads
text in: `int2`, `int4`, `int8` as big-endian two's complement, `bool` one byte, `text` the bytes, `timestamp` and `timestamptz` microseconds since
2000-01-01 as an `int8` (written with no zone, read through the declared type's cast; a time with none is UTC to the engine). A binary value of a parameter
with no type declared or inferred (6ey), of a length its type does not have, or of a time out of the engine's range, is refused `binary-format`. Results are text, or binary for the types 6ei 4 names.

**Also:** `deallocate [prepare] all` in a Query alone forgets the connection's named statements (psycopg 3 sends it after every rollback); in a failed
transaction it is `25P02`. `deallocate` of one name is refused. A `timestamp` and a `timestamptz` column are described with size 8, as PostgreSQL does.
Code: `declared`, `types_known`, `typed`, `param_oid`, `bind_types`, `bind_text`, `deallocate_all` (`src/wire.cho`); `parse_message`, `bind_message`.

**Measured.** `tests/engine_drivers.py` (in the gate): beside PostgreSQL 16.15, 17 steps the same message for message (the seven types and `varchar` by binary and by
text values at their edges, a null, a type of 0 and 705, a `$1` in a string, a comment and a quoted name, `deallocate all`); the refusals above with their
tags; psycopg 3 and psycopg2 against the engine alone give the same rows. 14 mutants, all killed but one equivalent dropped.

## 6da. Drivers on the engine: the description of a statement

pg8000 sends, for every statement, `Parse` (unnamed, no types) and `Sync`; `Describe` of the statement and `Sync`; then `Bind` (text values), `Execute` and
`Sync`. It ignores the `ParameterDescription` and decodes the rows by the `RowDescription`.

**What the engine answers.** A `Describe` of a statement (the unnamed one or one by name; `26000` if there is none) is answered with a
`ParameterDescription` and then:

- for a statement that only reads (`drive.reads_only`, 6bs): it is **run once with every parameter null**, and its `RowDescription` sent, nothing else. A
  read writes nothing and is held to that, so running it changes nothing; its cost is paid twice (*a choice*: the engine has no other way to know an
  expression's type than to compute it);
- for a statement that may answer rows but is not such a read (a SELECT that calls an advisory lock's function, a SELECT INTO, any `with`) and for any
  statement with a `returning`: refused, `describe-statement` (running it would write). A SELECT that draws is described since 6dn;
- for any other statement (an INSERT, UPDATE or DELETE without `returning`, a definition, BEGIN, COMMIT, ROLLBACK): `NoData`, without running it.

**The parameters' types.** `ParameterDescription` gives each `$n` (up to the highest the text names) the type its cast or its declaration (6cz) gives it,
or, declared none, the type PostgreSQL infers from where it stands (`k = $1` is the column's type: 6ey); a Describe of one the server does not type is
refused `untyped-parameter` (6ey 2). In a failed transaction the run is refused as any statement there is (`25P02`).

**Code.** The extended protocol's messages (Parse, Bind, a portal's Describe, Close, and the layout of what a connection keeps) are in `src/messages.cho`;
`param_count`, `parameter_description`, `rows_kind` (`src/wire.cho`); `describe_statement` (`src/serve.cho`), which runs a read through `answer` in mode 4
(its description alone, no rows, no tag).

**Measured.** `tests/engine_drivers.py`: a Describe of ten statements beside PostgreSQL 16.15, the same messages and columns; one by name, `26000`,
`25P02`; the parameters' types as above; the tables the same after them; the refusals above. **pg8000 against the engine alone**: a table, a parametrised
insert, a rollback, a select by parameter, its rows those of psycopg 3 and psycopg2. asyncpg, which reads the parameters' types, is served by 6ey.
10 mutants, all killed.

## 6db. A commit's signing key, derived once

The server derives the log's public key once, when it starts (`src/enginerun.cho`), and keeps it beside the seed (`serve.g_pub`); `facts.seal` is given both
(64 bytes), signs with `sign_with_public`, and takes the log's key from them. Given 32 bytes (the test program, the soak) it derives the key as before. A
change of no behaviour: every byte of the log is the same. Without it a commit derived the public key twice (in `sign`, and in `facts.seal` to compare it
with the log's key), about half the commit's cost.

**Measured** (`scripts/measure_commit.py`: 300 inserts, each its own transaction, one client, a server with a signing key and one without): the current
figures, with the faster `std.ed25519`, are 6dg's.

**Held by.** The three verifiers over every log the server tests make (`tests/engine_wire.py`), which refuse a commit signed under any key but the log's; 2
mutants (the public key from the wrong bytes of the 64; the seed given as the public key), both killed. A mutant back to `sign` is equivalent in
behaviour; only the measure tells them apart (a smoke run of it is in the gate).

## 6dc. Branches on the engine's server: fork, serve, merge

**What a client sees (the proxy's, `docs/m2-branches.md` D1 to D42).**

- `select cancho_fork('<name>')`, outside a transaction, under a token that grants `call cancho_fork`: the connection's branch is forked as `<name>` (a name
  not taken; 1 to 63 bytes of `[a-z0-9_]`). The answer is one row, the new branch's name. (D2, D3.)
- The database a client logs in to is its branch; a name that is no branch is `3D000` (`login-branch-unknown`). (D1, D3.)
- `select cancho_merge('<source>')`: 6dd.
- The log is one log of chains (D4, `spec/commit.md` section 6): a branch's first commit has `seq` 0 and one parent, the commit it was forked at.

**How the engine does it.**

1. *A branch is a slot.* The page file has 16 root slots, kept together in each superblock (M3a), so a commit that touches two is still one superblock
   write. Slot 0 is `main`. A fork takes the first empty slot and gives it the connection's branch's tree: O(1), the tree shared page for page (6o). At most
   15 branches; a fork beyond is `53400` (`branch-limit`). A branch is not deleted.
2. *A branch knows its name and its fork point*: an entry of the catalog (log space, kind 16, `tables.branch_key`) in its own tree: the name, the source
   branch's name, and the fork point (the source's last commit id, its state, its `seq`). `main` has none.
3. *Its chain starts at the fork.* The fork resets the new tree's head (log space, kind 4) to `seq` 0, the fork point as the only parent; `facts.seal` writes
   the branch's name. The fork writes nothing to the log (*a choice*: the proxy's fork appends a commit, D2; here the branch's first commit is its first
   write, whose parent says where it came from, as `spec/commit.md` allows).
4. *One log, read out in an order the verifier accepts.* Each branch's records stay in its own tree, keyed by its `seq` (6as). `logexport ... log` writes the
   commit graph in rounds (`put_graph`): each branch's records in order, as far as each one's parents are written, until all are; a round that writes nothing
   with records left is `damaged`. A branch's first commit and a merge are the only records with a parent on another branch. The export checks that the
   fork point's record is where the branch entry says.
5. *An erase while there is more than one branch is refused* (`erase-branches`, 55000): a fork shares its source's pages, so a row erased on one branch is
   still in the file through the other.
6. *Serving a branch.* A connection has a slot (`st[28]`), used wherever the server means "the branch". A plain transaction still has the whole database to
   itself (6aq), whatever branch it is on (*a choice*: it keeps every rule of 6aq to 6cx as it is).

Code: `src/branches.cho` (the table of names in the server's globals, `fork_name`, `fork_tree`, the fork's step), `facts.seal`.

**Measured.** `python3 tests/engine_branches.py build/engine build/enginecheck`: forks from `main` and from a branch (one with no commit of its own), writes
on each with the other unchanged, the refusals (an empty name, one of 64 bytes, a fork in a transaction, a sixteenth branch, an erase with two branches),
the logins (to a name that is no branch, `3D000`; with a token whose branch pattern does not allow it), `AS OF` before and after a fork, a restart, a server
killed right after a fork, and the log of four, then five, branches verified by the three verifiers at L1 and L2. Mutants: 15 on the rules
(`MUTANT_ONLY="branches: " python3 tests/mutants.py wire`), 3 on the export (`"export: branches"`), all killed.

## 6dd. Merge on the engine's server

**What a client sees.** `select cancho_merge('<source>')`, simple protocol, outside a transaction, on the connection's branch, answers one row, one column
`cancho_merge`: how many keys it applied. The commit is on the target with **two parents**, the target's tip and the source's, its `state` the chain over
both (`spec/state.md` section 4), its statement the call, its effect `call cancho_merge`, its `changes` the facts of the rows applied. The rule is D34: for
every table, by key, over the row's image (not its salts): source unchanged since the base, the target's row stays; target unchanged, the source's row (or
its absence) is taken; both changed alike, nothing; else a conflict. Every table is judged before anything is applied. A source with no commit since the
base answers 0 and makes no commit (the proxy makes one with no facts); any other merge is a commit, even one that applies nothing. `merge-raced` cannot
happen: the server runs one statement at a time.

**Refusals:** `merge-malformed` (not one quoted name of 1 to 63 bytes of `[a-z0-9_]`; the proxy's `merge-bad-name`), `merge-in-transaction` (25001), the call
not granted (42501), `merge-unknown-branch` (3D000), `merge-same-branch` (55000), `merge-denied` (42501: the token may not write every table of the target,
D38), `merge-no-base` (55000), `merge-schema-differs` (55000), `merge-conflict` (40001, naming up to ten keys as `<table> <key>`), `merge-constraint`
(23505 a unique value, 23503 a reference). A refused merge leaves the target as it was and the log without a commit. A transaction beside the others needs
no refusal: one that commits after a merge is put on the branch by 6bw's rule, which holds each key it wrote to what the branch held when it began.

**The base.** The engine keeps what it needs in the trees, not a commit graph:

1. *A merge leaves a note in the target's tree* (log space, kind 17, `merged_key(<source's name>)`): the source tip it took (its `seq`, id) and the page
   file's commit number. That tip is an ancestor of both branches from then on.
2. *The candidates* for a merge of S into T: T's note for S, S's note for T, and the two fork points, where a fork point counts only if the other branch's
   history has it (its `AS OF` key is in that tree).
3. *The nearest:* a note before a fork point, of two notes the later, of two fork points the one with the later transaction in T's tree. Between one pair of
   branches merged back and forth this is the nearest common ancestor. Through a third branch it can be an older one: then more keys are judged changed on
   both sides, and the merge refuses more, or, where a side changed a row and changed it back, takes the other side's change. Said, not solved.
4. *No candidate*, or a history trimmed past it (6bb): `merge-no-base`. The base's rows are its tree as of it (`facts.as_of`).

**Schemas.** The base, the target and the source must hold the same schema (the hash of 6bc), or `merge-schema-differs` (*a choice*, stricter than the
proxy's: two trees that made the same table apart may number it apart).

**Applying.** The keys the source changed since the base are found by walking each table's rows in the base and the source side by side (`merge.changed`),
noted as `merge.onto` reads them (6bw); `merge.branch` judges every key, counting conflicts and naming the first ten, then puts each row as an update does
(`exec.row_put`, `exec.row_del`, with its fact; the key's salt kept, a new salt for the row, 6ag) or takes the key out. Every reference of every table of
the result is then held (`merge.references_hold`): a row that finds no key is `merge-constraint` (23503). *A departure:* a delete the source made that
PostgreSQL would cascade (`on delete cascade`) is refused.

**The commit.** The merge runs as a statement of its own and `session.close` commits it, after the note of rule 1 and the second parent (kind 18,
`parent_key`, which `facts.seal` reads and takes out) are put in the tree. Sequences are not merged (D39). Code: `src/merge.cho`, `merge_base`,
`merge_check`, `merge_into` (`src/branches.cho`).

**Measured.** `python3 tests/engine_merge.py build/engine build/enginecheck 60 SEED`, the oracle (D41's, with a Python reference of D34 over three tables,
one with a unique index and one with a reference) at seeds 1 and 2: 120 merges, 15 conflicts (each naming the reference's keys), 6 unique values taken, 2
references broken, 71 merged row for row, 26 with nothing to take; every refused one left the target as it was. Fixed cases: the parents, the effect, the
`state` (recomputed with `tools/state.py`), the facts, a second merge, the other way, `merge-no-base`, each refusal, a restart; the log verified by the
three verifiers at L1 and L2.

*Cost* (`python3 scripts/measure_merge.py build/engine ROWS CHANGED`, three servers each, signed and synced): 100 changed rows of 2,000: 30 to 45 ms; 100
of 20,000: 228 to 241 ms; 1,000 of 20,000: 301 to 388 ms. Linear in the table, about 11 ms for each thousand rows walked. *Not built:* a structural walk
that skips the pages both trees share, which would make it linear in what changed.

*Mutants:* 24 on the rules (`MUTANT_ONLY="merge: " python3 tests/mutants.py wire`) and 2 on the export's order (`"export: merge"`), all killed.

## 6de. The agent keeps its key: a login by challenge, and commits the agent attests

**Why.** With the password login a client sends the seed of its token's last key (`src/login.cho`), so the server could make commits in the agent's name
that L2 accepts (L2 checks the token's chain and grants, "not who presented it", `docs/spec/token.md` section 1). Here the agent's key never leaves the
agent, and every commit made in its name carries its own signature, which a verifier checks without the server.

**1. A login by challenge.** By PostgreSQL's SASL exchange, with a mechanism of Cancho DB's own, `CANCHO-ED25519`:

- the client asks for it with a startup parameter, `cancho.attest` = `1`; the server answers `AuthenticationSASL` naming the mechanism (without the
  parameter, or with another value, the password login is unchanged);
- `SASLInitialResponse`: the token, its bytes as stored; `AuthenticationSASLContinue`: a fresh 32-byte nonce (`exec.fresh`, 6ag, asked afresh at each
  login) and the log's public key;
- `SASLResponse`: the Ed25519 signature, by the token's last key, over `"cancho-db/login/v1" || 0x00 || nonce || log key || database`;
- the checks are the password login's (chain, revocation, expiry, principal, branch pattern; `login.after_proof`), with the signature in place of the seed:
  `login-bad-proof` if it does not verify. A message that is no SASL response is `08P01`.

The engine started with `logins=challenge` refuses the password that carries the key (`28000 login-challenge-required`). Code: `src/challenge.cho`,
`login.check_signed`, and in `src/serve.cho` two login states (4: the token awaited; 5: the signature) and `admit`.

**2. Commits the agent attests.** After each commit of a session that logged in by challenge, the server sends the commit's whole record, signed, before
the statement's answer, as a `ParameterStatus` named `cancho_commit` (hexadecimal). The client checks the signature under the log key named at the login;
the record's `token`, `principal` and `branch`; its `time` within 30 seconds of its clock; its `seq` after the last it attested on that branch; no more
`statements` than it sent since then (how many a commit names depends on rules the client does not reproduce); its effects allowed by its own token. If all
hold it sends `'a'`: the Ed25519 signature, by the token's last key, over `"cancho-db/attest/v1" || 0x00 || commit id`. The server takes one only from a
challenge session, checks its commit and signature (`attest-malformed`, `attest-unknown-commit`, `attest-bad-signature`, each ending the connection), keeps
up to 16 (`attest-too-many`), and writes them (kind 9) with a commit of the page file when the session is idle and no other connection's transaction holds
the database. `logexport ... attest` writes the store. A client that finds anything wrong attests nothing; the commit stays, unattested.

**Detection, not prevention (a choice).** The commit is durable before it is attested, so no new waiting state is needed. *Not built:* the server waiting
for the attestation before the commit, which would cost a round trip in every commit.

**What L2 checks** (`docs/spec/token.md` section 9; `tools/verify.py --attest FILE [--require-attest]`): a store, magic `CHODBAT1`, of entries (commit id,
signature), each a `u32` length, 96, and the bytes. A store shorter than its magic or cut in an entry is `attest-truncated`, another magic
`attest-bad-magic`, an entry not of 96 bytes `attest-bad-encoding`, a signature that does not verify under the last key of the commit's token
`attest-bad-signature`, an entry for no commit `attest-unknown-commit`. With `--require-attest` the first commit without a valid entry is
`commit-unattested`; without it the verdict counts them, `ok ... attested=N`.

**What it proves.** With `--require-attest`, every commit in the log was seen and accepted by the holder of its token's last key: the server cannot make a
commit in the agent's name, nor shift an attested commit's time by more than 30 seconds, without a commit the verifier refuses. It does not prove that the
server ran the agent's statements faithfully: the client checks how many, not which (a statement's id hashes its lowered IR and a salted hash of its
constants, `docs/spec/ir.md` section 8). *Not built (stage 2):* the client lowering its own statements with the server's code and comparing the ids.

**The sidecar.** Drivers know neither the mechanism nor the attestation, so they talk, unchanged, to `proxy/sidecar.cho` on the agent's machine
(`build/sidecar LISTEN_PORT SERVER_HOST SERVER_PORT PASSWORD_FILE`): it listens on 127.0.0.1 only, holds the token and its key, logs in by challenge, relays
up to eight driver connections with one poller, splits statements with the server's `src/cut.cho`, and attests. Its reach is pinned in `tests/authority.sh`.
A merge through it is attested like any commit; an owner who merges with a seed login makes unattested commits, and the verifier says so.

**Measured.** `python3 tests/engine_challenge.py build/engine build/enginecheck`: a login by challenge with no seed in the bytes sent, its writes verified
at L2, eleven refusals with their tags, `08P01`, and `logins=challenge`. `python3 tests/engine_attest.py build/engine build/enginecheck`: through the
sidecar, every commit attested (one at a time, two in one Query, a transaction, more than the queue holds, a fork and a merge) and the log verified with
`--require-attest`; the store altered six ways, each with its tag; a commit made with the seed `commit-unattested`; a record changed in flight seven ways,
none attested; the server's four refusals. The cost through the sidecar is 6dg's. Mutants: 13 on the login (`MUTANT_ONLY="challenge: " python3
tests/mutants.py wire`), 11 on the attestations (`"attest: "`), 1 on the export, 12 on the sidecar (`python3 tests/mutants.py sidecar`), all killed.

**Not built:** the cancho and Go verifiers' `--attest` and its vectors (only `tools/verify.py` reads the store); attestations a connection holds when it
closes are lost if another transaction held the database until then (the commit is then `commit-unattested`, never wrongly attested).

## 6df. The SQL a client needs next

The owner's aim: the SQL extended until the private sibling is covered. Its repository is private, so what is written here of it is counts and refusal
tags only (6bx's rule).

**The measures.** (a) Its statements one at a time (`scripts/measure_client.py`): 56 of 56 migration statements; **126 of 141 queries run**, 15
stopped by a constraint on the measure's placeholder values, **none refused**; 8 more are pieces of a statement that the client completes before it sends
it, counted apart and not sent. Completed as the client completes them and sent by the extended protocol on the client's schema, all 8 run (by hand, with
`build/engine` of 7b41b5f; the hand count is not a check that runs again). (b) **Its own end-to-end checks, with its database on the engine's server**
(its run against `a2ffec0`): 49 scripts, **4,699 of 5,362** checks pass on the engine, all 5,362 on PostgreSQL 16.15; all 21 of its migrations apply as
written; every failure is an error and none a wrong answer. Of the 663, 427 come from the run's setup (333 from scripts that make a second database, which
the engine does not have; 94 from a route the login could not take) and 236 from SQL the engine refuses. Its login grants all five kinds; with `read`,
`write` and `ddl` alone 540 pass, its migrations stopping at the 17th (6fh 1). 6fh answers the two statements one script's setup stopped at (164 checks):
the numbers are expected to change by them, not measured (the sibling's next run measures it).

**The engine's work for it, in this order (choice)**, each a section of its own, held to PostgreSQL by the differential, with its mutants:

1. Large values: 6dh.
2. Time: `interval`, `at time zone`, `to_char`: 6di.
3. Subqueries in `from`, within each other, a scalar one with `order by ... limit`: 6dj.
4. `insert ... select` from a table, a SELECT with no FROM, `with`: 6dk.
5. `count(distinct ...)`, `md5`, `left`, `right`, a table joined with itself (`string_agg` with its own `order by` is 6cj, `split_part` 6cq): 6dl.
6. Building JSON: 6dm.
7. `nextval` on a sequence the schema made: 6dn.

The shapes left after these are 6do and 6dp; what the sibling's own checks found after them is 6dr to 6dt.

**Done is:** the end-to-end check passes on the engine as it does on PostgreSQL, and every statement of measure (a) runs, the partial ones as the client
completes them.

## 6dg. A faster `std.ed25519`, measured here

Since cancho 1506cec (cancho#943), `std.ed25519` works on the 51-bit field and `verify` is one double-scalar multiplication (in the compiler's own bench,
`sign_with_public` 1.8 to 0.14 ms and `verify` 3.9 to 0.11 ms). CI installs the compiler's prebuilt release binary, the one `cancho.toml` pins.

- *Measured* (`python3 scripts/measure_commit.py ENGINE 300`, the engine built by each compiler, alternating, three runs each, one machine the same hour,
  load about 1): a commit with the log **2.10 to 2.36 ms** (the old compiler's engine: 4.15 to 4.77 ms); without the log 1.41 to 1.48 ms against 1.32 to
  1.71, the same, so the difference is the signature. Through the sidecar (6de), one run: **3.63 to 4.16 ms** a commit against 1.84 to 2.29 ms with the
  password: three signature operations per commit (the sidecar verifies the record and signs it, the server verifies the attestation) and a second sync of
  the page file. Writing the attestations with the next commit would save the sync (not built).
- `sh scripts/check.sh checks`: all green with this compiler.

## 6dh. Large values

**Why.** PostgreSQL takes a text value of a gigabyte; a row in the tree is at most 748 bytes (6n: the tree's 800, less the 32 bytes of salts and the
history entry's flag).

**Out-of-line values are tree entries, not pages of a new type (choice).** A value is cut into parts of 768 bytes stored under the key `0xFFFFFFFD` + value
id (8) + part (2), in the same tree as the row (`large.part_key`). Entries ride on what the tree already guarantees (copy-on-write, a fork's sharing, the
sweep's reach, the crash tests), where a new page type would need the sweep, `purge`, the page checker and the crash tests taught a third kind of page.

- **In the row**, a value longer than **512 bytes** (choice) is a reference of 17 bytes: a tag (10 a text, 11 a bytea), its length in bytes (4), in
  characters (4, for `length`), and its id (8). A value a statement has made and not yet stored has tag 12 or 13 and, for the id, its place in the
  statement's staging (`Work.big`, 16 MiB); such a row is never in the tree. The characters are checked against the parts when a value is read whole. A
  row's other values stay in it: a row of two texts of 500 bytes is over 748 bytes and refused `engine-too-big`.
- **The id** comes from a counter entry of the tree (`0xFFFFFFFD` and eight bytes `0xFF`), so a rollback takes it back, and ids are unique within a tree.
- **Versions of a key share parts by id**, with no count. New parts are written only for a value that is new: an insert, an update that sets the column to
  another value (set to the same value it keeps the reference, `largex.place_kept`), a row a merge takes from another branch or a transaction puts on a
  branch that moved (`large.detach`, `largex.carry`), and a row an update moves to another key, so that no id is named under two keys.
- **The parts live as long as a version of their key names them.** A version leaves the tree without a record in three ways, and each notes the values it
  names (`exec.lose_row`, into `Work.lfree`): written over or removed in the transaction that wrote it, trimmed (6bb), erased (6bf). When the statement ends,
  `largex.settle` takes out the parts of each value noted that neither the row at its key nor any history entry of the key (6bi) names. Dropping and
  truncating a table delete its rows into the history (6ai, 6ao): their parts go with its trim. The sweep zeroes the pages, as for any entry.
- **Limits.** A value is at most 65,535 bytes, and a row's values together, whole, at most 65,536 (the evaluator's slot for a bound row, `exec.row_slot`,
  and the `u16` length of an inline value); a statement is at most 65,536 bytes once lowered (`drive.Run.ir`). Longer is `engine-too-big` (or the lowering's
  `too-big`), never a value cut. A key, an indexed and a unique column refuse a reference (`row.stored_key`, `row.index_part`: `engine-too-big`).

**Inside a statement a value is whole.** A row bound for the evaluator is resolved into its slot (`exec.bind_at`: a scan, the row an update or a delete
reads, a join's rows, the row a check or a generated column reads, the rows RETURNING reads), so every expression works on a large value as on any (`=`,
`like`, `~`, `||`, `coalesce`, `length`, a check). A value over 65,535 bytes made by `||` is `engine-too-big` where it is stored or answered; an expression
whose values fill the arena (256 KiB) is `engine-unsupported`. Images are made of the rows resolved (`exec.change_def`), and so are the export's and the test
program's dumps. The pattern matcher keeps two bytes a character and refuses a text of more than 65,535 characters (`regex.matches`).

**Merge and fork.** A fork shares the tree, parts included. A merge reads a large value of the source in the source's tree and writes it under an id of the
target's (`merge.take`); whether a row changed is asked of the values whole (`largex.same_rows`). `AS OF` replays the history onto a tree that shares every
page of the real one, its parts among them.

**Code.** `src/large.cho` (parts, keys, the counter, `resolve`, `store`, `stage`, `detach`), `src/largex.cho` (`place`, `place_kept`, `bind_row`,
`same_rows`, `carry`, `settle`), `src/row.cho` tags 10 to 13; in `src/exec.cho` the `Work`'s `big`, `lfree` (1 MiB), `lx` and `row_slot` (64 KiB each).

**Measured.** `tests/engine_large.py` (in `scripts/check.sh`, 400 statements, seeds 1 and 2): every answer and error PostgreSQL's, the `engine-too-big`
refusals all ones that may be; no value that no version names left in the page file after two commits and a sweep, or after a restart; erases, trims,
dropped tables, AS OF, a fork. `tests/engine_crash.py`: a history of large values (174 steps, 348 crashes). `tests/engine_log.py` (L3a),
`tests/engine_merge.py`, `tests/engine_sidebyside.py` carry them too. 28 mutants, all killed (`MUTANT_ONLY="large:" python3 tests/mutants.py engine
$(which cancho)`, and 3 in `wire`).

*Cost* (`python3 scripts/measure_large.py build/engine 100 1000`, three runs, a server with the log, one client): a commit that inserts a row with a 50 kB
text, **5.4 to 5.9 ms**, against 2.1 to 2.8 ms with one of 100 bytes; one that updates another column of such a row, **3.1 to 3.8 ms**, against 2.4 to
2.9 ms (the two images are made of the rows whole: 66 parts read twice); 1,000 such updates write **no part**: 6,601 parts and 5,092,420 bytes before and
after, the history 404 to 1,404 entries (`usage`). The page file grew 10.9 to 11.2 MiB over them, as for any 1,000 commits before their pages are swept.

**Not built.** A value over 65,535 bytes or a row's values over 64 KiB together (a part that streams a value; 1,000,000 bytes is the aim); a row of several
texts of 500 bytes; a `bytea` column (the tags of a bytea are written by the text's code and not tested); a statement over 64 KiB once lowered, so one
large value a statement; one statement's staging (16 MiB) and its facts' images (16 MiB: about 160 rows of 50 kB changed in one statement); a generated
column's value of more than about 28 KiB (`tmp`); a parameter's values together over 64 KiB; a version let go in a transaction of several statements is
noted in 1 MiB (about 35,000 a statement); an expression that fills the arena is `engine-unsupported`, not `engine-too-big`.


## 6di. Time: `interval`, `at time zone`, `to_char`

Arithmetic on times (`now() - interval '24 hours'`, `now() - ($1::int * interval '1 minute')`), a time read in UTC and a time written in a format are
answered as PostgreSQL 16 answers them in a session whose zone is UTC; the rest of what PostgreSQL reads is refused.

**1. An interval is a value, not a column type (choice).** PostgreSQL's triple, months (32 bits), days (32 bits), microseconds (64 bits): type 15 of the
evaluator (`row.t_interval`), the microseconds in `a`, months × 2³² + days in `b`. A column of type `interval` is refused `engine-unsupported`, and so is an
interval that reaches `exec.enc` anywhere but an answer (a key of `group by`, `order by`, `distinct`, a `union`, an aggregate's argument). Into a text column
it is its text. An answered item is written as text when its row is made, in PostgreSQL's `IntervalStyle = postgres` (`1 year 2 mons 3 days 04:05:06.789`,
`-1 days +02:00:00`, `100:00:00`), the column described as `interval` (1186, 16 bytes). A scalar subquery of one is bound back as `($n::interval)` (6dj).

**2. What is read.** `interval '...'`, `'...'::interval`, `cast(... as interval)`, `$1::interval`: one or more `<integer> <unit>` (PostgreSQL's spellings of
microseconds to years, case-insensitive, seconds alone with up to six fraction digits), `hh:mm[:ss[.ffffff]]`, a sign before any number or time, `ago` at the
end. The fields are decided right to left with PostgreSQL's masks, so of two faults the error is the one PostgreSQL finds first: no field, a word that is no
unit, or a unit twice `22007`; a number past 64 bits or a field past its range `22015`; months past 2³¹ − 1 `22008`. *Refused, `engine-unsupported`*: a
fraction of another unit, `decade` and longer, ISO 8601 and SQL's forms, a number with no unit, `@`, a text of more than 128 bytes; `infinity` (16's
`22007`) and `ago` not at the end (16 reads `1 day ago 2 hours` as `-1 days -02:00:00`), both measured, because a later version answers them otherwise. A
constant that is no interval is refused as a constant that always raises (6bp).

**3. Arithmetic, as PostgreSQL does it in UTC.** `timestamp[tz] ± interval` and `interval + timestamp[tz]`: `timestamp_pl_interval`'s three steps, months by
the calendar (31 January + 1 month is 29 February in 2024, 28 in 2023), then days, then microseconds; a step before year 1 or after 9999 is refused, past
PostgreSQL's own range `22008`. `timestamp - timestamp`: `justify_hours` of the difference. `interval ± interval` and unary `-`: `22008` on overflow. An
integer times an interval: exact where each product is under 2⁵³, else refused (floating point would decide it); months or days past 32 bits `22008`.
`interval / integer` only when each field divides exactly; `/ 0` `22012`. Comparisons by `interval_cmp_value` (a month of 30 days). A literal of no type as
an operand, and a numeric or float factor, are refused; any other pair is `42883`. A statement is refused when the arithmetic of any row it computes leaves
the engine's years, even a row its `where` then drops; PostgreSQL answers.

**4. `at time zone`** is lowered to `timezone(z, x)`, as PostgreSQL does; in UTC both directions keep the number and change the type. The zone must name UTC
as PostgreSQL 16.15 reads it here: `utc`, `gmt`, `uct`, `z`, `zulu`, `etc/utc`, `etc/gmt`, case-insensitively. `Universal` is `22023` there (Ubuntu's zone
database has no such link), and `Etc/UCT`, `Etc/Zulu`, `Etc/Universal` are links of the same kind: these and every other zone, offset or POSIX string are
refused `engine-unsupported`.

**5. `to_char(t, f)`**, `t` a `timestamp` or `timestamptz` (in UTC): the format read as PostgreSQL's `parse_format` reads it, longest keyword first, case as
written: `YYYY` to `Y`, `MM`, `DD`, `DDD`, `HH24`, `HH12`, `HH`, `MI`, `SS`, `MS`, `US`, the AM/PM forms, the month and day names (padded to 9), `TZ`,
`tz`, `OF`, `FM`, quoted text. Every other keyword PostgreSQL reads, and `TH`, `SP`, `TM`, is refused `engine-unsupported` rather than guessed; so is
`to_char` of anything but a time. An empty format is null; the result is at most 65,535 bytes.

**6. Nothing new in the IR.** An interval literal is a `Cast` of a text `Const`; `timezone` and `to_char` are `Call`s (`call timezone`, `call to_char`).
`AT TIME ZONE` parses at PostgreSQL's precedence. A generated column with an interval or `to_char` is refused (PostgreSQL's `42P17`). Code:
`src/interval.cho`, `src/tochar.cho`.

**Measured.** `tests/engine_check.py`: `INTFIXED`, **308 statements, none refused, each answer PostgreSQL 16's in UTC** (88 literals, 19 column texts that
are PostgreSQL's errors, the calendar's edges, overflows, `at time zone` in ten spellings, `to_char` with 115 formats on ten times); `INTUNSUP`, **94
refused on purpose beside PostgreSQL 16's answer**; `clocked`, held to the test program's clock. The random histories carry interval arithmetic and `at
time zone` (seeds 1 to 3). `tests/engine_wire.py` by the extended protocol; `tests/engine_log.py` verifies such commits at L2. `tests/parse_diff.py`: 400
generated statements, every rendering's plan PostgreSQL's (371) or the same error (29). 81 mutants, all killed (`ENGINE_CHECK_ONLY=interval python3
tests/engine_check.py` judges 74).

*Cost* (`python3 scripts/measure_key.py build/engine times`, three runs, a server with no log key, the mean of 20 statements over 10,000 rows): the rows
with their `timestamptz` **17.5 to 19.4 ms**; with `to_char` of seven patterns **27.1 to 28.9 ms**; plus `interval '1 month 2 days 03:00'` **22.3 to 26.7
ms**; `at time zone 'utc'` 19.2 to 20.6 ms. About a microsecond a row for `to_char` or a month added.

**Not built.** An `interval` column; an interval sorted, grouped, made distinct, aggregated, in a `union`, or an item of a grouped `select`; any zone but UTC
(named zones would come from `cancho-tz`, an IANA zone library in cancho); the other input forms; an interval times a `numeric` or a float, a division that
carries a fraction down; `justify_*`, `age`, `extract`, `date_trunc`, `date` and `time`; `to_char` of a number or an interval; a parameter declared
`interval` by `Parse` (`parameter-types`); `$1::interval` is described as `text` (6da).

## 6dj. Subqueries: in `from`, within each other, and a scalar one with `order by ... limit`

A subquery is computed before its statement and what it gave put in its place in the text (6ac, 6cf, 6ck, 6cy; keyed, 6ci, 6cl, 6cr). Every SELECT run for
one is held to the token and recorded with the statement (6co), so **a subquery needs no IR**.

**1. Derived tables.** `(select ...) [as] alias [(c1, ...)]`, or with no alias (PostgreSQL 16 takes none), after `from`, `join` or a comma, at any depth,
read as a table: WHERE, joins, GROUP BY, aggregates, ORDER BY, LIMIT, OFFSET, `*`, `d.*`. Its columns are named as PostgreSQL names them (`output_names`:
`k::text` is `k`, `k + 1` is `?column?`, `count(*)` is `count`), the first ones renamed by a column list; their types the answer's. Inside: anything the
engine answers in a SELECT, a UNION (6ct), `distinct on` (5), its own subqueries (3). *Refused*: `lateral`; a derived table that names the statement around
it (PostgreSQL's `42P01`); a column list longer than the columns (`42P10`); two columns of one name where a `*` or the name reads them (PostgreSQL's
`42702` if it names them; a column is read by its name, so `*` would give the first one's values for all); a column name with a space, a colon or a line
end; a column of a type no table has; a quoted name beginning with `#`. Each is `engine-unsupported`.

**2. Evaluation (choice).** Each derived table's SELECT is run once, before the statement, into the statement's room: `exec.Work`'s `vt` (16 MiB of rows)
and `vti` (262,144 rows in all, and for each of at most 16 derived tables its name, its definition of at most 800 bytes and 64 columns, its rows); past
either `engine-too-big`, never cut short. It is named `"#dN"` in the text; `exec.schema` adds its line, `exec.bind_table` and `bind_join` find it before the
tree's tables and bind it with no index and no key (read whole, its WHERE applied after the copy). A derived table over `t` may be joined with `t`. The room
is the statement's: emptied before `prepare`, for a text `prepare` did not write, and after every statement. An error raised computing a derived table
refuses the statement `engine-order-dependent`: PostgreSQL pushes the outer conditions into it, so whether it meets the row that raises is its plan's.

**3. Nesting.** Innermost first: each pass runs every subquery with no `(select` inside it and writes the statement again, in a buffer of its own (16 KiB).
**A subquery may stand at depth 4**; at depth 5 the statement is refused `engine-too-big` before any pass. A subquery that is a whole item is given the name
PostgreSQL gives it (` as "max"`).

**4. A scalar subquery with `order by ... limit`** that names nothing around it is run as written. No row is null, one row its value. **Two or more rows
are `21000`** where the engine can know PostgreSQL computes it: among the items of a SELECT that is the statement. There the statement is run with a null in
its place: a row means `21000`; no row is PostgreSQL's answer; an error is `engine-order-dependent`. Elsewhere two rows are refused `subquery`. The value is
bound as an integer, `boolean`, `text`, a time, an `interval` (and `json`, `jsonb`, 6dm); `bytea` is refused. A correlated one with `order by ... limit 1` is
6do 4; another LIMIT is refused.

**5. `distinct on`**, read by the driver (the parser refuses it, so the proxy does): `select distinct on (e1, ..., em) items from ... [order by o1, ...]
[limit L] [offset F]` runs `select items, e1, ..., em ... order by o1, ..., e1, ..., em`, keeps the first of each run of equal `e`s (by stored value, nulls
equal), skips F, keeps L, drops the `e`s. PostgreSQL's `42P10` (`transformDistinctOnClause`) is answered as an error. A row that ties the first of its group
on every ORDER BY key and differs in an item is `engine-order-dependent` (with no ORDER BY, every group of two different rows). L and F are integer
literals. At the top level the statement becomes `select * from "#dN"`.

**6. Records (no IR change).** A statement over `"#dN"`, which is no table, is held to the token and recorded as **its reading of the stored tables**: a
`Select2` of the tree's columns it names anywhere over those tables (`vtab.shape`), nothing if it reads only derived tables. A commit's effects are `read t`
and `read t.c` of what PostgreSQL's reading implies.

**7. Writes and refusals.** `update ... from` (the parser's `syntax`) and `delete ... using` (`unknown-construct`) are refused; a derived table inside a
write's subquery is computed as any subquery is. `prepare` answers -1 (nothing to do), -2 (the parser refuses, `subquery`) or -3 (a tag or `42P10`, kept in
`Sub`), and the server and the test program call `drive.refuse`, or after a prepared text `drive.settle` (4's `21000`). Code: `src/vtab.cho`,
`src/derived.cho`, `src/pass.cho`, `src/codes.cho`.

**Measured.** `tests/engine_check.py`: `SUBFIXED`, **152 statements on five tables, none refused, each answer PostgreSQL 16's**; `SUBUNSUP`, **26 refused on
purpose beside PostgreSQL 16's answer**; `ENGINE_CHECK_ONLY=subquery` runs them in under a second. The random histories read SELECTs through derived tables
(149, 156 and 176 in seeds 1 to 3). `tests/engine_wire.py`: `subqueries` by the extended protocol, and in `logins` a token for one table refused what reads
the other only through a derived table. `tests/engine_log.py`: `subqueried`, five commits, effects exact, at L2 and L3a. 54 mutants, all killed.

*Cost* (`python3 scripts/measure_key.py build/engine derived`, three runs, a server with no log key, the mean of 20 statements), on 10,000 and 20,000 rows:
all the rows **21.5 to 25.3 and 45.4 to 46.4 ms** from the table, **23.6 to 27.0 and 50.6 to 53.5 ms** from a derived table of them; DISTINCT ON 12.2 to 14.2
and 21.8 to 22.1, a GROUP BY of the same groups 9.6 to 11.7 and 16.4 to 18.5. A derived table costs about 0.2 to 0.4 µs a row, linear in the rows.

**Not built.** `lateral`; a derived table that names the statement around it; `21000` anywhere but a whole item of a SELECT that is the statement; two
columns of one name read by that name or `*`; DISTINCT ON with `nulls first|last` or a LIMIT by parameter; `update ... from`, `delete ... using`; an index or
a key for a derived table.

## 6dk. Statements: `insert ... select`, a SELECT with no FROM, and `with`

No IR tag holds a SELECT inside an INSERT, a subquery or a CTE (`docs/spec/ir.md` 1), and none is added: each statement is recorded as what it writes and
what it reads, in the IR there is.

**1. `insert ... select ... from`** (PostgreSQL 16's semantics), the SELECT anything the engine answers, with `on conflict do nothing` and `returning`. The
driver (`src/insel.cho`) runs the SELECT as a derived table (6dj: the tables as they were before the statement, PostgreSQL's snapshot; at most 262,144 rows
and 16 MiB, past which `engine-too-big`), every constant item (literals, parameters, casts, operators, no column and no call) written again as it is, since
PostgreSQL raises `5000000000::bigint` into an `integer` (`22003`) when it plans, even with `where false`. The statement is then written as `insert into t
(columns) select X1, ..., Xm [on conflict ...] [returning ...]` (6ac's form), a computed `Xi` being `($p::type)` of a parameter of the engine's own, and the
executor makes that row once for each row of the derived table (`execw.insert`). So each value is assigned as PostgreSQL assigns it, a constant is checked
before any row, rows are stored in the SELECT's order each held to the table before the next (`insert into t select ... from t` is `23505` on the first row),
and a reference that finds nothing is the statement's error at its end (6ca). An error computing the SELECT is `engine-order-dependent`. Refused: `on
conflict ... do update` (`on-conflict`), a `nextval`, a `bytea` item.

**2. A SELECT with no FROM**: `select [distinct] items [where condition]` of constants, typed parameters, casts, calls, scalar subqueries, `exists` and `in
(select ...)`, no other clause; one row, or none if the condition is false or null. It stands as the statement, a subquery's SELECT or a derived table's
(`src/nofrom.cho`, through `subq.scalar`). A condition that is not a boolean is `42804`; an error of a value (`1/0`) is refused as 6cn refuses it (PostgreSQL
folds constants when it plans), never answered as a null; `select $1` with no type is refused. A bare `now()` item is refused (6cn); inside a call it is
6dm 10. Each outermost call is recorded as the statement `Call` of that call (`call f`); one with no call and no subquery is in no record.

**3. `with`.** A *read-only CTE* is written in place of each reference in a FROM as the derived table `(select ...) as x [(columns)]` (`cte.inline`), once
for each reference; a later CTE may read an earlier one. A *writing CTE*, `with u as (insert | update | delete ... returning ...) select ...`, is
`drive.with_run`'s: the write runs first as the statement it is; its returned rows become a derived table; the SELECT runs over the tree as it was before the
write (PostgreSQL's snapshot), the write's counts and changes kept aside; the answer is the SELECT's, the tree the write's. A statement refused after the
write gives back the identity values the write drew (except the SELECT's own error, which is PostgreSQL's after the draw). Refused (`engine-unsupported`):
`u` read in a subquery, a writing CTE without RETURNING that the SELECT names (PostgreSQL's `0A000`), two writing CTEs, a writing CTE whose body is an
`insert ... select ... from`, a main statement other than a SELECT, `with recursive`, a CTE name twice (`42712`), more than 8 CTEs, a name a writing CTE
returns twice. A `with` is never read beside a transaction, and its Describe is `describe-statement` (6da). The pass leaves a CREATE or an ALTER alone (a
subquery in a check stays refused `subquery`, PostgreSQL's `0A000`).

**4. Records.** `insert ... select`: the `Insert` of the one row written again (`write t`), the SELECT run for the derived table, the RETURNING's SELECT; a
token that may write `t` and not read `s` is refused `insert into t select ... from s` (`42501 effect-denied`) before anything runs. A writing `with`: the
write's statements, then the SELECT's reading of the stored tables. *Not proposed:* an `Insert` whose rows are a SELECT (a v4 tag); the rows written are in
the facts.

**Measured.** `tests/engine_check.py`: `STMTFIXED`, **96 statements on four tables, none refused, each answer PostgreSQL 16's**; `STMTUNSUP`, **19 refused on
purpose beside PostgreSQL 16's answer**; `ENGINE_CHECK_ONLY=statements`. The random histories write inserts as `insert ... select` and writes with RETURNING
as a writing `with` (seeds 1 to 3). `tests/engine_wire.py` (`statements_wire`, and the token checks in `logins`), `tests/engine_log.py` (`statemented`,
four commits, effects exact, L2 and L3a), `tests/engine_crash.py` (215 steps, 430 crashes). 21 mutants, all killed.

*Cost* (`python3 scripts/measure_key.py build/engine statements`, two runs of three, a server with no log key): 10,000 rows of three columns copied by **one
`insert ... select`: 211 to 300 ms**; by **10,000 INSERTs in one transaction: 4,735 to 5,436 ms**, about 20 times as long.

**Not built.** Two writing CTEs; a writing CTE read in a subquery or before a main statement that is no SELECT; a writing CTE whose body is an `insert ...
select ... from`; ON CONFLICT DO UPDATE or a `nextval` in an `insert ... select`; a `bytea` item; `with recursive`.

## 6dl. Functions and aggregates: a table joined with itself, `md5`, `left` and `right`, `count(distinct ...)`

**1. A table joined with itself.** A table named more than once in one SELECT's FROM under different aliases (inner, left, a comma, three times), wherever a
SELECT stands. The IR names a column by its table (`Col(t, c)`, ir.md 1), so `lower` gives a `Select2` whose FROM names `t` twice: **that IR is what the
token is held to and the record told**, and its effects are what PostgreSQL reads. For the executor only, the statement is lowered again (`lower_apart`,
mode 2 of `lower_as`), a repeated entry written `t#N` (N its place, 1 to 9) in the FROM and every `Col`; `exec.bind_join` binds `t#N` to `t`, and the
evaluator tells them apart by name (`src/apart.cho`, from `drive.run` and `subq.scalar`). Two entries of one visible name, two different tables included,
are refused `cannot-lower` (PostgreSQL's `42712`); an unqualified column is `ambiguous-column` (`42702`). `#N` takes two of the 63 bytes a name may have, so
a table whose name has 62 or 63 bytes is refused `engine-unsupported` when joined with itself. A derived table is never told apart: each, a CTE's every use
among them, is an entry under its own name, and one named twice is refused (so a temporary table, 6dr, is not joined with itself). A self-join of tables
read `AS OF` a commit is refused `engine-unsupported`. A self-join costs what a join of two tables costs (a joined table is searched by its key, 6dx).

**2. `md5(text)`, `md5(bytea)`**: 32 lowercase hexadecimal digits of the MD5 (RFC 1321) of the bytes, written in cancho in `src/bytefn.cho` (no `std` has
one); a literal of no type is a text, another type `42883`. Immutable, so a generated column may use it.

**3. `left` and `right`.** The parser reads them before `(` as calls (`t left join u` is the join). `(text, integer)` by characters: `left(s, n)` the first
`n`, or all but the last `-n`; `right(s, n)` the last `n`, or all but the first `-n`. A `bigint` count is `42883`. `right('abc', -2147483648)` is the
empty text, as on PostgreSQL 16.16 (an older 16 overflows and gives `abc`; `tests/engine_check.py` checks it alone and notes such a version).

**4. `count(distinct ...)`, `sum`, `min`, `max`.** `distinct` after a call's `(` is kept on the call and rendered back; it is lowered as the `Call` of one
argument that is a `Cast` to the type name `distinct` (no IR change: a cast's name is free and adds no effect, ir.md 6). `min` and `max` distinct are
`min` and `max`. `count(distinct x)` and `sum(distinct x)` keep every row's record, and when a group is complete its non-null values are sorted by their
stored bytes and counted or summed once per run (`src/aggd.cho`). `sum(distinct x)` of an `integer` or `smallint` is a `bigint`; of a `bigint` refused
(PostgreSQL's `numeric`). Refused: `distinct` in `string_agg` or any other call, with two arguments, an ORDER BY or in `nullif` (`cannot-lower`), an interval
(any aggregate of one, 6di), `count(distinct *)` (the parser's syntax error), past a grouped query's bounds (262,144 rows, 16 MiB: `engine-too-big`).

**5. `||` of a text and an integer** of any width, either side, is the text with the integer's text (PostgreSQL's `anynonarray` concatenation); two
integers stay `42883`.

**6.** A correlated subquery in an aggregate's argument or in another scalar subquery is 6cl's keyed path (6dm 11); a correlation two levels down by `in`
or EXISTS is 6dp 2.

**7. Records.** No IR, spec or verifier change. A token that may read `t` and `t.k` only is answered a self-join over `k` and refused one over `g`. `md5`,
`left`, `right` are `call md5`, `call left`, `call right`.

**Measured.** `tests/engine_check.py`: `FUNCFIXED`, **83 statements on four tables, none refused, each answer PostgreSQL 16's**; `FUNCUNSUP`, **16 refused on
purpose beside PostgreSQL 16's answer**; `ENGINE_CHECK_ONLY=functions`. The random histories put in self-joins, `md5`, `left`, `right` and distinct
aggregates (seeds 1 to 3). `tests/parse_cases.cho` (329 cases), `tests/engine_wire.py` (`functions`), `tests/engine_log.py` (`functioned`, effects exact,
L2 and L3a). 37 mutants, all killed.

*Cost* (`python3 scripts/measure_key.py build/engine functions`, one idle machine of 4 cores, a server with no log key, 10,000 rows): `select k, s` 15.6 ms,
with `md5(s)` 26.0 ms, with `left` and `right` 20.0 ms; `count(g), count(s)` 5.2 ms, distinct 8.0 ms; grouped, `count(s)` 7.0 ms, `count(distinct s)` 7.3
ms.

**Not built.** A self-join `AS OF` a commit; `string_agg(distinct ...)`; `sum(distinct ...)` of a `bigint`; distinct intervals; a table whose name has 62 or
63 bytes joined with itself; `md5($1)` of a parameter of no type; `bytea` columns. A join condition with arithmetic (`a.k = b.k + 1`) is refused (6k).

## 6dm. Building JSON: `json_build_object`, `json_agg`, `jsonb_pretty` and the casts; `lower` and `upper`; arithmetic of scalar subqueries

Everything here is measured against PostgreSQL 16.15 (a UTF8 database with the C locale, the session in UTC); a differing answer of 18.7 in CI is a note
(`JSONPINNED`), not a change of the engine.

**1. `json` and `jsonb` are values the evaluator computes (choice).** Types 16 and 17 (`row.t_json`, `row.t_jsonb`), a text in the arena: a `json` value
is its text as written or built; a `jsonb` value is always **its canonical text**, PostgreSQL's output of it. A column of `json` is 6ec's; a column of
`jsonb` is refused `engine-unsupported`. `exec.enc` refuses both, so neither is a key of a UNION, a derived table's column, or an aggregate's argument but
`json_agg`'s and `count`'s; a `json` key of an ORDER BY, GROUP BY or DISTINCT is `42883` before any row, as PostgreSQL's (6ec 4), a `jsonb` one is
refused. Into a text column it is its text. An answered item is written as its text, described as `json` (114) or `jsonb`
(3802), size -1. A scalar subquery of one is bound back as `($n::json)` or `($n::jsonb)`. `json` compared, `greatest`, `least` is `42883`, as PostgreSQL's;
`jsonb` compared, in arithmetic or LIKE, and `in` of either, are refused `engine-unsupported` (`jsonb`'s operators are its own). A `json` beside a text in
`||` is joined as text (6dr 4a); a `jsonb` there is refused.

**2. What is read.** `'...'::json`, `cast(... as json)`, a literal that meets `json` (`coalesce(x, '[]')`), `$n::json`, `text::json`, and the same for
`jsonb`, by PostgreSQL 16's JSON grammar (`json_lex`); anything else is `22P02`, refused as a constant's error when constant. *Refused,
`engine-unsupported`*: `\u0000` and a lone surrogate (16 takes them as `json`, errs as `jsonb`); nesting past 100; in `jsonb`, an exponent past ±1,000 or a
scale past 16,383.

**3. The canonical text of `jsonb`**: keys by length, then bytes, by a stable merge sort, the last of a key given twice kept; `": "` and `", "`; strings
decoded and written by `escape_json`; numbers as `numeric_in` and `numeric_out` make them (`1e2` is `100`, `1.50e1` `15.0`); built with an explicit stack, no
recursion.

**4. `json_build_object(k1, v1, ...)`**: `{"a" : 1, "b" : 2}`, at most 100 arguments. Values: integers, booleans, texts, null, the two times (as JSON writes
them, a fraction's trailing zeros dropped), `json` and `jsonb`; a parameter of no type, a bytea and an interval are refused. Keys: a text, a literal, an
integer, a boolean, a time; null `22004`; `json` or `jsonb` `22023`; an odd count `22023`; refused when every argument is a constant (6bp). It is `stable`, so
in a generated column `42P17`.

**5. `json_agg(x order by key)`**: lowered as `string_agg` (6cj); `[1, 2, null]`, null over no row; records in `ck` (262,144 bytes and 32,768 entries a group,
for `string_agg` too), sorted by a stable merge sort; two equal keys of different values `engine-order-dependent`. Several keys are 6dp 4. Refused: no ORDER
BY, DISTINCT, a key of `json` or `jsonb`. Any answer past 65,535 bytes (C258) is `engine-too-big`, never cut short.

**6. Casts and `jsonb_pretty`.** `::text` of either, and `jsonb::json`, give the text; `json::jsonb` the canonical text (`json` to `jsonb` is an assignment
cast, so `jsonb_pretty` of a `json` is `42883`). `jsonb_pretty(j)`: four spaces a level, and an empty object or array as its bracket, a newline, `4d`
spaces and the closing bracket (PostgreSQL 16 writes neither `{}` nor `[]` there).

**7. `lower` and `upper`** change the ASCII letters alone, as PostgreSQL does where `LC_CTYPE` is C: the engine's collation (section 8's Q4) carried to
case. Immutable; `lower(1)` is `42883`.

**8. ORDER BY an expression** over the FROM's columns is answered, pinned with joins, derived tables, GROUP BY and `lower(coalesce(...))`. `nulls first` and
`nulls last` in a statement's ORDER BY are refused (`unknown-construct`); in a call's ORDER BY they are taken.

**9. Arithmetic of scalar subqueries.** A subquery that begins an item and is followed by an operator (a punctuation token other than `::`, `,`, `)`, `(`,
`[`, `.`) is a value, the item named `?column?`. A cast of a scalar subquery is 6dp 5. Parentheses inside the item list are told from the list itself.

**10. `now()` inside a call, in a SELECT with no FROM**, is the `Nondet now` among the arguments of the statement `Call` it is recorded as (effects `call
f`, each inner `call`, `nondet now`, ir.md 3). A bare `now()` item stays refused (6cn).

**11. Correlated subqueries inside an aggregate's argument or another scalar subquery** are 6cl's keyed path: one SELECT over the inner table, grouped by its
correlations, written into the text as a CASE over the keys. *The bound*: that SELECT at most 262,144 rows (6dj's room), the text at most 16 KiB; past either
`engine-too-big` or `subquery`.

**12. Records and the server.** The functions are `Call`s, a cast a `Cast` with no effect; no IR, spec or verifier change. RowDescription gives 114 and 3802;
a `Parse` declaring `json` is `parameter-types` (6cz) and `$1::json` is described as `text` (6da). Code: `src/json.cho`, `src/jsonb.cho`, `src/oagg.cho`.

**Measured.** `tests/engine_check.py`: `JSONFIXED`, **164 statements on five tables, none refused, each answer PostgreSQL 16's** (one table of 30 texts read
as `json` and `jsonb` row by row); `JSONUNSUP`, **48 refused on purpose beside PostgreSQL 16's answer**; `JSONPINNED`, 5; `ENGINE_CHECK_ONLY=json`. The
random histories put JSON SELECTs in after a SELECT (stream `SEED * 547 + 29`), the rest of each history unchanged. `tests/engine_wire.py` (`jsons`),
`tests/engine_log.py` (`jsoned`, effects exact, L2 and L3a). 88 mutants, all killed; 8 equivalent ones are written down as not written.

*Cost* (`python3 scripts/measure_key.py build/engine json`, one run, load about 2, a server with no log key, 10,000 rows): `select k, s` 17.5 ms; as
`json_build_object` 22.2 ms; cast to `jsonb` 33.8 ms; through `jsonb_pretty` 38.5 ms; grouped, `json_agg(s order by k)` 10.2 ms against `string_agg` 11.8
ms; an ORDER BY of `lower(coalesce(s, ''))` 19.1 ms against 16.3 ms of the column. `json_agg` of objects over all 10,000 rows is refused `engine-too-big`
in 6.3 ms.

**Not built.** A `jsonb` column; `jsonb` compared, sorted, grouped or made distinct; `json_agg` with no ORDER BY or with DISTINCT;
`json_build_object` of an interval, a bytea, a parameter of no type, or more than 100 arguments; the JSON operators (`->`, `->>`, `@>`, `-`, `||`) and the
other JSON functions; `\u0000` and a lone surrogate; nesting past 100, a `jsonb` object of more than 1,024 members open at once; `lower` and `upper` beyond
ASCII; `nulls first` and `nulls last` in a statement's ORDER BY.

## 6dn. `nextval` on a sequence the schema made: a SELECT that draws

A client that keeps ids in a sequence takes one with a bare `select nextval('<sequence>')`, usually by the extended protocol, and uses it in the
statements that follow. A sequence is 6y's counter under a name of its own: a catalog entry (its number and its least value, 12 bytes; 20 with a
maximum) and a counter that holds the value given next. A draw is noted outside the tree (`seq_note`) and written into the statement's tree
(`seq_put`); a failed statement or a rolled-back transaction leaves a tree without it, into which the notes are written again (`seq_replay`): a draw
is never given back.

*PostgreSQL 16.15, measured* (psql, and the extended protocol by `tests/engine_wire.py`'s client; each a statement of the gate): `select nextval('ka')`
of a new sequence is 1, named `nextval`, type `bigint` (20); two in one statement are drawn left to right; an item that is the call through
parentheses and `::` casts is named `nextval`, `nextval('dz') - 1` is `?column?`. The name is read as `regclass` (`'KA'` and `'public.ka'` find
`ka`). `select nextval('nope')` is `42P01` while the statement is read (by the extended protocol at Parse), before any draw. A constant's error is
raised when the statement is planned, before the draw (`select nextval('ka'), 1/0` is `22012` and draws nothing); `where false` draws nothing. A
sequence made `maxvalue 2` gives 1, 2, then `2200H`, and the failed call changes nothing. Parse and Describe draw nothing; a rollback and a failed
statement do not give a draw back.

**1. Where a SELECT draws (choice).** A SELECT that is the statement, with no FROM and nothing but its items: no WHERE, GROUP BY, HAVING, ORDER BY,
LIMIT, OFFSET, DISTINCT, INTO, FOR, set operation or `;`, and not under a `with`. In its items, `nextval('<name>')` wherever a value stands, outside
any subquery, with nothing before it that may leave it uncomputed (6ae's rule: `case` anywhere; `coalesce`, `and`, `or`, `in` before it). The planner
folds a strict operator or function with a null constant away, and the `nextval` with it, so an item that holds a parameter, `null`, `and`, `or`,
`between` (its operand computed twice), an operator of more than one character beginning `-` or `#`, or a call other than `nextval`, `greatest` and
`least` is refused (`draw.item_ok`). **At most 8** calls in a statement (`Work.dr`'s room); more is `engine-too-big`.

**2. The name (choice, 6ad's).** A string literal of lower-case letters, digits and `_`. Anything else (a parameter, a column, `'KA'`,
`'public.ka'`, `'ka'::regclass`) is refused `engine-unsupported` beside PostgreSQL's answer.

**3. The value and when it is drawn (choice).** The pass puts the value the sequence gives next in place of the call, `($n::bigint)`, the k-th draw
of a sequence its counter plus k. `drive.run` makes the draws after the row is computed (`draw.apply`: written into the tree, then noted). So a
refused statement draws nothing, and one that raises an error with a draw in it, or a scalar subquery of more than one row beside a draw (6dj 4), is
refused `engine-order-dependent` (PostgreSQL raises a constant's error before the draw and a row's after it).

**4. The column's name (choice).** The pass writes ` as "nextval"` after an item that is the call under parentheses and `::type` casts, with no
alias of its own (`draw.whole`). `cast(... as ...)` around it and a cast with a modifier (`::varchar(5)`) are refused.

**5. Errors (choice).** An unknown sequence's `42P01` is answered when that `nextval` is the first thing of the first item and is followed by the
item's end, a comma, an alias or an operator (not a cast), and nothing is drawn (`draw.first_alone`); anywhere else the statement is refused
`engine-order-dependent`. `create sequence` takes `maxvalue n` (needed to reach `2200H` at all: the engine takes no start over 18 digits).
`minvalue` at or above `maxvalue`, `start` above `maxvalue` and `start` below `minvalue` are refused `engine-unsupported` (PostgreSQL's `22023`
beside it); a `maxvalue` past 18 digits is refused (`22003` beside it). A `nextval` past the maximum is `2200H` when it is the first thing of the
first item, the statement's only `nextval`, and the rest of the statement computes: it is run with a null in the call's place and settled after it,
as a scalar subquery's `21000` is (6dj 4); nothing is drawn. Anywhere else, and in an INSERT, it is refused. In a failed transaction, `25P02`.

**6. Durable and recorded (choice: no change to the IR, the record or the verifiers).** Each draw is the statement `Call nextval(Const '<name>')`
(the IR's statement tag 5), kept among the statement's `reads` (6co): held to the token (`call nextval`, 42501 `effect-denied`) and recorded. **A
statement that drew is a commit of the log** (`exec.stmts_define`), as a definition is (6bc): its statements, its effects inferred from them, and no
fact. In a transaction, a draw makes the transaction one that commits to the log. An INSERT's draw (6ad) is kept the same way, and an INSERT that
drew and stored no row (`on conflict do nothing`) is a commit. **What no verifier re-derives:** the value drawn and the counter. No part of the log or
the state holds a counter (`docs/spec/state.md`: the state is rows), and a statement's bound values are not in the record (L3b, not built). A restart
goes on from the page file, whose committed tree holds the counter. Putting the counters in the state was rejected: a spec change of every verifier
for a value that is no row and that a rollback does not take back. A draw that a rollback or a failed statement does not take back is in the page
file and in no commit.

**7. Describe (choice).** A SELECT whose only word of a write is `nextval` (`drive.draws_only`) is described as a read is (6da): run once with every
parameter null and its draws not made (`quiet`: no draw, no record, the tree unchanged). RowDescription `nextval`, 20. A quiet run keeps no `Call
nextval`, so a token without `call nextval` is refused at Execute, not at Describe. An unknown sequence's `42P01` is answered at Describe or Execute,
PostgreSQL's at Parse.

**8. What stays right.** *Write-wait* (6bs): `reads_only` is unchanged, so a draw beside another connection's transaction waits like a write.
*Transactions beside the others* (6bv): a draw is a write, refused `40001` when another drew from the sequence meanwhile. *A branch* (6dc): each
branch draws from its own counter, so two branches give the same numbers (6y's limit). *AS OF*: a `nextval` there is refused. *`insert ... select
... from`* (6dk 1): a `nextval` in it stays refused.

**9. Not built (choice).** `nextval` in a SELECT with a FROM, a WHERE or any clause (PostgreSQL draws in its plan's order), in a subquery, under a
CASE or after a COALESCE; `currval` (a state of the connection the engine does not keep), `setval`, `lastval`; a name other than a lower-case
literal; `increment` and every option of `create sequence` but `maxvalue`; `minvalue` below zero.

**Where.** `src/draw.cho` (the draws of a statement in `Work.dr`, a sequence's counter and maximum, the shape of a SELECT that draws), the `nextval`
branch of `src/pass.cho`, `drive.draws_only`, `serve.describe_statement`.

**Measured.**

- `ENGINE_CHECK_ONLY=nextval` (`tests/engine_check.py`): `SEQFIXED`, 83 statements on eight sequences and a table, none refused, each answer
  PostgreSQL 16's; `SEQUNSUP`, 58 refused on purpose, each beside PostgreSQL 16's answer and followed by a draw that brings the engine's counter to
  PostgreSQL's (`take_back`). Where PostgreSQL 18 may differ, it is compared on 16 and noted on another version.
- Random histories: 3 in 100 statements a SELECT that draws, from a stream of its own (`SEED * 613 + 37`): 99, 90 and 96 put in for seeds 1 to 3 of
  3,000 statements, answered 76, 77 and 66 (values or `42P01`; the rest refused).
- `tests/engine_wire.py` `drawn`: both protocols, Describe (`nextval`, 20), two connections, a rollback, `2200H`, `42P01`, `42501` for a token
  without `call nextval`, a restart going on from the last value drawn, the log verified at L2 with statements and by the three verifiers of L3a.
  `tests/engine_log.py` `drawn`: five commits with their statements and effects counted, a rollback and a `42P01` none, at L2 and L3a.
  `tests/engine_drivers.py`: the Describe answered as PostgreSQL's, nothing drawn by it, and Parse, Describe, Bind, Execute in one Sync drawing once.
  `tests/engine_sidebyside.py` and `tests/engine_branches.py`: 8 above.
- Mutants: 37 `nextval:` (judged by `ENGINE_CHECK_ONLY=nextval`), 2 `log:`, 6 `drivers: nextval:` in `wire`, all killed; 8 equivalent, written down
  as not written.
- Cost (`python3 scripts/measure_key.py build/engine nextval`, one machine of 4 cores, no log key, 2,000 statements, three runs): outside a
  transaction a draw is a commit of the page file, **123 to 222 a second** by the simple protocol and **136 to 204** by the extended (an INSERT of one
  row committed alone: 125 to 149); inside one transaction **11,633 to 16,179** and **13,187 to 23,805**, against `select 1` at 46,583 to 59,653 and
  14,173 to 43,093.

## 6do. Correlated subqueries as joins against the room, and an `in` that is any SELECT

**Why.** Shapes of a client's statements (6df's measure (a)), written again over tables of this repository's own, beside PostgreSQL 16.15. The text
forms (6ci, 6cl, 6ck) compute a subquery once and write it into the statement as constants; the parser's value stack (64) and the 16 KiB text bound
them. Past those, and for forms they refuse, a SELECT's correlated subquery is joined as a table of the room (C265).

**The fallback (choice).** The pass runs as before. When it refuses a statement that begins with `select` (`-2`, or `-3` with no reason of its own),
`drive.prepare` has `corr.rewrite` write it again with its rooms (at most `derived.max_depth()` rounds, innermost subqueries first), and
`pass.prepare_again` prepares that text, its parameters tested as a part's. A statement the pass answers is never touched; when the rewrite takes
nothing, the pass's own refusal stands.

**1. An `in`'s SELECT is any SELECT (choice).** Each part of an `in`'s UNION is run as the engine runs a SELECT (`subq.scalar`: any join, self-joins,
DISTINCT); 6cy's two steps (`subq.joined`) are tried after it and answer a join whose WHERE is not quiet (6dq 4). Exact: `in` asks membership only.
The record of an `in` over a join holds its SELECT as one statement.

**2. A SELECT with no FROM and a parameter used twice (choice).** It is refused only if one of *its own* parameters is one `src/ptype.cho` decides
(`ptype.any_in`).

**3. The text forms' bound (choice).** In a SELECT, 6ci's list, 6cl's CASE and 6ck's list take at most **48 values**; beyond, the room (4). A write
has no room and keeps its bounds (63 values; 2,048 for 6cl's CASE).

**4. A correlated subquery as a join against the room (choice).** A subquery that stands in a SELECT with a FROM (the *frame*: the statement, a
derived table's SELECT, a subquery's, a UNION's part) is computed once into a table of the room, `D`, and the frame is given `left join "#dN" on <its
correlation>` at the end of its FROM; the subquery's place becomes an expression of `D`'s columns. Its WHERE is cut at the ANDs of its own depth (a
WHERE with an OR at that depth is one conjunct, C274); a conjunct that lowers over the subquery's own FROM alone is *kept* (it filters `D`), any other
is a *correlation*. A correlation's names that lower over the subquery's FROM become `D`'s columns, named `"#k"`, `"#c1"`, ..., `"#v"`, `"#n"`,
`"#m"` (names no column of a frame can be). A correlation `a = b` with `a` the subquery's own and `b` naming none of its columns is a *key*: the first
key is `D`'s first column, its nulls left out, `D` sorted by it, the ON `"#dN"."#k" = (b) and (...)`. A correlation that is an OR of branches is a
room for each branch (6dz).

- *EXISTS, NOT EXISTS*: `D` is `select distinct` its columns and `true as "#m"`, joined semi; the place `("#dN"."#m" is not null)`. `exists (A union
  B)` is `exists (A) or exists (B)`. `limit n` with n of 1 or more is dropped; `limit 0` is refused `subquery`. An EXISTS whose items are an
  aggregate (a row over none) is refused `subquery` (`subq.no_row_over_none`, C274). An uncorrelated EXISTS is left to the pass.
- *A scalar subquery*: an **aggregate** is computed `group by` its keys, every correlation a key (else refused `subquery`); the place `(case when
  "#dN"."#m" is null then <the item over no row> else "#dN"."#v" end)`. A **value** is computed beside its keys; a key two rows have is refused
  (PostgreSQL's 21000). A value with `order by ... limit 1` is `distinct on` its keys (a tie of two values refused `engine-order-dependent`); another
  LIMIT and an OFFSET are refused.
- *`x in (select y ...)`*, correlated, or not and of more than 48 values: three-valued as PostgreSQL's, two rooms: `DA` keyed on `y` with the
  correlation, and `DB` with the correlation and `(y is null or x is null)`, both semi; the place `(case when "#dA"."#m" is not null then true when
  "#dB"."#m" is not null then null::boolean else false end)`, `not` before it for NOT IN. Not correlated, `DB` is two constants. `x` is a column or a
  parameter. (An `in` of a UNION is 6dw's one room.)
- *A correlation that is not an equality* (`w.j < o.y`): in an EXISTS or an `in`, answered with the room not keyed (every row read for each row
  before it, up to the bound); in a scalar subquery, refused `subquery`.
- *Where it stands*: the frame's WHERE; its items and ORDER BY when the frame has no GROUP BY, HAVING or aggregate (and, since 6dr 2c, inside an
  aggregate's argument in a grouped frame). In an ON, a HAVING, a GROUP BY, a LIMIT, a frame whose FROM has a comma, or an UPDATE's, DELETE's or
  INSERT's own clauses: refused as before. A frame's bare `*` is written as each FROM entry's `q.*`.
- *Outer names*: whatever does not lower over the subquery's FROM (the nearest scope first). Two levels down is 6dp 2.
- Not answered, with their tags: a correlation inside the subquery's own ON (`reserved-word`); a key that is arithmetic of the outer row, `= o.y + 0`
  (`engine-unsupported`: an ON must be quiet, 6k); `is not distinct from` (`reserved-word`: the engine has no such operator). A key the search cannot
  compare (another kind than the room's first column) is refused `engine-unsupported`.

**5. Errors (choice).** `D` is computed whole before the statement: an error computing it refuses the statement `engine-order-dependent` (PostgreSQL
computes a correlated subquery only for the rows that reach it). The ON must be quiet (6k). The frame's WHERE is not held to 6k's rule when the only
tables joined are rooms (`probe.only_marked`); it is when the frame joins tables of its own.

**6. The executor (choice).** A room table is marked *semi* (the first row whose ON is true is the only one) and *keyed* (sorted by its first
column). For a keyed table whose ON's first conjunct is `k = e`, each row before it evaluates `e` once and `D`'s rows of that `k` are found by binary
search (integers of any width, texts by their bytes, booleans, `timestamp`, `timestamptz`); the ON is then computed over those rows only. **The
bound**: at most **1,000,000 rows of the room** visited by one statement's joins of this kind, past which `engine-too-big`, never cut short.

**7. Recorded (choice: no IR or verifier change).** `D`'s SELECT is run by `subq.scalar`, held to the token and recorded (6co); the frame is recorded
as what it read of the stored tables (6dj 6).

**8. Bounds of memory.** Every buffer of `src/corr.cho` that grows with the statement is one of `subq.Sub`'s, on the heap (`cx`, `ck`, `co`, `ce`:
16 KiB each and 4 × 16,392 `int`s); its regions are of a fixed size (96 edits, 3 KiB; `probe`'s key, 1,100 bytes; a key over 1,024 bytes refused). A
statement longer than 16 KiB stays refused as the pass refused it; a text written past 16 KiB is `engine-too-big`.

**9. Not built (choice).** A correlated scalar subquery whose correlation is not a key; a frame that is not a SELECT (an UPDATE's or DELETE's WHERE
keeps the text forms, 6ds 1 aside); a subquery in an ON, a HAVING or a GROUP BY; LATERAL; `= any (select ...)`.

**Where.** `src/corr.cho` (the rewrite and the rooms), `src/probe.cho` (the search, semi, the bound), `drive.prepare` (the fallback).

**Measured.**

1. `ENGINE_CHECK_ONLY=correlated PG_E2E_PORT=5594 python3 tests/engine_check.py build/enginecheck`: 119 statements as PostgreSQL 16.15 answers them
   (`CORRFIXED`), none refused; `CORRUNSUP` refused on purpose, each beside PostgreSQL's answer; `engine_check.corr_long`, 37 statements the pass
   refuses made long (0 to 140 subqueries beside a shape, literals of up to 17,000 bytes, up to 1,700 items, EXISTS 14 deep), each answered or
   refused with a tag and the program going on.
2. Histories (`tests/engine_check.py build/enginecheck 1500 N`, N = 1 to 3, stream `SEED * 709 + 43`): correlated SELECTs put in 61, 56, 54,
   answered 57, 51, 46, each as PostgreSQL's.
3. `tests/engine_corr.py build/engine build/enginecheck`: PASS (statements by the extended protocol past the text forms, the bound refused
   `engine-too-big`, 42501 for a token that may not read the subquery's table, the log at L2 and L3a, the 37 long statements by both protocols with
   the server answering a new connection after them).
4. `PG_E2E_PORT=5594 python3 scripts/measure_key.py build/engine correlated` (10,000 outer rows, 10,000 inner, through the server; each answer
   PostgreSQL 16.15's):

   | statement | time | answer |
   |---|---|---|
   | `count(*)` of the outer table alone | 3.9 ms | 10000 |
   | EXISTS, keyed | 34.3 ms | 10000 |
   | NOT EXISTS, keyed, a kept conjunct | 28.4 ms | 8000 |
   | a correlated count among a derived table's items | 34.3 ms | 2 (its max) |
   | `in` of 8,000 values | 34.8 ms | 8000 |
   | EXISTS not keyed (`<`), a room of 10 rows | 6.2 ms | 9956 |
   | EXISTS not keyed, a room of 2,000 rows: past the bound | 6.5 ms | refused `engine-too-big` (PostgreSQL: 9996) |

   The keyed path is linear in the outer rows; an unkeyed one over two tables of 10,000 is refused, not run.
5. Mutants (`MUTANT_ONLY='corr: '`, judged by `ENGINE_CHECK_ONLY=correlated`): 46 written, 42 killed, 4 equivalent and written down in
   `tests/mutants.py` (they change which statements are refused or with which tag, never an answer); among them `corr: a round's text, tokens and
   output are a region's` and `corr: the statement's tokens are a region's`, killed. 6cy's four mutants of the two steps and "parts of two types" are
   killed (6dq 4).

## 6dp. A UNION ordered as a whole, a correlation two levels down, a key of an expression, ordered aggregates of several keys, a cast of a scalar subquery

**Why.** Five constructs of a client's statements, written again over this repository's own tables and measured beside PostgreSQL 16.15. Each
change below answers one; no IR, spec or verifier change (`tests/authority.sh` as before).

**1. A UNION's ORDER BY, LIMIT and OFFSET as a derived table (choice).** A SELECT whose SELECTs are joined by UNION or UNION ALL at its own depth,
the last followed by an ORDER BY, LIMIT or OFFSET at that depth, is written again before the pass (`pass.union_order`) as `select * from (<the
SELECTs>) "#u" <the clauses>` and prepared as any statement. Its columns are the first SELECT's, named as it names them. Where two of them have one
name (two literals, one column twice), `pass.union_head` names each item by the rules of a subquery's item (`pass.named`) and writes `select
"#u"."#1" as "<name>", ... from (<the SELECTs>) "#u" ("#1", ...) <the clauses>`; where an item cannot be named so (a `*`, a CASE, `cast(`, another
cast, a quoted name) or past 128 items, the statement is refused as before.
- *Keys*: an output column's position or bare name, with `asc` or `desc`. Anything else is refused `engine-unsupported` before anything is computed:
  an expression (PostgreSQL `0A000`), a qualified name (`42P01`), `nulls first`. A name two columns have is `ambiguous-column` (PostgreSQL `42702`;
  the server sends every refusal as `0A000` with its tag, the proxy's guard sends `42702`, `guard.sqlstate`); a name no column has `unknown-column`
  (`42703`).
- *Where*: the statement only, in the plain mode (`drive.prepare`). A UNION with an ORDER BY inside a derived table, a subquery or an `in` stays
  refused; an `in (... union ... order by/limit)` is refused (`subq.in_list`). A LIMIT with no ORDER BY is compared by its count.
- *Bounds*: the room's 262,144 rows and 16 MiB (`engine-too-big`); the text written is at most 16 KiB (`Sub.ct`, on the heap).

**2. A correlation two levels down: the inner subquery lifted (choice).** A leaf subquery `S2` that names a frame further out than the SELECT around
it (`S1`), and is `e in (select y ...)` or `exists (select ...)`, not negated, standing alone as a conjunct of `S1`'s WHERE, is written as an inner
join of `S1` with a room `D` (`corr.lift`):
- `S2`'s WHERE is cut at its ANDs; a conjunct naming only `S2`'s tables is *kept*; every other must be an equality `own = other` (else the subquery is
  left, refused as before); the `in`'s `y = e` is one more pair.
- `D` is `select distinct (own_key) as "#k", (own_2) as "#c2", ... from <S2's FROM> where <kept>`, the key's column first wherever its pair stands.
- Pairs whose `other` names only `S1` (or a constant, a parameter) are the ON, `join "#dN" on "#dN"."#k" = (other_1) and ...`: `D` keyed, not semi.
  With no such pair the ON is `true` and `D` is read whole for each row (a join's 262,144 rows are the bound met first).
- Pairs whose `other` names a frame further out replace `S2` in `S1`'s WHERE, `"#dN"."#cK" = (other)`, so `S1` becomes a subquery correlated one
  level, which 6do 4 takes.
- `D` is computed whole before the statement (an error `engine-order-dependent`); the ON must be quiet and, the join being inner, so must `S1`'s WHERE.
- *Not taken*: NOT IN and NOT EXISTS two levels down; `S2` under an OR or a NOT; a UNION, GROUP BY, HAVING, ORDER BY, LIMIT or OFFSET in `S2`; a
  correlation not an equality, or in `S2`'s FROM or items; a scalar `S2`; an `S1` whose FROM has a comma (all `subquery`). A `json_agg` two levels
  down is answered (the room holds its text, 6dr 2b); `max`, `count` and the rest are answered.

**3. `||` is quiet (choice).** `execs.quiet` (6k) takes `||` of quiet operands: of the evaluator's operands it raises nothing. So `l.nm = o.nm ||
'.x'` is a key, `l.nm in (o.nm || '.p', ...)` a correlation read whole up to the bound, and `||` is quiet in any join's ON or WHERE. Arithmetic,
a cast to anything but `text`, LIKE and `~` stay not quiet (6ds 2 and 9 below widen the list): `= o.y + 0` may overflow.

**4. Ordered aggregates of several keys (choice).** `string_agg(x, sep order by k1 [dir], k2 [dir], ...)` and `json_agg(x order by k1, ...)`.
Each key of a call's ORDER BY is a node `n_okey` whose data is its direction (1 DESC, 2 NULLS FIRST, 4 NULLS LAST, 8 ASC or DESC said, so `asc
desc` is PostgreSQL's syntax error); lowered to `string_agg(x, sep, d1, k1, d2, k2, ...)`; each key a part of kind 7 of a row's record; entries
sorted by their keys in order (a stable merge sort); two entries whose keys are all equal and whose values differ are `engine-order-dependent`.
Several keys in any other call are `cannot-lower`. Bounds: 64 parts a statement (`engine-too-big`), the parser's 64 values (`nested-too-deep`), a
group's 32,768 entries and `ck`'s 262,144 bytes, an answer's 65,535 (C258).

**5. A cast of a scalar subquery, and its name (choice).** The pass and `corr.shape` take a scalar subquery wrapped in parentheses that are no
call's and followed by `::type` casts up to the item's end (`pass.wrapped`): with no name of its own, ` as "<its item's name>"` is written
(`item_name`), as PostgreSQL's `FigureColname` names it through parentheses and casts. Inside a larger expression or a call
(`jsonb_pretty((select ...)::jsonb)`), the subquery is computed as any value. The item's depth is required, so a subquery among a call's arguments
is not taken for the whole item. `cast((select ...) as t)`, a CASE's ELSE, and an item that goes on otherwise than by AS or an operator (`is null`,
`between`, `in (...)`, `collate`) are refused `subquery`. `::varchar(3)` and `::numeric(5)` are `engine-unsupported` (the evaluator has neither
cast), `::char(2)` `unknown-type`.

**6, 7. Bounds, recorded, PostgreSQL 18 (choice).** Nothing grows in a region: the UNION's text is in `Sub.ct`, the lift's pairs (at most 30) and
edits (96) are of a fixed size, `n_okey` nodes in the parser's arena. The UNION's SELECTs are run by `derived.compute` and `D` by `subq.scalar`,
held to the token and recorded; the aggregates are `Call`s (`call string_agg`, `call json_agg`). Answers are held to PostgreSQL 16.15; where 18 could
differ (an error's code, a name), the gate requires agreement when `PGMAJOR[0] == 16` and notes otherwise. `parse.kw`, `punct` and `opr` answer false
for a token before the first, so a statement that begins with `(` reaches no token at -1.

**8. `strpos`, and a parameter typed `text` (choice).** `strpos(text, text)` (`eval.scalar_fn` 23, `bytefn.strpos`): bytes compared, the place in
characters (`strpos('héllo', 'l')` is 3), 1 for an empty needle, 0 for none, null if either is null; another type or count `engine-unsupported`
(PostgreSQL `42883`). A parameter is typed `text`, as PostgreSQL resolves it (measured with `prepare` and `pg_prepared_statements.parameter_types`),
where it is the other side of a comparison with a string literal (`ptype.expr` reads the lowering's kinds), an argument of `lower`, `upper` or
`strpos`, or beside another unknown (`$1 = $2`, `eval.unify`). 6cg's rule is kept: every use must give one type (`id = $1 or lower($1) = 'x'` stays
refused, PostgreSQL `42883`).

**9. Quiet calls in a join's WHERE (choice, from what each call can raise for the types it takes, read from `eval.bytes_fn`, `text_fn`, `json.call`,
measured on PostgreSQL 16.15).** A type that is not the call's is `42883` before any row, so only what a value can raise counts (`execs.quiet_call`):
- *Quiet*: `lower`, `upper`, `strpos`, `length`, `char_length`, `octet_length`, `md5`; `left` and `right` with a count that is an integer constant
  (a negative one too, 6dq 9); `split_part` with a field that is an integer constant over 0; `coalesce`; each argument itself quiet.
- *Not quiet*: a cast from a text (`22P02`), arithmetic, `chr` (`22023`), `substr` of a negative count (`22011`), `encode`, `decode`, `~`, `to_char`,
  `timezone`, `json_build_object`, `greatest`, `least`, `split_part`, `left`, `right` with a field or count that is no constant integer.

**Where.** `src/pass.cho` (`union_order`, `union_head`, `wrapped`), `src/corr.cho` (`lift`), `src/execs.cho` (`quiet`, `quiet_call`),
`src/oagg.cho`, `src/parse.cho` (`n_okey`). Tests in `tests/engine_shapes.py` (`SHAPEFIXED`; `SHAPEUNSUP`, with a third field for the tag where it
matters; `shapes_long`; the histories' stream `SEED * 827 + 59`).

**Measured.**

1. `ENGINE_CHECK_ONLY=shapes PG_E2E_PORT=5594 python3 tests/engine_check.py build/enginecheck`: `SHAPEFIXED` each as PostgreSQL 16.15 answers it,
   none refused; `SHAPEUNSUP` refused on purpose with its tag beside PostgreSQL's answer; `shapes_long` (UNIONs of up to 200 branches, nesting to
   200 deep), each answered or refused with a tag, the program going on. With item 9: 144, 52 and 81.
2. Histories (`tests/engine_check.py build/enginecheck 3000 N`, N = 1 to 3, every mode): `ok (PostgreSQL 16.15)`; SELECTs of the five put in 53,
   57, 48, answered 51, 57, 35, each as PostgreSQL's.
3. `tests/engine_corr.py build/engine build/enginecheck`: PASS, with compositions by the extended protocol with parameters (rows, types, names),
   the client's `strpos` form and a join's quiet calls, and the long forms through the server by both protocols.
4. `python3 scripts/measure_key.py build/engine shapes` (through the server, three runs a statement, the mean; two passes, the second's in brackets;
   each answer PostgreSQL 16.15's):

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

   A UNION ordered and cut costs less than the same UNION sent whole; the lifted count is linear in the outer rows; an entry with a second key takes
   about 37 bytes against 26, so two keys over 10,000 rows pass `ck` and are refused (open).
5. Mutants (`MUTANT_ONLY='shape: ' PG_E2E_PORT=5594 python3 tests/mutants.py engine`, judged by `shapes` then `correlated`; and the parser's,
   `tests/mutants.py parse`): every one killed or written down as equivalent in `tests/mutants.py` with its reason. `names: an item with its own name
   is refused` is equivalent (6do's rewrite answers what it refuses, the same on 32 statements) and is not run.

**Open.** A statement that begins with a parenthesis in the forms 6dq 7 leaves. NOT IN and NOT EXISTS two levels down, a correlation two levels down
under an OR or a NOT, or two frames out in two pairs (`subquery`). A `string_agg` two levels down. `cast((select ...) as t)`, a CASE's ELSE, an item
that goes on from the parentheses otherwise than by AS or an operator. A cast to `varchar(n)` or `numeric(n)`. An ordered aggregate past `ck`'s
262,144 bytes.

## 6dq. Hardening: Bind's count, the refusals of the random histories, dead code, and the leftovers of 6dl to 6dp

Each item was reproduced with `build/enginecheck` and `build/engine` beside PostgreSQL 16.15 (`sh scripts/pg_throwaway.sh start 5594`), then built
or left refused with its reason.

**1. Bind's count (choice: PostgreSQL's).** A statement's parameter count is the larger of the types its Parse declared (zeros counted) and the
highest `$n` its text names (`wire.param_count`); the declared count is kept at Parse (`xi`; `layout.index_size` grows by 65 ints). A Bind with
another number of values is `08P01` with PostgreSQL's message, no BindComplete, the rest skipped to the Sync (after a portal's name, `26000`). The
Describe answers that count (a declared type the text does not use described, `text` for a 0). An error of the extended protocol in a transaction
(`26000`, `34000`, `08P01`) fails it (`messages.fails`: `E` at the Sync). A value bound to a declared parameter the text does not use is refused
`engine-unsupported` by 6w's rule, where PostgreSQL ignores it (open). The simple protocol's `$1` is pinned beside PostgreSQL's `42P02`. A portal
executed twice is `34000` where PostgreSQL says `55000`.

**2a. A name of 61 to 63 bytes (choice).** `gencol.load` reads the catalogue entry after the generated columns' prefix into a key of
`btree.max_key()` bytes, so such a table is created, written, updated, read and dropped.

**2b. `exists (select ...)` (choice).** The parser refuses at the query with `subquery`, the tag `in (select` and `(select` give; `exists` elsewhere
stays `reserved-word`.

**3. The histories' refusals.** `ENGINE_CHECK_REFUSED=<file>` (`tests/engine_check.py`) writes a line for each statement PostgreSQL answers and the
engine refuses, with its tag and stream. Built:
- *3a.* A parameter that is a whole item, an ORDER BY or a GROUP BY key is a `text` (PostgreSQL resolves an `unknown` output to `text`); another use
  of another type is PostgreSQL's `42P08` at the Parse, and a bare parameter as a WHERE a `boolean`, as PostgreSQL types them (6ey).
- *3b.* `min` and `max` of a literal alone are `text`; `sum` and `avg` of one stay refused.
- *3c.* An integer literal of 19 digits that fits a `bigint` is one; `9223372036854775808` and `-9223372036854775808` stay refused.

Left, each with its reason: a text not in ISO 8601 read as a time (PostgreSQL's date reading is a design of its own); a `sum` of a `bigint` (a
`numeric`, which the engine does not compute by an aggregate, 6ew); a derived table or a writing CTE's RETURNING read by `*` with two columns of one name (6dj's rule: a column is
read by its name, and a derived table's outer clauses name its columns); `nextval` twice in a row of a multi-row INSERT (`nondeterministic`: the
plan's order); a parameter that met no type (`$1 || $2`, `$1 like ...`: 6cg's rule); a RETURNING item that is not quiet (6k); a GROUP BY by a
functional dependency or of a CASE; `json_agg` of ties (`engine-order-dependent`); `alter column type`, an interval of months beside a timestamp,
`$1 in (k)`.

Measured (`tests/engine_check.py build/enginecheck 3000 SEED`, seeds 1 to 3, the evaluator's and executor's places told apart by a build that numbers
each `unsupported()`, not committed): 195 statements PostgreSQL answers and the engine refuses (60, 72 and 63); `engine-unsupported` 169,
`nondeterministic` 15, `subquery` 5, `engine-order-dependent` 5, `insert-select` 1. Of the 80 that 3a, 3b, 3c and 9 aimed at, 68 are answered and 12
refused for a second reason (`min($1)` beside `min('')`, `9223372036854775807 + 0`, a derived table read by `*`). 6ds and 6dt move these to 60, 71
and 63.

**4. Dead code (measured).** 6cy's two steps (`subq.joined`) are reached: a join in an `in` whose WHERE is not quiet (`where b.z + 0 = 5`) is refused
by the first try (6k) and answered by them (six statements of `HARDFIXED`, refused `subquery` by a build without them). Their four mutants and
"parts of two types" (a UNION of a `bigint` and a `text` of digits, `42804`) are killed. `pass`'s `named_item` was redundant beside `named` and is
taken out of `ok`.

**5. An expression past 1,024 nodes is `engine-too-big` (choice).** `eval.scan` answers -2 past `max_nodes()` (-1 stays a malformed IR), and every
caller maps it to `too_big` (`exec.scanned`, 18 places). A SELECT with no FROM past the 4,096 bytes it is lowered into, or its 256-deep walk, is
`engine-too-big` at `nofrom.calls` (`exec.lowered`). `eval.eval`'s `too_many()` (-10) and `exec.stat`'s mapping of it are guards no SQL reaches.
No `engine-malformed` among the long forms or the histories.

**6. `offset n limit m` (choice).** The clauses are read in either order, each at most once (PostgreSQL `42601`), the IR the same as `limit m
offset n` (rendered so by `parse.render`; `tools/gen_stmt.py`'s 464 cases).

**7. A statement that begins with a parenthesis (choice: PostgreSQL's grammar).** In the plain mode, before `union_order`, `drive.prepare` writes it
again into `Sub.pp` (16 KiB, on the heap):
- `( Q ) tail`, `tail` ORDER BY, LIMIT, OFFSET or nothing: the parentheses taken away and the clauses merged, written in the parser's order;
  nested parentheses taken in turn (to 64). A clause in both is left twice and refused `syntax` (PostgreSQL `42601`).
- A UNION or UNION ALL of SELECTs or parenthesised SELECTs: a part without clauses loses its parentheses; one with its own ORDER BY, LIMIT or OFFSET
  is written `select * from (Q) cdb_partN` (`derived.spells_derived` refuses a quoted name beginning `#`).
- Refused `unsupported-statement`: a parenthesised UNION as a part, INTERSECT and EXCEPT, `(with ...)`, anything but a SELECT inside the parentheses
  (PostgreSQL `42601` for `(insert ...)`), and a parenthesis that does not close (PostgreSQL `42601`). In a transaction such a statement is refused as
  before. `wire.rows_kind` and `drive.reads_only` look past the leading parentheses.

**8. An empty parameter in the test program.** `proxy/enginecheck.cho` reads an empty field of `!params` as an empty value, as `.` is
(`engine_hard.empty_field`, 4 rows).

**9. A negative integer constant is quiet (choice).** `execs.quiet` takes a minus over an integer constant; `quiet_call` takes it as the count of
`left` and `right`; `split_part`'s field stays one over 0. A minus over anything else stays not quiet.

**Measured.** `ENGINE_CHECK_ONLY=hard PG_E2E_PORT=5594 python3 tests/engine_check.py build/enginecheck` (lists in `tests/engine_hard.py`): 75
statements none refused (agree-changes 17, ddl 12, facts 17, rows 49), 21 refused on purpose with their tags beside PostgreSQL's answer, 50 long and
deep forms (23 answered, 8 `engine-too-big`, 7 `nested-too-deep`, 4 `syntax`, 8 `unsupported-statement`, none `engine-malformed`).
`tests/engine_corr.py`: 18 Bind exchanges beside PostgreSQL 16.15, the Describes, `select $1` by the simple protocol, 15 statements in parentheses by
both protocols, the 50 long forms through the server. Histories, seeds 1 to 3: 3,375, 3,369 and 3,375 statements, unchanged. Mutants: 23 `hard:`
(judged by `ENGINE_CHECK_ONLY=hard`), 9 `bind:` (judged by `tests/engine_corr.py`), one parser mutant judged by `tools/gen_stmt.py`, all killed; two
equivalent (`exec.stat`'s and `eval.eval`'s mapping of `too_many()`) written down. `shape: the token before the first is read` is killed by four
forms that 7 leaves as they are, in `tests/engine_shapes.py`.

**Open.** A SELECT with no FROM and an ORDER BY (`select 1 as a order by 1 desc`) is `cannot-lower`, where PostgreSQL answers.

## 6dr. Temporary tables made by a SELECT, a correlated aggregate inside an aggregate, PostgreSQL's messages for a constraint, `||` of any type, FILTER and `generate_series`

**Why.** Each construct here is one the private sibling's end-to-end checks needed. Each is written over tables of this repository's own (`own`,
`itm`, `tg`, `doc`, `note`; 6bx) and measured with `build/enginecheck` beside PostgreSQL 16.15 (`sh scripts/pg_throwaway.sh start 5594`).

*PostgreSQL 16.15, measured* (each a statement of the gate):

- *Temporary tables.* `create temp table N as select` answers `SELECT n`; its columns are named as the SELECT's items; two of one name are `42701`.
  It hides a permanent table of its name from that connection (`public.N` reads the other). `on commit drop`: gone at the end of the transaction, or
  of the statement out of one. With no ON COMMIT it lives as long as the connection, unless made in a transaction rolled back. A second of one name
  is `42P07`; another connection does not see it (`42P01`).
- *Constraint messages* (`M`): `null value in column "n" of relation "a1" violates not-null constraint`; `new row for relation "a1" violates check
  constraint "a1_code_check"`; `duplicate key value violates unique constraint "a1_pkey"`; `insert or update on table "a6" violates foreign key
  constraint "a6_p_fkey"`; `update or delete on table "a4" violates foreign key constraint "a6_p_fkey" on table "a6"`. Default names: `<table>_pkey`,
  `<table>_<col>[_<col>...]_key`, `<table>_<col>_check` (one column named, else `<table>_check`, a second numbered), `<table>_<col>_fkey`, cut to 63
  bytes by `makeObjectName`. Which one when several fail: NOT NULL before CHECK, the columns in order; CHECKs by name in byte order; unique indexes in
  the order made, the key first; a multi-row INSERT's rows in order.
- *`||`*: the operand's cast to text (`'club:' || false` is `club:false`; a time, an interval, a `json` the same); `null || true` is a null `text`;
  `true || false` and `1 || 2` are `42883`; beside a `bytea` or `jsonb` an untyped literal takes that type.
- *FILTER*: each aggregate over the rows the condition keeps; `json_agg(x) filter (where false)` is null; a condition that is no boolean `42804`.
- *`generate_series`*: the column is `generate_series`, the alias, or the column list's name; `integer` or `bigint`; `(5, 1)` no row; a step of 0
  `22023`; a null bound no row; untyped parameters and `smallint`s `42725`.

**What the engine has to work with.** The room (6dj): up to 16 tables `"#dN"`, read by the lowering as tables, bound by the executor before the
tree's, and never seen by the token and the record (what filled them was held to the token and recorded when it ran, 6co). One `exec.Work` serves
every connection; a statement runs whole before another starts. `prepare` runs only out of AS OF and out of a failed transaction.

**1. Temporary tables (choice: a table of the connection, in memory, put in the room of each of its statements).**

- *Taken*: `create temp[orary] table N [on commit drop | on commit preserve rows] as <SELECT>` (any SELECT the engine answers). Its answer is
  `SELECT n`; its columns and types are the answer's (two of one name `42701`; a `json` column refused, 6dm 1). A second of the connection's with
  that name is `42P07`.
- *The store*: in `exec.Work` (`tm`, 4 MiB and 16 KiB of bytes; `tmi`, 256 + 65,537 ints; `src/temp.cho`): up to 16 tables over every connection,
  8 of one, 4 MiB and 65,536 rows in all; each with its owner's slot, name, definition, rows, whether it goes at the end of the transaction and
  whether the open transaction made it. Past those, `engine-too-big`. Nothing of it is in the page file, the tree, the log or a commit.
- *How it is read*: before each statement (`temp.load`, called by the server and the test program) the room is emptied and the connection's tables
  copied in first, as `"#d1"` to `"#dT"`, kept by `vtab.clear` (`vti[137]` to `vti[139]`). In `prepare` (`src/front.cho`), each name of one standing
  as a table or a qualifier is written `"#dK"` and the text prepared in the forced form. So it is read as a derived table is: FROM, joins, `in`,
  EXISTS, scalar subqueries, the WHERE of a DELETE or UPDATE, `insert ... select`. A quoted `"#dN"` written by a client is refused
  `engine-unsupported` while the connection holds one.
- *Lifetime* (`temp.ended`, called whenever a statement leaves the connection out of a transaction; `temp.gone` when a connection ends): ON COMMIT
  DROP tables go; tables made in a transaction rolled back (`session.said` 3), refused a commit too large (5), or lost (`40001`, in the server) go;
  the others are kept.
- *Log, AS OF, fork, erase (choice)*: no commit, fact or history. The CREATE is recorded as the SELECT it ran, held to the token; a statement that
  reads one is held and recorded as one that reads a derived table. Read AS OF it is `unknown-table` (`prepare` does not run there). A fork holds
  none. `cancho_erase` is refused `erase-beside-temporary` (`55000`) while any connection holds one (a copy would outlive the erase in memory).
- *Refused `temp-table`*: columns written (`create temp table N (a integer)`), `on commit delete rows`, a column list, `global`, `local`,
  `unlogged`; an INSERT, UPDATE, DELETE, TRUNCATE, ALTER or DROP of one; its name as an alias, a column or a CTE's; `pg_temp.N`. Joined with itself:
  `engine-unsupported` (a room table is named once).

**2. A correlated subquery whose item is an aggregate of texts or JSON, inside an aggregate (choice).**
- *(a)* `corr.aggregate` takes `string_agg` and `json_agg` (with their ORDER BY) and `coalesce(<an aggregate>, <a constant>)`; the place is
  `coalesce("#dN"."#v", 0)` for a count, `coalesce("#dN"."#v", <the constant>)` under `coalesce`, `("#dN"."#v")` otherwise.
- *(b)* A `json_agg`'s room column is its text and the place casts it back (`("#dN"."#v")::json`). `jsonb_agg` is not an aggregate the engine has.
- *(c)* A frame with a GROUP BY or HAVING takes a room for a subquery inside an aggregate's argument among its items (`count`, `sum`, `min`, `max`,
  `avg`, `string_agg`, `json_agg`, `bool_and`, `bool_or`, `every`), joined semi by the key; anywhere else in such a frame it is refused as before.
- Over a table with no row, a correlated `string_agg` or `json_agg` is refused `subquery` (6dj: either over no row is `engine-unsupported`); `max`,
  `count` and the others are answered. `sum((select count(*) ...))` (a `numeric`) and a value with LIMIT and no ORDER BY stay refused.

**3. PostgreSQL's message for a broken constraint (choice).** For `23502`, `23503`, `23505` and `23514` the error carries PostgreSQL 16's primary
message, with its names (6bz's check names, `<table>_pkey`, a UNIQUE constraint's or unique index's name, `<table>_<col>_fkey` cut as
`makeObjectName` cuts it). It is written by `src/cmsg.cho` into `exec.Work`'s `emsg` (4,608 bytes) and sent by the server in place of `cancho-db:
error <code>`, and by the test program after `!messages` as `M <hex>`. The message has a state: none, one, two that differ (two rows of one UPDATE:
refused `engine-order-dependent`), and "none to send", for which the code is sent with the old message: a range (6x), an `insert ... select` of more
than one row, a row two unique indexes reject, two rows whose references fail by two columns, a DELETE referenced by two references or that
`cascade`s first, a `set null` that breaks a NOT NULL (`engine_sibling.NOMSG`, 6 statements, each PostgreSQL's code). Every other error keeps its
message.

**4. Three small refusals (choice).**
- *4a. `||`*: a text or untyped literal beside a `boolean`, an integer, a `timestamp`, a `timestamptz`, an `interval` or a `json` is the other's text,
  joined; null if either is null. `bytea` (`unknown-type`), `jsonb` and two operands neither a text (`42883`) are `engine-unsupported`.
- *4b. FILTER*: `agg(...) filter (where c)` is written as `agg(case when (c) then <its first argument> end, <the rest>)` (`count(*)` as
  `count(case when (c) then 1 end)`), for `count`, `sum`, `min`, `max`, `avg`, `string_agg`, DISTINCT and ORDER BY kept; the IR, the record and the
  token see the CASE. A condition that is no boolean is `42804`. `json_agg` (it keeps nulls) and the boolean aggregates with FILTER are
  `engine-unsupported`.
- *4c. `generate_series(a, b [, s])` in a FROM*: computed into a room table of one column, written `"#dN" <alias>(<column>)`; `integer`, or `bigint`
  if a bound is a `bigint` literal or a parameter cast to `bigint`; each argument an integer literal (a minus allowed) or a parameter cast to
  `integer` or `bigint`. A column's bound (`lateral`), an uncast parameter (PostgreSQL `42725`), a `smallint`, `numeric` or time: `engine-unsupported`.
  A step of 0 is `22023`; past the room's 262,144 rows `engine-too-big`.
- 4b and 4c are written in `prepare` (`src/front.cho`).

**Measured.** `ENGINE_CHECK_ONLY=sibling PG_E2E_PORT=5594 python3 tests/engine_check.py build/enginecheck` (lists in `tests/engine_sibling.py`):
`SIBFIXED` each answer PostgreSQL 16's, none refused (31 statements compared with `!messages`); `SIBUNSUP` refused with its tag beside PostgreSQL's
answer; `sib_long`, 40 forms (23 answered, 14 `engine-too-big`, 3 `subquery`; the eighth temporary table of a connection made, the ninth
`engine-too-big`), none `engine-malformed`. `tests/engine_corr.py`: the transaction that makes and reads a temporary table by the simple protocol
(one Query of several statements too) and the extended one; a second connection's `unknown-table` and its own table; a connection that ends;
`cancho_erase` refused; 13 constraint messages in the `M` field beside PostgreSQL's; the 40 long forms by both protocols. Each run has its own
databases (`E2E_DB`). Mutants: 46 `sib:` (judged by `ENGINE_CHECK_ONLY=sibling`) and 4 `sibw:` (judged by `tests/engine_corr.py`), all killed.

**Open.** DETAIL and the fields naming the constraint; PostgreSQL's numbered default names (`t_pkey1`); a temporary table with columns written, `on
commit delete rows`, written to, joined with itself, or named by a statement that begins with a parenthesis or a UNION ordered as a whole (6dq 7,
6dp 1: refused `engine-unsupported`); `jsonb_agg`; FILTER on `json_agg` and the boolean aggregates; `generate_series` of a column, of times, of
`smallint`s.

## 6ds. A correlated EXISTS or `in` whose correlation is no equality of columns, a pattern in a join, `~*` and `repeat`

**Why.** Constructs the sibling's checks needed, written over tables of this repository's own (`node`, `pfx`, `emp0`, `ta`, `tb`; 6bx), measured
with `build/enginecheck` beside PostgreSQL 16.15 in a database `encoding 'UTF8' lc_collate 'C' lc_ctype 'C'`.

*PostgreSQL 16.15, measured:* an invalid regular expression in a join's WHERE is `2201B` over empty tables (read while planning); a LIKE pattern
ending in a lone backslash is `22025` only at a row it is computed for. `~*` under `lc_ctype 'C'` folds ASCII letters only; a bracket matches a letter
of either case; `[[:lower:]]` and `[[:upper:]]` both become `alpha`. `repeat(text, integer)`: a count of 0 or less is the empty text, a null is null,
a `bigint` count and `repeat(1, 2)` are `42883`, past 1 GB `54000`.

**1. A correlated EXISTS or `in` whose correlation is no equality of columns (choice: its inner rows written into the statement, after a nested
loop that finds any error).** Where 6ci does not take an `exists (...)` and 6ck does not take an `x [not] in (select ...)` (`src/spell.cho`):

- *The shape.* `select <items> from T [[as] a] where C`: one table (stored, temporary or of the room), nothing after its WHERE; for `in`, one item
  `y` naming `T` alone and `x` a column. Its *frame* (the SELECT, UPDATE or DELETE whose clause holds it) reads **one table**.
- *Parts.* `C` is cut at its ANDs; a conjunct over `T` alone is *own*, any other a *correlation*. A correlation's columns of `T` are *inner columns*,
  at most 16.
- *Rows.* `R` = `select distinct <inner columns> from T`; `D` = the same `where <own>` (with `y` for `in`). Each at most **64 rows**; past that a write
  is refused `engine-too-big`, a SELECT is left to 6do's room.
- *The probe.* Each correlation, its inner columns written as each row of `R`'s values, is computed over every row of the frame's table
  (`select count((c')), ... from <frame's FROM>`, parts of at most 4 KiB and 200 items). An error refuses the statement `engine-order-dependent`:
  PostgreSQL computes a correlation only for the pairs its plan meets, and the probe computes them all, so if none raises no plan raises.
- *The place.* EXISTS: `(<d1> or <d2> ...)` over `D`'s rows, each `(coalesce((c1j), false) and ...)`, `(false)` for no row. `in`: each `<dj>` also
  `and (x) = <yj>`, `not` before it for NOT IN. Exact: EXISTS is never null, and `in` keeps PostgreSQL's three values.
- *Where*: anywhere a value stands in the frame (WHERE, items, ORDER BY, SET, RETURNING; `subq.value_place` reads ORDER BY for every text form). A
  frame of a join or a comma is refused `subquery`.
- *Order of the forms*: 6ci, then this, then 6do's room for a SELECT. `spell` declines a subquery with another SELECT inside it, an uncast parameter,
  and an inner table past 64 rows in a SELECT.
- An own conjunct that raises: `engine-order-dependent`. `R`, `D` and the probes are reads of `T` and of the frame's table, held to the token and
  recorded (6co). Cost: each correlation for every row of the frame's table times `R`'s rows (at most 64).

**2. A pattern, `substr` and `repeat` are quiet in a join (choice; 6k's list).** `~`, `!~`, `~*`, `!~*` with a string literal of 6by's subset;
`like`, `ilike` and their NOT with a literal not ending in a lone backslash; `substr(x, <any quiet start>[, <integer literal not below 0>])` (no start
raises in PostgreSQL 16.15, measured); `repeat`. A pattern that is a column, a parameter, a cast or an expression, and a `substr` count that is not
such a literal, stay not quiet (`engine-unsupported` in a join).

**3. `~*` and `!~*` (choice).** PostgreSQL's `texticregexeq` and `texticregexne`: parsed as `~`, the pattern 6by's subset, a character or bracket
taking the same ASCII letter in the other case; letters beyond ASCII keep their case. `lex.op_text` writes both back (`parse.render`).

**4. `repeat(text, integer)` (choice).** PostgreSQL's; a result past the evaluator's arena (256 KiB less what the statement uses) is `engine-too-big`.

**Also held to PostgreSQL** (C274): a subquery's WHERE with an OR at its own depth is one conjunct (`subq.conjuncts`); an EXISTS of an aggregate is
refused `subquery` by 6ci and 6do (`subq.no_row_over_none`); `substr` with an end at or before 1 is the empty text (`bytefn.substr_at`, C228; three
expressions in `tests/bytefn_check.py`).

**Measured.** `ENGINE_CHECK_ONLY=nested PG_E2E_PORT=5594 python3 tests/engine_check.py build/enginecheck` (lists in `tests/engine_nested.py`): 93
statements as PostgreSQL 16.15 answers them (61 rows, 18 changes, 16 facts, 12 DDL, 2 errors), 16 refused on purpose beside PostgreSQL's answer;
`nest_long` 37 forms (25 answered, 5 `engine-too-big`, 3 `engine-unsupported`, 4 `subquery`; none `engine-malformed`). `tests/regex_check.py`: 456
patterns with all four operators, 56 in a WHERE and a left join's ON. `tests/engine_corr.py` passes (the temporary-table transaction by both
protocols). Mutants: 39 `nest:` and 3 `nestrx:`, all killed; the parser's `parse` group, 76, all killed.

**Open.** A correlated scalar subquery whose correlation is no key; a subquery over a join, or with GROUP BY, ORDER BY, LIMIT or UNION; a frame of
more than one table; an `in` whose left side is no column; an inner table past 64 rows in a write; an EXISTS of an aggregate; `is [not] distinct
from`; in a join, a cast from a text, `chr`, `decode`, `to_char`, `split_part` with a field that is no literal, arithmetic, a pattern or `substr`
count that is a column or a parameter.

## 6dt. A read-only catalogue: `information_schema.tables` and `information_schema.columns`

**Why.** A client's tests ask the database about its own schema. Names below are this repository's own (`gadget`, `widget_part`), measured with
`build/enginecheck` beside PostgreSQL 16.15 (`sh scripts/pg_throwaway.sh start 5594`, `encoding 'UTF8' lc_collate 'C' lc_ctype 'C'`, as superuser).

*PostgreSQL 16.15, measured:* `information_schema.tables` lists the tables of `public` and 209 of PostgreSQL's own (140 in `pg_catalog`, 69 in
`information_schema`); `columns` 2,055 of PostgreSQL's own (1,166 distinct names). No sequence or index is a row; a temporary table is a row of
`pg_temp_N`. `is_nullable` is `NO` for NOT NULL, a key's column, a `serial` and an identity; `data_type` and `udt_name` are PostgreSQL's names; the
integers' `numeric_precision` 64, 32, 16; `column_default` is `pg_get_expr`'s text, which depends on how the default was written (`5` or `'5'::bigint`
for a `bigint`). The columns are of `sql_identifier` (sent as `name`, 19), `character_data` and `yes_or_no` (`character varying`, 1043) and
`cardinal_number` (`integer`). Writes are `55000` (INSERT, UPDATE, DELETE) and `42809` (TRUNCATE, DROP TABLE, ALTER TABLE).

**1. Two views computed into the room (choice).** `information_schema.tables` and `.columns` (any case, quoted or not) where a table is read are
computed in `prepare` (`src/isch.cho`, in `front.body` after FILTER and before the names) into a room table, written `"#dN" <alias>`. So they are read
wherever 6dr's series is: a SELECT, a join, a derived table, `in`, EXISTS, a CTE, a UNION's part, a temporary table made by a SELECT. One row for
each table of the branch and each of its columns, `table_schema` `public`. Built: 10 columns of `tables`, 38 of `columns` (a definition of 722
bytes); not the `..._catalog` columns (the engine has no database name; `current_database()` is refused). Where the engine cannot know a value
(`column_default` of an identity, or where it depends on how the default was written; `is_identity` and `identity_*` of an identity;
`generation_expression`), the room holds a null and the view is marked as not knowing it.
- *Refused `catalog-column`*: a statement that names a column not built, or one the view does not know for a row it holds (whichever view comes
  after it); a `*` or `alias.*` among the items of a frame that reads a view directly.

**2. PostgreSQL's own rows (choice: answered only where none can reach the answer).** `src/pgnames.cho` holds PostgreSQL 16.15's 209 relations and
2,055 columns (written by `tools/gen_pgnames.py`, whose `--check` holds it to a server). For each view read, the frame's WHERE is cut at its ANDs; a
conjunct is *usable* if it names only `table_schema`, `table_name` or `column_name` and no subquery. The probe, `select count(*) from "#dP" <alias>
where (<usable conjuncts>)` over PostgreSQL's rows, must be 0; else, with no usable conjunct, or if the probe raises, the statement is refused
`catalog-system`. A view in a frame with an outer join, or where no SELECT holds it, is `catalog-system` too.

**3. Types (choice).** `name` (18 in the room, sent as 19, `typlen` 64) and `character varying` (sent as 1043), never a stored table's
(`tables.entry_ok`); `cardinal_number` columns are `integer`; a value of either is a text to every operator. An item that is the column keeps its
type, through a derived or temporary table. `coalesce`, `nullif`, `greatest`, `least` of one, and a CASE one of whose results is one, are
`catalog-type`. An `in`'s list of one is
answered, compared as texts; a scalar subquery of one is `subquery`, `insert ... select` `engine-unsupported`, a UNION with a text `cannot-lower`. A
parameter of no type compared with such a column, which PostgreSQL types `name` (19), is not typed by the server: its Describe is refused
`untyped-parameter` (6ey); one declared `text` or `varchar` is described as declared.

**4, 5. Refused.** `catalog-temporary`: a view read while the connection holds a temporary table (PostgreSQL lists it under its backend's schema).
`catalog-relation`: any other relation of `information_schema`, and any of `pg_catalog` but the four 6ee computes and 6ef's `pg_attribute`, qualified or by one of its 140
names bare where a table is read.
`catalog-write`: an INSERT, UPDATE, DELETE, TRUNCATE, DROP TABLE or ALTER TABLE of either schema's relations (in `front.rewrite`).

**6. Recorded (choice).** In `prepare` (not AS OF nor in a failed transaction). A statement that reads only views is recorded as reading no stored
table (`vtab.shape`). *Open*: a token that may read only some tables does not hide the others' names from the catalogue.

**7. A pattern of branches (choice).** An alternation at the top of a pattern is read as PostgreSQL reads it, binding least: any branch of 6by's
subset, each with its own anchors, every branch compiled whatever the row (`regex.search`, `regex.check`). `|` inside brackets or after `\` is a
character; an empty branch and an alternation in a group are refused. Held by `tests/regex_check.py` (a quarter of its random patterns of branches;
`a|`, `|a`, `a||b`, `a|(b)` refused).

**8. The work of a join's nested loop (choice).** The loop counts its work from 0 for each statement: for each row bound of a table after the first,
2 and a quarter of its bytes; for each set of rows the WHERE is computed over, half the statement's bytes. Past 2^28 the statement is refused
`engine-too-big` (`src/keyjoin.cho` `max_work`, with 6dx's search counted against it). Measured through the server: three or four derived tables of
303 rows joined by a comma refused in 2.2 and 2.7 s; 3, 4 and 8 views of 301 rows in 3.3 to 4.8 s. The test program holds the long forms to 120 s.

**Measured.** `ENGINE_CHECK_ONLY=catalog PG_E2E_PORT=5594 python3 tests/engine_check.py build/enginecheck` (lists in `tests/engine_catalog.py`):
lists `main` 102, `marks` 11, `known` 2, `bigd` 3, `worded` 2, `empty` 3 (18 `agree-ddl`, 58 `agree-rows`, 5 `agree-changes`, 3 `agree-facts`), and 46 refused on purpose beside PostgreSQL's answer (13
`catalog-column`, 10 `catalog-system`, 7 `catalog-write`, 7 `catalog-relation`, 4 `catalog-type`, 1 `catalog-temporary`, 1 `subquery`, 1
`cannot-lower`, 1 `unknown-column`); `cat_long` 350 forms (338 answered, 7 `engine-too-big`, 2 `cannot-lower`, 2 `subquery`, 1 `catalog-system`; none
`engine-malformed`). `tests/engine_corr.py`: 16 statements with PostgreSQL's rows and types, 6 refused with their tags, the Describe, the 350 forms
by both protocols. `tests/regex_check.py`, seeds 1 and 2: 266 patterns as PostgreSQL's, 36 outside the subset refused. Histories: no statement moves.
Mutants: 62 `cat:`, 6 `regex:`, 1 `catw:`, all killed.

**Open.** The `..._catalog` columns, `current_database()`, `current_schema()`, `pg_typeof`; `column_default` where it depends on how a default was
written; an identity's columns; `generation_expression`; a temporary table's rows; PostgreSQL's own rows; every other view and relation of the
catalogue; the type of a parameter of no type compared with a view's column (its Describe refused, 6ey); a join method but the nested loop and 6dx's search by key.

## 6du. Erasure a client can rely on: a server whose DELETEs and UPDATEs erase

**Why.** A client erases a person as one transaction of ordinary statements: DELETEs across tables and UPDATEs that set columns to null. Without the
mode a value deleted or written over stays readable in the page file (measured through `build/engine` with invented names: after `begin; delete
...; update ... set owner = null, note = null ...; commit`, the deleted key 19 times, after 30 more commits 169). `cancho_erase` cannot serve this
client: it is a statement of its own outside a transaction (`erase-in-transaction`) and names one row by a key.

**Where a deleted or overwritten value is after its commit** (read: `src/exec.cho` `remember`, `src/execw.cho` `erase`, `src/pstore.cho`
`sweep`, `purge`, `src/largex.cho`, `src/temp.cho`, `src/facts.cho`, `src/enginerun.cho`): (1) the history (6n), under the transaction's number and
by key (6bi), most of the copies; (2) old pages until a sweep or purge zeroes them (6aw, 6bh); (3) the older superblock's state (6bf); (4) bounds in
internal pages (6bc), including index entries of up to 24 bytes of a value (6bo); (5) large values' parts (6dh); (6) free pages, zeroed when freed by
a sweep or purge, or by the next erase; (7) a temporary table, in memory only; (8) the commit's record and facts, which hold no value (salted hashes
whose salts go with the row; statements' records hold a hash of the constants); (9) nothing else but what the export tool is asked to write.

**What was weighed** (choices). Every DELETE and UPDATE erasing by default: refused, since `AS OF`, a merge's base and replay are made of the
history. **Built: a mode of the server**, `deletes=erase` on its command line: every statement that writes over or removes a row erases that row's
past, and every commit that did so is made twice and purged before it is answered; no client change. Not built: an `erase` form inside a transaction
(a rewrite of the client, and syntax PostgreSQL refuses); `set local cancho.erase = on` for one transaction (PostgreSQL takes it as a placeholder),
**the next step if the mode's cost or its loss of the past is too much for a database**: the mechanism is the same, only the switch differs.

**Design.**

1. *Noted when written.* In the mode, each row `exec.row_put` writes over (UPDATE, `on conflict do update`, a cascade's `set null`) and each row
   `exec.row_del` removes (DELETE, cascade, TRUNCATE, DROP TABLE) is noted (`exec.wipe_note`): its table, its key, and each built index's entry of it
   (`index.note`). An insert is not noted, nor a row `alter table ... add column` writes again.
2. *Erased when the statement ends* (`src/wipe.cho`, called by `drive.run` before `largex.settle`). For each note, on the tree the statement left:
   the index entries are scrubbed from internal pages; every history entry of the key, the transaction's own included, is removed with its by-key
   entry, scrubbed, with its version's index entries scrubbed and its large values given to `largex.settle` (`exec.lose_row`); the key is scrubbed if
   the row is gone. Per statement, not at the commit, so that a row written twice in one transaction leaves no middle version. A rollback throws the
   transaction's tree away and leaves rows and past as they were.
3. *`AS OF`* then finds a deleted row in no earlier state and an updated row, as of any earlier commit, as it is now (as `cancho_erase` does, 6o).
4. *Committed as an erase is* (6bf, 6bh; `serve.wipe_bar`, `st[30]`): a transaction that noted a row, or such a statement outside one, commits twice
   so that both superblocks name the state without the values, and the garbage is purged (or the file swept with no base) before the client is
   answered. Others commit as before.
5. *Refused*: while the file has more than one branch, `erase-branches` (55000); while a transaction beside the others is open, or when it is one,
   `erase-beside-transaction` (25001); each rolled back and told at the COMMIT. A tree whose history is not all findable by key (before 6bi):
   `erase-unindexed` (0A000). More notes than the room holds (2 MiB): `engine-too-big`. A merge that writes over a row is not refused (its writes are
   its own; a merge of 4,000 rows commits, one of 6,000 or more is refused `commit-too-large`, `54000`, with the mode or without).
6. *A start* (every server, `serve.start_clean`): sweeps, commits once so both superblocks name the current tree, and sweeps again, so nothing of the
   state before a crash is kept (for `cancho_erase` too). The second sweep's time is not measured.

**Limits.** A copy of the file made before the erasure (`cp`, `logexport ... pages`, a backup) holds the values. The disk under the file system is not
this program's. The server's memory is not wiped. Values that a rolled-back transaction wrote stay in free pages until the next commit that erases
(measured: 15 to 31 a seed after a rollback, none after the next erasing commit). A merge keeps the past of what it writes. A file with a fork
refuses every erasure until the branch is gone. Without the mode nothing changes.

**Measured** (`PG_E2E_PORT=5541 python3 tests/engine_wipe.py build/engine build/enginecheck 600 SEED`, seeds 1 to 6, beside PostgreSQL 16.15):

- *The differential*: per seed 50 to 56 erasing transactions committed and 12 to 14 rolled back, 988 to 1,052 statements, every answer and table
  PostgreSQL's (conditions, a cascade, a `set null`, `on conflict do update`, rows put in and removed in one transaction, a third sent as one Query).
- *The file*: after each committed erasure, 13,899 to 16,747 searches a seed (whole, the first 12 bytes, a middle piece of texts of 20 to 60 kB) for
  every value no row holds: none found; every value a row holds found. The six outputs of the export tool (`log`, `facts`, `tokens`, `stmts`,
  `live`, `pages`): none.
- *Indexes*: 1,500 rows of two indexes written over, 1,500 put in and written over in one transaction, half of 1,500 text keys deleted: none of the
  11,250 values in the file (with past index entries not scrubbed, a mutant, 62 found; with the history's keys not scrubbed, 115).
- *AS OF*, TRUNCATE, DROP TABLE, a DELETE outside a transaction, the refusals, and the mode off (all six values left: the gate can fail), as above.
- *A crash*: the fsync shim of 6bm failed each of 16 syncs in turn; after a start, either the erasure is there and none of its values, or it is not
  and the rows are as before.
- *Cost* (`python3 scripts/measure_wipe.py build/engine 300 ROWS`, one machine of 4 processors, 2,000 and 20,000 rows, each its own commit, no
  `check-purge`): an insert 1.3 to 1.6 ms either way; an UPDATE of one row 1.2 to 1.6 ms without the mode, 2.6 to 3.4 ms with it; an erasure as a
  client makes one (BEGIN, DELETE, UPDATE to null, COMMIT) 2.5 to 2.9 ms without, 3.6 to 4.4 ms with; the file 11.5 MB against 13.7 MB, 34 MB against
  38.7 MB. So the mode is offered to a database written over mostly to erase.
- *Mutants* (`MUTANT_ONLY=erase2: python3 tests/mutants.py wire ...`, judged by `tests/engine_wipe.py`): 24, all killed; `erase2: an erase notes its
  own rows` retired as equivalent (`bigmerge`, a merge of 4,000 rows under the mode, is in the test). The older mutants of `src/serve.cho` and the
  engine's group are left to CI's shards.

**Measured with the sibling** (counts only): its end-to-end check passes 1,599 of 1,599 with `deletes=erase`, and its feature scripts give the same
counts as without the mode. After its erasure check, 4 distinctive values of the accounts it erases are found 0 times in the page file with the mode
and 135 times without it (`grep -a -c -F` on the file); a value of an account it does not erase is found in both.

## 6dv. Real root keys and login tokens: `build/keys`

**Why.** The server takes a root's public key and lets in a connection whose password is a token signed under it (6at), and reads the root's list of
revoked tokens (6bd). `tools/mint.py`'s keys derive from fixed strings, known to anyone who reads this repository. `build/keys` makes a root from the
system's randomness, mints and revokes, with nothing but the programs this repository builds.

**What the server takes** (read). *The root's public key*: a file of 64 lowercase hex digits and at most a newline (`src/enginerun.cho` `hex_of`).
*The password*: `base64url(token || seed of the token's last key)`, no padding (`src/login.cho`); a token is `u32 count` and blocks of `principal (32)
|| branch || effects || expiry (u64 ms) || next_key (32) || signature (64)`, each signed by the previous block's `next_key` (`docs/spec/token.md`
section 1). Kinds `0` read, `1` write, `2` ddl, `3` call, `4` nondet. *The revocation list*: `CHODBRV1` and entries of 104 bytes (a token's id, a
`since`, the root's signature), at most 256; a list that does not check stops every login (`src/revoke.cho` `load`). The server reads it again when
its size changes, through the file it opened, so a list is added to in place, never replaced by a rename.

**The tool (choice).** `proxy/keys.cho`, built by `scripts/check.sh` as `build/keys` from `src/commit.cho`, `src/build.cho`, cancho-token's `src/token.cho`,
`src/login.cho`, `src/revoke.cho` (the token made by the modules that check it; `std.ed25519`, `std.crypto`; no Python). Its authority is pinned in
`tests/authority.sh` (`args clock dir_read dir_write err_write file_read file_write fs_read("") io_write`: no network, heap, signal, program or
foreign code).

```
keys root PRIVATE PUBLIC
keys mint (--key PRIVATE | --from PASSWORDFILE) --grants KIND:TARGET[,KIND:TARGET...] (--expires-in SECONDS | --expires-at MS | --no-expiry)
          [--database PATTERN] [--principal HEX] [--out FILE]
keys revoke --key PRIVATE --list FILE (--id HEX | --password-file FILE) [--since MS]
```

1. *`root`*: 32 bytes of `/dev/urandom` are the seed. PRIVATE (the seed in hex) is created with mode 0600 and never over a file that exists
   (`O_CREAT|O_EXCL|O_NOFOLLOW`, the mode given at creation); PUBLIC 0644, the server's form. Both synced with their directories; a second `root`
   over either is `keys-exists`.
2. *Reading a private key*: the permission bits first (`dir_mode`, not following a link); any bit for group or others is `keys-key-mode` and the
   file is not opened (a link reads as `0o777`). Then 64 lowercase hex digits (`keys-key-unreadable`).
3. *`mint`*: a fresh seed is the token's last key, its seed the password's last 32 bytes. Grants: `read`, `write`, `ddl`, `call`, `nondet` (or `r`,
   `w`, `d`, `c`, `n`), a colon and a pattern, sorted into the specification's order; a duplicate, an unknown kind, a target outside 1 to 127 bytes,
   more than 32: `keys-bad-grant`. Expiry: one of the three must be given (none or two `keys-usage`); one not after now `keys-expiry-past`; not a
   number or past 100 years `keys-bad-expiry`. Database: `main` if not given, a pattern of 1 to 63 bytes. Principal: 64 hex digits
   (`keys-bad-principal`), 32 zero bytes if none. The password and a newline go to standard output, or with `--out` to a file made new with mode
   0600; the token's id goes to standard error.
4. *`mint --from PASSWORDFILE`*: the token is extended by one block signed by its last key (it can only narrow, section 5), so the root can be kept
   offline and daily tokens minted from an issuing key. A password that does not decode or whose seed is not its last key's: `keys-bad-password`.
5. *`revoke`*: every entry of the list is checked under the root's public key with `revoke.load` (`keys-revocations-unreadable`, nothing written); at
   256 entries `keys-revocations-full`. The entry is `--id` (any prefix's id) or a password file's whole token's id; `since` now unless given. It is
   appended with one write (an empty or absent file gets the magic in the same write; `dir_open_append` creates it) and synced. Revoking an issuing
   token revokes every token minted from it (`revoke.hit`).
6. *Refusals*: one line, `keys: refused <tag>: <why>`, status 1; a command line it does not take `keys-usage`, status 2. Nothing is written by a
   refused command; buffers are bounded (a password file of 8 KiB, 256 entries).

**Measured** (`python3 tests/engine_keys.py build/engine build/enginecheck`, 30 checks, about 10 s; 369 runs of the tool, 74 refused: 54 with a tag
and status 1, 20 `keys-usage`):

- *Roots*: two runs, two seeds, each public key checked by Python's `cryptography`; 0600 and 0644; `keys-exists` leaves both files as they were.
- *Logins*: grants held (`read:*,read:t1` refused an insert `42501 effect-denied`; `w:t1,r:t1x,r:t1` writes `t1`, refused `t2`; `read:*,write:*`
  refused a table made), through psql 16 in clear and with `sslmode=verify-full`, psycopg 3 and psycopg2, the test's client in clear and through
  `ssl`, and the sidecar with `mint --out`'s file; the kinds 35 statements need beyond `read`, `write` and `ddl` (6fh 2).
- *Refused at login*: `--expires-in 1` let in, then `28P01 login-expired`; another root or a byte of principal or signature `login-bad-signature`; a
  byte of the seed `login-bad-proof`; another database `3D000 login-branch-denied`; revoked, the open connection told `28P01 token-revoked` and the
  token refused `login-revoked`; tokens minted `--from` a revoked issuing token refused.
- *Refused by the tool*: a key of mode 0640, 0604, 0660, 0602, a link, a `--from` password of 0644 (`keys-key-mode`); bad keys, grants, expiries,
  principals, databases, ids, times, password files and lists, each with its tag and nothing written; a list filled to 256, then
  `keys-revocations-full`.
- *The private keys* (hex in both cases, raw, base64url) are in none of the 60 other files the test leaves and none of the 379 outputs.
- *The verifiers*: `ok ... level=2+ir` for `tools/verify.py`, `build/verify` and `build/verify-go` under the tool's PUBLIC (9 commits); `reject
  rule=token-bad-signature` under another root.
- *Cost*: 50 `mint`s take 0.08 to 0.1 s.
- *Mutants* (`python3 tests/mutants.py keys $(which cancho)`, shard `mutants-k`, judged by `tests/engine_keys.py`): 63, all killed.

**Lengths** (the password without its newline; they follow from the encoding):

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

A block costs 142 bytes and its database and grants (three bytes and the target each); the password is four characters for three bytes of the token
and its 32-byte seed. A token for `main` fits 255 with two grants of `*` and no more; one from an issuing key never does.

The server takes an empty revocation list and the verifiers refuse it (`revocations-truncated`: `docs/spec/token.md` section 4 asks for the magic);
the tool writes the magic with the first entry, and the README makes a list with it (`printf CHODBRV1 > revoked`).

**Measured with the sibling** (counts only): a root made by `keys root` and a token of all five kinds on `*`, database `main` (270 characters), log
its client in, and its end-to-end check passes 1,599 of 1,599. A token of `read:*,write:*,ddl:*,nondet:*` (264) is refused `effect-denied` at its
first migration (it needs `call`). Its client takes 270 characters; the 255 limit is `cancho-hooks`'s.

**Open.** *Rotating the root*: the server takes one root, read once at start, so a new root means a restart and new tokens; an issuing key below
the root rotates with the server running (`--from`, revoked by its token's id). A login by a key the agent made and kept (`--holder`, 6de). A shorter
presentation for clients limited to 255 characters. A name for a principal. The root's seed stays in the tool's memory until it ends, not overwritten.

## 6dw. An `in` subquery of more than a few dozen rows: a UNION in the room, and a join's first table filtered first

**Why.** A client's SELECT of this shape, written over tables of this repository's own, was answered only while its subquery gave 48 values or
fewer:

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

An uncorrelated `in`'s values are computed by the pass and written as constants (6ck, 6cy), at most 48 in a SELECT (`text_values`, 6do 3); past
them 6do's rewrite joins the subquery as a room, which took a UNION only in an EXISTS. Inside a part, a self-join was 6k's nested loop over every
pair of rows before the WHERE, refused past 2^28 of work from about 1,750 rows.

**1. An `in` of a UNION, not correlated, joined as a room (choice; `corr.in_union`).** `x [not] in (S1 union [all] S2 ...)` (up to 16 parts) whose
parts name nothing of the statement around them is one room computed from one SELECT, the parts written again and joined by UNION: `select distinct
(y1) as "#k", true as "#m" from <F1> where (<W1>) union select distinct (y2) ...`. Its nulls are taken out (`vtab.drop_nulls`), keeping it sorted and
keyed, and two facts of the statement are kept: whether a null was among the values, and whether any value was. The place is `(case when
"#dA"."#m" is not null then true when <c> then null::boolean else false end)`, `not` before it for NOT IN, `<c>` a constant: `true` when a null was
among the values, `((x) is null)` when values were and none null, `false` when there was none. Exact (6eb 2): `in` asks only whether a value is
among the parts' values and whether a null is, so UNION and UNION ALL answer alike. The room's UNION is `derived.compute`'s (integers of two widths
widened). A part is taken in 6do's form of one SELECT: one item, DISTINCT or not, no aggregate, a FROM without a comma, a WHERE, nothing after it.
The left side is a column or a parameter (`left_side`); a cast column, `p.id::bigint`, makes an ON that is not quiet and is `engine-unsupported`; a
cast parameter is answered. The pass runs every part first, so a part that raises is refused `subquery`, as an `in` of one SELECT that raises is.

**2. A join's first table filtered by its own conditions first (choice).** In 6k's nested loop (`via.lead_calm`, `lead_list`, `first_only`,
`lead_pass`; `execs.join_load`, `rows_next`), a row of the first table is dropped at once when a conjunct of the WHERE naming only that table is not
true for it, before any later table is bound. Only where the whole WHERE is quiet (so no error is found or missed) and only for the first table
(which no inner or left join fills with nulls). At most 5 such conjuncts (`pos`, `p_tab() + 2` and `+ 3` to `+ 7`); the WHERE is still computed whole
for each set of rows. A dropped row costs no work, so the self-join above is linear.

**3. Past the bounds: `engine-too-big`, not `subquery` (choice).** Where the pass's values pass the text's bound (48 for a SELECT, 63 for another
statement) or the list's 16 KiB, or a part is too big to run, the pass refuses `engine-too-big` (`derived.refuse`); a SELECT still tries 6do's
rewrite first. A write's `in` past 63 values, or past 16 KiB of its list, is `engine-too-big`.

**4. A CASE is quiet when its parts are (choice).** A CASE raises nothing of its own, and `quiet` walks all its nodes; so the WHERE of a frame
joined to the rooms is quiet wherever its own conditions are, a LEFT JOIN beside the rooms is taken as any join, and a CASE in any join's WHERE or
ON is taken. A stored table joined by its key is searched (6dx).

**Measured.** `ENGINE_CHECK_ONLY=insub PG_E2E_PORT=5594 python3 tests/engine_check.py build/enginecheck` (lists in `tests/engine_insub.py`, tables
of 0 to 3,000 rows with nulls and duplicates; the shape with and without its NOT EXISTS, beside a LEFT JOIN, `in` and `not in`, parameters): 200
statements as PostgreSQL 16.15 answers them, none refused; 18 refused on purpose beside PostgreSQL's answer (a WHERE that can raise beside a LEFT
JOIN and a CASE with a division among them); 5 forms past the room (a part of 200,000 rows answered, 270,003 refused `engine-too-big`).
`tests/engine_corr.py`: the shape at 70 and 3,000 rows by both protocols, beside a LEFT JOIN with the literals as parameters, a `not in` with
parameters, a DELETE past 63 values refused `engine-too-big`. The cost of the shape, alone and beside a LEFT JOIN, is 6eb's (`scripts/measure_keyjoin.py`).
Mutants: `insub:`, judged by `ENGINE_CHECK_ONLY=insub`, each killed or retired as equivalent with its reason in `tests/mutants.py`.

**Measured with the sibling** (counts only, 6bx): of five checks of one of its feature scripts, four pass and the fifth, which this slice does not
aim at, fails (162 pass, 1 fails); its engine check is 1,599 of 1,599.

**Open.** A write's `in` past 63 values (a write has no room); a correlated part, or a part with GROUP BY, HAVING, an aggregate, ORDER BY or LIMIT,
past 48 values; a cast column as the left side; a condition of a later table computed before the tables after it.

## 6dx. A joined table searched by its key

*Each statement is a choice (marked), a read (with the file), or measured (with its command), or open.*

**Why.** The nested loop reads every table after the first into memory once (`src/execs.cho` `join_load`: `jbuf`, `jix`, 16 MiB and 262,144 rows,
past which `engine-too-big`) and, for each set of rows bound before it, binds each of its rows in turn (`rows_next`). Without a search a join of N rows
to M costs N x M, and past 6dt's 2^28 of work it is refused `engine-too-big` (at 2737659 a LEFT JOIN by the key alone: 3,031.8 ms at 7,000 rows,
refused at 10,000).

**1. Which tables, by which key (choice).** For each stored table *j* after the first (a derived table or a table of the room is read as 6dj and 6do
say), a *key* is up to 4 conjuncts `c = x`, either way round, `c` a column of *j* and `x` an expression of the tables before *j* only (or a constant
or a parameter), taken from *j*'s own ON always (6k requires every ON to be quiet), and from the WHERE only where it is quiet (`calm`, 6dw 2) and *j*
is not left joined (a left join's row of nulls depends on the ON alone). A column is taken only if it is an integer of any width (one 64-bit value,
D-M3-5) or `text` (byte by byte, the C collation, D-M3-5, Q4), indexed or not; a column named twice keeps its first conjunct. No stored table can have a
`bytea` column (refused `unknown-type`), so there is no `bytea` key. A key whose columns' longest texts take more than 32 KiB together is not taken.

**Why this changes no answer (read, `rows_next`).** The loop binds a row of *j* only when its ON is true, and an ON holding `c = x` is false or null for
a row whose `c` is not `x`; so the rows the search tries are a superset of those bound, in the same order, and the answer and its order are the same.
The ON being quiet, no row left untried hides an error; the same holds of a quiet WHERE's conjunct, not of one beside a left join.

**2. The method: the rows in memory sorted by the key, searched by halving (choice).** Each table with a key has its part of `jix` sorted by the key's
columns (a stable merge sort in `idx2` and `gix`, nulls last; nothing to sort when the rows are already in that order, as for a primary key). Each time
the loop comes to *j*, the values of `x` are encoded as a row stores them (`exec.enc`) and two halvings find the rows of that key, which alone are given
to the loop (as 6do gives a room's). M log M once, then N log M. Not the B-tree: the rows are in memory already, and an index has no history for AS OF
(6bo). Not a hash join: memory the 16 MiB bound would have to count, and code of its own; at 262,144 rows log M is at most 18.

**3. What does not change (read).** Nulls never match. Integers of the three widths compare as one value (`eval.unify`); `'n1'`, `'n1 '` and `'N1'`
are three keys. An untyped literal or parameter takes the column's type (`src/eval.cho` `meet`); a value that cannot be one tries no row. `text =
bigint` in an ON is answered with PostgreSQL's 42883 before any row. A join whose ON or WHERE can raise is refused as before.

**4. The work (choice).** 6dt 8's count, for the rows tried (2 and a quarter of a row's bytes for each row bound, half the statement's bytes for each set
the WHERE is computed over) and 2 a halving step; past 2^28 `engine-too-big`. **Where:** `src/keyjoin.cho` (`plan`, `take`, `take_all`, `order_rows`,
`merge_pass`, `enter`, `cmp_val`, `max_work`), called from `probe.enter`, `via.where_static` and `via.lead_calm`; plans in `pos` from 3700.

**Measured.** `ENGINE_CHECK_ONLY=keyjoin PG_E2E_PORT=5595 python3 tests/engine_check.py build/enginecheck` (lists in `tests/engine_keyjoin.py`, run by
`scripts/check.sh`): 194 statements as PostgreSQL 16.15 answers them, none refused, the first table cut at 0 to 100,000 rows; 5 refused on purpose
(an ON or WHERE that can raise, `engine-unsupported`; a join with no key past 2^28, `engine-too-big`). The cost (`PG_E2E_PORT=5595 python3
scripts/measure_keyjoin.py build/enginecheck`, at 4c80490; best of three, the engine's process time less an empty run's; ms, engine / PostgreSQL 16.15;
every answer PostgreSQL's):

| N | lplain | inner | comma | three | plainix | noindex |
|---|---|---|---|---|---|---|
| 5,000 | 21.0 / 1.5 | 20.2 / 1.3 | 20.1 / 0.8 | 49.5 / 1.5 | 42.2 / 1.6 | 19.5 / 1.0 |
| 20,000 | 86.3 / 5.2 | 95.7 / 2.6 | 82.7 / 2.4 | 195.2 / 8.9 | 133.0 / 5.7 | 82.0 / 2.7 |
| 100,000 | 497.3 / 31.7 | 474.9 / 13.8 | 467.5 / 13.1 | 1,252.3 / 35.4 | 904.5 / 31.7 | 556.0 / 14.1 |

(`lplain` a LEFT JOIN of `pal` to `look` by its key, counted; `inner` the inner join; `comma` `from pal p, look v where v.id = p.id`; `three` with
`crew` left joined by both columns of its key; `plainix` `seat` by a plain index of repeated values; `noindex` by a column of no index.) About linear,
5 to 6 microseconds a row for a key of one column, 15 to 40 times PostgreSQL's time. 6dw's shape (`left`) is measured in 6eb.

**Mutants.** `PG_E2E_PORT=5595 MUTANT_ONLY='keyjoin: ' python3 tests/mutants.py engine $(which cancho)`: 13 `keyjoin:`, all killed; four retired as
equivalent, each with its reason in `tests/mutants.py`.

**Open.** A derived table's, a CTE's or a temporary table's rows searched by a key; a `boolean`, a time or a `bytea` key; an equality inside an OR, or a
range, used to search; keys longer than 32 KiB together; the join order as written (a large first table and a small later one cost N log M, where
PostgreSQL may begin from the small one); the 16 MiB and 262,144 rows of the tables after the first.

## 6dy. M3j J5: the shadow run

*Each statement is a choice (marked), a read (with the file), measured (with its command), or open. It is 6s's J5 and section 5's gate 5 made
concrete.*

**What it is.** Before a database moves to the engine (section 7), the engine is given what PostgreSQL is given, its answers and committed rows are
compared with PostgreSQL's, and PostgreSQL's are served. The engine never reaches a client.

    client  <->  proxy  <->  PostgreSQL                  (what the client is sent is unchanged)
                   |  the tee: one loopback connection the comparator opens; the proxy never waits on it
                   v
              comparator (build/shadow)  <->  the engine's server (its child: build/engine ... places=64 shadow, page file in /dev/shm)
                   +--> PostgreSQL, a connection of its own (pg=): the load (J5e) and the images of each commit (J5c)

- *The proxy only copies* (J5a): with `shadow=PORT` it sends the comparator every client message, every byte it sends a client, each commit it put in
  the log, and each pairing and end; it parses and keeps nothing for the shadow and changes nothing it sends. The *tee-only proxy* (J5g) forwards an
  application's messages unchanged, for an application the guard refuses.
- *Not in the proxy*: the proxy is one thread; an engine statement in it would be time every client waits, and an engine that traps would take it down.
- *The engine's server, not a library*: J6 is that server answering clients, so replaying the client's own messages to it judges exactly what J6 would
  send (extended protocol, descriptions, tags), with no second copy of `src/serve.cho`'s handling.
- *The engine is given the client's text* (choice), not the guard's rendering: it is what J6 would be given. A difference can be the rendering's.
- *The page file is in `/dev/shm`* unless `pages=` names a directory (choice): writes cost a third (below), nothing needs to survive a crash, and it
  holds rows a client may since have erased in PostgreSQL. The price is memory as large as the database.
- *Writes given to PostgreSQL other than through the proxy* never reach the engine; they show in the images, or as `unknown-table`.

**Measured** (`PG_PORT=5597 python3 scripts/measure_shadow.py build/proxy build/engine 400`, at 55f2969; `fsync` on; 4 processors; three runs, the
lowest and highest median, ms):

| one client, median | point select | insert | update | txn (5) | scan of 1,000 rows |
|---|---|---|---|---|---|
| PostgreSQL directly | 0.06 to 0.08 | 0.06 to 0.29 | 0.07 to 1.77 | 0.36 to 2.41 | 0.13 to 0.21 |
| the proxy in front of it | 1.86 to 2.04 | 3.00 to 3.19 | 4.93 to 5.42 | 9.30 to 9.42 | 2.92 to 3.56 |
| the engine's server, page file on disk | 0.07 to 0.10 | 0.64 to 0.71 | 0.49 to 0.61 | 0.94 to 1.13 | 0.75 to 0.76 |
| the same, page file in `/dev/shm` | 0.07 to 0.10 | 0.18 to 0.27 | 0.21 to 0.23 | 0.58 to 0.73 | 0.73 to 0.76 |

On a mix of the five: the proxy 387 to 410 statements a second with 4 clients, the engine's server from one client 2,732 to 3,327 in `/dev/shm`, so a
comparator feeding it one statement at a time keeps up on this mix. Not on every statement: a join of 100,000 rows takes the engine 0.5 to 1.3 s (6dx),
and a workload of those grows the backlog until the run ends `shadow-overflow`; the report names the slow statements.

**1. How a run starts.** A *run* is one copy of the database in the engine, from a start to an end. With `pg=`, every run starts by a load of what
PostgreSQL holds (J5e; from an empty database, a load of no table). Without `pg=`, a run starts only if the log holds 0 commits and no client was paired
before, else `shadow-not-empty`. The load is exact because the tee starts between two steps of the proxy's loop, when no commit is half made, and the
proxy builds every commit itself (`src/commitpath.cho` `conclude`), reads included, so the log is a total order of every transaction that ran a
statement. A table the engine refuses cannot be loaded: `shadow-unloadable` with the tag. The history before the load is not the engine's.

**2. Units, order, alone and crossed (choice).** A *unit* is what one client sends from one `ReadyForQuery` of status `I` to the next: one transaction
with every message of it. The proxy sends the final `ReadyForQuery` only after `conclude`, so unit ends come in the log's order. Each unit is replayed on
its client's own engine connection, message by message, as soon as it ends; the engine never has two transactions open. Rolled-back units are replayed
too (a statement prepared by name outlives a rollback on both sides). A unit is *open* from its first `Query` or `Execute` to its end; it is **alone**
if no other client had a unit open meanwhile, else **crossed**, decided from the tee's order alone. An alone unit ran against exactly the state the
engine holds, so a difference is the engine's (or the rendering's): `engine-divergence`. A crossed unit may have seen a commit made while it was open,
which the serial order does not give: a difference in its answers is `shadow-crossed` (counted, the run goes on), in its images `shadow-crossed-images`
(the run ends).

**3. What is compared** (choice: the reference is the client's bytes, whoever made them):

| message | compared | not compared |
|---|---|---|
| `RowDescription` | count, names, type oids, format codes | table oid and column number, type length and modifier |
| `DataRow` | values' texts or nulls, as a multiset; the order where an `ORDER BY` allows | |
| `CommandComplete` | the tag, exactly | |
| `ErrorResponse` | that there is one, and its SQLSTATE | message and other fields |
| `ReadyForQuery` | the status | |
| `ParseComplete`, `BindComplete`, `CloseComplete`, `NoData`, `ParameterDescription`, `EmptyQueryResponse`, `PortalSuspended` | in its place; a description's types | |
| `NoticeResponse`, `ParameterStatus`, `NotificationResponse` | nothing | asynchronous or advice |

- *Rows*: each `DataRow`'s body hashed (SHA-256, in memory), the multisets compared as sorted lists of the first 7 bytes. The order is compared where
  the text has `order by` outside every parenthesis and each item is a column's place or exactly one output column's name: ties may come in any order;
  any other item is `shadow-order-unchecked`. Texts are cut into statements by the engine's lexer (`src/lex.cho`).
- *By count only*, counted `not-compared` with the reason: `LIMIT`, `OFFSET` or `FETCH` with no `ORDER BY` at its depth (`shadow-limit-unordered`); an
  unordered `string_agg`, `array_agg`, `json_agg`, `jsonb_agg`, `json_object_agg` or `jsonb_object_agg` (`shadow-agg-unordered`; unreachable today, the
  engine refuses each); a unit naming the clock with no recorded time (`shadow-clock`); a statement prepared in an earlier exchange or that does not lex
  (`shadow-text-unknown`); `DataRow`s past a unit's first 1 MiB (`shadow-answer-cut`). A statement with `as of` is not replayed (`shadow-as-of`).
- *The proxy's own answers* (an `ErrorResponse` with no routine field `R`: the proxy's errors go through `login.error_response`, which writes `S`, `V`,
  `C`, `M` only, and PostgreSQL 16's carry `R`) are not compared (`shadow-proxy-answered`); the engine is given, by the client's status: `E`, `select 1
  from cdb_shadow_absent` (refused `unknown-table`, which fails its transaction); `I` in a transaction, `rollback`; `T`, nothing (`begin` in a
  transaction, the proxy's `25001`, `shadow-proxy-own`). A commit the proxy failed, and part of an exchange it refused: J5d.
- *An engine refusal* (`0A000`, `cancho-db: refused <tag>`) of a statement PostgreSQL answered is the measure, not a divergence: `engine-refused` with
  the tag; the rest of the unit is sent and not compared (`shadow-after-refusal`). If the unit's **C** says it wrote, the run ends
  `engine-refused-write`. That flag is the proxy's two-phase flag, set for any statement that calls a function, reads included.
- *Reasons*: `outcome`, `sqlstate`, `tag`, `columns`, `rows`, `order`, `status`, `description`, `images`, `crash`.
- *A definition* has no facts; it is compared by its answer and by the statements after it (Q10).

**Images** (J5c). A commit's *image root* is SHA-256 of `cancho-db/shadow/images/v1`, a zero byte, and its net facts ordered by table name and then
SHA-256 of the plain key, each `kind:hex(table):hex(H(key)):hex(H(before)) or -:hex(H(after)) or -`, space-separated, `kind` 0 insert, 1 update, 2
delete, `H` SHA-256 with no salt, netted as `cdb.facts` nets, a fact with equal images dropped. Not the `changes` root, which each side's salts make
different (6ag). It catches a row stored otherwise in a column never read back. The unsalted hashes are payload (C135) and are never written.

**Nondeterminism.** Before a unit whose **C** carries a time (recorded `now()`, or, while a comparator is attached, the transaction's `now()` for every
commit that wrote, 6ea) the engine is sent `select cancho_shadow_clock(<microseconds>)` (counted `clocks`), and the unit is compared in full. Every
client's session zone must be `UTC` or `Etc/UTC` (read from the login relay's `ParameterStatus`), else the run ends `shadow-timezone`. `random()` and
the like are refused by the proxy's lowering (`src/lower.cho` `is_nondeterministic`). Sequences are loaded as counters (J5e).

**4. Cost: asynchronous, bounded, dropped rather than waited for.** The client is answered as with no shadow. The proxy's queue to the comparator is a
4 MiB ring; a record that does not fit closes the tee (`tee-overflow`); the proxy never waits, refuses or tells a client. The comparator holds unended
units in 64 MiB (past it `shadow-overflow`); a unit of more than 4 MiB of messages is not replayed (`shadow-unit-too-large` if it wrote, else counted).
An engine that does not answer within 30 s, or whose socket or process ends, is `engine-divergence reason=crash`.

**5. Ends, new runs, and what is logged.** At an end the engine is killed, its page file deleted, every held unit dropped.

| what happened | tag | the run | a new run |
|---|---|---|---|
| an alone unit's answer or images differ, or the engine died | `engine-divergence` with its reason | ends | only with `resync=all` (Q1) |
| the engine refused a statement of a unit PostgreSQL committed as a write | `engine-refused-write` with the tag | ends | yes |
| the engine refused a statement of a unit that wrote nothing | `engine-refused` with the tag | goes on | |
| a crossed unit's images differ | `shadow-crossed-images` | ends | yes |
| the store or ring overflowed, or the tee ended with a client paired; a unit too large | `shadow-overflow`, `shadow-unit-too-large` | ends | yes |
| an unseen client's write past the load (J5e) | `shadow-unseen-write` | ends | yes |
| a merge PostgreSQL committed (J5f) | `shadow-merge` | ends | yes |
| a client's zone not UTC | `shadow-timezone` | ends | yes |
| a stop signal; PostgreSQL lost | `shadow-stopped`, `shadow-pg` | ends | no |
| a table or definition that cannot be loaded | `shadow-unloadable <tag>` | does not start | at the next try |

A new run needs `pg=`; `resync=none|ends|all` (default `ends`: every end but `engine-divergence`) and `every=SECONDS` (0 to 86,400, default 600: at
most one load so often, since a load reads every table) decide when. Ending and loading again is the one way to the rows the engine missed that does
not depend on its coverage.

**What is logged: tags, SQLSTATEs, fingerprints, positions; never a value or a statement's text.** A divergence is one line on standard error:

    engine-divergence reason=sqlstate run=3 unit=1842 slot=5 at=2 fp=9c41e07a5d2b6f13 msg=E pg=23505 engine=23514 alone

`unit` the commit's index in the log (`-` for none), `slot` the client, `at` the statement's place in its unit, `msg` the message type where they differ,
`col` a column's number. The *fingerprint* is the first 8 bytes, in hexadecimal, of SHA-256 of `cancho-db/shadow/fp`, a zero byte and the statement's
tokens by the engine's lexer, a string or number as `?`: its shape, never its values. Not logged: a value, a row, a row count, a text, a parameter, an
unsalted hash, a hash of an answer.

**6. The report: gate 5's measure.** `shadow.counts`, rewritten whole every 10 s, after a quiet second of the tee, and at the end (its first line also on
standard error then): units, alone, crossed, statements, compared, agreed, divergent, the measure (per mille); `engine-refused` by tag (up to 32,
`<tag>:n`); the proxy's answers, `commit-failed`, `proxy-partial`, the crossed counts; `not-compared` by reason; `engine-ms`, `pg-ms`, `held-max`, the
runs and the last end; the images' and the loads' counts; the 10 fingerprints of largest engine time. Every count is since the comparator started; no
count of rows.

- **The measure** is `agreed / (agreed + engine-refused - crossed-refused + divergent)` over alone units (`src/shadowrep.cho` `report_text`): how much
  of the workload the engine answered, and answered right. Crossed units are beside it (Q4).
- `pg-ms` sums the proxy's clock from a unit's first message to its end (what the client waited); `engine-ms` the comparator's around each replay.

**7. Gates.** `tests/tee_e2e.py` (the tee, against a stub `tests/tee_stub.py`) and `tests/shadow_e2e.py` (`build/proxy`, `build/shadow`, `build/engine`,
`build/enginecheck`, PostgreSQL of `scripts/pg_throwaway.sh`), run by `scripts/check.sh`. `$SHADOW_PARTS` names parts, `$SHADOW_ADVERSARIES` a
directory of adversarial engines built once (it reuses one whenever its mutant's text is still in its file: empty it after a change), and
`$SHADOW_FAIL_FAST=1` stops the test at its first failed check. `tests/mutants.py` sets it for every shadow mutant, since one failed check kills a
mutant: a quarter of them takes 2,274 s with it and 4,544 s without (`SHADOW_FAIL_FAST=1 sh scripts/check.sh mutants-p`, then `=0`). Parts: `agree`,
`adversary`, `bytes`, `crash`, `quiet`, `refused` (J5b); `images`, `clock` (J5c); `crossed`, `failed` (J5d); `load`, `sequence`, `unloadable`,
`again` (J5e); `calls` (J5f); `default` (6ea); `teeonly` (J5g); and `suites` (J5f), on its own line of `scripts/check.sh`. Each must be able to fail:
adversarial engines (`shadow-engine:`) each give their reason, and every mutant of the tee (`tee:`), the comparator (`shadow:`, `shadow-crowd:`,
`shadow-load:`, `shadow-suite:`, `shadow-default:`), the engine's shadow mode (`shadow-mode:`) and the tee-only proxy (`tee-only:`) is killed or retired
with its reason.

**8. Questions answered at a default (the owner's to overturn).**

- **Q1.** A new run after an `engine-divergence`? *No*, unless `resync=all`: a divergence overwritten by a load is one nobody looks at.
- **Q2.** The page file on a disk? *No, `/dev/shm`*, unless `pages=`.
- **Q3.** An order that differs only in rows that tie? *Not a divergence.*
- **Q4.** Crossed units in the measure? *No*, beside it.
- **Q5.** Who starts the comparator? *Its operator*, beside the proxy, with the proxy's PostgreSQL (`pg=`); it starts the engine itself. The proxy never
  starts or dials anything for the shadow.
- **Q6.** The client's text, not the guard's rendering (1).
- **Q7.** A busy proxy dropping reads from the tee? *No*: every unit or none; an overflow ends the run.
- **Q8.** Which engine made a commit? *Not part of J5*: neither proxy nor engine sets a commit's `code` (`src/commitpath.cho` `conclude`,
  `src/facts.cho` `seal`). J6's to decide.
- **Q9.** Long enough for gate 5? *The end-to-end suites with `divergent=0` (J5f), then a sibling's workload for 24 hours*, its measure written down,
  not held to a threshold: the measure is what an owner decides J6 on. The suites are run (J5f); the 24 hours are not.
- **Q10.** A definition is compared only through the statements after it. *So.*

**Open.** What the engine answers after a refusal failed its transaction; tables outside `public`; no run against a real application for 24 hours; one
machine.

### 6dy J5a: the tee

**The command line.** `shadow=PORT`, the word after the signing key file: 1 to 65535 and not the listen port, else `shadow-port`, status 2. The listener
is opened before `listening` is printed (`tee-listen`, status 3, if it cannot be). Without the word there is no port and no queue.

**The connection.** Loopback only (`tee-not-loopback`), one comparator at a time (`tee-busy`). The comparator sends nothing: a byte closes the tee
(`tee-protocol`), as its end does (`tee-gone`, read at once even with no client connected). On standard error, `proxy: tee <tag>` only (also
`tee-connected`, `tee-overflow`): no slot, count or byte of a record.

**The records.** A 15-byte header (the kind's letter; the client's slot, 2 bytes big-endian, 65535 for none; the proxy's `clock_ms`, 8; the payload's
length, 4), then the payload:

| kind | payload | made where |
|---|---|---|
| `H` | `CHODBTE1` (`CHODBTO1` from the tee-only proxy) and the commits the log holds (8; 0 tee-only) | first on every connection |
| `O` | 3 bytes: [0] 1 if already paired when the tee connected; [1] bit 1 *inside a unit*, bit 2 *holds prepared statements or portals*; [2] its branch's index | `pair_one`; after `H` for every paired client |
| `M` | a client message whole | `frame_client`, whatever is done with it |
| `A` | bytes `shared.send` queued for the client, from `AuthenticationOk` on | `shared.send` |
| `C` | 50 bytes: index in the log (8, `cdb.mark`'s `ord`), id (32), wrote (1), the time's source (1: 0 none, 1 recorded in the commit, 2 the transaction's `now()` for the tee only, 6ea), microseconds since 1970 (8) | `commitpath.conclude`, once the commit is in the log, before `COMMIT PREPARED` or `COMMIT` |
| `U` | none: the client is no longer followed | the tee-only proxy (J5g) |
| `X` | none | `shared.shut` |

**The ring (choice).** Records are stamped and written when the ring is flushed, at the end of each pass of the loop, and mid-pass once it holds a
quarter of its size (`tee.pressing`): flushed after each step instead, a query waited for the tee's write (a point select 0.078 to 0.111 ms longer). A
commit's waits are inside its step, so `pg-ms` is what the client waited. The ring is 4 MiB, its head only moving on; a record goes in whole or not at
all; one that does not fit closes the tee (`tee-overflow`) and empties the ring until a comparator connects again (it then gets `H` and the `O`s). A
failed write closes it (`tee-gone`). **Where:** `src/tee.cho`; `src/shared.cho` (`tq`, `ti`, `send`, `shut`); `commitpath.conclude`;
`proxy/proxy.cho` (`frame_client`, `pair_one`, `tee_greet`, `tee_after`). The proxy's authority is unchanged (`tests/authority.sh`).

**Measured.** `PG_E2E_PORT=5603 python3 tests/tee_e2e.py build/proxy`: 70 checks, all passed. Seven clients, simple and extended queries, transactions,
errors, refusals, `now()`, 30 selects of a 23 MB table: the clients' bytes the same with no comparator and with one that reads, never reads, is stopped,
reads slowly, closes or is killed; one that reads gets every record, one `C` per commit, the ring wrapping five times; a stalled one is closed
`tee-overflow`, the slowest statement 0.026 to 0.028 s against 0.177 s with none. The cost (`PG_PORT=5606 TEE_ONLY=1 TEE_PROXY=normal
TEE_KINDS=point,insert,update,txn python3 scripts/measure_shadow.py build/proxy build/engine`, two runs; one proxy with `shadow=`, one client, 8,000 of
each statement in rounds of 100, A B B A, a stub that reads everything attached in A, the disk out): the medians moved by at most 0.086 ms (point 1.25
to 1.44 ms, transaction 7.6 to 7.7), the control by up to 0.074. A count over a table's rows (`TEE_KINDS=scan`) moved +0.078 to +0.190 ms in three
runs, its control up to 0.178: open.

**Mutants.** `PG_E2E_PORT=5596 MUTANT_ONLY='tee:' python3 tests/mutants.py proxy $(which cancho)`: 33, 31 killed (among them a proxy that waits for
room in the tee), two retired as equivalent with their reasons.

**Open.** The scan's move: the tee's or the reader's. A pass that queues more than the ring closes the tee even if the comparator keeps up: no gate makes
one. The cost with several clients and a comparator that falls behind.

### 6dy J5b: the comparator

**The command line.**

    shadow TEE_PORT ENGINE ENGINE_PORT REPORT_DIR [pages=DIR] [pg=PORT/ROLE/DATABASE] [resync=none|ends|all] [every=SECONDS]

`TEE_PORT` the proxy's `shadow=` port on 127.0.0.1; `ENGINE` the engine's server, started by its directory and name (`exec_under`); `ENGINE_PORT` its
loopback port, chosen by the operator; `REPORT_DIR` where `shadow.counts` goes; `pages=` an absolute directory for `shadow-<ENGINE_PORT>.pages`. Each
option at most once; else `shadow-usage`, status 2. The start, each failure a tag and status 3, nothing left running: `shadow-pages`,
`shadow-report`, `shadow-signals`; `shadow-pg` (PostgreSQL by the proxy's trust login, within 30 s); `shadow-engine-start` (`ENGINE PAGEFILE
ENGINE_PORT places=64 shadow`, its streams to nothing, connected within 10 s); `shadow-tee` (10 s); then a first record that is not `H` is
`shadow-protocol`, 4. Its authority (`tests/authority.sh`):

    args child_signal clock conn_read conn_write dir_write err_write exec_under file_write fs_read("") heap net_out("127.0.0.1") poll signals("INT,TERM") signals_read

**Records into units.** Per slot, the client's messages (`M`) and its answers (`A`, parsed as they come). An *exchange* is the messages up to a `Query`
or `Sync` and the answer up to the next `ReadyForQuery`; a unit is the exchanges up to one whose status is `I`. A `C` between a unit's opening and end
is that unit's. A client on a branch other than the first is not replayed (`shadow-branch`). Each slot gets an engine connection of its own (database
`main`, user `shadow`, 6dc), closed at its `X`. A unit is replayed when its last `ReadyForQuery` comes, before the tee is read further (the proxy's ring
holds what comes meanwhile), so `held-max` reports the most store chunks in use (KiB).

**The end of a run** kills the engine, removes its page file, drops every held unit and says `shadow: run N ended <tag>`. The comparator ends when the
tee ends, or at `SIGINT` or `SIGTERM` (`shadow-stopped`), writing the report, status 0. A tee that ends with a client paired or a unit held ends the run
`shadow-overflow`, since an overflow cannot be told from a proxy that stopped.

**Measured** (`PG_E2E_PORT=5597 python3 tests/shadow_e2e.py build/proxy build/shadow build/engine build/enginecheck`):

- `agree`: seeds 1 to 3 of `tests/engine_check.py`'s generator, after a filter that removes what the proxy answers itself, what the engine refuses and
  where a proxy with no shadow and the engine's server differ (the test program and the server differ, so the first cannot stand for the second): 111,
  95 and 218 statements compared, all alone, all agreed. The gate's own workload (transactions, errors, rollbacks, guard refusals, ties, a `LIMIT`, a
  large answer, a statement reused by name): 150 agreed.
- `adversary`: six adversarial engines give `rows` twice, `sqlstate`, `tag`, `columns` and `status`; the engine killed midway `crash`.
- `bytes`: 3,636,430 bytes to the client, the same with no shadow, with one, and with each adversarial engine.
- `crash`: four clients, 30 answers of 770 KB; engine or comparator killed or stopped: every client's bytes as with no shadow, the slowest statement 0.074
  to 0.109 s against 0.159 s, the proxy's log verified by the three verifiers.
- `quiet`: the markers `zq-marker-7341` and `918273645` and their SHA-256 in nothing the comparator writes; its page file gone.
- `refused`: each start refusal said by its tag alone.

**Mutants.** `PG_E2E_PORT=5597 MUTANT_ONLY='<label>' python3 tests/mutants.py shadow $(which cancho)`: 9 `shadow:`, all killed.

**Open.** The gate's histories are short (94 to 217 of 1,500 statements left), since the guard refuses most of the generator. A refused read that calls a
function ends the run as a refused write would. A statement prepared in an earlier exchange is compared by count. No adversary breaks a checked order.
Window functions whose values depend on an unfixed order are compared as any rows.

### 6dy J5c: the images and the clock

**The engine's `shadow` word.** `build/engine PAGEFILE PORT shadow`; with a KEYFILE or ROOTFILE it is refused `shadow-keyed`, status 2. In
`src/shadowmode.cho`, called from six places of `src/serve.cho`. `select cancho_shadow_clock(N)`, exactly that simple Query, N 1 to 18 digits of
microseconds since 1970, is answered as a function returning text (one empty row, `SELECT 1`), and the connection's next transaction takes `N -
946684800000000` as its clock (6bp), once. In the extended protocol, or without `shadow`, it is `engine-unsupported`.

**The images on the engine.** A list in `subq.Sub` (about 690 KB), at most 4,096 facts (the proxy's `shared.facts_max`), each its table's name (at most
63 bytes), SHA-256 of its plain key and of each image, indexed by name then key hash. After each INSERT, UPDATE, DELETE or SELECT that ran, its changes
are folded (a new fact takes both images, a known one keeps its before). A definition adds no fact: PostgreSQL's capture has no delta rows for one. At a
commit the root goes to the client as a `NoticeResponse` (`C` `01000`, `M` `cancho-shadow images <64 hex>`, or `too-many`, or `unknown` if another
connection ran a statement meanwhile) before the committing statement's `CommandComplete`, or at a Query's implicit commit (6cm).

**PostgreSQL's images.** `cdb.image_root(commit_id bytea)` in `sql/capture.sql` (`src/capture_sql.cho` by `tools/gen_capture.py`), one SQL statement
over `cdb.delta` by `delta_commit`: the same text, images as `jsonb::text` (the engine's image, C150); null when the commit's plain keys were erased
(`cdb.erase`). Read after the commit on the comparator's connection: nothing is added to the client's commit.

**At each unit's end.** The engine's root is the unit's last notice (of no fact if none). If its **C** wrote: `select cdb.image_root('\x<id>')`; a null
is `images-gone`; `too-many` and `unknown` are counted so; else `images-agreed` or `reason=images` (alone, `msg=-`) or `shadow-crossed-images`. With no
**C**, or one that did not write, the engine's root must be of no fact. A wrong answer or lost connection ends the run `shadow-pg`. Without `pg=`,
`images-off`.

**Measured** (`PG_E2E_PORT=5598 SHADOW_ADVERSARIES=<dir> python3 tests/shadow_e2e.py build/proxy build/shadow build/engine build/enginecheck`, at
42003bf, 156 checks, all passed): `agree` with 28, 13, 73 and 130 images agreed; `images` (out-of-order inserts, multi-row and no-op updates, a key
update, deletes, rollbacks, a row inserted and deleted in one transaction, 50 rows, `now()`): 14 of 14 agreed, each root equal to one computed from
`cdb.delta` in Python, the root of no fact `7f5817b505b125d21ebbb52e91895d8a85442413bcf77b77e9c2324804fe4152`, an erased commit `images-gone`;
`clock`: `select cancho_shadow_clock(1767323045678901)` then an insert of `now()` reads back `2026-01-02 03:04:05.678901+00`, PostgreSQL's
`to_timestamp(1767323045678901 / 1000000.0)`; an adversarial engine whose UPDATE's image after is its image before gives `reason=images` alone.

**Mutants.** Same runner: 10 `shadow-mode:`, all killed.

**Open.** `images-unknown` and `images-too-many` are reached by no test; no mutant makes the engine write facts where PostgreSQL wrote none; a lost
PostgreSQL connection is tested at the start only; a table dropped in a transaction that wrote to it; temporary tables (the capture tracks `public`);
`current_date`, `current_timestamp`, `localtimestamp` in a statement (`reserved-word`). A clock given to a unit the engine refuses before its transaction
begins waits for that connection's next transaction.

### 6dy J5d: several clients

**Crossed units** are beside the measure: `agreed`, `compared` and the measure are over alone units; a crossed unit's agreements are `crossed-agreed`, its
refusals `crossed-refused` (also in `engine-refused`, out of the measure's denominator), its differences `crossed-differed`. A lost update whose writes
are values the clients computed leaves the images equal (each write sets the row in either order); the second reader's read differs. A phantom ends the
run: a DELETE by a condition that does not see a row another client committed before the DELETE's unit ended keeps that row in PostgreSQL and deletes
it in the engine, `shadow-crossed-images`.

**A commit the proxy failed (choice).** A proxy error (no `R`) whose `M` begins `commit-failed:`, `log-unavailable:`, `transaction-too-large: the
statement changed` or `transaction-too-large: the transaction changed` (`finish_autocommit`, `transaction_control`; PostgreSQL rolled back each). In
autocommit the engine is given `begin`, the exchange and `rollback`, none compared, so what outlives a rollback (a statement prepared by name) is on both
sides; in a transaction, `rollback`. Counted `commit-failed`.

**Part of an exchange the proxy refused (choice).** The proxy answers each extended-protocol message as it comes, and a refusal skips to `Sync`, so the
messages before it ran in PostgreSQL. The comparator walks the messages beside the client's answer to the first answered by the proxy's error and gives
the engine those before it and a `Sync` (between its own `begin` and `rollback` in autocommit), then `select 1 from cdb_shadow_absent`. Counted
`proxy-partial`. A `Query`, and an answer the walk cannot follow, are left as J5b. **Where:** `src/compare.cho` `commit_failed`, `refused_at`;
`proxy/shadow.cho` `give`, `proxied`.

**Measured** (`PG_E2E_PORT=5599 SHADOW_ADVERSARIES=<dir> python3 tests/shadow_e2e.py build/proxy build/shadow build/engine build/enginecheck`, at
2bac073, 219 checks, all passed; clients scripted step by step). `crossed`: (a) four clients on their own rows, 12 units (4 alone, 8 crossed), 4 agreed,
23 crossed-agreed, 1 crossed-refused, 0 differed, 8 images agreed, measure 1,000; (b) a read skew and (c) a lost update, `crossed-differed=1`, images
agreed, the run goes on; (d) a phantom, the run ends `shadow-crossed-images`, no `engine-divergence`. `failed`: 52 agreed, `commit-failed=3`,
`proxy-partial=2`, 47 images agreed, nothing divergent; the proxy refuses each of 7 statements that would make a column draw from a sequence, so a run
from empty draws none. `crash` midway (crossed units, then four clients, the engine killed or stopped): `reason=crash`, every client's bytes as with no
shadow, the slowest statement 0.109 to 0.112 s against 0.193 s.

**Mutants.** 11 `shadow-crowd:`, all killed.

**Open.** A `Query` of several statements the proxy refused part of; clients writing at random rows with lock waits; a fork's or merge's race errors
(`40001`, `42710`).

### 6dy J5e: the load, and a new run after an end

**A run's start (choice).** When a run is asked for (after `H` and its `O`s; after an end, once `every=` allows), the engine starts on a new page file
and each slot is looked at once: a followed client between units is held from its next message; one inside a unit is held from after the `ReadyForQuery`
`I` that ends it; an unseen one is never held. The snapshot is taken when no client waits, then the load, then replay resumes. A unit whose commit the
snapshot saw is in the load, not replayed (`in-load`): for the normal proxy a **C** at most the last index the comparator had read, or past it with an
id among those the snapshot read from `cdb.mark` (J5f); for the tee-only proxy an xid visible in the snapshot (J5g). Every followed client's units open
and end in the comparator's eyes, run or no run, so a unit open across the snapshot is crossed with every commit made between its statements and it.

**Unseen clients.** A client paired before the comparator with `O`'s bit 2, or that sent a named `Parse` before a run's load (or in a unit in the load),
is unseen in that run: its units are not replayed (the new engine lacks its statements: `26000`), counted `unseen`. One with bit 1 is unseen and its
answers not parsed (they may begin mid-message). An unseen client's **C** that wrote, past the load, ends the run `shadow-unseen-write`.

**The load.** On PostgreSQL: `set timezone to 'UTC'`; *S1*, each public sequence's `pg_sequence_last_value`; `begin isolation level repeatable read,
read only` and the snapshot (it is taken before any lock wait, measured); one catalogue query of `public`'s definitions with each table's counter; *S2*,
and if it differs from S1, `rollback` and again (`load-retries`; after three, `sequence-moving`); the rows by a cursor, `fetch 100` at a time; `commit`.
Between fetches it asks every 250 ms whether a session waits on a lock it holds (`pg_locks`, `pg_blocking_pids`) and if so rolls back, `load-lock`
(J5f). The tee is not read during a load.

**What the engine is given**, on a connection of its own: `select cancho_shadow_load(N)` before each table and `(0)` at the end; `create table` in the
engine's words (a column with an owned `nextval` default as `serial`, `bigserial` or `smallserial`; identity as declared, `generated always` or
`generated by default`; generated columns;
defaults with casts taken out; a one-column foreign key as `references`; keys and checks unnamed); the rows by the extended protocol, as many a
statement as fit 64 values and 65,000 bytes (the engine's `Bind` limits); `insert into <t> (<col>) select 1 where false` for a serial or identity
column; each plain non-constraint index. An error stops the run's start: `shadow-unloadable` with the engine's rule tag, else its SQLSTATE in lower case,
`pg-error` for PostgreSQL's, or the comparator's own: `load-default` (a default that calls a function or reads the clock, but 6ea's four), `load-too-wide`
(over 64 columns), `load-row-too-large`, `load-index` (a unique index of expressions or with a condition; a non-unique one is skipped), `load-sequence`
(increment not 1, counter below 1), `load-schema-too-large` (2 MiB), `load-sequences` (64 KiB), `load-marks` (over 1,024 ids), `load-snapshot`
(tee-only), `shadow-engine-start` (an engine that does not answer its probe, tried again).

**`cancho_shadow_load(N)`** (`src/shadowmode.cho`), on a server started `shadow`: while a connection's load is N ≥ 1 an `INSERT` may give a value to an
identity column (a `serial` is one, 6y), stored as given, and the counter is set to N after the statement; with 0, a value given is refused as before,
but to a `generated by default` identity (6es).
PostgreSQL's counter is `pg_sequence_last_value + 1`, or the start when never drawn. Kept beside the clock in the connection's context (`execw.load_set`).
**Where:** `src/shadowload.cho`, `src/shadowio.cho`, `proxy/shadow.cho`; `src/servein.cho` (split from `src/serve.cho`).

**Measured** (`PG_E2E_PORT=5601 SHADOW_ADVERSARIES=<dir> python3 tests/shadow_e2e.py build/proxy build/shadow build/engine build/enginecheck`, at
0185ef1, 301 checks, all passed). `load`: a database made in PostgreSQL directly, a table of 100,000 rows and tables of each loadable type and
constraint: run 1 started 5.7 to 6.9 s after the comparator connected, the load 4.6 to 5.8 s (`load-ms`) for 7 tables; four runs, four loads, 284
statements and 166 images agreed, nothing divergent; clients paired before followed or unseen as above. `sequence`: draws through the proxy during and
after the load agreed; a value drawn in PostgreSQL directly during the snapshot gives `load-retries=1` and the next insert 22 on both sides; commits made
while the comparator waits on S1 counted `in-load`. `unloadable`: `unknown-type` (a `double precision` column), `load-too-wide`, `load-default`.
`again`: three refused writes, four runs, the clients' bytes as with no comparator; `resync=none` and the default `every=` one run each; an adversarial
divergence no new run unless `resync=all`.

**Mutants.** `... SHADOW_PARTS='<parts>' MUTANT_ONLY='<label>' python3 tests/mutants.py shadow $(which cancho)`: 17 `shadow-load:`, all killed.

**Open.** A sequence drawn before S1 by a unit that commits after the snapshot, or moved between the definitions and S2: no test makes either. A client
that prepared by name is unseen in every later run and its writes end each one; a table of each client's prepared statements given to each new engine
would follow it. A load long enough for the ring to fill ends its run `shadow-overflow`: not measured; millions of rows not loaded.

### 6dy J5f: the suites under the comparator

**The harness.** `tools/pgtee.py` `proxy_popen`, which each of the eight end-to-end suites calls for its proxies: with `$SHADOW_SUITE` set it adds
`shadow=PORT` and starts a comparator (`$SHADOW_BIN`, `$SHADOW_ENGINE`, `pg=` the suite's, `$SHADOW_WORDS`, default `every=0 resync=all`), reporting in
`$SHADOW_SUITE/<suite>-<n>/`; without it, `subprocess.Popen`. Each suite runs on its own database, `<E2E_DB>_sui_<suite>`, so that its comparators load
its tables only.

**The proxy's calls (choice).** A statement naming `cancho_fork(`, `cancho_merge(` or `cancho_erase(` is answered in different words by the proxy and the
engine (the engine refuses a fork with no key, `fork-no-commit`, knows no branch the proxy made, `merge-unknown-branch`, answers an erase in other
columns): not compared, counted `call`. A fork is not given to the engine; an erase PostgreSQL committed is; a merge PostgreSQL committed ends the run,
`shadow-merge`. **The unnamed statement (choice):** from a run's start a client is `fresh` until a unit of its parses an unnamed statement; a unit whose
first use of one is a `Bind` or `Describe` is not given, counted `unseen`, and if it wrote ends the run `shadow-unseen-write`.

**The gate.** Part `suites`: each suite passes as without a comparator; every comparator ends 0, or 3 with `shadow-tee` alone (a proxy the suite starts
to see it refused); no divergence but a parameter's description (6da), which the part counts: since 6ey there is none. Part `calls` holds the calls, the load giving way, the snapshot's ids, the unnamed statement.

**Measured: gate 5's first run** (`PG_E2E_PORT=5604 E2E_DB=cdb_j5f_g python3 tests/shadow_e2e.py build/proxy build/shadow build/engine
build/enginecheck suites`, at 4a91b1f, summed per suite; *without*: the suite alone on its own database; one run each, on a shared machine; the rows
of `ext_e2e` and `drivers_e2e` by `scripts/check.sh checks` at 6ey, *with* alone):

| suite | comparators | units (crossed) | statements | compared | agreed | divergent | refused by the engine | `call` | runs / loads / unloadable | ends | with / without |
|---|---|---|---|---|---|---|---|---|---|---|---|
| `proxy_e2e` | 31 (7 `shadow-tee`) | 15 (0) | 88 | 8 | 8 | 0 | 6 (`unknown-table` 6) | 0 | 15 / 193 / 178 | `load-lock` 168, `pg-error` 10 (not started); `shadow-overflow` 7 | 104.4 / 87.0 s |
| `ext_e2e` | 1 | 70 (0) | 45 | 4 | 4 | 0 | 17 (`unknown-table` 10, `untyped-parameter` 3, `binary-format` 3, `row-limit` 1) | 0 | 1 / 118 / 117 | `engine-unsupported` 117 (not started); `shadow-overflow` 1 | 15.1 s |
| `erase_e2e` | 1 | 16 (0) | 18 | 4 | 4 | 0 | 0 | 3 | 1 / 1 / 0 | none | 2.2 / 2.2 s |
| `fork_e2e` | 14 | 28 (2) | 30 | 11 | 11 | 0 | 0 | 3 | 8 / 8 / 0 | `shadow-overflow` 4 | 31.1 / 21.3 s |
| `merge_e2e` | 16 | 43 (3) | 45 | 20 | 20 | 0 | 0 | 13 | 15 / 15 / 0 | `shadow-merge` 3, `shadow-overflow` 4 | 28.5 / 28.5 s |
| `asof_e2e` | 2 | 281 (0) | 281 | 70 | 70 | 0 | 0 | 1 | 2 / 2 / 0 | none | 31.3 / 28.6 s |
| `l3a_e2e` | 2 | 10 (0) | 10 | 8 | 8 | 0 | 0 | 2 | 3 / 3 / 0 | `shadow-merge` 1 | 4.7 / 5.0 s |
| `drivers_e2e` | 1 | 25 (0) | 17 | 3 | 3 | 0 | 18 (`unknown-table` 9, `untyped-parameter` 9) | 0 | 1 / 9 / 8 | `engine-unsupported` 7, `load-lock` 1 (not started) | 2.2 s |

Every suite passed with its comparators; every commit's images that were compared agreed (`erase_e2e` 2 and 1 gone, `fork_e2e` 13, `merge_e2e` 26,
`asof_e2e` 70, `l3a_e2e` 8).

- *`divergent=0` in the eight suites.* The divergences `ext_e2e` and `drivers_e2e` had, `reason=description msg=t` (a parameter of no type the
  engine described `text` where PostgreSQL infers its type), are gone with 6ey: the engine infers it, and where its statement reads a table the engine
  does not have (made with `psql` after the load) it refuses the Describe, `untyped-parameter` (3 and 9), a refusal and no divergence.
- *Little of the suites is compared*: most statements are the proxy's own answers, `AS OF`, a branch's, or made while no run went on (a table the engine
  refuses in the database; a load giving way while `proxy_e2e`'s proxies install their capture). `unknown-table` is a table made with `psql` after the
  load. `shadow-overflow` here is a proxy stopped while a client was paired.
- In `scripts/check.sh checks` the suites part takes 215 s of 3,510 (6 %).

**Measured: `calls`** (the J5e command, at 4a91b1f, every check passed): an erase, a fork and a merge `call=3`, the merge ending run 1 `shadow-merge`
and run 2 starting; a session taking `access exclusive` on a 200,000-row table being loaded gets it in 0.17 to 0.20 s, the run `not started ...
load-lock`; a proxy with a fresh log on a database whose `cdb.mark` holds another log's commits, its inserts agreed; the unnamed statement `unseen=2`.

**Mutants.** 17 `shadow-suite:`, all killed.

**Open.**

- *cancho-hooks' own test through the proxy* is not run: against PostgreSQL directly its `tests/history_test.py` passes 42 checks; through the normal
  proxy the service does not start, as the proxy refuses 10 of the 16 statements it prepares (`on-conflict` 2, `subquery` 3, `returning` 3,
  `reserved-word` 1, `unsupported-statement` 1) and its administration. That is the proxy's (M1's statement classes).
- What a fork and a merge answer is not compared; a branch's clients are not followed; a sibling's workload for 24 hours (Q9).
- The load gives way only between fetches; a lock it waits for itself is PostgreSQL's deadlock detector's. One machine.

### 6dy J5g: the tee-only proxy

**Why.** A shadow run sees only what reaches PostgreSQL through the proxy, and the guard refuses many statements the engine answers: of 22 (tables with
`serial` and `default now()`, correlated `exists`, scalar subqueries, `in (select ...)`, `union`, `with`, `returning`, `on conflict`, `insert ...
select`), the engine gave PostgreSQL's rows and tags for all 22 and the normal proxy refused 17 (`psql` against each, PostgreSQL 16.15, at bd3335c). The
tee-only mode is for shadowing only: every client message goes to PostgreSQL as it is, with no guard, rendering, capability or log, and is copied to
the comparator.

**1. Starting it.** `proxy <listen port> <upstream host> <upstream port> <upstream user> <upstream database> shadow=PORT tee-only`, seven words,
`tee-only` last; otherwise `tee-only-usage`, and without `shadow=` `tee-only-needs-shadow`, both status 2 (the mode cannot be had without a comparator's
port). It prints `listening tee-only` and says on standard error `proxy: tee-only: no guard, no capability, no log; for shadowing only`. Before
listening it opens the *observer*, a connection of its own to PostgreSQL, and installs the capture and the mode's statements (`tee-only-capture`, status
7; `tee-only-upstream`, status 6).

**2. What it adds to PostgreSQL** (each start, idempotent): `pid` and `xat` (the transaction's `now()` in microseconds) on `cdb.delta`, indexed with
`xid`; `cdb.tx (pid, xid, xat)` filled by an event trigger on `ddl_command_end`; `cdb.image_root_x(xid)`; and the capture's three functions made
`security definer` with `search_path = pg_catalog, pg_temp`, so an application role that is not a superuser writes through it. Its delta rows have no
`commit_id` or `ord`.

**3. Login: passed through.** The startup message (at most 10,000 bytes) goes to PostgreSQL unchanged and the exchange is relayed, so `pg_hba.conf`
decides and a driver logs in with its usual user and password. Authentication never reaches the tee. Refused with a `FATAL` error:
`tee-only-protocol` (08P01), `tee-only-database` (3D000, another database than configured), `tee-only-full` (53300, the table full at 2 x 64 + 1
connections), `upstream-unavailable` (08006). `SSLRequest` and `GSSENCRequest` are answered `N`; `CancelRequest` is passed to PostgreSQL.

**4. The C record.** At each `ReadyForQuery` `I` to a followed client while a comparator is attached, before relaying it, the proxy asks the observer
one blocking question: the xids past `L` (the last accounted for) of that backend (its `BackendKeyData` pid) in `cdb.delta` and `cdb.tx`, committed
rows only, how many, and the largest's time. While the `ReadyForQuery` is held the client cannot begin another transaction, so they are the unit's. None:
no **C**. Else **C** with the largest xid as index, `wrote` 1, the time (flag 2, 6ea), and the id's first byte 2 when the unit made several transactions
(images then `images-unknown`). `wrote` is known by effect: delta rows or a `cdb.tx` row. An observer that fails (closed, an error, silent 5 s) closes
the tee, `tee-observer`; clients are served on.

**5. Order.** After forwarding a `Query` or `Sync` the proxy reads nothing more of that client until the answering `ReadyForQuery` is relayed (but for
`COPY ... from stdin` data). A client is read only while PostgreSQL's queue (256 KiB) has room for a read (64 KiB).

**6, 7. What cannot be followed.** `CopyData`, `CopyDone`, `CopyFail`, `FunctionCall` and messages over 256 KiB are forwarded and the client is
*unfollowed*: a **U** record, then only **C** and **X**; the comparator counts `unfollowed`, takes it as unseen, and its write past the load ends the
run. Refusing them would make the application fail where it does not fail without the proxy.

**8, 9. The comparator in this mode; what the mode does not do.** `H`'s `CHODBTO1` sets the mode: images by `cdb.image_root_x(<xid>)`, the load's
snapshot `txid_current_snapshot()` (up to 64 xids in progress), a unit in the load when its xid is visible in it (`shadowload.in_load`); the rest as for
the normal proxy. No guard, rendering, capability, log, signature, two-phase commit, erasure, branches or `AS OF`: nothing it forwards is recorded, and
every claim of the log (C287 and before) is about the normal proxy only. **Where:** `src/teeonly.cho`, called from `proxy/proxy.cho` `main`;
`src/tee.cho`; the comparator's files. No file of the engine; the proxy's authority unchanged.

**Measured** (`PG_E2E_PORT=5606 SHADOW_ADVERSARIES=<dir> SHADOW_PARTS=teeonly python3 tests/shadow_e2e.py build/proxy build/shadow build/engine
build/enginecheck`: 43 checks, all passed). 168 statements (four definitions with `serial` and `default now()`, the 22 shapes by the simple protocol and
13 by the extended one, thirty Queries at once, three clients at once with `returning`, upserts, `insert ... select`, subqueries and `with`, a reader),
132 units: every statement compared and agreed (78 alone, 90 crossed), `divergent=0`, `engine-refused=0`, `not-compared=0`; every write one **C**, its
images agreed and its clock given; the client's bytes the same with and without a comparator. An adversarial engine (`tests/mutants.py`
`SHADOW_ENGINE_TEEONLY`, an `UPDATE ... RETURNING` answering the row before) gives `reason=rows`. A `scram-sha-256` role logs in and writes; a wrong
password is PostgreSQL's 28P01; COPY and a 300,000-byte message unfollow their client.

The cost (`for m in normal tee-only; do PG_PORT=5606 TEE_ONLY=1 TEE_PROXY=$m TEE_KINDS=point,insert,update,txn python3 scripts/measure_shadow.py
build/proxy build/engine; done`, twice; as J5a's; ms, run 1 / run 2):

| statement | tee-only, no comparator | tee-only, comparator attached | moved |
|---|---|---|---|
| point | 0.106 / 0.106 | 0.267 / 0.286 | +0.161 / +0.179 |
| insert | 0.385 / 0.468 | 0.691 / 0.923 | +0.307 / +0.455 |
| update | 0.758 / 0.856 | 1.063 / 1.236 | +0.305 / +0.380 |
| txn | 1.694 / 1.640 | 2.099 / 1.977 | +0.405 / +0.337 |

**With a comparator attached the median moves by 0.16 to 0.46 ms**, the observer's round trip before each `ReadyForQuery` (controls at most 0.029);
with none, nothing. It stays below the normal proxy's with none (point 0.27 against 1.25 ms).

**Mutants.** `PG_E2E_PORT=5606 MUTANT_JOBS=2 SHADOW_ADVERSARIES=<dir> MUTANT_ONLY='tee-only:' python3 tests/mutants.py proxy $(which cancho)`: 20, all
killed; of the comparator (`... tests/mutants.py shadow ...`): 10, 9 killed, one retired (the load's snapshot taken as the log's: no test puts a unit in
the load at a chosen moment).

**Open.** A unit in the load by the snapshot's xids: built, not reached. Sequence draws are not recorded: crossed units drawing from one sequence can
differ. Writes the capture does not see (another schema, a temporary table, `truncate`, a sequence alone) make no **C**. `cdb.delta` grows while the
mode runs. TLS between client and proxy; a pipelining client held at each `Sync`; the cost with several clients. One machine.

## 6dz. A correlated EXISTS whose WHERE is an OR: a room for each branch, each searched by its own key

*Each statement is a choice (marked), a read (with the file), or measured (with its command), or open.*

**Why.** A subquery's WHERE with an OR at its own depth is one conjunct (`subq.conjuncts`, 6ds), so 6do 4 finds no key `own = outer`, the room is not
keyed, and each row of the frame visits every row of the room, refused `engine-too-big` past 1,000,000 visits (6do 6). 6dw's shape has such a NOT
EXISTS: `not exists (select 1 from mute b where (b.a = 1 and b.b = p.id) or (b.a = p.id and b.b = 1))`. With few keys the pass's text forms answer it
(6ci); the room is reached past 48 keys, or when another subquery sends the statement to the rewrite.

**1. An OR of branches is a room for each branch (choice).** In `corr.shape`, for a part of an EXISTS, NOT EXISTS or correlated `x [not] in` whose
conjuncts have no key and one of which is an OR naming the SELECT around it, the OR's branches (cut at its own depth, never inside parentheses or a CASE
... END) each get a room, as a UNION's parts do: the part's other conjuncts and the branch's own (cut at its ANDs, not a BETWEEN's), so its key is the
branch's first `own = outer`. The place: for EXISTS the OR of the rooms' `"#m" is not null`, `not` before it as written; for `in`, each branch's two rooms
(6do 4) and the OR of their CASEs. *Why no answer changes* (PostgreSQL's three-valued logic): `C and (B1 or ... or Bm)` is true exactly when `C` and some
`Bj` are, so the EXISTS is the OR of the branches' EXISTS, never null; `x in (...)` is the OR of `x = y` over a union of the branches' rows, whatever
rows they share. Nothing is counted, so a scalar subquery is not split.

**2. When it is taken (choice).** No conjunct beside the OR is a key; at least one branch has a key (else every branch's room is read whole); at most 4
branches; and the statement's rooms so far, the frame's tables, the branches' rooms and a reserve for the subqueries after it in the text (two tables for
each EXISTS and `in (select`, one more for each UNION: `later`) fit the executor's join of 8 tables (`exec.max_tables`): cut past it, a statement is
refused where one room each is answered. A branch with no key is read whole, counted against the same visits. Nulls, parameters and integer widths
behave as 6do 6 (`probe.compare`). **Where:** `src/corr.cho` `or_split`, `branches`, `branch`, `inside`, `has_key`, `opens`, `closes`, `later`, `shape`.

**Measured.**

1. `ENGINE_CHECK_ONLY=orkey PG_E2E_PORT=5602 python3 tests/engine_check.py build/enginecheck` (lists in `tests/engine_keyjoin.py`, run by
   `scripts/check.sh`): 148 statements as PostgreSQL 16.15 answers them, none refused, the outer table at 0 to 20,000 rows; 2 refused on purpose
   (`engine-too-big`, an OR of branches none keyed), each beside PostgreSQL's answer.
2. The cost (`PG_E2E_PORT=5602 MEASURE_ONLY=orex,ornotex python3 scripts/measure_keyjoin.py build/enginecheck 5000 20000 100000`; an EXISTS and a NOT
   EXISTS alone over `mute2`, 100 pairs; best of three; ms, engine / PostgreSQL 16.15): `orex` 7.7 / 18.2, 27.5 / 76.9, 119.3 / 288.1 and `ornotex` 8.2
   / 18.4, 26.2 / 94.6, 121.9 / 290.3 at 5,000, 20,000 and 100,000 rows: about 1.2 microseconds a row, linear, where without the split both are refused
   at 20,000. PostgreSQL plans a subplan for each row and is slower here.
3. Mutants (`PG_E2E_PORT=5602 MUTANT_FILES=src/corr.cho python3 tests/mutants.py engine $(which cancho)`): the 71 of `src/corr.cho`, 19 of them `anti:`
   (judged by `orkey` and then `correlated`), all killed but one retired as equivalent with its reason in `tests/mutants.py`.

**Open.** An OR none of whose branches has a key; more than four branches; an OR under a NOT; a branch's key that is an expression of the outer row, or
inside a CASE's condition (`case ... end = p.id` is no key); an OR in a correlated scalar subquery or a write's WHERE; the reserve may keep whole an OR it
could have cut; rooms together past 262,144 rows or 16 MiB; one parameter cast to two types (`src/ptype.cho`, refused).

## 6ea. A column whose default reads the clock, in the shadow run

*Each statement is a choice (marked), a read (with the file), measured (with its command), or open.*

**Why.** An insert that leaves out a column of `default now()` takes PostgreSQL's `now()` in PostgreSQL and the engine's clock in the engine, unless the
comparator gives the engine PostgreSQL's time; `default now()` is common.

**Measured first** (`psql` against `build/engine PAGES PORT places=8 shadow` of 7b41b5f and PostgreSQL 16): in one transaction `now()` equals
`transaction_timestamp()`, `current_timestamp` and `localtimestamp` (as `timestamp`), not `statement_timestamp()` or `clock_timestamp()`. The engine
takes `default now()` on `timestamptz` and `timestamp` and refuses the other clock defaults (`reserved-word`, `unknown-construct`, and `now()` on a
`date` column `engine-unsupported`); under the clock call such a default stores PostgreSQL's time.

**1. Which clock defaults are loaded (choice).** On a `timestamp with time zone` or `timestamp without time zone` column, exactly `now()`,
`CURRENT_TIMESTAMP`, `transaction_timestamp()` or `LOCALTIMESTAMP` is loaded as `default now()` (each is the transaction's time; the session is UTC).
Any other default that calls a function or reads the clock keeps its table `shadow-unloadable load-default`:

| default | why it is not loaded |
|---|---|
| `statement_timestamp()` | not the transaction's time (the proxy opens PostgreSQL's transaction with a `BEGIN` of its own); the engine has no clock of a statement |
| `clock_timestamp()`, `timeofday()`; `random()`, `gen_random_uuid()` | the time of a call, or a draw: no record carries it |
| `CURRENT_DATE`, `now()` on a `date` column | the engine takes no clock default on a `date` column |
| `CURRENT_TIMESTAMP(3)`, `LOCALTIMESTAMP(0)` | a precision the engine's `now()` does not round to |
| an expression; a function of constants (`lower('AB'::text)`, `(1 + 2)`) | the engine takes none as a default |

**2. The C carries `now()` for every commit that wrote, while a comparator is attached (choice).** When the commit wrote, the tee is attached
(`tee.attached`) and the commit has no `now()` of its own, the facts' question the commit already asks gets a second column, `(extract(epoch from now())
* 1000000)::bigint`, read whatever the first holds: no round trip is added. **C**'s byte 41 is then 2, for the tee only; the commit's `nondet` (P2-D9),
the log, its verifiers and the client's bytes are unchanged, and with no comparator attached the question is byte for byte the one without. The
comparator gives the engine the clock before every unit whose **C** has a time. The engine is not given each default's value: that needs the
statement's meaning; the clock call runs the engine's own semantics, as J6 would. **Where:** `src/commitpath.cho` `conclude`, `second_number`;
`src/tee.cho`; `proxy/shadow.cho`; `src/shadowload.cho`. No file of the engine.

**Measured.** `PG_E2E_PORT=5603 SHADOW_ADVERSARIES=<dir, emptied first> python3 tests/shadow_e2e.py build/proxy build/shadow build/engine
build/enginecheck`, at 5921197: 369 checks, all passed, in 12 min 24 s with the adversarial engines built. Part `default`: two tables whose seven clock
columns carry the four defaults on both types, loaded; inserts that leave them out from one client and then three at once: 36 units, 78 statements all
agreed (19 alone, 59 crossed), `clocks=30` for the 30 commits that wrote, 30 images agreed; each of the ten defaults not loaded `run 1 not started
shadow-unloadable load-default`. `PG_E2E_PORT=5603 python3 tests/tee_e2e.py build/proxy`: every **C** of a write with no `now()` of its own has flag 2
and, for `tdef (k, at timestamptz default now())`, exactly the microseconds `cdb.delta` says the default stored. The cost (`PG_PORT=5603 TEE_ONLY=1
TEE_KINDS=insert,update,txn python3 scripts/measure_shadow.py PROXY ENGINE`, two runs before and two after, on a shared machine): every move with a stub
attached is within the controls' own (up to 0.25 ms); the clock call is not seen in a replay's `engine-ms`.

**Mutants.** `PG_E2E_PORT=5603 MUTANT_JOBS=2 MUTANT_ONLY='shadow-default:' python3 tests/mutants.py proxy $(which cancho)` (judged by
`tests/tee_e2e.py`): 8, all killed; `... SHADOW_PARTS=default ... tests/mutants.py shadow ...`: 6, all killed.

**Open.** A unit that wrote and made no commit has no time: a `select` in it reading back a row whose clock default it took can differ (`reason=rows` if
alone); no test makes one. The defaults not loaded (a function of constants is the engine's to evaluate; `CURRENT_DATE` needs a clock default on a
`date` column). Through the normal proxy a clock default cannot be made (`unsupported-statement`), and upserts, `insert ... select`, `returning` and `set
c = default` are refused, so it reaches a clock default only by the load and a plain `insert ... values`; the tee-only proxy (J5g) passes them. The cost
with several clients. One machine.

## 6eb. An `in` of a UNION beside a LEFT JOIN in about linear time: a joined table read along its leaves, and the UNION's parts computed once

*Each statement is a choice (marked), a read (with the file), or measured (with its command), or open.*

**Why.** 6dw's shape beside a LEFT JOIN (`left` of `scripts/measure_keyjoin.py`) has two costs that grow faster than its rows unless removed (read and
measured at edb4fc0, where it took 4,320.4 ms at 100,000 rows, PostgreSQL 65.3): a table after the first read by `btree.next_after`, which walks from the
root for each row (`uload`, a joined table read with no row of the first kept, ten times `uscan`, the same rows scanned); and the UNION's parts of an
`in` computed three times (the pass's `subq.in_list`, then `corr.in_union`'s two rooms `DA` and `DB`).

**1. A joined table read along its leaves (choice).** `join_load` reads each table after the first by `btree.scan_step` with the scan's own leaf and
state (`w.leaf`, `w.lst`, free until the first table is read), emptied before each table and again by `exec.scan_start`. The rows and their order are the
same: a tree is never changed while it is read, and `scan_step` answers what `next_after` does. Every join takes it.

**2. The UNION's values in one room, computed once (choice).** `in_union` writes one SELECT of the parts, `select distinct (y1) as "#k", true as "#m"
from <F1> where (<W1>) union select distinct (y2) ...`, computed once; its null `"#k"` is taken out (`vtab.drop_nulls`, the room still sorted and keyed)
and two facts kept: whether a null was among the values, and whether any value was. The place's second WHEN is a constant: `true` when a null was among
the values, `((x) is null)` when values were and none null, `false` when there was no value. *Why no answer changes* (PostgreSQL's `x in (S)`): true when
some value equals x, else null when S has a value and either x or a value is null, else false; S names nothing around it (6dw 1), so the constants hold
for every row. Each `in` of a UNION takes one table of the join, so four of them beside the frame fit its 8 tables.

**3. Not built.** The pass's run of the first part stays: whether its values pass the text forms is known only once it has run, and a LIMIT would not
make it cheaper (at 100,000, `limit 49` 152.9 ms against 154.2 whole). 6do's room of an `in` of one SELECT keeps `DA` and `DB`: for a correlated `in`,
`DB` is keyed by the outer row and no constant can stand for it. **Where:** `src/execs.cho` `join_load`; `src/corr.cho` `in_union`, `shape`;
`src/vtab.cho` `drop_nulls`.

**Measured.**

1. `ENGINE_CHECK_ONLY=left PG_E2E_PORT=5605 python3 tests/engine_check.py build/enginecheck` (`tests/engine_keyjoin.py` `left_lists`, run by
   `scripts/check.sh`): 110 statements as PostgreSQL 16.15 answers them, none refused (nulls on either side, values only null and none, integer widths,
   duplicates across parts, four `in`s of a UNION in one statement, parameters; 0 to 20,000 rows, the shape at 100,000); 1 refused on purpose
   (`engine-too-big`, parts past the room's 262,144 rows). `insub`, `keyjoin`, `orkey` and `correlated` pass with it.
2. The cost (`PG_E2E_PORT=5605 MEASURE_ONLY=left,leftnx,inunion,upart,union,uload,uscan python3 scripts/measure_keyjoin.py build/enginecheck 5000 20000
   100000 200000`; best of three; ms, engine / PostgreSQL 16.15; every answer PostgreSQL's; `leftnx` `left` without its NOT EXISTS, `inunion` the `in`
   alone, `upart` the UNION's first part, `union` the UNION):

   | N | left | leftnx | inunion | upart | union | uload | uscan |
   |---|---|---|---|---|---|---|---|
   | 5,000 | 39.7 / 3.3 | 37.6 / 4.7 | 29.2 / 3.0 | 6.8 / 0.8 | 14.9 / 2.3 | 7.1 / 0.1 | 3.6 / 0.2 |
   | 20,000 | 155.7 / 12.3 | 149.8 / 12.2 | 114.2 / 13.3 | 24.5 / 2.6 | 57.5 / 9.0 | 28.0 / 0.1 | 13.9 / 0.7 |
   | 100,000 | 868.0 / 72.7 | 862.5 / 64.8 | 643.4 / 90.3 | 142.3 / 13.2 | 327.3 / 62.5 | 145.1 / 0.1 | 71.3 / 3.2 |
   | 200,000 | **refused** / 533.4 | **refused** / 507.1 | **refused** / 253.9 | 308.7 / 24.1 | **refused** / 108.2 | 286.2 / 0.1 | 139.8 / 5.1 |

   (**refused**: `engine-too-big`, the room's 262,144 rows, which the UNION's two parts pass together before its one of each.) `left` grows 5.6 times
   from 20,000 to 100,000 rows and is about 12 times PostgreSQL's time at every size; `uload` is twice `uscan`. The gap is the engine's cost of a row
   (`uscan` is 22 times PostgreSQL's at 100,000) over the many tables `left` reads: of its 868.0 ms, the pass's run of the first part is about `upart`'s
   142.3, the room `union`'s 327.3, the rest `pal`'s scan and `look`'s LEFT JOIN.
3. Mutants (`PG_E2E_PORT=5605 MUTANT_FILES=src/corr.cho,src/execs.cho,src/vtab.cho python3 tests/mutants.py engine $(which cancho)`): the 231 of the
   three files, all killed, 14 of them `left:` (judged by `left` and then `insub`).

**Open.** `left` within 10 times PostgreSQL: the cost of a row read (a page read, its salts, the row's check, a copy), a matter for the scan; the pass's
run of the first part, wasted where the values pass the text forms; 6do's room of an `in` of one SELECT still computes `DA` and `DB` (not measured); the
room's 262,144 rows, passed at 200,000; 6dz's reserve still counting two tables for an `in (select` of a UNION.

## 6ec. A `json` column

*Each statement is a choice (marked), a read (with the file), measured (with its command), or open.*

**Why.** A schema that declares `tags json` was refused whole (`engine-unsupported`): 6dm made `json` a value the evaluator computes, never a column's
type. PostgreSQL 16 is the reference here as everywhere.

**Measured first** (`psql` against PostgreSQL 16.15, a UTF8 database). A `json` column keeps the text it was given byte for byte (spaces, key order, a key
given twice) and checks it on every write: a text that is not JSON is `22P02`, a null is a null. `\u0000` and a lone surrogate are taken as `json`, but
`to_jsonb` of the row fails on `\u0000` (`22P05`). A `text` or an integer value into a `json` column is `42804`; a `jsonb` one is taken (an assignment
cast). `json` has no equality and no order: `=`, `<>`, `<` and `in` are `42883` "operator does not exist"; ORDER BY "could not identify an ordering
operator", DISTINCT, GROUP BY, `count(distinct ...)` and UNION "could not identify an equality operator", all `42883` and all raised when the statement is
read, on an empty table too; `min` and `max` are `42883` (no such function). An index, a primary key or a UNIQUE constraint on it is `42704` "data type
json has no default operator class". `information_schema.columns` says `json` in `data_type` and `udt_name`, and a default as `'...'::json`. A generated
column `generated always as (n::json) stored` is taken. RowDescription gives the type 114.

**1. The column type (choice).** Type 16 (`row.t_json`) is a column type; `jsonb` (17) is not, and a column of it stays `engine-unsupported`. A `json`
value is stored with the tag of a text (3), so a value of more than 512 bytes is stored out of line as a text is (6dh) and every path that reads a text reads
it. A definition with a `json` column in its key is not well formed (`row.columns`, `bad def`): no statement makes one (4).

**2. Assignment checks the JSON (choice).** `json.assign`, called by `eval.assign` for a column of `json`: a `json` value as it is, a `jsonb` as its
canonical text, a literal or a parameter of no type read by 6dm 2's grammar (not JSON: the row's error 4, `22P02`, a constant's too); a null stays null; any
other type `42804`. Every write goes through it: `insert ... values`, `update ... set`, `on conflict do update`, `returning`, parameters, a column's
default (checked when the table is made, `22P02` for a default that is not JSON, `42804` for one of an integer), `alter table add column ... json default`,
and a generated column. Where the value is staged it becomes a text (`execw.staged`, `gencol.fill`, `execc.column_defs`), so `exec.enc` stores its bytes
unchanged. A row whose `json` column holds no JSON is not a row (`row.row_ok`): the log, the past and a branch can hold none. *Refused*, before any row is
written, `engine-unsupported`: a value whose image (3) cannot be made: `\u0000`, a lone surrogate, nesting past 100, an exponent past ±1,000 (6dm 2).

**3. The image is `to_jsonb`'s (choice).** The row's image (6dm's `to_jsonb(row)::text`, C148) writes a `json` column as `jsonb`'s canonical text
(`row.json_image`, by `jsonb.canonical`): keys by length then bytes, the last of a key given twice, numbers as `numeric_out` writes them. The stored bytes and
an answer stay the text as given. So the log, `AS OF`, a fork, a merge, an erase and the shadow run see a `json` column as a text column whose image is
PostgreSQL's; the log carries no column type of its own (the schema text it hashes names the type's number, 6bl), and no IR, spec or verifier changes.

**4. Keys PostgreSQL has no operator for (choice).** When the statement is planned, before any row: an item of a DISTINCT, an ORDER BY (an item or an
expression), a GROUP BY key and the argument of `count(distinct ...)` of type `json` are noted `42883` (`otype.keys`, `execs.select`, `execs.grouped`);
`count(j)` reads only whether it is null. A `json` column in a column's PRIMARY KEY or UNIQUE, in the table's PRIMARY KEY (...) or UNIQUE (...), or in
`create index` is `42704` (`codes.e_no_opclass`, `execc.json_keyed`, `execd.create_index`). `=`, `<>`, `<`, `min` and `max` were already `42883` (6dm 1).
*Refused*, `engine-unsupported`: `create index if not exists` on it (PostgreSQL's `42704` comes before the IF NOT EXISTS the engine reads first), `in (...)`
and a UNION of `json` (PostgreSQL's `42883`; 6dm 1 refuses them as values), `insert ... select` that reads a `json` column and `create temp table ... as
select` of one (a derived table's column of `json`, 6dm 1).

**5. The catalogue.** `information_schema.columns` gives `json` in `data_type` and `udt_name`, and a default always quoted, `'...'::json` (6dt).
RowDescription 114, as 6dm 12.

**Where.** `src/row.cho` (`columns`, `storage_tag`, `row_ok_as`, `json_image`); `src/json.cho` `assign`; `src/eval.cho` `assignable`, `assign`;
`src/execc.cho` (`column_defs`, `json_keyed`); `src/execd.cho` `create_index`; `src/execw.cho` `staged`; `src/gencol.cho` `fill`; `src/otype.cho` `keys`;
`src/execs.cho`; `src/isch.cho`; `src/codes.cho` `e_no_opclass`.

**Measured.**

1. `ENGINE_CHECK_ONLY=jcol PG_E2E_PORT=5631 python3 tests/engine_check.py build/enginecheck` (`tests/engine_jcol.py`, run by `scripts/check.sh`):
   **146 statements none refused, each answered as PostgreSQL 16.15 answers it** (rows, errors, images of each change, the facts): 14 JSON texts stored and
   read back, 14 that are not JSON `22P02`, a text of more than 512 bytes, a parameter holding newlines, `42804` for a text and an integer, a `jsonb` and a
   built object stored, `returning`, `update`, an upsert, a CHECK, a rolled-back transaction, `alter table add column` with three defaults, generated
   columns, the `42883` keys on a table with rows and an empty one, the five `42704` places, `information_schema`; `AS OF` read before and after the
   writes. **14 refused on purpose**, each beside PostgreSQL's answer (the column of `jsonb` twice, the four images of 2, `->`, `->>`, `#>`, `create index
   if not exists`, `in`, `insert ... select`, UNION, a temporary table). `ENGINE_CHECK_ONLY=json` passes with three of 6dm's refusals now `42883` as PostgreSQL's.
2. `PG_E2E_PORT=5631 python3 tests/row_check.py build/rowcheck`: besides its 40 tables, 10 tables of one to three random `json` columns (520 rows of
   objects, arrays, numbers, strings with escapes, keys given twice), every image `to_jsonb`'s; a row holding no JSON, one holding `\u0000`, and a key
   column of `json` refused.
3. `python3 tests/engine_log.py build/engine 300 1` (`jcolumned`): six commits writing `json` columns, their effects exact, the images canonical, verified
   at L2 and by the three verifiers of L3a.
4. A client written for PostgreSQL (`psycopg2`) with `tags json` in its schema, run against the engine and against PostgreSQL 16.15: every answer the same,
   values and type 114, but the message of `22P02` (the engine's `cancho-db: error 22P02`). Its schema file, through `psql -f`, makes its table on the
   engine but for its first line, `drop table if exists`, which the engine's grammar does not take (`syntax`).

**Mutants.** `PG_E2E_PORT=5631 MUTANT_ONLY='jcol:' python3 tests/mutants.py engine $(which cancho)` (judged by `jcol`): 34, all killed, one equivalent written down as not written;
`PG_E2E_PORT=5631 MUTANT_ONLY=json python3 tests/mutants.py row $(which cancho)`: the 8 of `row.cho`, all killed, one equivalent written down as not
written.

**Open.** The message of `22P02` is the engine's, not PostgreSQL's "invalid input syntax for type json". A `jsonb` column; the JSON operators and
functions on a column; `in` and UNION of `json` refused where PostgreSQL says `42883`; `insert ... select` and `create temp table ... as select` of a `json` column; `\u0000`, a lone surrogate,
nesting past 100 and an exponent past 1,000 refused where PostgreSQL stores them; an untyped parameter is described as `text` (6da). The shadow run's
load of a `json` column (its type name read from PostgreSQL's catalogue) is not tested. `drop table if exists` (refused `syntax`, no matter of `json`). Measured against PostgreSQL 16 only (18 not run here). One
machine.

## 6ee. `pg_catalog` for psql's `\d`, `\dt`, `\dn` and `\l`: `pg_class`, `pg_namespace`, `pg_am` and `pg_database`

*Each statement is a choice (marked), a read (with the file), measured (with its command), or open.*

**Why.** psql's backslash commands, and then GUIs that browse a database through pgJDBC's metadata (DBeaver, DataGrip), read `pg_catalog`. 6dt
answered two views of `information_schema`; everything in `pg_catalog` was refused `catalog-relation`. This section closes that gap one measured piece at
a time: first what the clients send, then the pieces in order, each answered as PostgreSQL 16.15 answers it or refused with a tag that names why.

**0. What the clients send (measured).** `sh tools/record_clients.sh 5652` starts a throwaway PostgreSQL 16.15 (`scripts/pg_throwaway.sh`), turns on
`log_statement = all`, makes a database `main` (UTF8, collation C) holding two invented tables and an index, runs each command in a session of its own
behind a marker query, and cuts the server's log into `tests/clients/psql.sql` and `tests/clients/pgjdbc.sql`: statement text only, each under the call
that sent it, with its parameters. psql 16.15 sends **94** statements: 31 for `\d` (1), `\dt` (1), `\d gadget` (12), `\d widget_part` (12), `\di`,
`\dn`, `\l`, `\du`, `\df` (1 each), 49 for their `+` forms and patterns (6en 0), and 14 for `\dv`, `\ds`, `\dT`, `\dx` and theirs (6ep 0). pgJDBC 42.7.15 (`tools/RecordJdbc.java`, the jar from Maven Central held to its SHA-1) sends **47** for what a GUI does on
connecting and browsing: `SET application_name` and `SHOW TRANSACTION ISOLATION LEVEL` on connecting (its startup message sets `DateStyle`,
`TimeZone`, `client_encoding`), `version()`, `current_schema()`, `current_database()`, `current_user`, `session_user`, nine `SHOW`s, then
`getCatalogs`, `getSchemas`, `getTables` twice, and for each table `getColumns`, `getPrimaryKeys`, `getIndexInfo`, `getImportedKeys`,
`getExportedKeys`; `getTypeInfo`, `getProcedures`, `getFunctions`; `getTablePrivileges`, `getColumnPrivileges`, `getBestRowIdentifier`,
`getSQLKeywords`, `getDefaultTransactionIsolation`, `getMaxTableNameLength`; then, in a second connection, `getVersionColumns` and `getUDTs`
(6em), `getProcedureColumns` and `getFunctionColumns` (6eq). Before this section the engine answered none of the 65 the two recordings then held (the recordings through
`origin/main`'s `build/enginecheck`: 49 `catalog-relation`, 11 `unsupported-statement`, 3 `reserved-word`, 1 `engine-unsupported`, 1 for its
`E'...'` string, which 6eu reads).

**1. What they need, by slice (measured from the recordings, `tests/engine_pgcat.py` `recorded`).**

| Slice | Client calls | Relations | Functions, casts, syntax | Session |
|---|---|---|---|---|
| 6ee (this) | `\d`, `\dt`, `\dn`, `\l`, `getCatalogs` | `pg_class`, `pg_namespace`, `pg_am`, `pg_database` | `pg_get_userbyid`, `pg_table_is_visible`, `pg_encoding_to_char`, `array_to_string(datacl, E'\n')` | |
| 6ef: `\d TABLE`'s first three | its lookup, its `pg_class` row, its columns | `pg_attribute` (with psql's subqueries over `pg_attrdef`, `pg_type`, `pg_collation`); `pg_class`'s `relchecks`, `relhasindex`, `relhasrules`, `relhastriggers`, `relrowsecurity`, `reltablespace`, `reloftype`, `relreplident` | `format_type`, `pg_get_expr`; `::regtype`; `OPERATOR(pg_catalog.~)`, `COLLATE pg_catalog.default`; a relation's oid answered and read back by the next statement | |
| 6eg: the rest of `\d TABLE` | its other 9 statements, and the checks' | `pg_index`, `pg_constraint`, `pg_policy`, `pg_roles`, `pg_statistic_ext`, `pg_publication*`, `pg_trigger`, `pg_inherits`; `pg_class`'s `reloptions` | `pg_get_indexdef`, `pg_get_constraintdef`, `pg_get_triggerdef`, `pg_partition_ancestors`; `::regclass` | |
| 6eh: the session | pgJDBC's connect | | `version()`, `current_schema()`, `current_database()`, `current_catalog`, `current_user`, `session_user` | `SET application_name`, `SHOW` of 9 settings and the isolation level |
| 6ei: JDBC metadata | `getSchemas`, `getTables`, `getColumns`, `getPrimaryKeys`, `getIndexInfo`, `getImportedKeys`, `getExportedKeys`, `getProcedures`, `getFunctions` (recognized by their text, not computed from these relations) | `pg_description`, `pg_settings`, `pg_proc`, and the next slice's | `current_schemas`, `pg_type_is_visible`, `pg_get_function_result` | |
| 6ej: `getTypeInfo` | `getTypeInfo` | `pg_type` | | |
| 6ek: `\di`, `\du`, `\df` (recognized by their text) | `\di`, `\du`, `\df` | `pg_index`, indexes as rows of `pg_class`; `pg_roles`, `pg_proc` | `pg_function_is_visible`, `pg_get_function_arguments` | |

**`\d TABLE` is cut from this slice (choice).** It is twelve statements over twelve relations, five functions that print SQL, two casts, and an oid that
one statement answers and the next reads; psql stops at the first that fails, so an answer for fewer than all twelve prints nothing. A smaller exact piece
comes first; 6ef answers the first three of the twelve, 6eg the rest.

**2. Four relations computed into the room (choice).** As 6dt's views: `pg_class`, `pg_namespace`, `pg_am` and `pg_database`, bare or qualified
`pg_catalog.`, any case, where a table is read, are computed in `prepare` (`src/pgcat.cho` `rewrite`, in `front.body` before FILTER and 6dt) into a room
table written `"#dN" <alias>`. The columns built are the ones psql's four commands and `getCatalogs` read:
- `pg_class`: `oid`, `relname`, `relnamespace`, `relowner`, `relam`, `relkind`, `relpersistence`, `relispartition`. A row for each table of the
  branch (`r`, access method 2 `heap`), each sequence (`S`, 0), and, for each identity column (a `serial` is one), the sequence PostgreSQL makes for it,
  named `TABLE_COLUMN_seq`; all in `public` (2200), owned by `postgres` (10), `relpersistence` `p`.
- `pg_namespace`: `oid`, `nspname`, `nspowner`. PostgreSQL 16.15's four schemas of a new database, exactly: `pg_catalog` 11, `pg_toast` 99, `public`
  2200 owned by `pg_database_owner` (6171), `information_schema` 13256, the others owned by `postgres`.
- `pg_am`: `oid`, `amname`, `amtype`. PostgreSQL's seven: `heap` 2 (`t`), `btree` 403, `hash` 405, `gist` 783, `gin` 2742, `brin` 3580, `spgist` 4000.
- `pg_database`: `oid`, `datname`, `datdba`, `encoding`, `datlocprovider`, `datistemplate`, `datallowconn`, `datconnlimit`, `dattablespace`,
  `datcollate`, `datctype`, `daticulocale`, `daticurules`, `datcollversion`: 4.
Measured: `psql -c "select relnamespace, relkind, count(*) ... from pg_class group by 1, 2"` and the like on a database made `encoding 'UTF8' lc_collate
'C' lc_ctype 'C' template template0` of a throwaway 16.15. A user's table there is owned by the role that made it, `relam` 2, `relpersistence` `p`; its
`bigserial` makes `TABLE_COLUMN_seq` (`S`, `relam` 0) and its key an index (`i`, 403).
- *Refused `catalog-column`*: a column of these relations not built (`relpages`, `datfrozenxid`, ...), `*` or `alias.*` among their items, and a name
  of the room's own (`"#u"`).

**3. Types and the functions psql calls (choice).** `name` as 6dt's; `"char"` (`relkind`, `amtype`, `datlocprovider`) stored as a text and sent as 18
(`typlen` 1); `oid` stored and computed as an integer and sent as 26 (`typlen` 4); `datcollate` and the other locale columns `text`. Two kinds of `oid`:
PostgreSQL's own numbers (a schema's, an access method's, `relnamespace`, `relowner`, `relam`, `datdba`, `dattablespace`) are answered; the numbers the
engine gives (`pg_class.oid`, 6ef 1; `pg_database.oid`) are not PostgreSQL's, so they may only be compared for equality with another oid column
(`c.oid = d.oid`) or a literal, or be an item of a SELECT (6ef 1); any other use is refused `catalog-oid`. An `oid` in arithmetic, an aggregate or a call
that gives no boolean is `catalog-type` (the evaluator's integer, where PostgreSQL's type or operator differs). A CASE is `catalog-type` only where one
of its results is a column of the catalogue (6dt 3's rule was any column in it); psql's `CASE c.relkind WHEN 'r' THEN 'table' ... END` is a `text`.
The functions psql calls are written as hidden columns of the room's (`src/pgcat.cho` `calls`): `pg_get_userbyid(A.relowner)` (or `nspowner`,
`datdba`) as `A."#u"`, the owner's name; `pg_table_is_visible(A.oid)` as `A."#v"`; `pg_encoding_to_char(A.encoding)` as `A."#e"`;
`array_to_string(A.datacl, E'\n')` as `A."#a"` (null: a branch has no ACL). An item that is such a call with no alias is named as PostgreSQL names it.
psql's `E'\n'` is a plain string of a newline by the time the statement is read (6eu); `array_to_string`'s second argument must be that string,
its one byte.
- *Refused `catalog-function`*: one of these four functions on another column, or bare (`pg_table_is_visible(oid)`: psql writes `c.oid`),
  `array_to_string` with another separator, and any
  other `pg_catalog.f(` in a statement that reads these relations.

**4. `pg_database` lists the branches (choice).** A branch is the database name a client logs in to (6dc), so each is a row: `datname` the branch's
name, owned by `postgres`, `encoding` 6 (`UTF8`), `datlocprovider` `c`, collation and ctype `C`, not a template, `datallowconn` true, `datconnlimit`
-1, `dattablespace` 1663, the ICU columns and `datacl` null; as PostgreSQL 16.15 makes a database with `encoding 'UTF8' lc_collate 'C' lc_ctype 'C'
template template0` (measured as above). The server gives the statement the names of its branch table (`src/serve.cho` `databases`, before
`drive.prepare`); the test program has `main` alone. PostgreSQL's `postgres`, `template0` and `template1` are no rows: there are no such databases to
log in to. So `\l` prints the branches, and `getCatalogs` lists them.

**5. PostgreSQL's own rows (choice: answered only where none can reach the answer).** `pg_namespace`, `pg_am` and `pg_database` hold every row
PostgreSQL would (4 above). `pg_class` does not: PostgreSQL has 415 relations of its own in a new database (`pg_catalog` 64 tables, 76 views, 124
indexes; `pg_toast` 41 TOAST tables and 41 indexes; `information_schema` 4 tables and 65 views), and the branch's indexes. As 6dt 2, the frame's WHERE
is cut at its ANDs and a probe counts, over the rows not held (`relkind`, `relnamespace`, `pg_table_is_visible`, the schema's name and the
relation's: `r`/`v`/`i` of 11, visible, and `r`/`v` of 13256, not visible, by their names; `t`/`i` of 99, not visible, of no name; `i` of 2200,
visible, the branch's indexes by their names: 6ef 2, 6en 3), the rows its usable conjuncts keep; it must be 0. A conjunct is usable if it names only `c.relkind`, `c.relnamespace`, `pg_table_is_visible(c.oid)`, and the `nspname` and `oid` of a `pg_namespace`
joined to it by `n.oid = c.relnamespace` (the whole of an ON, or a conjunct of a WHERE with no OR at its depth), read as the class row's own. `\d`'s
`relkind IN ('r','p','v','m','S','f','')` and `nspname <> 'pg_catalog'`, `!~ '^pg_toast'`, `<> 'information_schema'` keep none.
- *Refused `catalog-system`*: a probe that counts one (`select count(*) from pg_class`, `relkind = 'r'` alone, `relnamespace = 2200` alone);
  `pg_class` on the side of an outer join that may be null, or with RIGHT, FULL or NATURAL in its frame; no WHERE; a table whose name begins `pg_`
  (PostgreSQL's `pg_table_is_visible` could hide it behind one of its own); an identity's sequence whose name PostgreSQL would have chosen otherwise
  (`TABLE_COLUMN_seq` past 63 bytes, which it cuts, or a name a relation already has, which it numbers).
- *Refused `catalog-temporary`*: as 6dt 4, while the connection holds a temporary table.
- *Refused `catalog-relation`*: every other relation of `pg_catalog`, qualified or bare where a table is read, before anything is said of its columns.
- *Refused `catalog-write`*: a write to any of them (6dt 5).

**Out of scope here.** Roles: `postgres` is every relation's and branch's owner (`pg_get_userbyid` answers by that rule, not from a table of roles).
Comments (`pg_description`) and privileges (`datacl`, `relacl`) but a schema's (6en 4), tablespaces, partitions, `pg_class`'s statistics columns (`reltuples`, `relpages`), and
`pg_database`'s `datfrozenxid`, `datminmxid`. A row's oid is the engine's, not PostgreSQL's (6ef 1).

**Where.** `src/pgcat.cho` (with `src/pgdesc.cho`, 6ef); `src/front.cho` (`rewrite`, `body`); `src/row.cho` (`t_char`, `t_oid`, `t_oidk`, `eval_type`); `src/otype.cho` `item`;
`src/answer.cho` `oid`; `src/wire.cho` `type_size`; `src/subq.cho` (`dbs`, `set_databases`); `src/serve.cho` `databases`; `src/isch.cho` (`def_of`'s
letters); `src/codes.cho` (`catalog-function`, `catalog-oid`).

**Measured.**

1. `ENGINE_CHECK_ONLY=pgcat PG_E2E_PORT=5653 python3 tests/engine_check.py build/enginecheck` (`tests/engine_pgcat.py`, run by `scripts/check.sh`):
   scenes `main` 65, `hidden` 3, `taken` 4, `long` 2, `empty` 3. psql's recorded `\d`, `\dt`, `\dn` each answered as PostgreSQL 16.15 answers them, rows,
   names and types, with a `bigserial`, a sequence, an identity and an index in the branch, and with none; 21 more statements answered (`pg_class` joined
   to `pg_namespace` by an ON and by a WHERE, a LEFT JOIN to `pg_am`, a parameter, `c.oid = d.oid`, a table joined, `pg_table_is_visible`, a table
   dropped, a string `E'\n'` compared); **39 refused on purpose**, each beside PostgreSQL's answer: 17 `catalog-system`, 5 `catalog-column`, 6
   `catalog-function` (`array_to_string` with `E'\n,'` and with `E'\t'` among them), 3 `catalog-oid`, 2 `catalog-type`, 3 `catalog-relation`, 2
   `catalog-write`, 1 `catalog-temporary`. psql's recorded `\l`: the branch's row is PostgreSQL's row of its
   own database made as above (9 columns, their names and types). Where a later major changes the answer, PostgreSQL 16's is recorded beside the
   statement (`PG16`, `L16` in `tests/engine_pgcat.py`): on 16 the live answer must equal it, on another major (CI's PostgreSQL is 18.7) the engine is
   held to it. Two statements: `select oid, nspname from pg_namespace order by oid` (18 gives `information_schema` the oid 13330) and `\l` (17 renamed
   `daticulocale`, so psql 16's statement is 42703 there).
2. The recordings through the test program (the same command): psql's 94, **4 answered** by this slice (`\d`, `\dt`, `\dn`, `\l`), 6 more by
   6ef, 18 by 6eg, 3 by 6ek, 43 by 6en and 12 by 6ep, 8 refused on purpose (6en 2, 6ep 1); pgJDBC's 69, **1 answered** by this slice (`getCatalogs`), 19 more by 6eh, 16 by 6ei, 3 by 6ej, 9 by
   6em, 2 by 6eq, 17 by 6er, 1 by 6et and 1 by 6eu: all 69.
3. psql 16 against the server (`tests/engine_wire.py`, `with_psql`): `\d`, `\dt` and `\dn` print what they print against PostgreSQL, with a table and a
   `bigserial` table. `tests/engine_branches.py`: `pg_database` lists the five branches, from `main` and from a branch.
4. `ENGINE_CHECK_ONLY=catalog`: 6dt's scenes as before, its `pg_class` refusal now `pg_index`'s.

**Mutants.** `PG_E2E_PORT=5653 MUTANT_ONLY='pgcat: ' python3 tests/mutants.py engine $(which cancho)` (judged by `pgcat`): 37, all killed; 2
`branches:` (`src/serve.cho`, judged by `tests/engine_branches.py`: `MUTANT_ONLY='branches: pg_database' python3 tests/mutants.py wire $(which cancho)`),
both killed; and 6dt's 2 `cat:` mutants this slice moved, both killed.

**Open.** Roles other than PostgreSQL's own (6ek 3, 6en 3). The type of a parameter of no type compared
with a column of these (its Describe refused, as 6dt 3).

## 6ef. psql's `\d TABLE`, its first three statements: the lookup, the table's row of `pg_class`, its columns in `pg_attribute`

*Each statement is a choice (marked), a read (with the file), measured (with its command), or open.*

**Why, and the cut (choice).** psql's `\d TABLE` sends 12 statements (6ee 1), and it stops at the first one that fails. This slice answers the first three,
exactly as PostgreSQL 16.15 answers them. They are numbered by their place in `tests/clients/psql.sql`, after `\d` (S1) and `\dt` (S2):
- S3 finds the table by its name (`c.relname OPERATOR(pg_catalog.~) '^(NAME)$' COLLATE pg_catalog.default`);
- S4 reads the table's row of `pg_class` by the oid S3 answered;
- S5 reads its columns from `pg_attribute`, with its defaults and collations.

The other nine (S6 to S14) read the table's indexes and constraints, then relations that are empty for a branch; 6eg answers them. psql's
recorded `\d gadget` and `\d widget_part` (6ee 0) are 24 statements, so 6 are this slice's.

**1. The oids are the engine's own (choice; measured).**
- A table's oid is 16384 plus its number in the tree, as PostgreSQL's first user relations are numbered.
- A sequence's oid is 1,000,000,000 plus its number. The sequence of an identity column is 2,000,000,000 plus its table's number.
- An index has no row; DBeaver's statements of indexes give it an oid of 4,100,000,000 plus a number (6fd 2). A TOAST table has no oid and no row.
- PostgreSQL's oids are not reproduced: they depend on the history of the cluster.
- Every relation of PostgreSQL's own has an oid below 16384. In a new 16.15 database there are 413, the greatest being 13604. A table's TOAST table
  and its indexes are above. Measured with `psql -At -c "select count(*), max(oid::int8) from pg_class where oid < 16384"` on a throwaway
  (`scripts/pg_throwaway.sh`).
- A statement may name a relation only by an oid of 16384 or more. One of PostgreSQL's own (`c.oid = '1259'`) is refused `catalog-system`, because
  its answer would be PostgreSQL's catalogue.
- As 6ee 3 says, such an oid may be:
  - an item of a SELECT, sent as `oid` (26), which psql reads and sends back;
  - compared with `=` to a literal (`'16385'` or `16385`, either side);
  - compared with `=` to another oid column, as before.
  Anything else is refused `catalog-oid`: `max(c.oid)`, `ORDER BY c.oid`, `min(a.attrelid)`.
- The harness compares an oid by the relation it names: each side's oid is written as the table's name (`tests/engine_pgdesc.py` `placed`).

**2. `pg_class` for S3 and S4 (choice; measured).** 6ee's room gains the columns S4 reads, each with PostgreSQL 16.15's value for a table and a sequence
that the engine can make:

| Column | Value |
|---|---|
| `relchecks` | the table's checks, plus its ranges (6x), which PostgreSQL keeps as checks |
| `relhasindex` | true for a table, since every table has a key; false for a sequence |
| `relhastriggers` | true if a reference is from the table or to it (PostgreSQL's foreign-key triggers are on both tables) |
| `relhasrules`, `relrowsecurity`, `relforcerowsecurity` | false |
| `reltablespace`, `reloftype` | 0 |
| `relreplident` | `d` for a table, `n` for a sequence |

The checks and references are read from the catalog keys `0x09` to `0x0b` (`pgdesc.facts`). That reading passes over the head of the log
(`0x00000000 0x04`, 6ah), which the server keeps and which comes before them. The harness runs its engine under `!log`, so the head is there.

- *Forms.* S3's pattern `OPERATOR(pg_catalog.~) '^(NAME)$'` is written `= 'NAME'`, and `COLLATE pg_catalog.default` is dropped. The engine's regex
  has no groups, and a `NAME` with no `.` (each `\c` the character c) matches exactly itself, so these give the same answer; another pattern is
  6en 1's.
- *S4's other forms.*
  - The CASE over `c.reloftype` ... `::regtype::text` is written as a hidden text column of the room, and named `reloftype` as PostgreSQL names it.
  - `LEFT JOIN pg_catalog.pg_class tc ON (c.reltoastrelid = tc.oid)` is left out when `tc` is not read elsewhere. A TOAST table has no row
    (`pgdesc.prepass`).
- *The probe (6ee 5).* Three more conjuncts may stand in a WHERE:
  - `c.oid = <oid of 16384 or more>`, which no row of PostgreSQL's own meets;
  - `c.relname = 'NAME'` with `NAME` not beginning `pg_`;
  - `c.relname ~ '^X$'`, a pattern as 6en 1 writes it.

  The probe rows of `pg_catalog`'s and `information_schema`'s relations carry their names, `pg_toast`'s none (6en 3). The branch's indexes
  are rows of the probe by their names. These are each table's key (`TABLE_pkey`, cut to 63 bytes as PostgreSQL cuts it) and every index of the tree.
  So `c.relname = 'shelf_pkey'` is refused `catalog-system`, since its answer is an index row the room does not hold, and `c.relname = 'shelf'` is
  answered.
- *Refused `catalog-system`, as 6ee 5 refuses it.*
  - A name PostgreSQL would have given otherwise: an index, a table or a sequence named as another relation's key or identity sequence, where
    PostgreSQL would number one of them. Read with `btree.get` of the table and sequence keys (`pgdesc.taken`) and over the list of names.
  - A name beginning `pg_`; a name or a pattern one of PostgreSQL's own relations has or passes (6en 3).
- *Refused `catalog-column`.* `reltoastrelid` and every other column not built.

**3. `pg_attribute` (choice; measured).** It is a room computed as 6ee's relations are, with the columns S5 reads plus `atttypmod`, `attisdropped`
and `attcollation`. Its rows are built for the relations that the statement names by oid (`pgdesc.ties`): every alias of it must be tied by a conjunct
`A.attrelid = <oid>` of its frame's WHERE, at no OR's depth. Otherwise the statement is refused `catalog-system`: with no tie, with the tie inside an OR,
or with the tie in an ON.

A table's rows, measured beside PostgreSQL 16.15:
- *Its columns.* `attnum` from 1, and `attnotnull` (a key is not null).
- *`atttypid`, `atttypmod` and `format_type`.* The types a table of the engine's may have: `integer` 23, `bigint` 20, `smallint` 21, `boolean` 16,
  `text` 25, `json` 114, `timestamp without time zone` 1114, `timestamp with time zone` 1184. `atttypmod` is -1. The engine refuses any other type in
  `CREATE TABLE` (`engine-unsupported` or `unknown-type`).
- *`attcollation`.* 100 for `text`, 0 otherwise.
- *The six system columns.* `tableoid` -6 to `ctid` -1, with their types.

A sequence's rows are `last_value`, `log_cnt` and `is_called`. An identity column's sequence has the same three.

`format_type(A.atttypid, A.atttypmod)` is the room's hidden `#f`. A call to it otherwise is refused `catalog-function`.

psql's two subqueries in S5 are recognised whole and written as hidden columns of the room (`pgdesc.prepass`). They read `pg_attrdef`, `pg_type` and
`pg_collation`, which are not rooms here.
- `(SELECT pg_get_expr(d.adbin, d.adrelid, true) FROM pg_attrdef d WHERE ...)` becomes `A."#x"`. It holds a column's default as PostgreSQL prints it:
  6dt's `column_default` (`isch.default_text`), and `now()`.
- `(SELECT c.collname FROM pg_collation c, pg_type t WHERE ...)` becomes `A."#l"`. It is null: a branch's columns have their type's collation.

Each subquery is named as PostgreSQL names the bare item (`pg_get_expr`).

A correlated subquery over a room table takes one correlation, and psql's two take two each. So `pg_attrdef`, `pg_type` and `pg_collation` read in any
other form are refused `catalog-relation`, including a subquery that differs from psql's.
- *Refused `catalog-column`: what the engine does not keep as PostgreSQL does.*
  - An identity column made before the engine kept how it was declared (6ej 1): its `attidentity`, its `atthasdef`, and its default. A `serial`'s and
    a `generated always as identity` column's are answered (6ej 2).
  - A generated column's expression.
  - A default the engine cannot print as PostgreSQL does.

  The statement is refused if it reads one of these for such a column (`pgdesc.unknown`). For the same table, S3 and S4 are answered.
- *Refused `catalog-column`.* `attlen`, every other column not built, and a hidden name of the room's (`"#x"`).

**Out of scope here.** S6 onward (6eg). `pg_attribute` for an index, a view or a TOAST table. A column's options. Dropped columns
(the engine renumbers no column). A column's statistics target and comment are `\d+ TABLE`'s, the default's and none (6en 4).

**Where.** `src/pgdesc.cho` (new: the oids, `pg_attribute`, `prepass`, `ties`, `facts`); `src/pgcat.cho` (`pg_class`'s columns, `build_class`,
`class_probe_rows`, `conjuncts`, `rewrite`, `rooms`); `src/isch.cho` (`default_text`, `def_of`'s `s`).

**Measured.**

1. `ENGINE_CHECK_ONLY=pgcat PG_E2E_PORT=5671 python3 tests/engine_check.py build/enginecheck` (`tests/engine_pgdesc.py`, run by `tests/engine_pgcat.py`
   and `scripts/check.sh`).
   - The tables are invented and cover a key, a unique column, defaults of each kind, `json`, a check, a range, a reference, an index, a table with no
     default, a sequence, an identity, a `serial`, a generated column, and a 63-byte name whose key name PostgreSQL cuts.
   - **40 statements are answered as PostgreSQL 16.15 answers them**: rows, names and types, each oid as the relation it names.
     - S3, S4 and S5 in psql's own text for `shelf`, `bin`, `loose`, the sequence `counter_no`, (6ej) the identity and `serial` tables and
       `"Spindle"` (`"Id" bigserial`), and (6es) `ledger` (`generated by default as identity`).
     - S3 and S4 for the generated table.
     - Twelve more: system columns, types, a UNION ALL of two tables, `pg_attribute` joined to its class, a sequence, a count, `pg_class`'s new
       columns, lookups by name and oid that find nothing, a name looked up in every schema (6en 3), (6ej) the identity's and the `serial`'s
       `attidentity` and `atthasdef`, and (6es) `ledger`'s.
   - **35 are refused on purpose**, each beside PostgreSQL's answer:

     | Tag | Count |
     |---|---|
     | `catalog-system` | 19 |
     | `catalog-column` | 5 |
     | `catalog-relation` | 4 |
     | `catalog-oid` | 4 |
     | `catalog-function` | 3 |

     Four of the `catalog-system` refusals are branches of their own, each with a name that collides; the same statement is answered in each
     branch before its colliding name is made.
   - On 16, the live answers must equal PostgreSQL 16's recorded ones (`RECORDED`). On another major the engine is held to them and the server is not
     asked.
2. The recordings through the test program (the same command):
   - psql's: 6ee's 4 and S3 to S5 of `\d gadget` and of `\d widget_part` answered; 6eg 2 counts the rest of these, 6en 2 the others.
   - pgJDBC's 34: as in 6ee 2.
3. psql 16.15 `\d shelf` against the server (`build/engine`) and against PostgreSQL 16.15, with the same table (a key, a unique `text`, two defaults, a
   check): each of S3 to S5, run by `psql -A -f` on both, gives the same rows, except S3's `oid`, which is the engine's own (16385). psql's whole
   `\d TABLE` is 6eg 3.

**Mutants.** `PG_E2E_PORT=5671 MUTANT_ONLY='pgcat: ' python3 tests/mutants.py engine $(which cancho)`, judged by `pgcat`: 89, all killed (52 of them this slice's, 6ee's 37 with the ones it moved).

**Open.** The oid of a relation across a dump and restore.

## 6eg. psql's `\d TABLE` whole: its indexes, checks, references both ways, and the relations a branch has nothing in

*Each statement is a choice (marked), a read (with the file), measured (with its command), or open.*

**Why, and the cut (choice).** After S5 (6ef), psql 16 sends up to ten statements for a table and prints nothing until each is answered. In psql's
order, as `tests/clients/psql.sql` records them for `\d gadget` (S6 to S14) and `psql -E` shows the one of checks:

| Statement | Reads | Sent |
|---|---|---|
| S6 | its indexes: `pg_index`, `pg_class`, `pg_get_indexdef`, `pg_get_constraintdef`, `pg_constraint` | always |
| (checks) | its checks: `pg_constraint`, `pg_get_constraintdef` | when `relchecks` > 0 |
| S7 | its references: `pg_constraint`, `::regclass` | when `relhastriggers` |
| S8 | the references to it: `pg_constraint`, `pg_partition_ancestors`, `::regclass` | when `relhastriggers` |
| S9 | its policies: `pg_policy`, `pg_roles` | always |
| S10 | its statistics: `pg_statistic_ext` | always |
| S11 | its publications: `pg_publication` and three more | always |
| S12 | its triggers: `pg_trigger` | when `relhastriggers` |
| S13, S14 | its parents and children: `pg_inherits` | always |

This slice answers all ten. They read eleven relations and five functions that no other statement of psql's needs, so each is recognised whole, in
psql 16's text, rather than as rooms any statement could read (as 6ee's are).

**1. The statements recognised whole (choice; measured).** `src/pgfoot.cho` holds psql 16's text of each, its runs of white space made one space, with
`@` where the table's oid stands (`template`). A statement is one of them when its text, so squashed, is the template with every `@` the same digits
(S8 holds the oid twice, S11 four times). Anything else, a statement that goes on after psql's or two different oids, is no template and goes on as any
statement does (6ee: `pg_index` and `pg_constraint` are refused `catalog-relation`).
- The oid is read as 6ef 1 gives it: below 16384 (PostgreSQL's own relations) the statement is refused `catalog-system`; a table's gives its rows; any
  other (a sequence's, none) gives no rows, as PostgreSQL gives for a sequence and for an oid no relation has.
- The answer is a table of the room (6ee), computed for that oid, and the statement is written over it: `SELECT A.relname, ... FROM "#dN" A ORDER BY
  ...`, each item named as PostgreSQL names it (`pg_get_expr` twice in S9, `?column?` twice in S11) and ordered as psql orders it.
- Hooked in `front.rewrite` before anything else reads the text.
- *Types.* PostgreSQL's for each item, measured on 16.15 with the statements below: `name` 19, `"char"` 18, `oid` 26, `regclass` 2205 (new: the
  room's type 23, a text to the evaluator, four bytes to a client), `integer`, `boolean`, `text`.
- psql 18 writes some of these statements otherwise, so its `\d TABLE` is not recognised and is refused as above (open).

**2. S6, the indexes (choice; measured).** A row for the key and one for each index of the table (`0x00000000 0x01`, 6bo), as PostgreSQL 16.15 gives
them:
- the key: `TABLE_pkey` (6ef 2's name), `CREATE UNIQUE INDEX TABLE_pkey ON TABLE USING btree (cols)`, `PRIMARY KEY (cols)`, contype `p`;
- a unique constraint's index (6bo's `TABLE_COL_key`): `CREATE UNIQUE INDEX ...`, `UNIQUE (cols)`, contype `u`;
- an index: `CREATE [UNIQUE] INDEX name ON TABLE USING btree (cols) [WHERE col]`, the constraint's three columns null;
- every name quoted as `quote_ident` quotes it: a capital, a byte other than a lower-case letter, digit or `_`, or one of the 156 keywords PostgreSQL
  16 does not leave bare (`select count(*) from pg_get_keywords() where catcode <> 'U'`, the list in `src/pgexpr.cho`);
- `indisclustered` false, `indisvalid` true, `indisreplident` false, `condeferrable` and `condeferred` false, `reltablespace` 0.

**3. The checks (choice; measured).** Each check of the table (`0x00000000 0x09`, 6bz) by its name, its text as `pg_get_constraintdef(oid, true)`
prints it, from the IR the engine keeps (`pgexpr.check_def`); and each range (6x), named `TABLE_COL_check` and printed `CHECK (c >= lo AND c <= hi)`.
The forms printed, each measured beside PostgreSQL 16.15:
- comparisons (`=`, `<>`, `<`, `<=`, `>`, `>=`) of integer, text and boolean columns, constants, `length(text column)`, and arithmetic of two of these
  in parentheses (`(a + 1) > 2`); `~~`, `!~~`, `~~*`, `!~~*` for LIKE and its kind; `~`, `!~`, `~*`, `!~*`;
- `IS [NOT] NULL`; a boolean column alone; `IN` and `NOT IN` of an `integer` or `smallint` column (`= ANY (ARRAY[1, 2])`, `<> ALL (...)`) or a text
  one;
- AND, OR and NOT, an OR in an AND and anything but a comparison in a NOT in parentheses (`NOT (NOT f)`), nothing else (`NOT a > 0`);
- an integer constant of no sign as its digits, a negative one `'-3'::integer`, one past `integer` `'3000000000'::bigint`; a text `'it''s'::text`;
  `true`, `false`.

Anything else (another function, an `in` of a `bigint` column, which PostgreSQL writes `ARRAY[1::bigint, ...]`) refuses the statement
`catalog-function`, as does a range beside a check of its table whose name begins as the range's (which of them PostgreSQL named first is the order
they were written in, not kept).

**4. S7 and S8, the references (choice; measured).** A reference from the table (`0x0a`, 6ca) and one to it (`0x0b`), each named `TABLE_COL_fkey` as
PostgreSQL names it, `FOREIGN KEY (col) REFERENCES other(key)` with ` ON DELETE CASCADE` or ` ON DELETE SET NULL`, the other table as `regclass`
(its name, quoted where `quote_ident` quotes it). A name past 63 bytes, which PostgreSQL cuts, refuses the statement `catalog-system`.

*Names PostgreSQL would have given otherwise.* PostgreSQL chooses a constraint's name so that no other constraint of the schema has it
(`ChooseConstraintName`), and numbers the later. So S6 to S8 are refused `catalog-system` where two constraints of the branch have one name: a key's,
a unique constraint's, a check's (named or not), a range's, a reference's (`pgfoot.names_once`); and where an index's name collides as 6ef 2 refuses
it (`pgcat.named_so`).

**5. S9 to S14 (choice; measured).** No rows: a branch has no policies, statistics, publications, triggers of its own (PostgreSQL's triggers of a
reference are internal and psql reads none) or inheritance. The rooms are empty with PostgreSQL's names and types.

**Out of scope here.** psql 18's text. A self-reference and a name with a space, which the engine refuses at `CREATE`. `\d+` is 6en's. A table with an identity
column made before 6ej, refused at S5 (6ef 3); one made since is answered (6ej 2).

**Where.** `src/pgfoot.cho` (new: the templates, the rooms, the names), `src/pgexpr.cho` (new: `quote_ident`, a check's text), `src/front.cho`
(the hook), `src/pgcat.cho` (`named_so`), `src/row.cho` (`t_regclass`), `src/isch.cho` (`def_of`'s `r`), `src/answer.cho` and `src/wire.cho` (2205).

**Measured.**

1. `ENGINE_CHECK_ONLY=pgcat PG_E2E_PORT=5673 python3 tests/engine_check.py build/enginecheck` (`tests/engine_pgfoot.py`, run by `tests/engine_pgcat.py`
   and `scripts/check.sh`).
   - The tables are invented: a key, a unique column, defaults, a check and a reference to it (`depot`, `crate`); a partial index, a unique index of
     two columns, quoted names, a keyword as a column, a reference that sets null (`node`); a range, two references in an order that is not their
     names', one that cascades, and a later table's reference (`leaf`, `bolt`); 73 checks of the forms in 3 (`ck` to `ck4`).
   - **110 statements are answered as PostgreSQL 16.15 answers them**: the ten for each of ten tables, and the ten for an oid no relation has.
   - **40 are refused on purpose**, each beside PostgreSQL's answer on 16: `catalog-system` 34 (three oids below 16384, a range and a check, a
     reference's name cut, from either table, and seven branches of their own, each with two constraints of one name, or an index named as a key, S6
     to S8 refused and answered before the second), `catalog-function` 4 (`lower(t) <> ''`, `lower(t) = t`, `octet_length`, an `in` of a `bigint`), `catalog-relation` 2 (two
     different oids, a statement that goes on after psql's).
   - On 16 the live answers must equal the recorded ones (`ROWS`, `HEADS`); on another major the engine is held to them and the server is not asked.
2. The recordings (the same command): of the 31 statements of psql's first ten commands (6ee 0: no `+` or pattern), **28 answered** by 6ee, 6ef and this slice (6ee's 4, 6ef's 6, and S6 to S14 of `\d gadget` and
   `\d widget_part`), the other 3 (`\di`, `\du`, `\df`) by 6ek; pgJDBC's 34 as in 6ee 2.
3. psql 16.15 against the server and against PostgreSQL 16.15, the same statements: `\d depot` and `\d crate` print the same bytes
   (`tests/engine_wire.py` `with_psql`, run by `scripts/check.sh` where `psql` is 16; 28 statements, 111 lines). By hand, with
   `psql -X -c '<ddl>' ... -c '\d hub' -c '\d node' -c '\d leaf' -c '\d widget_part' -c '\d ck' -c '\d ck2'` against `build/engine` and a throwaway
   (`scripts/pg_throwaway.sh`): the same 146 lines.

**Mutants.** `PG_E2E_PORT=5673 MUTANT_ONLY='pgcat: ' python3 tests/mutants.py engine $(which cancho)`, judged by `pgcat`: 153, all killed
(64 of them this slice's).

**Open.** psql 18's text of these statements, recorded beside 16's.

## 6eh. The session pgJDBC opens: `SET application_name`, `SHOW`, and the session's functions

*Each statement is a choice (marked), a read (with the file), measured (with its command), or open.*

**Why (choice).** A GUI reaches a database through a driver, and DBeaver and DataGrip through pgJDBC. Before this slice pgJDBC's
`DriverManager.getConnection` failed at its first statement. What it sends (read: `tests/clients/pgjdbc.sql`, recorded by `tools/record_clients.sh`
from PostgreSQL 16's log): a startup message with `client_encoding`, `DateStyle` and `TimeZone`, then `SET application_name` by the extended
protocol; then what a GUI asks of the connection, statements 2 to 14 and 19 of the recording: `SHOW TRANSACTION ISOLATION LEVEL`
(`getTransactionIsolation`), `version()`, `current_schema()`, `current_database(), current_user, session_user`, `current_catalog`, and `SHOW` of
`search_path`, `server_version`, `server_encoding`, `client_encoding`, `TimeZone`, `DateStyle`, `standard_conforming_strings`, `transaction
isolation level` and `max_identifier_length`. Measured by hand with `log_statement = all` on a throwaway PostgreSQL 16.15
(`scripts/pg_throwaway.sh`): pgJDBC 42.7.15's connect, `getCatalogs` and a `select` send the `SET`, the `getCatalogs` statement (6ee) and the
`select`, nothing else.

**1. `SHOW` (choice; measured).** Ten settings, answered by the server itself before a statement is read as SQL (`sessq.which`, from
`serve.answer` and `proxy/enginecheck.cho`), as PostgreSQL 16.15 answers them: a RowDescription of one `text` column (oid 25, size -1) named by
the setting's own spelling (`TimeZone`, `DateStyle`, `transaction_isolation`, whatever the statement's), a DataRow, the tag `SHOW`; by the
extended protocol the same with a Describe of the portal or none, and a Describe of the statement gives the RowDescription.

| Setting | Answer | Why |
|---|---|---|
| `transaction_isolation` (`SHOW TRANSACTION ISOLATION LEVEL`) | `read committed` | PostgreSQL's default; a plain transaction is the database's alone, so at least that |
| `search_path` | `"$user", public` | the default |
| `server_version` | `16.0 (cancho-db engine)` | the engine's own, as its login reports it (`servein.welcome`) |
| `server_encoding`, `client_encoding` | `UTF8` | the engine's strings |
| `TimeZone` | `Etc/UTC` | the engine's times are UTC |
| `DateStyle` | `ISO, MDY` | the default |
| `standard_conforming_strings`, `integer_datetimes` | `on` | |
| `max_identifier_length` | `63` | |

**2. `SET application_name` (choice; measured).** `SET [SESSION] application_name {= | TO} 'value'` is taken outside a transaction, with a value of
printable ASCII of at most 63 bytes (PostgreSQL cuts a longer one and writes `?` for each other byte: the engine does not take what PostgreSQL would
change). It answers the tag `SET`, then, as PostgreSQL does, a ParameterStatus `application_name` only when the value is not the one the connection
last set (kept in the connection's state, `st[31..40]`, `src/layout.cho`); by the extended protocol NoData for a described portal. The value names
nothing else: no log, no `pg_stat_activity`.

**3. The session's functions (choice; measured).** A `select` of `version()`, `current_schema()` (or bare), `current_database()`,
`current_catalog`, `current_user` and `session_user` alone, up to eight, each with an alias (`AS`, quoted or not, or bare and not reserved) or none,
is written over a table of the room holding their one row (`sessq.rewrite`, hooked in `front.rewrite` after psql's `\d TABLE`): `select A.c0 AS
"label", ... FROM "#dN" A`. Each item is named as PostgreSQL names it (an unquoted alias in lower case) and typed as PostgreSQL types it: `version()`
`text`, the others `name` (19, size 64). The values: `PostgreSQL 16.0 (cancho-db engine)`; `public`; the branch the connection is served
(`current_database()` and `current_catalog`, from `branches.name_of`); `postgres` for both users (the engine has one role). Anything else in the
statement (a `FROM`, a `WHERE`, another function, a ninth item) is no such statement and goes on as any statement does.

**4. Refused (choice; measured).** Every other `SET` or `SHOW` but those of `client_min_messages` (6fh 3) is refused `session-setting` (0A000): a setting the engine does not hold (`work_mem`,
`search_path`, `extra_float_digits`), `SHOW ALL`, `SHOW application_name`, `SET LOCAL`, `DEFAULT`, a value PostgreSQL would change; and one longer
than 1,024 bytes, read by its first word past blanks and comments. A `SET` inside a transaction, a Query of several's implicit one too, is refused
`session-in-transaction` (0A000: PostgreSQL would undo it at a rollback and report the old value again). A refusal fails an open transaction, as any
refusal does, and in a failed transaction a `SHOW` or a `SET` is 25P02.

**Out of scope here.** `application_name` and `TimeZone` given in the startup message are not read (psql sends the first; pgJDBC the second, which
the engine answers as `Etc/UTC` whatever it was); a user other than `postgres`; where a ParameterStatus falls when Executes follow a `SET` in one
Sync. pgJDBC's metadata (statements 16 to 18, 20 to 40, 43 to 47, and 49, 50 and 52 to 66 in its simple-protocol mode): 6ei to 6em, 6eq, 6er.

**Where.** `src/sessq.cho` (new: the settings, `which`, the value kept, `rewrite`), `src/serve.cho` (`session_step`, the Describe of a `SHOW`, the
branch given to the statement), `src/front.cho` (the hook), `src/wire.cho` (`one_text_as`, `text_column`, `parameter_v`), `src/subq.cho` (`current`),
`src/codes.cho` (the two tags), `src/layout.cho` (the connection's state, 41 ints where it was 31), `proxy/enginecheck.cho` (`session_line`).

**Measured.**

1. `PG_E2E_PORT=5675 JDBC_JAR=postgresql-42.7.15.jar python3 tests/engine_session.py build/engine build/enginecheck` (run by `scripts/check.sh`,
   without `JDBC_JAR`):
   - **21 statements answered as PostgreSQL 16.15 answers them**, message by message, by the simple protocol, by Parse, Bind, Describe of the
     portal, Execute, Sync, by Parse, Bind, Execute, Sync, and, for each `SHOW`, by a Describe of the statement: the recording's 15 connect
     statements and 6 other spellings (`show timezone;`, `integer_datetimes`, `set session ... to 'it''s'`, a bare `current_schema`, aliases with and
     without `AS`, quoted and in capitals). PostgreSQL 16.15's answers are recorded in the test (`RECORDED`), the engine's version text in place
     of PostgreSQL's and the branch's name in place of the database's; on 16 the live answers must equal them, on another major (CI's 18.7) the
     differences are printed, not judged.
   - **11 refused** `session-setting`, each answered by PostgreSQL; a `SET` in a transaction refused `session-in-transaction` and the transaction
     failed, then 25P02 for a `SHOW` and a `SET`, and the rollback ends it; a `SET` in a Query of several refused; a value of the length of the one
     before reported, the same value again not.
   - pgJDBC 42.7.15 itself (`tests/clients/JdbcConnect.java`, the jar held to its SHA-1): `DriverManager.getConnection`, `getMetaData().getCatalogs()`
     gives `main`, `select 1 + 1` gives 2, against the server.
2. The recordings through the test program (`ENGINE_CHECK_ONLY=pgcat PG_E2E_PORT=5675 python3 tests/engine_check.py build/enginecheck`): pgJDBC's
   68, **19 answered** by this slice (1 before it: `getCatalogs`; the second and third connections' `SET` and `current_catalog` among them; 36 with 6ei's, 39
   with 6ej's, 48 with 6em's, 50 with 6eq's, 67 with 6er's); psql's, answered as in 6ee 2.

**Mutants.** `PG_E2E_PORT=5675 MUTANT_ONLY='sesq: ' python3 tests/mutants.py wire $(which cancho)`, each a server held to
`tests/engine_session.py`: 38, all killed.

**Open.** PostgreSQL 18's answers to these statements, recorded beside 16's where they differ: not measured here (CI's run prints them). Then
psql 18's text of `\d TABLE`, `\di`, `\du`, `\df` (pgJDBC's metadata: 6ei).

## 6ei. pgJDBC's metadata: schemas, tables, columns, keys and indexes, as a GUI's schema browser asks

*Each statement is a choice (marked), a read (with the file), measured (with its command), or open.*

**Why (choice).** A GUI's schema browser (DBeaver, DataGrip) asks pgJDBC, in this order: `getSchemas`, `getTables`, then for the table opened
`getColumns`, `getPrimaryKeys`, `getIndexInfo`, `getImportedKeys` and `getExportedKeys`. Before this slice each was refused `catalog-relation`
(pgJDBC 20 of its 68 recorded statements answered). pgJDBC 42.7.15 asks each by one fixed text over `pg_catalog` (read:
`tests/clients/pgjdbc.sql`, statements 16 to 34), with the filters as parameters it declares `varchar`.

**1. Recognized by their text, answered from the engine's catalogue (choice; measured).** A statement whose text, with its blanks squashed
(`pgfoot.squash`), is one of pgJDBC's (`jdbcmeta.matched`) is written over a table of the room (`jdbcrows.answer`, hooked in `front.rewrite` after
6eh's): `SELECT A.c0 AS "TABLE_SCHEM", ... FROM "#dN" A ORDER BY ...`, its columns named, typed and ordered as PostgreSQL 16.15 answers it. A text is
pgJDBC's fixed start for its call, then the filters pgJDBC writes only when it is given one (`AND n.nspname OPERATOR(pg_catalog.~~) $1` and the
like, LIKE for `getSchemas`, `getTables`, `getColumns`, `getProcedures` and `getFunctions`, `=` for the keys and indexes), `getTables`' types (any
of its 18 clauses, `AND (false OR ... )`), `getIndexInfo`'s `AND i.indisunique`, then its fixed end; anything else is no such statement and goes on as
any statement does. The calls and their rows:

| Call | Rows |
|---|---|
| `getSchemas` | `information_schema`, `pg_catalog`, `public` (a branch's three: PostgreSQL lists no `pg_toast` and no temporary schema), the branch as `TABLE_CATALOG` |
| `getTables` | each table (`TABLE`), index (`INDEX`: a key's `T_pkey`, a `unique`'s, each `create index`) and sequence (`SEQUENCE`, an identity's too) of the branch, of the types asked |
| `getColumns` | each column: its type's oid, `attnotnull` (a key's columns too), `attlen`, its number, its default as PostgreSQL prints it (6dt 3, `now()`), `typtype` `b` |
| `getPrimaryKeys` | the key's columns in the key's order, `KEY_SEQ` from 1, named `T_pkey` |
| `getIndexInfo` | the key, then each index, a row for each column: `NON_UNIQUE`, `TYPE` 3, the column as `quote_ident` gives it without its outer quotes, `A`, a partial index's condition column |
| `getImportedKeys`, `getExportedKeys` (and `getCrossReference`, 6el) | each reference: `KEY_SEQ` 1, `UPDATE_RULE` 3, `DELETE_RULE` 0 for `cascade`, 2 for `set null`, else 3, named `T_C_fkey`, `DEFERRABILITY` 7 |
| `getProcedures`, `getFunctions` | none (a branch has none) |
| `max_index_keys` (`pg_settings`, which `getIndexInfo` reads first) | `32` |

`getIndexInfo`'s `CARDINALITY` (`real`, oid 700) is `0` and `PAGES` 1: what PostgreSQL 16.15 answers for an index just built on a table, empty or not
(measured: `create table zz (k int primary key, v text); create index zz_v on zz(v); select relname, reltuples, relpages from pg_class where relname
in ('zz_pkey','zz_v')` gives 0 and 1 for both). After `ANALYZE` or autovacuum PostgreSQL's are its estimates and differ: a known divergence, which
no GUI shows as more than a hint. A RowDescription names no table or column number (as every answer of the engine), where PostgreSQL names
`pg_catalog`'s; pgJDBC prints the same.

**2. `varchar` parameters (choice).** A `varchar` (1043) parameter of a statement of 1's (`wire.some_varchar` and `jdbcmeta.recognized`) is
not written as a cast: the values are read as their bytes (`jdbcmeta.param_of`) when the statement runs. Any other statement's is `text` (6et). A Describe of the statement gives its parameters as `varchar`, as PostgreSQL does. A null
value passes no filter: no rows, as PostgreSQL's `x LIKE NULL`.

**3. What is refused (choice; measured).** The engine holds none of PostgreSQL's own relations. Measured on PostgreSQL 16.15 (`psql -At -c` on a
throwaway database): every relation of `pg_catalog` (264) and `pg_toast` (88) is named `pg_...` (`select n.nspname, count(*) filter (where
c.relname not like 'pg\_%'), count(*) from pg_class c join pg_namespace n on n.oid = c.relnamespace where n.nspname in
('pg_catalog','pg_toast','information_schema') group by 1`); `information_schema` holds 4 tables and 65 views (`jdbcrows.info_names`: `select
relkind, relname ...`), and no index; no system schema holds a foreign key (`select count(*) from pg_constraint where contype='f' and connamespace
in (...)` is 0). So a call is refused `catalog-system` (0A000) when its filters may let through a system row: a schema filter that `pg_catalog`
or `pg_toast` passes with a relation filter that may begin `pg_`, or that `information_schema` passes with one of its names passing the relation
filter (for `getTables`, by the types asked: `SYSTEM TABLE`, `SYSTEM INDEX`, `SYSTEM VIEW`, `SYSTEM TOAST TABLE`, `SYSTEM TOAST INDEX`; with no
types, any); for `getProcedures` and `getFunctions` a schema filter that `pg_catalog` or `information_schema` passes. While the connection holds a
temporary table (6dr), `getSchemas` is refused `catalog-temporary`, and so is any other call whose schema filter may begin `pg_temp_` or
`pg_toast_temp_` (for the references, both schemas' filters: 6el 4; for `getTables`, by the types `TEMPORARY TABLE`, `TEMPORARY INDEX`, `TEMPORARY SEQUENCE`, `SEQUENCE`). `getColumns` of a table
with an identity column made before the engine kept its declaration (6ej 1), a generated one, or a default whose text the engine does not keep is
refused `catalog-column`; a `serial` and a `generated always as identity` column are answered (6ej 2). A LIKE filter ending in its escape is refused `catalog-pattern` (new): PostgreSQL's
answer to it is 22025 when its matcher reaches the escape with text left (`c%\`), and no rows when its planner makes the pattern an equality
(`crate\`); the engine has no plan to follow. A filter over 256 bytes is `engine-too-big`.

**4. Binary results (choice; measured).** pgJDBC runs a statement by its name after five times (`prepareThreshold`), and then binds its results in
binary: the sixth `getColumns` of a browser was refused `binary-format`. The result formats of a Bind (none, one for every column, or one for each)
are now kept with the portal (`messages.formats_at`, 65 ints of the index that were zeros; `subq.Sub.fm` while it runs), written in the
RowDescription, and a value of a binary column is written in PostgreSQL's binary form (`wire.binary_value`): `int2`, `int4`, `int8` and `oid`
big-endian two's complement, `bool` one byte, `timestamp` and `timestamptz` an `int8` of microseconds from 2000-01-01 (as the engine keeps them),
`real` 0, -1 and 1 (the only `real`s the engine answers: 1's `CARDINALITY`, and a relation's `reltuples`, 6fb 4), and `bytea`, `text`, `name`, `varchar`, `"char"` and `json` their bytes.
A `numeric` is written as `numeric_send` writes it (6ew). A binary column of any other type (`interval`) is refused `binary-format` before the RowDescription (the engine answers no
`real` but 0, -1 and 1); a statement that
writes and answers rows (a `returning`) is refused so before it runs, whatever its columns; one that answers none (an `insert`, `update` or `delete`
without `returning`) has no column to write, and its formats are taken (6ey 5: asyncpg asks binary results of every statement).

**Out of scope here.** `getTypeInfo` and a `serial`'s or identity's `getColumns` (6ej), `getCrossReference` (6el), the privileges, the
best row identifier and `getUDTs` (6em); pgJDBC's simple-protocol mode (`preferQueryMode=simple`), which writes the values into the
text (6er); an ordinary statement's `varchar` parameters (6et); a schema other than `public` (a branch has none).

**Where.** `src/jdbcmeta.cho` (new: the texts, `matched`, `recognized`, the values `param_of`, the refusals `beyond`, `rewrite`), `src/jdbcrows.cho` (new: LIKE, each
call's rows, `answer`), `src/pgcat.cho` (`relations`: the branch's relations as PostgreSQL names them), `src/front.cho` (the hook),
`src/messages.cho` (`varchar` at `Parse`, the result formats at `Bind`), `src/wire.cho` (`some_varchar`, `result_formats`, `formats_fit`,
`binary_value`), `src/serve.cho` (the formats for an Execute), `src/row.cho` and `src/answer.cho` (`real`, a column of
the room only), `src/codes.cho` (`catalog-pattern`), `src/layout.cho` (the index, 65 ints longer).

**Measured.**

1. `PG_E2E_PORT=5679 JDBC_JAR=postgresql-42.7.15.jar python3 tests/engine_jdbcmeta.py build/engine build/enginecheck` (run by
   `scripts/check.sh`, without `JDBC_JAR`), on tables invented for it (`depot`, `crate`, `"Mixed"`, `plank`, `shelf` with a partial index, `pair`
   with a key of two columns in the other order, `bins`, a sequence, a generated column, 6ej's `serial`, `bigserial`, `smallserial` and
   identity columns and tables named as types, and 6el's references `bay`, `bay_a` and `"Slot"`, 6es's `stub`):
   - **511 answers equal to PostgreSQL 16.15's recorded ones** (`tests/clients/jdbcmeta16.json`, written by `--record`; 6ej's, 6el's, 6em's, 6eq's, 6er's, 6es's and 6et's among them): 210 statements built
     from the recording's texts, each in text and in binary, over every call of a browser on each table and the filters' edges (`_`, `%`, `\_`,
     a schema `p_bli%`, `PUBLIC` for `=`, no filter, no type, every type), a `select` of the integers, booleans, times and `json` of `bins` in
     binary, all and column by column, null values, and a Describe of each call's statement. On 16 the live answers must equal the recording;
     on another major (CI's 18.7) the differences are printed beside 16's, not judged.
   - **47 refused with their tags** (6eq's 11 among them), each answered by PostgreSQL (the escape's `c%\` by 22025; 6em's oids by its own errors); 12 more while the connection holds a temporary
     table (6ej's two, 6el's three and 6em's four among them); 6ej's 4 with a table whose array PostgreSQL names otherwise; 6et's 8; an `interval` and a write asked in binary `binary-format`, the write not done.
   - **pgJDBC 42.7.15 itself** (`tests/clients/JdbcMeta.java`, the jar held to its SHA-1): `getSchemas`, `getTables` three ways, then for each
     table `getColumns`, `getPrimaryKeys`, `getIndexInfo`, `getImportedKeys`, `getExportedKeys`, then (6el) `getCrossReference`, `getProcedures`,
     `getFunctions`, (6eq) `getProcedureColumns` and `getFunctionColumns`, (6em) the privileges, best row identifiers, version columns, `getUDTs` and three values, and (6ej) `getTypeInfo`, its ResultSets printed, column names and types too: **1216 lines, identical** against the server and against PostgreSQL 16.15
     (`tests/clients/jdbcmeta16.txt`), the database's name aside, 6et's prepared statements among them; in the simple-protocol mode and with `stringtype=unspecified`, 1217 (6er, 6et).
2. The recordings through the test program (`ENGINE_CHECK_ONLY=pgcat PG_E2E_PORT=5679 python3 tests/engine_check.py build/enginecheck`): pgJDBC's
   69, 36 answered with this slice (20 before it), three more (statement 20's identity column, `getTypeInfo`'s two) by 6ej's, nine by 6em's, two by 6eq's, 17 by 6er's, 1 by 6et's and 1 by 6eu's; psql's,
   answered as in 6ee 2.

**Mutants.** `PG_E2E_PORT=5679 JDBC_JAR=postgresql-42.7.15.jar MUTANT_ONLY='jdbc: ' python3 tests/mutants.py wire $(which cancho)`, each a server
held to `tests/engine_jdbcmeta.py`: 72, all killed.

**Open.** The rest of `DatabaseMetaData` (6em's open); PostgreSQL 18's answers to these statements, recorded beside
16's where they differ (CI's run prints them); binary results of `interval` and a `real` other than 0, -1 and 1.

## 6ej. `serial`, `bigserial` and identity columns as declared, and `getTypeInfo`

*Each statement is a choice (marked), a read (with the file), measured (with its command), or open.*

**Why (choice).** After 6ei, a schema browser on ordinary tables still stopped at two places: a table with a `serial`, `bigserial`, `smallserial` or
identity column (`getColumns` and psql's S5 refused `catalog-column`: the engine kept all four alike, and PostgreSQL shows them apart), and
`getTypeInfo` (pgJDBC's statements 31 and 32 over `pg_type`, refused `catalog-relation`), which DBeaver calls when it connects.

**1. The declaration, kept (choice; measured).** A column's marks (one byte of the table's entry, `src/tables.cho`) hold 8 for an identity column.
Two more bits say how it was declared: 64 `serial` (and `bigserial`, `smallserial`: the type says which), 128 `generated always as identity`, both
`generated by default as identity` (6es). The statement's node carries the first as its flag 256 and the last as 512 (`src/stmt.cho`), and `CREATE
TABLE` writes them (`src/execc.cho`). A column with 8 and neither was made by an engine before this slice; how it was declared is not known, and it is
refused `catalog-column` as before. A `serial` and a `generated always` column refuse a value given to them (6y); a `generated by default` one stores
it (6es).

What sees the bits:
- *The tree, so a fork and `AS OF` (read: `src/tables.cho`, `src/asof.cho`).* The marks are in the entry, which a fork copies and an `AS OF` reads as
  of its commit: each sees the declaration the table had then.
- *The log (read: `src/commit.cho`).* A commit's `schema` is the SHA-256 of the typed schema text, which prints each column's marks (6bl): a table
  with such a column made by this slice hashes otherwise than one made before. No verifier checks the field (C196). The statements' record (6au)
  holds the `create table`'s text as before.
- *A load or a replay (read: `src/shadowload.cho`).* What makes a table again from its text (the shadow run's load, 6dy, which writes `serial` for an
  owned `nextval` default, `generated always as identity` for `attidentity` `a` and `generated by default as identity` for `d`) gets the bits from
  that text.
- *An engine before this slice* refuses an entry with them (`entry_ok`), and so every statement on such a file: measured, a file with a `serial`
  table made by this slice's `build/engine`, served by 6ei's: `select 1` is refused `engine-damaged`.

**2. Shown as PostgreSQL 16.15 shows them (choice; measured).** For a column marked so:

| | `attidentity` | `atthasdef` | default (`pg_get_expr`) | `attnotnull` |
|---|---|---|---|---|
| `serial` | (none) | true | `nextval('SEQ'::regclass)`, `SEQ` the sequence's name as `quote_ident` gives it | true |
| `generated always as identity` | `a` | false | null | true |
| `generated by default as identity` (6es) | `d` | false | null | true |

`SEQ` is `TABLE_COLUMN_seq`, the identity's sequence 6ee lists (`pgdesc.listed`); a name PostgreSQL would have chosen otherwise is refused
`catalog-system` there already. A quote in it would be doubled for the literal; the engine takes no name with a quote. `getColumns` (6ei,
`jdbcrows.column_rows`), psql's S5 (6ef, `pgdesc.column`) and so `\d TABLE` (6eg) answer them; `attnotnull` is true for an identity column that is
not the key.

**3. `getTypeInfo` (choice; measured).** pgJDBC sends statement 31 (each type's name and oid, but a table's row type) and 32 (each type: whether it is
an array, `typtype`, name, oid; by `pg_type_is_visible`, then oid, descending), each recognized whole by its text (families 10 and 11 of
`src/jdbcmeta.cho`; neither has a parameter). Their rows (`jdbcrows.type_rows`):
- PostgreSQL 16.15's 613 types of a new database, a constant (`src/pgtypes.cho`): name, `typtype`, whether it is an array, whether statement 31 lists
  it, whether it is visible and `pg_catalog`'s, and its oid, in the order of the heap. Statement 31's plan is a scan of `pg_type` (measured, `explain`
  on 16.15), so its order is the heap's: the engine gives the constant's, then the tables' arrays.
- For each table of the branch, in the order the tables were made: its array (`b`, `_TABLE`, in both) and its row type (`c`, named as the table, in 32
  alone: its `typrelid` is a table). Their oids are past every one of PostgreSQL's, the array's 3,000,000,000 plus twice the table's number and the
  row type's one more, so that 32's order by oid is PostgreSQL's (each table's oid is the engine's own, 6ef 1). A sequence has no type (`reltype` 0).
- A table's type is visible unless `pg_catalog` has a type of its name (a table `line`: its `line` and `_line` are not; a table `views`, named as an
  `information_schema` type, is).

Refused: `catalog-temporary` while the connection holds a temporary table (its types are in its temporary schema); `catalog-system` while a table's
name begins with `_` or is 63 bytes long (PostgreSQL names or moves its array otherwise); `engine-too-big` past 512 tables.

**Out of scope here.** `information_schema.columns`' identity columns
(`is_identity` and the rest, 6dt). A table of the engine made before this slice, whose identity column stays refused. psql's `\d` of an identity's
sequence (`Owned by`).

**Where.** `src/stmt.cho` (the flag), `src/execc.cho` (the marks), `src/tables.cho` (`declared`, `entry_ok`), `src/pgdesc.cho` (`column`,
`nextval_of`; `listed` moved from `src/pgcat.cho`), `src/jdbcrows.cho` (`column_rows`; `getTypeInfo`'s `type_rows`, `catalog_has`, `array_oid`),
`src/jdbcmeta.cho` (statements 31 and 32, `beyond`), `src/pgtypes.cho` (new: the 613 types).

**Measured.**

1. `PG_E2E_PORT=5681 JDBC_JAR=postgresql-42.7.15.jar python3 tests/engine_jdbcmeta.py build/engine build/enginecheck` (6ei's test, its tables now
   with `reel` (`serial`), `"Tally"` (`"Id" bigserial`), `nib` (a `smallserial` beside the key), `seqd` (`generated always as identity`), `line` and
   `views`): `getColumns` of each and `getTypeInfo`'s two statements, in text and in binary, **equal to PostgreSQL 16.15's** recorded answers, the oid
   of a type a table made aside (written `table's`, its order kept); both refused `catalog-temporary` with a temporary table, and `catalog-system`
   with a table `_under` and with one of 63 bytes, which PostgreSQL answers. pgJDBC 42.7.15's `getColumns` of the four tables and `getTypeInfo`
   (`tests/clients/JdbcMeta.java`): its 1216 lines (6el's, 6em's, 6eq's, 6er's, 6es's and 6et's calls among them) identical against the server and PostgreSQL 16.15.
2. `ENGINE_CHECK_ONLY=pgcat PG_E2E_PORT=5681 python3 tests/engine_check.py build/enginecheck`:
   - pgJDBC's 68 recorded statements: **39 answered** with this slice (36 before it; 48 with 6em's, 50 with 6eq's, 67 with 6er's; 68 of 69 with 6et's, 69 with 6eu's); psql's, answered as in 6ee 2.
   - `tests/engine_pgdesc.py`: S3 to S5 of the identity table `tally`, the `serial` table `spool` and `"Spindle"`, and their `attidentity`, `atthasdef` and
     `attnotnull`, answered as PostgreSQL 16.15 answers them (6ef 3's count); and a file made by 6ei's `build/enginecheck` (9760a42) with an
     identity and a `serial` table (`tests/fixtures/pre6ej.db`): each column's `attidentity`, `atthasdef` and default refused `catalog-column`, its
     names and `attnotnull` answered. That check is the engine's alone, so it holds whatever PostgreSQL CI runs.
3. psql 16.15's `\d` of five tables (a `serial` key; `generated always as identity`; a quoted `"Key" bigserial` in `"MixedCase"`; a `smallserial`
   key; a `smallserial` beside the key), on the server (`build/engine`) and on PostgreSQL 16.15: `psql -X -c '\d T'` on each, `diff` empty for all
   five.
4. Statements 31 and 32 on seven tables (among them `text` and `int4`, named as types of `pg_catalog`, and three with `serial` columns), `psql -At` on
   both, each oid of 16384 or more written `OID`: 411 and 627 rows, `diff` empty.

**Mutants.** `PG_E2E_PORT=5681 JDBC_JAR=postgresql-42.7.15.jar MUTANT_ONLY='jdbc: ' python3 tests/mutants.py wire $(which cancho)` and
`MUTANT_ONLY='pgcat: ' ... engine`: this slice's 38, all killed (21 new `jdbc:`, 10 new `pgcat:`, and 7 earlier
ones rewritten for the new code: two `jdbc:`, `identity:`, `now:`, `stmt:`, and `pgcat:`'s `attidentity` and `atthasdef` of an identity, which
only a file made before this slice reaches). A `jdbc:` mutant that left `generated always as identity`'s default to
the stored one survived: the branch did what the next one does, and is gone. 92 `jdbc:` and 163 `pgcat:` in all.

**Open.** `information_schema.columns`' identity columns; PostgreSQL 18's types, which
differ from 16's (its `pg_type` is not recorded here).

## 6ek. psql's `\di`, `\du` and `\df`

*Each statement is a choice (marked), a read (with the file), measured (with its command), or open.*

**Why (choice).** Of the 31 statements psql 16 sends for the ten commands 6ee 0 recorded first (no `+` or pattern), 6ee to 6eg answer 28; the other three are `\di`, `\du` and `\df`, one statement
each, which read `pg_index`, `pg_roles` and `pg_proc` (each refused `catalog-relation` without this slice). They are the last of those ten, and the
lists a person types after `\d`.

**1. What they read (read: `tests/clients/psql.sql`, statements 27, 30 and 31).**
- `\di`: `pg_class` of kind `i` or `I` joined to `pg_namespace`, `pg_am`, `pg_index` and the index's table in `pg_class`, the system schemas
  left out, `pg_table_is_visible`; the columns `Schema`, `Name`, `Type` (psql's CASE over `relkind`), `Owner` (`pg_get_userbyid`) and `Table`;
  `ORDER BY 1,2`.
- `\du`: `pg_roles` whose `rolname !~ '^pg_'`: `rolname`, `rolsuper`, `rolinherit`, `rolcreaterole`, `rolcreatedb`, `rolcanlogin`,
  `rolconnlimit`, `rolvaliduntil`, `rolreplication`, `rolbypassrls`; `ORDER BY 1`. psql 16 makes its `Attributes` column from them itself.
- `\df`: `pg_proc` joined to `pg_namespace`, `pg_function_is_visible`, `pg_catalog` and `information_schema` left out; `Schema`, `Name`,
  `Result data type` (`pg_get_function_result`), `Argument data types` (`pg_get_function_arguments`), `Type` (a CASE over `prokind`);
  `ORDER BY 1, 2, 4`.

**2. Recognised whole, as 6eg's (choice).** Each statement reads relations and functions no other statement of psql's or pgJDBC's needs, and has no
value of its own in it but a pattern (6en 2). So each is recognised by its text, squashed as 6eg 1 squashes it (`pgpat.squash`), equal to psql 16's
(`src/pglists.cho` `head`, `none`, `tail`), and written over a table of the room computed for it: `SELECT A.e0 AS "Schema", ... FROM "#dN" A ORDER BY ...`, each
item named and typed as PostgreSQL 16.15 names and types it (`name` 19, `text` 25, `boolean`, `integer`, `timestamp with time zone` 1184). Hooked in
`front.rewrite` after `\d TABLE`'s. Their `+` forms and patterns are 6en's (`\di+` refused `catalog-size`); any other text (`\dti`, psql 18's)
is no such statement and goes on as any statement does: refused `catalog-relation`.

**3. The answers (choice; measured).**
- `\di`: a row for each index of the branch, as 6eg 2 and 6ei 1 list them: each table's key (`TABLE_pkey`, 6ef 2's name), each unique constraint's
  index (`TABLE_COL_key`) and each `create index`, unique or partial; `public`, `index`, `postgres`, and the table's name, each name as it is (psql
  prints `relname`, not `quote_ident`'s). In the order of their names, byte by byte (`name` sorts by C). With no table the answer has no row, and psql
  prints `Did not find any relations.`
- `\du`: one row, `postgres`, the one role the engine logs in (6eh 3): superuser, inherits, creates roles and databases, logs in, replicates, bypasses
  row security, no connection limit (`-1`), no expiry (null): the row of the bootstrap superuser of a new PostgreSQL 16.15 cluster made by
  `initdb -U postgres`, the only role of its 16 not named `pg_...` (measured: `psql -At -c "select rolname from pg_roles order by 1"` on a throwaway,
  `scripts/pg_throwaway.sh`). psql prints `postgres  | Superuser, Create role, Create DB, Replication, Bypass RLS`.
- `\df`: no row. The engine has no function a statement can make (no `CREATE FUNCTION`); in a new 16.15 database every function of `pg_proc` is
  `pg_catalog`'s (3286) or `information_schema`'s (11), the two schemas the statement leaves out (measured: `select n.nspname, count(*) from pg_proc
  p join pg_namespace n on n.oid = p.pronamespace group by 1`). psql prints the header and `(0 rows)`.

**4. Temporary tables, and what is refused (choice; measured).**
- A temporary table has no index: the engine makes one only by `create temp table ... as` (6dr) and takes no key or index on it (`create index` on
  one is refused `unknown-table`, `alter table ... add primary key` `temp-table`), and PostgreSQL gives such a table none either. So `\di` is
  answered while the connection holds one, with the branch's indexes alone (PostgreSQL lists an index of a temporary table under `pg_temp_N`:
  measured, `\di` after `create temp table tt (id integer primary key)` on 16.15 gives `pg_temp_3 | tt_pkey`).
- `\di` is refused `catalog-temporary` where a temporary table is named as an index of the branch: its schema is first in PostgreSQL's search path,
  so `pg_table_is_visible` is false for the index and psql does not list it.
- `\di` is refused `catalog-system` where a name is not the one PostgreSQL would have given, as S6 is (6eg 4: `pgcat.named_so`, `pgfoot.names_once`),
  for a table named `pg_...` (6ee 5), and for an index named `pg_...` (the engine takes `create index pg_x`; PostgreSQL's `pg_table_is_visible` hides
  one named as an index of `pg_catalog`'s, which psql then does not list).
- `\du` and `\df` are refused nothing: their answers do not depend on the branch.

**Out of scope here.** `\di+`, `\du+`, `\df+` and every command with a pattern (`\di gadget*`): 6en's. psql 18's text of these three. Roles other
than PostgreSQL's own (the engine logs in no other, 6eh). Functions (`\df`'s answer is empty because there are none).

**Where.** `src/pglists.cho` (new: the three statements, `rewrite`, the roles, `index_rows`), `src/front.cho` (the hook), `src/isch.cho` (`def_of`'s
`z`, a `timestamptz`).

**Measured.**

1. `ENGINE_CHECK_ONLY=pgcat PG_E2E_PORT=5701 python3 tests/engine_check.py build/enginecheck` (`tests/engine_pglists.py`, run by
   `tests/engine_pgcat.py` and `scripts/check.sh`):
   - **10 statements answered as PostgreSQL 16.15 answers them**, names, types and rows, in five scenes: `\di`, `\du` and `\df` on tables
     invented for it (a key, a unique column, a partial index, a unique index of two columns, a quoted `"Mixed"` table and `"Big"` index, a
     `bigserial`, a 63-byte table name whose key PostgreSQL cuts) and on a branch with none; `\di` after a table and its index are dropped, and
     with a temporary table; `\di` and `\df` with a single table.
   - **8 refused on purpose**, each answered by PostgreSQL: `catalog-temporary` with a temporary table named as an index; `catalog-system` with an
     index `pg_x`, with an index named as a later table's key (PostgreSQL names the key `mug_pkey1`), with two checks of one name, and with a table
     `pg_t`; `catalog-relation` for psql's text of each of the three otherwise (`LIMIT 1` after `\di`, `ORDER BY 1 DESC` in `\du`, `ORDER BY 1, 2`
     in `\df`).
   - PostgreSQL 16's answers are recorded in the test (`RECORDED`). On 16 the live answers must equal them (for `\du`, the live row of `postgres`:
     the cluster the gate runs on may hold the roles of other tests); on another major (CI's 18.7) the engine is held to them.
2. The recordings through the test program (the same command): the 31 statements of psql's first ten commands (6ee 0), **31 answered** (28 before
   this slice), 6en 2 the others; pgJDBC's 69, all answered (6em's nine, 6eq's two, 6er's 17, 6et's 1 and 6eu's 1 among them).
3. psql 16.15 against the server and against PostgreSQL 16.15, the same tables: `\di` and `\df` print the same bytes (`tests/engine_wire.py`
   `with_psql`, run by `scripts/check.sh` where `psql` is 16). By hand, `psql -X -c '\di' -c '\du' -c '\df'` against `build/engine` and a throwaway
   16.15 (`scripts/pg_throwaway.sh`), with the tables of 1's first scene and with none: `diff` empty (23 and 11 lines).

**Mutants.** `PG_E2E_PORT=5701 MUTANT_ONLY='pgcat: ' python3 tests/mutants.py engine $(which cancho)`, judged by `pgcat`: this slice's 22 (20 of
`src/pglists.cho`, the hook in `src/front.cho`, `def_of`'s `z` in `src/isch.cho`), all killed; 185 `pgcat:` in all.

**Open.** psql 18's text of `\d TABLE`, `\di`, `\du` and `\df`, recorded beside 16's.

## 6el. pgJDBC's `getCrossReference`: the references between two tables

*Each statement is a choice (marked), a read (with the file), measured (with its command), or open.*

**Why (choice).** A schema browser draws a line between two tables from `getImportedKeys` and `getExportedKeys` (6ei), and asks
`getCrossReference(referenced, referencing)` for the line between a chosen pair. Without this slice that call was refused `catalog-relation`: its
text, with a filter of each table, was neither of 6ei's two, and went on as any statement over `pg_catalog` does.

**1. One text for the three calls (read: PostgreSQL 16.15's log, `log_statement = all`, while pgJDBC 42.7.15 asks `getCrossReference` with six sets of
arguments and `tests/clients/JdbcMeta.java` runs).** pgJDBC writes the three calls by one method: 6ei's fixed start, then a filter for each argument
given, in this order, `AND pkn.nspname OPERATOR(pg_catalog.=) $n` (the referenced table's schema), `fkn.nspname` (the referencing table's),
`pkc.relname` (the referenced table), `fkc.relname` (the referencing table), each numbered after the ones before it; then `ORDER BY
fkn.nspname,fkc.relname,con.conname,pos.n` when the referenced table is named, else `ORDER BY pkn.nspname,pkc.relname, con.conname,pos.n`. A null
argument writes no filter; an empty one writes a filter (`= ''`, which no table passes). `getImportedKeys` names the referencing table's two,
`getExportedKeys` the referenced table's, `getCrossReference` any of the four.

**2. Recognised, any filters (choice).** `jdbcmeta.rest` takes each of the four filters where it may stand, then either order: 32 texts, 6ei's two among
them. The family is the order: 5 by the referenced table, 6 by the referencing. The referenced table's filters are `ps[1]` and `ps[2]`, the referencing
table's `ps[8]` and `ps[9]`; each value is read as 6ei 2 reads them, as its bytes, the parameters declared `varchar`.

**3. The rows (choice; measured).** `jdbcrows.references`: for each table of the branch whose name passes the referencing filter, each of its
references (its entries `0x0a` in the catalogue, 6ca) to a table whose name passes the referenced filter, a row as 6ei 1 makes it (`KEY_SEQ` 1,
`UPDATE_RULE` 3, `DELETE_RULE` 0 for `cascade`, 2 for `set null`, 3 for no action, `T_C_fkey`, the key's `T_pkey`, `DEFERRABILITY` 7), when both
schema filters let `public` through (else none); ordered by the room's `ORDER BY`, pgJDBC's. The three calls are computed so: 6ei's walk of the
referenced table's entries (`0x0b`) for `getExportedKeys` is gone. A reference the engine holds is of one column, to the key of one column of another
table, `on delete` no action, `cascade` or `set null`, `on update` no action, not deferrable (6ca): every row it can need has `KEY_SEQ` 1,
`UPDATE_RULE` 3 and `DEFERRABILITY` 7. A reference of several columns (PostgreSQL's `KEY_SEQ` 1 to n), `restrict`, `set default`, `on update cascade`
and `deferrable` are refused at `create table` (6ca), so none is in the recording.

**4. Refused (choice; measured).**
- `catalog-temporary` while the connection holds a temporary table (6dr) and both schema filters may let a temporary schema through (`pg_temp_...`,
  `pg_toast_temp_...`; no filter lets any through): PostgreSQL holds a temporary table's references in that schema, and a temporary table references
  only temporary tables and is referenced by no other (measured on 16.15: `create temp table tt (id int primary key, p int references pp)` with `pp`
  permanent is `constraints on temporary tables may reference only temporary tables`, the other way `... on permanent tables may reference only
  permanent tables`). Either filter `public` is answered with one held.
- `catalog-system` where a reference's name is not the one PostgreSQL gives: one whose table, column and `_fkey` pass 63 bytes, which PostgreSQL cuts
  (`pgfoot.fkey_name`), and a branch with two constraints of one name (`pgfoot.names_once`), as 6ei.
- `engine-too-big` for a filter over 256 bytes, any of the four.
- A null value is no row, as PostgreSQL's `= NULL`.

**Out of scope here.** The rest of `DatabaseMetaData` (6em); a reference of several columns and the actions the engine does not take (6ca); a schema other than `public`.

**Where.** `src/jdbcmeta.cho` (`rest`'s four filters and two orders, `slots`, `beyond`'s referencing schema, `rewrite`'s two more values),
`src/jdbcrows.cho` (`references`, `referencing`; `imported` and `exported` gone).

**Measured.**

1. `PG_E2E_PORT=5740 JDBC_JAR=postgresql-42.7.15.jar python3 tests/engine_jdbcmeta.py build/engine build/enginecheck` (run by `scripts/check.sh`,
   without `JDBC_JAR`), 6ei's tables with three more: `bay` (two references, to `depot` with `set null` and to `crate` with `on update no action on
   delete no action`), `bay_a` (to `depot`, its constraint `bay_a_dep_fkey` sorting before `bay_depot_id_fkey`, so that the two orders differ) and
   `"Slot"` (a quoted `"Bay"` to `bay_a`, `cascade`):
   - **292 answers equal to PostgreSQL 16.15's recorded ones** with this slice (`tests/clients/jdbcmeta16.json`, written by `--record`; 217 before, 425 with 6em's, 448 with 6eq's, 461 with 6er's, 463 with 6es's, 511 with 6et's): 139 statements in
     text and in binary, among them 18 `getCrossReference`s (a pair each way, one table, one side's schema, none, four empty strings, `PUBLIC` on
     either side, a table of no reference, `Bay`), `getImportedKeys` and `getExportedKeys` of each new table, two null values of its filters, and a
     Describe of its statement with four parameters.
   - With a temporary table: 3 refused `catalog-temporary` (`getImportedKeys(null, crate)`, `getCrossReference` with the referencing schema
     `pg_temp_3` or `pg_toast_temp_3`), 3 answered as without one (either schema `public`). A table `wwww...` (40 bytes) with a column `cccc...` (20)
     referencing `depot`: its `getImportedKeys`, `depot`'s `getExportedKeys` and their `getCrossReference` refused `catalog-system`, each answered by
     PostgreSQL. A filter of 300 bytes for the referencing schema, then the referencing table: `engine-too-big`.
   - **pgJDBC 42.7.15 itself**: `tests/clients/JdbcMeta.java` with the three tables, their five calls each, and `getCrossReference` of eight sets of
     arguments: **1216 lines (6em's, 6eq's, 6er's, 6es's and 6et's calls among them), identical** against the server and against PostgreSQL 16.15 (`tests/clients/jdbcmeta16.txt`).

**Mutants.** `PG_E2E_PORT=5740 MUTANT_ONLY='jdbc: ' MUTANT_FILES=src/jdbcmeta.cho,src/jdbcrows.cho python3 tests/mutants.py wire $(which cancho)`:
this slice's 15 new `jdbc:` (each filter not read, the two orders, the temporary schemas, a filter too long, the dispatch, both schemas, both tables'
filters), all killed, with the earlier `jdbc:` mutants of the two files; 6ei's `an exported key's column is the first`, of the walk that is gone,
removed. 106 `jdbc:` in all.

**Open.** PostgreSQL 18's answers to these statements, recorded beside 16's where they differ (CI's run prints them).

## 6em. The rest of pgJDBC's metadata a schema browser asks: privileges, a best row identifier, keywords, `getUDTs`

*Each statement is a choice (marked), a read (with the file), measured (with its command), or open.*

**Why (choice).** After 6el a browser on the branch's tables still stopped at the tabs and the calls it makes on connecting: `getTablePrivileges`
and `getColumnPrivileges` (a table's and a column's privileges tabs), `getBestRowIdentifier` and `getVersionColumns` (what an editable result set
keys its rows by), `getSQLKeywords` (the editor's highlighting), `getDefaultTransactionIsolation`, `getMaxTableNameLength` and its like, and `getUDTs`
(the types tree). Each was refused `catalog-relation`. Every method of `DatabaseMetaData` was then called once, by hand, against the server and
against PostgreSQL 16.15 over the same invented tables, the two outputs `diff`ed: with this slice and 6eq's (`getProcedureColumns` and
`getFunctionColumns`) they differ only in what 6ee and 6eh say (`getCatalogs` lists the branch alone; the server's version), and in a call with every
argument null, which reaches PostgreSQL's own rows: `getTables`, `getProcedures`, `getFunctions`, `getProcedureColumns` and `getFunctionColumns`
refused `catalog-system` (6ei 3, 6eq 3), `getColumns`, whose text with no filter is not 6ei's, `catalog-relation`.

**1. What pgJDBC sends (read: `tests/clients/pgjdbc.sql`, statements 35 to 45, recorded by `tools/record_clients.sh` with `tools/RecordJdbc.java`;
and PostgreSQL 16.15's log, `log_statement = all`, while pgJDBC 42.7.15 made each call with other arguments).**
- `getTablePrivileges` (35): `current_database()`, `nspname`, `relname`, `rolname` and `relacl` of `pg_class` of kinds `r`, `p`, `v`, `m`, `f`, with
  LIKE filters of the schema and the table (`$1`, `$2`, each written only when given), `ORDER BY nspname, relname`. pgJDBC makes the privileges
  itself from `relacl`: a null one gives the owner each of the seven (`DELETE`, `INSERT`, `REFERENCES`, `SELECT`, `TRIGGER`, `TRUNCATE`, `UPDATE`),
  grantable.
- `getColumnPrivileges` (36): the same with `attacl` and `attname` of `pg_attribute`, tables alone (`relkind = 'r'`), `=` filters of the schema and
  the table and a LIKE of the column, `ORDER BY attname`.
- `getBestRowIdentifier` (37): `attname`, `atttypid` and `atttypmod` of the key's columns (`indisprimary`), `=` filters, `ORDER BY a.attnum`; pgJDBC
  makes the row itself (scope, `DATA_TYPE`, size). `getVersionColumns` sends nothing of its own: pgJDBC answers `ctid`, of type `tid`, which a new
  connection looks up (43, by name, `varchar`; 44, by oid, a parameter declared `int8` and bound in binary) and a connection that has met it
  (after `getTypeInfo`) does not.
- `getSQLKeywords` (38, 4,534 bytes: `string_agg` of `pg_get_keywords()` but SQL:2003's), `getDefaultTransactionIsolation` (39, `pg_settings`),
  `getMaxTableNameLength` and the other name lengths (40, `typlen` of `name`): no parameter.
- `getUDTs` (45): `pg_type` of kinds `c` and `d` outside `pg_catalog` and `pg_toast`, the types asked as `t.typtype IN ('c','d')` (none asked) or
  `(false OR t.typtype = 'c' ...)`, the name's and the schema's LIKE written into the text as literals, `'` doubled; `BASE_TYPE` a CASE with a
  `when` for each type the connection has met (59 in a new connection, 617 after `getTypeInfo`: 36 KB).

**2. Recognized, answered from the engine's catalogue (choice; measured).** 35 to 37, 43 and 44 are families 12, 13, 14, 18 and 19 of
`src/jdbcmeta.cho` (`prefix`, `rest_more`), their filters read as 6ei 2 reads them; 44's parameter is read as its text (the Parse wrote its
`int8` into the text as a cast, 6cz, and a binary `int8` is bound as its text). 38 to 40 are whole texts (15 to 17, `jdbcmore.whole`). 45 is read
where it is, without a copy (`jdbcmore.udts`, hooked first in `front.rewrite`: its CASE may be longer than any other text read there), each run of
blanks as one; any `when`s, the base types of the five domains read from them. The answers (`src/jdbcmore.cho`), as PostgreSQL 16.15 gives them:

| Call | Rows |
|---|---|
| `getTablePrivileges` | each table whose name passes, the branch, `public`, `postgres`, a null `relacl` (oid 1034, `aclitem[]`: the engine grants nothing) |
| `getColumnPrivileges` | each column of the table whose name passes, `relacl` and `attacl` null |
| `getBestRowIdentifier` | the key's columns in the table's order, their types' oids, `atttypmod` -1 |
| `getSQLKeywords`, `getDefaultTransactionIsolation`, the length of a `name` | PostgreSQL 16.15's 1,520 bytes; `read committed`; 64 (pgJDBC gives 63) |
| a type by name, by oid | 6ej 3's types (PostgreSQL's 613, and each table's row type and array), its name or oid; a table's type not visible beside `pg_catalog`'s of that name |
| `getUDTs` | of the kinds asked, whose schema and name pass: `information_schema`'s 69 composite types (2002) and 5 domains (2001, `BASE_TYPE` from the CASE, else 1111), each table's row type (2002, `public`) |

Measured on PostgreSQL 16.15, a new database (`psql -At`): `select t.typtype, count(*) from pg_type t join pg_namespace n on
n.oid=t.typnamespace where n.nspname='information_schema' and t.typtype in ('c','d') group by 1` gives `c` 69, `d` 5, the 69 being its relations
(`jdbcrows.info_names`), and the domains `cardinal_number` (`integer`), `character_data` and `yes_or_no` (`character varying`), `sql_identifier`
(`name`), `time_stamp` (`timestamptz`); no type is in `pg_toast` or `public`; `typlen` of `name` is 64; `default_transaction_isolation` is `read
committed`. A Describe of each gives PostgreSQL's columns; a null value passes no filter. The type `aclitem[]` is a type of the room
(`row.t_aclitems`, 25; `isch.def_of`'s `a`), sent as oid 1034, its binary form written only for a null (`wire.binary_value`), the only value it has.

**3. Binary results of a long text (choice).** A statement asked with binary results is refused `binary-format` before it runs unless it only
reads (6ei 4), which is decided by its tokens, and a text past 8 KiB was never read so. `getUDTs` after `getTypeInfo` is such a text: it is taken as
reading when it is that statement (`drive.reads_only`, `jdbcmore.is_udts`), and refused as before otherwise.

**4. Refused (choice; measured).**
- `catalog-system` where a filter lets through a row of PostgreSQL's own (6ei 3's rule): `getTablePrivileges` as `getColumns` (a schema
  `pg_catalog` with a table `pg_...`, `information_schema` with one of its names; no schema given, so `getTablePrivileges(null, %)` too);
  `getColumnPrivileges` the same but for `information_schema`'s views; `getBestRowIdentifier` as `getPrimaryKeys`, `pg_catalog`'s and `pg_toast`'s
  tables having keys (`select n.nspname, count(*) from pg_index i join pg_class c on c.oid=i.indrelid join pg_namespace n on n.oid=c.relnamespace
  where i.indisprimary group by 1`: 62 and 40, all on tables named `pg_...`; none in `information_schema`).
- `catalog-temporary` while the connection holds a temporary table: those three where the schema filter may reach its schema; a type looked up by
  name or oid (its types are in its schema); `getUDTs` asking composite types with a schema filter that `pg_temp_...` may pass.
- `engine-order-dependent` where one `ORDER BY` column ties rows of two tables: `getColumnPrivileges` of a column name, `getBestRowIdentifier` of a
  column number, in two tables (no table named): PostgreSQL's order among them is its plan's.
- `catalog-pattern` for a LIKE ending in its escape (6ei 3), `getUDTs`' literals too; `catalog-oid` for an oid that is no oid (`-1`,
  `4294967296`: PostgreSQL's 22003); one that is no `int8` (`x`, `2 3`) is PostgreSQL's 22P02 at the Bind, its message too (6ey 4);
  `engine-too-big` for a filter over 256 bytes.

**Out of scope here.** `getProcedureColumns`, `getFunctionColumns` (6eq); `getCatalogs` lists the branch alone (6ee); a schema other than
`public`; privileges granted (the engine grants nothing: `GRANT` is refused `unsupported-statement`).

**Where.** `src/jdbcmore.cho` (new: the whole texts, families 12 to 20's answers, `udts`, `is_udts`), `src/jdbcmeta.cho` (families 12 to 19: texts,
`rest_more`, `equal`, `beyond`), `src/jdbcrows.cho` (`type_rows` and its built-in rows filtered, `asked`), `src/front.cho` (`getUDTs`' hook),
`src/drive.cho` (`reads_only`), `src/row.cho`, `src/answer.cho`, `src/isch.cho` and `src/wire.cho` (`aclitem[]`).

**Measured.**

1. `PG_E2E_PORT=5760 JDBC_JAR=postgresql-42.7.15.jar python3 tests/engine_jdbcmeta.py build/engine build/enginecheck` (run by `scripts/check.sh`,
   without `JDBC_JAR`), on 6ei's tables:
   - **425 answers equal to PostgreSQL 16.15's recorded ones** (292 before, 448 with 6eq's, 461 with 6er's, 463 with 6es's, 511 with 6et's): 56 statements of this slice in text and in binary, among them
     `getTablePrivileges` with `%`, none, `cr%`, `PUBLIC`, `publi_`; `getColumnPrivileges` of five tables, of no schema, and with a backslash and a `_` in an `=` filter;
     `getBestRowIdentifier` of seven tables (`pair`'s key in the other order), of no schema, and with a backslash and a `_`; 16 types by name (`line`'s not visible) and 11 by oid (` 23 `, `+23`,
     `-0`, `00025`, null, in binary); `getUDTs` with each kind, no kind, a quoted name, a schema pattern, 649 `when`s, as pgJDBC sent it, over lines, and a
     domain's base named twice (the first counts) and none named (`OTHER`, 1111); a Describe of each.
   - **17 more refused** (and 2 oids that are no `int8` answered with PostgreSQL's 22P02 since 6ey), each answered by PostgreSQL or by its own error (a `getUDTs` text with more after it is another statement, `catalog-relation`); 4 more with a temporary table, 5 answered as without one.
   - **pgJDBC 42.7.15 itself** (`tests/clients/JdbcMeta.java`): `getTablePrivileges`, then for four tables `getColumnPrivileges`,
     `getBestRowIdentifier` and `getVersionColumns`, four `getUDTs` before `getTypeInfo` and one after, the three values: **1216 lines (6eq's, 6er's, 6es's and 6et's calls among them),
     identical** against the server and against PostgreSQL 16.15 (`tests/clients/jdbcmeta16.txt`).
2. The recordings through the test program (`ENGINE_CHECK_ONLY=pgcat PG_E2E_PORT=5760 python3 tests/engine_check.py build/enginecheck`): pgJDBC's
   69, **all answered** (9 by this slice, 2 by 6eq's, 17 by 6er's, 1 by 6et's, 1 by 6eu's); psql's, answered as in 6ee 2.

**Mutants.** `PG_E2E_PORT=5760 MUTANT_ONLY='jdbc: ' python3 tests/mutants.py wire $(which cancho)`: this slice's 86 `jdbc:` (each text not
recognized, each filter not read or not applied, each refusal, each column's type and order, each kind of `getUDTs`, the domains' bases, the
first `when`, the long text read as reading, `aclitem[]`), all killed, with the earlier `jdbc:` mutants; 4 of 6ei's and 6ej's rewritten for the
new lines of `beyond`. 192 `jdbc:` in all.

**Open.** A type looked up while a temporary table is held, refused where PostgreSQL answers a type not of that table; PostgreSQL 18's
answers to these statements (CI's run prints them).

## 6en. psql's `+` forms and name patterns: `\d+ TABLE`, `\dn+`, `\du+`, `\df+`, `\dt gad*`, `\di *_pkey`, `\df foo`; sizes refused

*Each statement is a choice (marked), a read (with the file), measured (with its command), or open.*

**Why (choice).** After 6ek psql's commands were answered only as typed bare. A person adds `+` for more columns and a pattern for fewer rows
(`\dt gad*`, `\d gadget`, `\di *_pkey`), and each such text was refused `catalog-relation` or `catalog-system`. This slice answers the `+` forms and
patterns of the commands 6ee to 6ek answer, as PostgreSQL 16.15 answers them, or refuses them with a tag where an exact answer cannot be given.

**0. What psql sends (measured).** `sh tools/record_clients.sh PORT` records 25 more commands than 6ek's, 49 statements (31 before; 6ep's
14 make 94): `\d+ gadget` (12), `\dt+`, `\di+`, `\d+`, `\dn+`, `\l+`, `\du+`, `\dg`, `\dg+`, `\df+`, `\dt gad*`, `\dt public.wid*`, `\dt "Gad"*`,
`\dt *`, `\d gad?et` (12), `\di *_pkey`, `\di public.*`, `\df foo`, `\df public.*`, `\du post*`, `\du *`, `\dn pub*` (2), `\dn+ pub*` (2), `\l main`
and `\dt+ gad*` (1 each). `\dg` sends `\du`'s text and `\dg+` `\du+`'s. `\dn PATTERN` sends a second statement, the publications of the schema the
pattern names (`WHERE n.nspname = 'pub*'`, the pattern as typed).

**1. psql's patterns (read: the recording; choice).** psql writes each part of a pattern as `VAR OPERATOR(pg_catalog.~) '^(X)$' COLLATE
pg_catalog.default`: `*` as `.*`, `?` as `.`, a quoted name's characters as they are and `$` after a `\`; as
`E'...'` with each `\` doubled where X holds one. A part that is `*` is written not at all. With a pattern psql leaves out its condition on the
system schemas, and with a schema part it writes the schema's condition in place of `pg_table_is_visible` (or `pg_function_is_visible`). The engine
reads X (`src/pgpat.cho` `pattern`): with no `.` it is a name, compared with `=` (each `\c` the character c); otherwise a regular expression `^X$`
of `src/regex.cho`'s subset (`.`, `.*`, `\` before a character that is not a letter or digit). psql's `E'...'` is the plain string of its value by
the time it is read (6eu: `E'^(x\\.y)$'` is `'^(x\.y)$'`, and psql's `\df a\n` a name holding a newline). Everything else psql passes on unchanged where
a pattern is (`|`, `+`, `[`, `(`, `{`, `^`, a `\` before a letter: psql's `\dt gad|wid` writes `'^(gad|wid)$'`) is refused `catalog-pattern`.

**2. Where each is answered (choice).**
- `\dt`, `\d`, `\dn` and `\l` with a pattern, and `\d+ TABLE` (S3 to S14, as `\d TABLE`'s, 6ef and 6eg), read 6ee's rooms: their pattern is
  written as 1 says (`pgdesc.prepass`) and the statement runs over the room.
- `\di`, `\du`/`\dg` and `\df` with a pattern, `\du+`/`\dg+`, `\df+` and `\dn PATTERN`'s second statement are recognised whole, as 6ek's
  (`src/pglists.cho`): psql's head, then its conditions with no pattern or a pattern's (the name's, the schema's, and the rule of visibility
  where it writes one), then its ORDER BY, compared with blanks squashed (`pgpat.squash`).

**3. PostgreSQL's own rows (choice; measured).** With a pattern, psql lists whatever passes it, PostgreSQL's own relations, functions and roles
among them. Measured on a new database of 16.15 (`psql -At -c "select relkind, count(*) from pg_class c join pg_namespace n on n.oid =
c.relnamespace where n.nspname = 'pg_catalog' group by 1"` and the like; the names are in `src/pgsys.cho`, which its head says how to make again):
- `pg_class`'s probe (6ee 5) holds `pg_catalog`'s 264 relations (64 tables, 76 views, 124 indexes, every name beginning `pg_`) and
  `information_schema`'s 4 tables and 65 views (`jdbcrows.info_names`) **by their names**, and `pg_toast`'s 40 TOAST tables and 40 indexes, named
  by oids (`pg_toast_N`, `pg_toast_N_index`), as rows of no name. A conjunct `c.relname ~ '^X$'` (1's form) is one the probe reads; it reaches the
  rows of no name only where X may begin `pg_toast_` (`pgpat.may_begin`). So `\dt gad*` and `\d gad?et` are answered, `\dt *`, `\dt pg_c*`,
  `\dt *.pg_class` and `\dt pg_toast.pg*` are refused `catalog-system`, and `c.relname = 'shelf'` with no schema or visibility, refused before
  (information_schema's rows had any name), is answered.
- `\di`: refused `catalog-system` where the pattern passes an index of `pg_catalog`'s, or where it may pass `pg_toast`'s (no visibility asked, the
  schema part may be `pg_toast`, the name may begin `pg_toast_`); otherwise the branch's indexes that pass it.
- `\df`: `pg_catalog`'s 2,694 names of functions (3,286 functions, all visible; 12 begin `RI_FKey_`) and `information_schema`'s 11 (not
  visible): refused `catalog-system` where one passes; otherwise no row (6ek 3).
- `\du` and `\dg`: PostgreSQL 16.15's 15 roles of a cluster made by `initdb -U postgres`, those the pattern passes (with none, `postgres` alone,
  psql's `rolname !~ '^pg_'`): `postgres` as 6ek 3; the 14 `pg_...` roles inherit and nothing else, no connection limit, no expiry.
- `\dn`: 6ee's four schemas, those the pattern passes; its publications: none.

**4. The `+` forms (choice; measured).**
- `\dn+`: `array_to_string(n.nspacl, E'\n')` and `obj_description(n.oid, 'pg_namespace')` are the room's `#a` and `#o` (`pgcat.calls`), 16.15's
  values: `pg_catalog` `postgres=UC/postgres` and `=U/postgres` on two lines, "system catalog schema"; `pg_toast` null, "reserved schema for TOAST
  tables"; `public` `pg_database_owner=UC/pg_database_owner` and `=U/pg_database_owner`, "standard public schema"; `information_schema` as
  `pg_catalog`, no comment.
- `\du+`, `\dg+`: `\du`'s columns and `description` (`text`), null: no role has a comment.
- `\df+`: 13 columns with PostgreSQL's names and types (`name`: `Schema`, `Name`, `Owner`, `Language`; the others `text`), no row.
- `\d+ TABLE`: S4 reads `array_to_string(c.reloptions || array(select 'toast.' || x from unnest(tc.reloptions) x), ', ')`, written `''` and
  named `array_to_string` (a branch's table has no options and no TOAST table); S5 reads four more columns of `pg_attribute`: `attstorage` (`x`
  for `text`, `json` and `bytea`, `p` for the others, their types' storage), `attcompression` (`''`), psql's CASE of `attstattarget` (null: the
  target is -1, the default) and `col_description` (null). The other ten statements are `\d TABLE`'s.
- **Sizes are refused `catalog-size` (choice; measured).** `\dt+`, `\di+`, `\d+` (the list) and `\l+`, with a pattern or none, call
  `pg_table_size`, `pg_indexes_size` or `pg_database_size`, which measure PostgreSQL's files. On 16.15 an empty table with a key and a `text` column
  measures `pg_table_size` 8192 (its TOAST table's index) and `pg_total_relation_size` 16384; after 100 rows inserted and deleted 16384, after
  `VACUUM` 24576 with `pg_relation_size` 0; a new database 7511 kB (`psql -At -c "select pg_table_size('sz'), ..."` on a throwaway). The numbers
  depend on the history of files the engine does not have, so a rule of the engine's would print numbers PostgreSQL would not: a statement that
  calls `pg_table_size`, `pg_relation_size`, `pg_total_relation_size`, `pg_indexes_size` or `pg_database_size` reading these relations is refused
  `catalog-size` before anything else (`pgcat.sized`).

**Out of scope here.** Sizes (refused). psql 18's text. The other commands and patterns of them (`\dv`, `\ds`, `\dT` and `\dx` are 6ep's).
Roles other than PostgreSQL's 15 (the engine makes none). A function (there are none to list).

**Where.** `src/pgpat.cho` (new: the patterns, `squash`, `form_at`), `src/pgsys.cho` (new: `pg_catalog`'s relations and
functions, made from 16.15), `src/pglists.cho` (the six statements, their conditions, `own_rows`, `role_rows`), `src/pgcat.cho` (the probe's rows
by name, `sized`, `pg_namespace`'s `#a` and `#o`, `obj_description`), `src/pgdesc.cho` (`prepass`: patterns and `\d+`'s forms; `pg_attribute`'s
four columns), `src/codes.cho` (`catalog-size`), `tools/record_clients.sh`.

**Measured.**

1. `ENGINE_CHECK_ONLY=pgcat PG_E2E_PORT=5780 python3 tests/engine_check.py build/enginecheck` (`tests/engine_pgplus.py`, run by
   `tests/engine_pgcat.py` and `scripts/check.sh`), over the recording's tables and one more:
   - **79 statements of 41 commands answered as PostgreSQL 16.15 answers them**, names, types and rows, each table's oid as the table it names:
     19 commands in psql's recorded text (`\d+ gadget`, `\dn+`, `\du+`, `\dg`, `\dg+`, `\df+`, and the patterns) and 22 whose pattern is written
     as psql writes it otherwise (`\d+ widget_part`, `\dt g*`, `\dt ga?ge`, `\dt *.gauge`, `\dt public.*`, `\dt pub?ic.g*`,
     `\dt information_schema.c*`, `\dt "x.y"`, `\dt a$b`, `\di widget*`, `\di *.gadget*`, `\di information_schema.*`, `\df public.f?o`,
     `\df _pg_expandarray`, `\du pg_read*`, `\dn nothing`, `\dn *`, `\dn+ *`, `\l nothing`, `\dt nothing*`, and `\df a\n` and `\dt a\n`, a
     newline in an `E'...'`, 6eu). A list of roles is read for
     PostgreSQL's 15 alone (the gate's cluster may hold the roles of other tests); `\l`'s pattern names PostgreSQL's database as the branch.
   - **22 refused on purpose**, each answered by PostgreSQL: `catalog-system` 10, `catalog-pattern` 5 (`|`, `[`, `+`, `(`, `\b`), `catalog-size`
     5, `catalog-function` 1 (`obj_description` of a schema named in another catalogue),
     `catalog-relation` 1 (`\di *_pkey` with `COLLATE pg_catalog."POSIX"`: not psql's text).
   - On 16 the live answers must equal the recorded ones (`RECORDED`, written by `PGPLUS_DUMP=FILE`); on another major the engine is held to them.
2. The recordings (the same command): of psql's 49 statements of these commands, **43 answered**, 5 refused `catalog-size` (`\dt+`, `\di+`, `\d+`,
   `\l+`, `\dt+ gad*`) and 1 `catalog-system` (`\dt *`), as `tests/engine_pgcat.py` `PSQL_REFUSED` requires; pgJDBC's 69, all answered (6eu 2).
3. psql 16.15 against the server and against PostgreSQL 16.15, the same tables (`tests/engine_wire.py` `with_psql`): `\d+ depot`, `\d+ crate`,
   `\dn+`, `\dt dep*`, `\dt public.c*`, `\dt "Dep"*`, `\d dep?t`, `\di *_pkey`, `\di public.*`, `\df foo`, `\df public.*`, `\dn pub*` and
   `\dn+ pub*` print the same bytes (43 statements, 237 lines).

**Mutants.** `PG_E2E_PORT=5780 MUTANT_ONLY='pgcat: ' python3 tests/mutants.py engine $(which cancho)`, judged by `pgcat`: this slice's 44 (the
pattern read, a name, a regular expression, the subset, `\`; each list's conditions, visibility and PostgreSQL's own rows; the probe's
rows by name and its pattern; the roles; `\dn+`'s and `\d+`'s columns; the sizes) and 17 earlier ones rewritten for the code they guard, all
killed; 234 `pgcat:` in all.

**Open.** psql 18's text of these statements, recorded beside 16's.

## 6eo. A path on a command line that the language would trap on

*Each statement is a choice (marked), a read (with the file), measured (with its command), or open.*

**Why (measured).** `build/enginecheck d/../x` ended with `Illegal instruction` (status 132) before it read a line. So did every other program
of this repository given such a path where it takes one: `python3 tests/paths_check.py DIR` with DIR the builds of 6en ends 64 of its 99 runs
with a path the language traps on by `SIGILL`, in each of the twelve programs (the other 35 were refused for another reason before the path was
opened, an empty key file first, say), and `erasecheck DIR ''` the same way: its STOP was read at `[0]`.

**Where it comes from (read: the compiler's `compiler/runtime.ll`, `cancho_path_covers` and `cancho_checked_path`; `docs/filesystem.md` 1.1,
`docs/processes.md` 4.13).** It is the language's rule and not a fault of the compiler: every operation of an `Fs` checks its path against the
prefix the capability was narrowed to, and a path that is 4,096 bytes or more, has two dots in a row anywhere, or leaves the prefix, traps
(`SIGILL`). An `Fs("")` has the empty prefix, so for these programs the trap is exactly "two dots in a row, or 4,096 bytes or more": `a/../b`,
`..`, and a name such as `x..y` alike. The handle operations (`dir_open_read`, `dir_remove` ...) are not the same: a name of `..` or one with a
`/` there is a refusal (`Failed`), not a trap. Edition 9's `fs_covers(&Fs, path) -> bool` answers by the same emitted function the trap calls,
so a program can ask first. A program of its own, with no code of this repository, shows it (measured): one that calls `open_read(fs, arg(g, 1))`
traps on `a/../x`, `x..y` and `a/..` and opens `x` and `./x`; `open_dir` the same; `fs_covers` answers false for the three and true for the two.

**What is done (choice).** A path is not resolved here (`a/../b` read as `b` is wrong where `a` is a link, and the rule is the language's bound,
not this repository's to get round): each program asks `fs_covers` of every path its command line names, **before it opens or makes anything**,
and refuses one it would trap on with the tag `path-unusable`, on standard error, and status 2 (the status of a command line it does not take).
A path the language takes is opened as before. Where:

| program | the paths asked | where |
|---|---|---|
| `engine`, `enginenarrow` | PAGEFILE, KEYFILE, ROOTFILE (not `-`), REVOKEDFILE, `tls=DIRECTORY` (for `enginenarrow`, also outside its directory, 6fg) | `enginerun.run`, before any file is read |
| `enginecheck`, `btcheck` | PAGEFILE | `main`, before `open_new` |
| `erasecheck`, `storecheck` | DIR (and `storecheck`'s KEYFILE); `erasecheck`'s STOP must be one character | `main` |
| `logexport` | PAGEFILE | `main`; tag `path-unusable` beside its `export-` tags, status 2 |
| `keys` | `root`'s two files; the value of `--key`, `--from`, `--out`, `--list`, `--password-file` | `paths_usable`, before the command |
| `sidecar` | PASSWORD_FILE | `main`, before it is read and before the listener |
| `proxy` | the log directory and the signing key file | `with_log`, before the key file is read |
| `shadow` | ENGINE (its directory and its name are parts of it), REPORT_DIR, `pages=DIR` | `main`, before a directory is opened |
| `verify`, `l3averify` | every file they read (LOG, `--tokens`, `--stmts`, `--revoked`; `--deltas`, `--base`, `--live-dump`) | `load` |

**Tests (measured).** `python3 tests/paths_check.py` runs each program of the table with each path it takes made `d/../x`, `x..y` and 4,096
bytes, in a directory of its own (33 cases): every run must end with status 2 and `path-unusable` on standard error, never on a signal, and the
directory must hold afterwards only what it held before; and once each with a path it takes (`ok`, not there), which must not be refused so;
133 runs in 0.4 s, all passing, and a stage of `scripts/check.sh`. Each check of the table is undone by a mutant of the group `paths`
(`tests/mutants.py`, shard `e`, 34 mutants): the group builds the program as `scripts/check.sh` builds it (its line is read from the script) and
judges it by `tests/paths_check.py` on that program alone; all 34 are killed, most by a signal (`python3 tests/mutants.py paths CANCHO`, about
5 minutes on four workers).

**Not done.** A path the language refuses is refused, not repaired: a page file named `x..pages` cannot be used, and an operator names it
otherwise. The `Exec` of `shadow` has the same rule (`exec_covers`); the engine's name is a part of ENGINE, which is asked, so it is not asked
again.

## 6ep. psql's `\dv`, `\ds`, `\dT` and `\dx`, their `+` forms and patterns

*Each statement is a choice (marked), a read (with the file), measured (with its command), or open.*

**Why (choice).** After 6en psql's lists of relations, indexes, schemas, databases, roles and functions were answered. The next lists a person
types are the views (`\dv`), the sequences (`\ds`), the data types (`\dT`) and the extensions (`\dx`); each was refused `catalog-relation` but
`\dv` and `\ds`, which 6ee's `pg_class` and 6en's patterns answered without anyone having checked them. This slice checks those and answers the
other two, as PostgreSQL 16.15 answers them, or refuses them with a tag.

**0. What psql sends (measured).** `sh tools/record_clients.sh PORT` records 13 more commands, so `tests/clients/psql.sql` holds **94** statements
(80 before): `\dv`, `\ds`, `\dT`, `\dx`, `\dv+`, `\ds+`, `\dT+`, `\dx+` (2), `\dv gad*`, `\ds gad*`, `\dT gad*`, `\dT+ gad*` and `\dx plpgsql`
(1 each but `\dx+`).
- `\dv` and `\ds` send `\dt`'s statement with `relkind IN ('v','')` and `('S','')` and no join to `pg_am`; with a pattern, `('v','s','')` and
  `('S','s','')`. Their `+` forms add `relpersistence`'s CASE, `pg_size_pretty(pg_table_size(c.oid))` and `obj_description(c.oid, 'pg_class')`.
- `\dT` reads `pg_type` joined to `pg_namespace`: the types whose `typrelid` is 0 or names a composite type (`relkind = 'c'`), no array (the
  `NOT EXISTS` over `typelem` and `typarray`), `pg_catalog` and `information_schema` left out, `pg_type_is_visible`; 3 columns, `ORDER BY 1, 2`.
  A pattern is written twice: `(t.typname ~ X OR pg_catalog.format_type(t.oid, NULL) ~ X)`, then the schema's condition or the visibility.
  `\dT+` has 8 columns (`Internal name`, `Size`, `Elements` from `pg_enum`, `Owner`, `Access privileges`).
- `\dx` reads `pg_extension` joined to `pg_namespace` and `pg_description`; 4 columns, `ORDER BY 1`. A pattern is a name alone: `\dx a.b` is psql's
  error (`improper qualified name`) and sends nothing.
- `\dx+` sends `SELECT e.extname, e.oid FROM pg_catalog.pg_extension e ORDER BY 1` (with a pattern, its condition), then for each row
  `pg_describe_object(classid, objid, 0)` over `pg_depend` where `refobjid = 'OID'`, the oid the first answered, as a string.
Measured with psql's `-E` against a throwaway 16.15 too (`\dT public.gad*`, `\dT *.gad*`, `\dx+ plpgsql`, `\dx a.b`): the schema's condition
is `AND n.nspname OPERATOR(pg_catalog.~) '^(X)$' COLLATE pg_catalog.default` in the visibility's place, as 6en 1 says of the others.

**1. `\dv` and `\ds` (measured: no code).** Both read 6ee's `pg_class` as `\dt` does, so they are answered by its room and its probe, and their
patterns by 6en 1 and 3. `\dv` lists nothing (the engine has no view); `\ds` lists each `create sequence`, and the sequence PostgreSQL makes for
each `serial`, `bigserial` and identity column (`TABLE_COLUMN_seq`, 6ee 2), as PostgreSQL 16.15 lists them. Their refusals come from the same
rules: `\dv *`, `\dv pg_stat*` and `\dv *.tables` reach PostgreSQL's views and are refused `catalog-system`; `\dv+` and `\ds+` call
`pg_table_size` and are refused `catalog-size` (6en 4); while the connection holds a temporary table, both are refused `catalog-temporary` (6ee 5),
as `\d` and `\dt` are.

**2. `\dT` and `\dT+` (choice; measured).** Recognised whole as 6ek's (`src/pglists.cho`): psql's head, its conditions with no pattern or a
pattern's (the name's written twice, the same string in both places, or it is not psql's text), its ORDER BY.
- *The answer: no row.* The engine makes no type a statement can name (no `CREATE TYPE`, `CREATE DOMAIN`); a table's row type has the `typrelid`
  of a relation of kind `r`, and its array type is an array, so psql's own conditions leave out every type of the branch's. On 16.15 `\dT` over
  the recording's tables answers no row (`public` holds 4 types: the two tables' row types and their arrays; a sequence has none).
- *PostgreSQL's own types.* With a pattern psql drops its condition on the system schemas. Measured on a new 16.15 database (`psql -At -c
  "select n.nspname, count(*) from pg_type t join pg_namespace n on n.oid = t.typnamespace where (psql's two conditions) group by 1"`):
  `pg_catalog` holds **107** such types, all visible, 15 of them printed by `format_type` otherwise than named (`int4` is `integer`, `timestamptz`
  `timestamp with time zone`, `char` `"char"`); `information_schema` holds **5** domains, not visible, printed qualified
  (`information_schema.cardinal_number`). Both names of each are in `src/pgsys.cho` `type_names`. A pattern that passes either name of one of the
  112 (`\dT int*`, `\dT *`, `\dT pg_catalog.*`, `\dT "timestamp with time zone"`, `\dT *.card*`) is refused `catalog-system`; one that passes none
  (`\dT gad*`, `\dT public.*`, `\dT *.gad*`) is answered with no row.
- `\dT+`'s columns: `Schema` `name`, `Name` `text`, `Internal name` `name`, `Size`, `Elements` `text`, `Owner` `name`, `Access privileges`,
  `Description` `text` (measured: psql's statement and `\gdesc` on 16.15).
- Neither depends on a temporary table: its row type is of a relation of kind `r`, which psql leaves out.

**3. `\dx` and `\dx+` (choice; measured).** Recognised whole in the same way.
- `\dx`: the one extension of a new 16.15 database: `plpgsql | 1.0 | pg_catalog | PL/pgSQL procedural language` (`name`, `text`, `name`, `text`),
  kept or not by the pattern (6en 1: a name compared with `=`, or the regular expression of the subset).
- `\dx+`'s first statement: `plpgsql` and its oid, **13608**, as `oid` (26). The number is a choice: it is 16.15's on this machine, but `initdb`
  numbers `plpgsql` after the objects it makes before it, among them a collation for each locale the machine has (853 here, oids 12344 to 13196:
  `select min(oid), max(oid), count(*) from pg_collation where oid >= 10000`), so another machine's PostgreSQL may give it another. The test
  reads each side's own oid, and holds the engine to 13608.
- `\dx+`'s second statement: for `refobjid = '13608'` plpgsql's 4 objects in C's order (`function plpgsql_call_handler()`,
  `function plpgsql_inline_handler(internal)`, `function plpgsql_validator(oid)`, `language plpgsql`), `Object description` `text`; for any other
  oid, no row. The string is read where it is 1 to 10 decimal digits below 2^32, the first not `0` unless it is `0` alone; any other string is
  refused `catalog-oid`. PostgreSQL's `oidin` reads with `strtoul` of base 0 (measured on 16.15: `select '010'::oid` is 8, `'0x3528'` and
  `' 13608'` are 13608, `'013608'` is 22P02, `'4294967296'` 22003), so a leading `0` is octal and is refused rather than read as decimal.
- Neither depends on the branch.

**4. Refusals (choice).** No new tag: `catalog-system`, `catalog-size`, `catalog-temporary`, `catalog-oid` and `catalog-pattern` (any other regular
expression psql passes on, 6en 1) as above; any text but psql 16's goes on as any statement does, refused `catalog-relation` (`pg_type`,
`pg_extension` and `pg_depend` are not computed).

**Out of scope here.** psql 18's text. A type, a domain, a view or an extension a statement makes (the engine makes none). `\dv+` and `\ds+`
(sizes, refused). Other backslash commands (`\dm`, `\dE`, `\dD`, `\dc`, ...).

**Where.** `src/pglists.cho` (the five statements: `\dT`, `\dT+`, `\dx`, `\dx+`'s two; `type_twice`, `oid_of`, `ext_rows`), `src/pgsys.cho`
(`type_names`), `tools/record_clients.sh`.

**Measured.**

1. `ENGINE_CHECK_ONLY=pgcat PG_E2E_PORT=5842 python3 tests/engine_check.py build/enginecheck` (`tests/engine_pgmore.py`, run by
   `tests/engine_pgcat.py` and `scripts/check.sh`), over 6ee's tables (two tables, a `bigserial`, an identity, a sequence, an index):
   - **36 statements answered as PostgreSQL 16.15 answers them**, names, types and rows: 12 in psql's recorded text of the 11 commands it answers
     (`\dv`, `\ds`, `\dT`, `\dT+`, `\dx`, `\dx+`, `\dv gad*`, `\ds gad*`, `\dT gad*`, `\dT+ gad*`, `\dx plpgsql`); 19 written as psql writes
     other patterns (`\ds part*`, `\ds *_seq`, `\ds public.*`, `\dv nothing`, `\dT public.*`, `\dT public.gad*`, `\dT *.gad*`,
     `\dT information_schema.x*`, `\dT "information_schema.yes_or_no"` (not visible, so no row), `\dT+ public.gad*`, `\dx pl*`, `\dx nothing`,
     `\dx+ plpgsql` (2), `\dx+ nothing`) or naming another oid (`'0'`, `'1'`, `'4294967295'`: no row; `E'13608'`, 6eu); and `\dT`, `\dT gad*`, `\dx`, `\dx+` (5)
     while a temporary table is held.
   - **31 refused on purpose**, each beside PostgreSQL's answer: `catalog-system` 11 (`\dv *`, `\dv pg_stat*`, `\dv *.tables`, `\dT int*`,
     `\dT+ int*`, `\dT *`, `\dT pg_catalog.*`, `\dT "timestamp with time zone"`, `\dT *.card*`, `\dT information_schema.s*`,
     `\dT *."information_schema.yes_or_no"`), `catalog-oid` 7 (`' 13608'`, `'0x3528'`, `'010'`, which PostgreSQL answers; `'abc'`,
     `''`, `'4294967296'`, `'18446744073709565224'`, which it refuses), `catalog-relation` 6 (psql's text otherwise: `\dT`'s two strings unlike,
     its second comparison of `format_type(t.oid, (-1))` or in `COLLATE pg_catalog."POSIX"`, `\dx` with a schema's condition, a visibility, or
     `LIMIT 1`), `catalog-temporary` 3 (`\dv`, `\ds`, `\ds gad*`), `catalog-size` 2 (`\dv+`, `\ds+`), `catalog-pattern` 2 (`\dT gad|wid`,
     `\dx pl+`).
   - On 16 the live answers must equal the recorded ones (`RECORDED`, written by `PGMORE_DUMP=FILE`); on another major the engine is held to them.
2. The recordings (the same command): psql's 94, **86 answered**, 8 refused as `tests/engine_pgcat.py` `PSQL_REFUSED` requires (6en's 6, and
   `\dv+` and `\ds+` `catalog-size`); pgJDBC's 69, all answered (6eu 2).
3. psql 16.15 against the server and against PostgreSQL 16.15, the same tables (`tests/engine_wire.py` `with_psql`): `\dv`, `\ds`, `\ds bin*`,
   `\dT`, `\dT+`, `\dT dep*`, `\dx`, `\dx+` and `\dx plpgsql` print the same bytes, with a `serial` and a `create sequence` beside 6en's tables
   (55 statements, 291 lines in all).

**Mutants.** `PG_E2E_PORT=5842 MUTANT_ONLY='pgcat: ' MUTANT_FILES=src/pglists.cho,src/pgsys.cho python3 tests/mutants.py engine $(which cancho)`,
judged by `pgcat`: this slice's 53 (each statement's text, conditions, columns, names and types; `\dT`'s second comparison; the oid's digits,
its leading `0`, its bound; the types and domains a pattern reaches, by either name and visibility; `plpgsql`'s rows) and 1 earlier one rewritten
for the code it guards (`kinds`), all killed, with the 35 older ones of the two files; 286 `pgcat:` in all. Two changes are not mutants, being
the same statement either way: `type_twice`'s -1 left unread (no condition begins at -1, so the statement is not psql's, `catalog-relation`),
and `\dx`'s conditions of no pattern, `""`, being those of a pattern with none written.

**Open.** psql 18's text of these statements, recorded beside 16's.

## 6eq. pgJDBC's `getProcedureColumns` and `getFunctionColumns`

*Each statement is a choice (marked), a read (with the file), measured (with its command), or open.*

**Why (choice).** After 6ep every method of pgJDBC's `DatabaseMetaData` that a schema browser calls was answered but two: `getProcedureColumns` and
`getFunctionColumns`, a routine's parameters and result, which DBeaver asks when a procedure or function is opened. Both were refused
`catalog-relation`. `getProcedures` and `getFunctions` were answered already (6ei: no row, or `catalog-system` where a schema filter lets
`pg_catalog` or `information_schema` through); this slice does not change them.

**1. What pgJDBC sends (measured).** `JDBC_JAR=postgresql-42.7.15.jar sh tools/record_clients.sh 5862` records the two calls on its second connection, after `getUDTs`, so
`tests/clients/pgjdbc.sql` holds the two (45 statements before): 46 `getProcedureColumns(public, %, %)` and 47 `getFunctionColumns(public, %, %)`.
Both send one text, the same for both (and PostgreSQL 16.15's log, `log_statement = all`, while pgJDBC 42.7.15 made each call with the schema and
the name null, `''`, `public`, `pub%`, `f%`, `zz%`):
- `current_database()`, `nspname`, `proname`, `prorettype`, `proargtypes`, the result type's `typtype` and `typrelid`, `proargnames`,
  `proargmodes`, `proallargtypes` and `oid`, of `pg_proc` joined to `pg_namespace` and to `pg_type` by `prorettype`, every `prokind`; then
  `AND n.nspname OPERATOR(pg_catalog.~~) $n` and `AND p.proname OPERATOR(pg_catalog.~~) $n`, each written when its argument is not null (an
  empty one is written, as `''`), each a parameter declared `varchar`; `ORDER BY n.nspname, p.proname, p.oid::text`.
- The column's pattern is not in the text: pgJDBC applies it to the rows itself, and makes each ResultSet's row (a parameter, the result, a
  column of a returned table) from a row of this statement. A row would also make pgJDBC look up each type it has not met (6em 1's 43 and 44,
  and `pg_attribute` of a returned composite); with no row it sends nothing more. `getProcedureColumns` sends `select current_catalog` first
  on a connection that has not asked it (6eh answers it).
- Its columns (`\gdesc` on 16.15): `name`, `name`, `name`, `oid`, `oidvector` (30), `"char"`, `oid`, `text[]` (1009), `"char"[]` (1002), `oid[]`
  (1028), `oid`.

**2. Recognised, answered with no row (choice; measured).** The text is family 21 of `src/jdbcmeta.cho` (its two filters where they may stand,
read as 6ei 2 reads them), answered in `src/jdbcmore.cho` over a table of the room with those eleven columns and no row: the engine has no
routine (`create function` and `create procedure` are refused `unsupported-statement`, measured on the server), and a schema of the branch
holds none of PostgreSQL's. Measured on a new 16.15
database (`psql -At -c "select n.nspname, count(*) from pg_proc p join pg_namespace n on n.oid = p.pronamespace group by 1"`): `pg_catalog`
holds 3,286 routines and `information_schema` 11; no other schema holds one, `public` and `pg_toast` none; nor, after `create temp table`, do
`pg_temp_3` and `pg_toast_temp_3` (`... where n.nspname like 'pg\_%temp%'`: 0).
The four types the room had not are its types `oidvector`, `text[]`, `"char"[]` and `oid[]` (`src/row.cho`), sent as their oids, never but
empty: their binary form is never written (no value), and a column of them may be asked in binary, as pgJDBC asks `text[]` and `oid[]`.

**3. Refused (choice).** `catalog-system` where the schema's filter lets `pg_catalog` or `information_schema` through (none written, `%`,
`pg_%`, `information_schema`): their routines are named anything, so the name's filter is not read for it (as 6ei 3 does for `getProcedures`
and `getFunctions`). `catalog-pattern` for a LIKE ending in its escape, `engine-too-big` for a filter over 256 bytes (6ei 3). A null value is
no row. No new tag; a temporary table held changes nothing (its schema holds no routine).

**Out of scope here.** A routine of the branch (the engine makes none); pgJDBC's simple-protocol mode (6er).

**Where.** `src/jdbcmeta.cho` (family 21: its text, its filters, `beyond`), `src/jdbcmore.cho` (its columns, no row), `src/row.cho`,
`src/isch.cho`, `src/answer.cho` and `src/wire.cho` (the four types), `tools/RecordJdbc.java` (the two calls), `tests/engine_jdbcmeta.py` and
`tests/clients/JdbcMeta.java` (the cases).

**Measured.**

1. `PG_E2E_PORT=5861 JDBC_JAR=postgresql-42.7.15.jar python3 tests/engine_jdbcmeta.py build/engine build/enginecheck` (run by
   `scripts/check.sh`, without `JDBC_JAR`), on 6ei's tables:
   - **448 answers equal to PostgreSQL 16.15's recorded ones** (425 before, 461 with 6er's, 463 with 6es's, 511 with 6et's; `tests/clients/jdbcmeta16.json`, written by `--record`): 23 of this
     slice, 10 statements in text and in binary (`public` with `%`, with no name, with `_pg_%`; `''` and `''`; `PUBLIC`; `PG_CATALOG`, which LIKE
     does not let `pg_catalog` through; `pub%` with `x`; `p_blic` with `f%`; `pg_temp%`; and the text as pgJDBC sent it, its blanks kept), two
     null values (of the schema, of the name), and a Describe of the statement with two parameters: its eleven columns and types, no row.
   - **11 more refused**, each answered by PostgreSQL (a pattern ending in its escape by 22025 or its plan): `catalog-system` 7 (no filter;
     `abs` alone; `%`; `pg_catalog` with `abs`; `pg\_%`; `information_schema`; `%_schema` with `_pg_%`), `catalog-pattern` 2 (`f%\` of the
     name, `p%\` of the schema), `engine-too-big` 2 (300 bytes of either). With a temporary table held, `public` and `pg_temp%` answered as
     without one.
   - **pgJDBC 42.7.15 itself** (`tests/clients/JdbcMeta.java`): `getProcedureColumns(public, %, %)`, `(public, x%, null)`,
     `getFunctionColumns(public, %, %)`, `(PUBLIC, null, c)`, each printing its columns and no row: **1216 lines (1140 before; 6er's three calls, 6es's one and 6et's prepared statements among them), identical** against
     the server and against PostgreSQL 16.15 (`tests/clients/jdbcmeta16.txt`).
2. The recordings through the test program (`ENGINE_CHECK_ONLY=pgcat PG_E2E_PORT=5861 python3 tests/engine_check.py build/enginecheck`):
   pgJDBC's 69, **all answered** (6eu 2); with 6ep's `build/enginecheck` (605af0f), 46 and 47 refused `catalog-relation`. psql's 94,
   answered as in 6ep 2.

**Mutants.** `PG_E2E_PORT=5861 MUTANT_ONLY='jdbc: ' MUTANT_FILES=src/jdbcmeta.cho,src/jdbcmore.cho,src/isch.cho,src/answer.cho,src/row.cho,src/wire.cho
python3 tests/mutants.py wire $(which cancho)`: this slice's 23 (the text not recognised, its family not looked for, each filter not read, the
family taken for `getFunctions`', the refusal, a column's type and name, each of the four types' letter, oid, place among a definition's
types and binary form), all killed, with the earlier `jdbc:` mutants of the six files; 2 of 6em's rewritten for the new lines
(`aclitem[]`'s binary form, its place among a definition's types). 215 `jdbc:` in all.

**Open.** PostgreSQL 18's answers to this statement (CI's run prints them).

## 6er. pgJDBC's simple-protocol mode: its values written into the text

*Each statement is a choice (marked), a read (with the file), measured (with its command), or open.*

**Why (choice).** pgJDBC's `preferQueryMode=simple` sends every statement by a Query, each parameter written into the text; a pooler in
transaction mode and some tools ask for it. `extendedForPrepared` sends by a Query only a statement the application does not prepare. Before this
slice, in the simple mode every metadata call with a filter was refused `catalog-relation` (its text was none of 6ei's), and a prepared statement
with an integer `unknown-type` (`::int4`).

**1. What pgJDBC sends (measured).** `java -cp postgresql-42.7.15.jar tests/clients/JdbcMeta.java PORT main ddl MODE`, MODE `extended` and then
`simple`, against a throwaway PostgreSQL 16.15 (`scripts/pg_throwaway.sh`) with `log_statement = all`, the two logs compared statement by
statement with each value of the second made `$n`: 128 statements each, the same texts in the same order (the CASE of `getUDTs` aside, whose
`when`s name the tables' oids, which differ between the two databases); `simple` then sends the program's six prepared statements, and the lookup
of a result's columns that pgJDBC makes where a RowDescription names a table (PostgreSQL's does, the engine's never: 6ei 1). So the metadata of
6ei to 6eq arrives as it did, but for its values:
- a value pgJDBC declares `varchar` is written `('...')`, each `'` doubled; when it holds a backslash, `(E'...')` with each backslash doubled too
  (with `standard_conforming_strings` on);
- the oid `getVersionColumns` looks up (6em 1's statement 44) is written `('27'::int8)`;
- `SET application_name` and the statements with no parameter are sent as before, by a Query.

`extendedForPrepared` sends the metadata as `extended` does (it prepares it). A statement an application prepares (measured by hand the same way, a
program calling each setter once): `setInt`, `setLong`, `setShort` written `('5'::int4)`, `('-7'::int8)`, `('3'::int2)`; `setBoolean` `('TRUE'::boolean)`;
`setString` `('x')`; `setNull` `(NULL)`; `setTimestamp` `('1970-01-01 00:00:00+00')`, no cast; `setDouble`, `setFloat`, `setBigDecimal` `::double
precision`, `::real`, `::numeric`; `setBytes` `'\x0102'::bytea`. The recording (`JDBC_JAR=postgresql-42.7.15.jar sh tools/record_clients.sh 5884`,
`tools/RecordJdbc.java`) gains a third connection in the simple mode: `tests/clients/pgjdbc.sql` holds **68** statements (47 before; 69 with 6et's), 48 to 68 its
`SET`, 15 calls (a pattern with a backslash and one with a quote among them) and two prepared statements, one with a backslash.

**2. Recognised (choice; measured).** Each filter of 6ei to 6eq is `$n` or a value written as above (`jdbcmeta.written`; an `(E'...')` reaches it
as the plain `('...')` of its value, 6eu); a written one is read
from the text (`written_value`) where a bound one is read from the Bind, and is then what 6ei 2 says of a parameter. The text is squashed with the
bytes between quotes kept (`pgfoot.squash_kept`), so that a value's blanks are its own. Statement 44's oid is taken as `('...'::int8)`. A text that
is not what pgJDBC writes for a value is none of these statements and goes on as any statement does: a null, `(NULL)` (pgJDBC writes none for its
metadata), a value with no parentheses or an oid with no cast (`catalog-relation`); a lone backslash in `E'...'` is what PostgreSQL makes of it
(`(E'bay\_a')` is `('bay_a')`, 6eu).

**3. A statement an application prepares (choice; measured).** `int2`, `int4` and `int8`, PostgreSQL's names of `smallint`, `integer` and
`bigint`, are taken as those types wherever a type is named (`lex.type_code`: a cast, a column of `create table`); a cast's column is named by
them as PostgreSQL names it. So the integers, a boolean, a text and a null are answered, and a text with a backslash, `(E'...')` (6eu). Refused as
any Query's: `::double precision` and `::bytea`, `unknown-type`; `::real` and `::date`,
`engine-unsupported` (`::bytea`, `::real` and `::date` measured by hand, `psql -c` against the server and the throwaway, each answered by
PostgreSQL). By the extended protocol (the default mode, and `extendedForPrepared`) pgJDBC declares a text `varchar`, which the engine
reads as `text` (6et). `::numeric` is answered as a value of 6ew.

**Out of scope here.** The `float4`, `float8`, `date` and `bytea` values (a `numeric`, 6ew); a `varchar`
parameter of an ordinary statement by the extended protocol (6et).

**Where.** `src/jdbcmeta.cho` (`written`, `written_value`, `take_as`, `value_of`, family 19's cast), `src/pgfoot.cho` (`squash_kept`), `src/lex.cho`
(the three names), `tools/RecordJdbc.java` (the third connection), `tests/clients/JdbcMeta.java` (MODE, three calls, prepared statements in the
simple mode), `tests/clients/jdbcsimple16.txt` (new), `tests/engine_jdbcmeta.py`.

**Measured.**

1. `PG_E2E_PORT=5882 JDBC_JAR=postgresql-42.7.15.jar python3 tests/engine_jdbcmeta.py build/engine build/enginecheck` (run by `scripts/check.sh`,
   without `JDBC_JAR`), on 6ei's tables:
   - **461 answers equal to PostgreSQL 16.15's recorded ones** (448 before, 463 with 6es's, 511 with 6et's): 13 of this slice, four statements in text and in binary (`it's%`;
     `bay\_a`; `bay\\_a`; 200 quotes, 400 bytes once written) and five statements an application prepares, as the simple mode writes them, by a Query
     (`int2`, `int4`, `int8`, a boolean, a text, a null, the columns named `int4`, `int8`, `int2`).
   - **195 statements in the simple mode** (196 with 6es's), each case of 6ei to 6eq with a parameter, its values written into the text as pgJDBC writes them (and 7
     oids as `('...'::int8)`, and `('s\_e%')`, a backslash with no `E`, itself): each answer is the extended protocol's in text, recorded; on
     PostgreSQL 16 too.
   - **44 refused in the simple mode**, each answered by PostgreSQL (a pattern ending in its escape by 22025 or its plan): the 38 refusals of 6ei to
     6eq with their tags; `(NULL)`, a value with no parentheses, an oid with no cast `catalog-relation`; a value of `%` and 300 blanks `engine-too-big` (kept as it is); `('2.5'::double precision)` `unknown-type`;
     `('1.5'::numeric)` `engine-unsupported` (answered since 6ew: 43 refused). A value whose quote is not closed: refused, PostgreSQL's 42601.
   - **pgJDBC 42.7.15 itself** (`tests/clients/JdbcMeta.java`, three calls more: `getTables(public, bay\_a)`, `getColumns(public, bay\_%, %)`,
     `getTables(public, it's)`), in each mode against the server and against PostgreSQL 16.15: `extended` and `extendedForPrepared` **1157 lines
     identical** (1176 with 6es's, 1216 with 6et's, `tests/clients/jdbcmeta16.txt`); `simple` **1170 lines identical** (1189 with 6es's, 1217 with 6et's) (`tests/clients/jdbcsimple16.txt`: the same calls, `getIndexInfo`'s
     `CARDINALITY` printed `0` where pgJDBC reads it in text and not `0.0`, then two inserts, an update, a select and a delete prepared with `setLong`,
     `setInt`, `setShort`, `setString`, `setBoolean` and `setNull`).
2. The recordings through the test program (`ENGINE_CHECK_ONLY=pgcat PG_E2E_PORT=5882 python3 tests/engine_check.py build/enginecheck`): pgJDBC's
   68 (69 with 6et's), **all answered** with 6eu's (the prepared statement with a backslash); with 6eq's `build/enginecheck` (34324c5), 50 answered,
   15 refused `catalog-relation`, 1 `catalog-function`, 1 `unknown-type`, 1 for its `E'...'` string. psql's 94, answered as in 6ep 2.

**Mutants.** `PG_E2E_PORT=5881 MUTANT_ONLY='jdbc: ' MUTANT_FILES=src/jdbcmeta.cho,src/pgfoot.cho,src/lex.cho python3 tests/mutants.py wire
$(which cancho)`: this slice's 18 (a quoted value's blanks squashed, the text squashed as any, a written value not read, read as a parameter or a
parameter as one, read a byte late or as none, a value looked for before its start, a doubled quote ending it or passed over as one, quotes read
doubled, read past its room, the oid's cast not required or required of every filter, and each of the three names), all killed, with the earlier
`jdbc:` mutants of `src/jdbcmeta.cho` (69 of that file in all). 236 `jdbc:` in all. 1 of
6ee's rewritten for the function beside the one it breaks (`pgcat: psql's white space is kept`, `MUTANT_ONLY='pgcat: psql' python3 tests/mutants.py
engine $(which cancho)`), killed.

**Open.** PostgreSQL 18's answers in the simple mode (CI's run prints them); the refusals of 3.

## 6es. `generated by default as identity`

*Each statement is a choice (marked), a read (with the file), measured (with its command), or open.*

**Why (choice).** A schema written for PostgreSQL 10 or later often declares its keys `generated by default as identity` (an ORM's default, a dump's
form), and loads or copies rows with their ids given. Before this slice the parser did not read the form (`syntax`), so such a schema could not be
made on the engine at all, and the shadow run's load (6dy) could not hold a table with `attidentity` `d`.

**1. What PostgreSQL 16.15 does (measured).** On a throwaway (`sh scripts/pg_throwaway.sh start PORT`), by hand: `psql -h 127.0.0.1 -p PORT -U
postgres -X -f FILE`, two files of invented tables, each statement below in them:
- A row with no value for the column draws from its counter; a value given is stored as given and **does not move the counter**, so a later draw may
  meet it: `23505`, and that draw is spent (the next row takes the one after). `DEFAULT` draws, in each row it is written in (`values (default, 'e')`,
  `values (default)` for the first column, a multi-row insert with `default` in some rows and values in others), and so does `default values`.
- `overriding system value` with a value: stored as given (on a `generated always` column too, where with no clause a value is `428C9`).
  `overriding user value` with a value: the value is not stored and the counter draws, the value not evaluated (`1/0` gives no error) but a literal
  still read as the column's type (`'zz'` into `bigint` is `22P02`); on a `serial` column the value given is kept. On a table with no identity both
  clauses change nothing.
- A null given is `23502`; a value out of the type's range is `22003` (`40000` into `smallint`); a negative one is stored.
- `pg_attribute`: `attidentity` `d`, `attnotnull` true, `atthasdef` false. `information_schema.columns`: `is_identity` `YES`,
  `identity_generation` `BY DEFAULT`, start 1, increment 1, maximum 9223372036854775807, minimum 1, cycle `NO`, `column_default` null. psql's `\d`:
  `generated by default as identity` in the Default column.
- `update ... set id = 50` sets it; `set id = default` draws. Two identity columns in a table are taken; a `text` one is `22023`; `default 3` beside it
  `42601` (both default and identity); `null` beside it `42601` (conflicting NULL/NOT NULL).
- A rollback does not give a draw back, as for every identity (6y).

**2. Taken (choice; measured).** `create table` reads `generated by default as identity` where it reads `generated always as identity` (6y), with
the same refusals (one identity column a table, an integer type, no options). The column's marks hold 8 and both 64 and 128 (6ej 1: 192); the
statement's node carries flag 512 (`src/stmt.cho`), and `CREATE TABLE` writes the bits (`src/execc.cho`). Then:
- An `INSERT` may give the column a value, which is stored as given; a statement in which it is given draws for no row, so the counter does not
  move (`src/execw.cho`, `given`). A later draw that meets the value is the unique key's `23505`, the draw spent, as in PostgreSQL.
- `DEFAULT` as a whole item of `VALUES` (`default` followed by `,` or `)`) is read for any column. When a column is `DEFAULT` in every row, the
  lowering leaves the column out as if it were not listed (`src/lower.cho`, `stmt.kept`): an identity column draws, another takes its default or
  null.
- `overriding system value` after the column list is read and changes nothing the engine does: a value given to a `generated by default` column is
  stored as without it; one given to a `generated always` column stays refused (2's table).
- A null given to any identity column is `23502` (`tables.not_null` is true for one: PostgreSQL makes each identity column `not null`).
- Each form of this slice (the declaration, `DEFAULT` in `VALUES`, `overriding system value`) is an engine form: the guard refuses it
  `unsupported-statement`, as it refuses `generated always as identity` (6x).

Refused, each beside PostgreSQL's answer:

| What | Tag | PostgreSQL |
|---|---|---|
| `DEFAULT` in some rows of a `VALUES` and not in others | `unsupported-statement` | draws in those rows |
| `DEFAULT` inside an expression (`default + 1`) | `reserved-word` | `42601` |
| `overriding user value` | `unsupported-statement` | draws, the value dropped (`22P02` for a literal not of the type) |
| `insert ... default values` | `syntax` (as before) | a row of defaults |
| `update ... set id = ...` or `= default` of the column | `engine-unsupported` (as for every identity, 6y) | sets it, or draws |
| a value given to a `generated always` column with `overriding system value` | `engine-unsupported` | stored as given |
| a second identity column; `alter table ... add column ... generated by default as identity` | `engine-unsupported` (as for `generated always`, 6y) | taken |
| options (`(start with 5)`); `null` beside it | `syntax` | taken; `42601` |
| a `text` identity; `default 3` beside it | `engine-unsupported` | `22023`; `42601` |

**3. Shown as `d` (choice; measured).** `tables.declared` reads the two bits as 1 `serial`, 2 `generated always`, 3 `generated by default`. In
`pg_attribute` (psql's S5, 6ef; `\d TABLE`, 6eg) and pgJDBC's `getColumns` (6ei) the column's `attidentity` is `d`, `atthasdef` false, its
default null and `attnotnull` true (6ej 2's table); its sequence is listed as `TABLE_COLUMN_seq` as any identity's (6ee, 6em), so `\ds`, `pg_class`
and `getTables`' `SEQUENCE` show it as PostgreSQL does. The shadow run's load (6dy) already wrote `generated by default as identity` for
`attidentity` `d`, and a load gives values to any identity column (`cancho_shadow_load`): such a table now loads. An engine before this slice
refuses a file holding such a table `engine-damaged` (`entry_ok` read the two bits together as damage).

**Out of scope here.** `information_schema.columns`' identity columns (`is_identity` and the rest, refused `catalog-column` as for every identity,
6dt). A value given to a `serial` column (PostgreSQL stores it; the engine refuses it `engine-unsupported`, 6bx).

**Where.** `src/stmt.cho` (the flag; `DEFAULT` in `VALUES`, `defaulted`, `kept`, `defaults_agree`; `overriding system value`), `src/lower.cho`
(`lower_insert`: a column `DEFAULT` in every row left out), `src/execc.cho` (the marks), `src/execw.cho` (`given`), `src/tables.cho` (`not_null`,
`declared`, `entry_ok`), `src/pgdesc.cho` (`column`, `attr_row`), `src/jdbcrows.cho` (`column_rows`).

**Measured.**

1. `PG_E2E_PORT=5902 python3 tests/engine_check.py build/enginecheck 3000 S`, S 1, 2 and 3, on a throwaway PostgreSQL 16.15: each identity table
   is `generated by default` with one chance in two; into one, an insert gives the column a value with one chance in two, and an insert by `VALUES`
   writes `DEFAULT` for a column in every row with one chance in seven (the identity column, when listed, three times in five). Inserts that do one
   or the other: **212, 89 and 210**, of which the engine answers **90, 41 and 118** (the rest refused for what else they hold, as before this
   slice); no disagreement. The fixed statements (`fbd` to `fbd4`, 52, none refused): a value given and the counter left where it was, a later draw
   meeting it (`23505`) and the next one past it, `DEFAULT` in one row and in several, and for a `generated always` column (also as
   `values (default)`), `overriding system value` with and without a value, a null given (`23502`), `returning`, `on conflict do nothing` and
   `do update` on the column, `insert ... select` giving it, the bigint's largest value, a draw rolled back and not given back, a `smallint` one
   at both ends of its range and past it (`22003`), one beside the key with `not null` and `unique`; each answered as PostgreSQL 16.15 answers it.
   13 refusals of 2's table, each beside PostgreSQL's answer.
2. `ENGINE_CHECK_ONLY=pgcat PG_E2E_PORT=5903 python3 tests/engine_check.py build/enginecheck`: `tests/engine_pgdesc.py`'s `ledger`, S3 to S5 and
   its `attidentity`, `atthasdef` and `attnotnull`, as PostgreSQL 16.15 answers them (6ef: 40 answered, 35 refused).
3. psql 16.15 against the server (`tests/engine_wire.py`, its psql script): `\d ledger` and `\d+ ledger` (`generated by default as identity`), a
   value given, two draws, `default` with `returning`, the rows, `\ds`; the same lines as against PostgreSQL 16.15.
4. `PG_E2E_PORT=5903 JDBC_JAR=postgresql-42.7.15.jar python3 tests/engine_jdbcmeta.py build/engine build/enginecheck`: `getColumns` of `stub`
   (`generated by default as identity`), in text and binary and in the simple mode: 463 answers and 196 simple statements equal to PostgreSQL 16.15's
   recorded ones (511 with 6et's); pgJDBC 42.7.15 itself, 1176 lines (`extended`, `extendedForPrepared`) and 1189 (`simple`) (1216 and 1217 with 6et's) identical against the server and
   PostgreSQL 16.15, `IS_AUTOINCREMENT` `YES` for `stub.id`.
5. `PG_E2E_PORT=5902 python3 tests/shadow_e2e.py build/proxy build/shadow build/engine build/enginecheck load failed`: the load holds `ld_bydef`
   (two draws and a value 50 given in PostgreSQL directly), eight tables; a draw (3) and a value given after it agreed; all checks passed. Through the
   proxy, `create table` with the column refused `unsupported-statement` (`failed`); `tests/guard_check.py`: the declaration, `DEFAULT` and
   `overriding system value` refused `unsupported-statement`.

**Mutants.** `PG_E2E_PORT=5901 MUTANT_ONLY='identity: ' python3 tests/mutants.py engine $(which cancho)`, and `MUTANT_ONLY` `pgcat: ` (engine),
`jdbc: generated by default` (wire), `engine-forms` (guard), `gencol: a value given` (engine): this slice's 31, all killed: 16 `identity:` (the
form not read or marked `always`, kept as `always`; a value refused to it or taken by `always`; a value moving the counter, or only the last column
listed seen; a null stored; `DEFAULT` a null, its column still named with and without a list, counted as a value, taken in some rows only or a later
row not looked at; `overriding system value` not read, `overriding user value` taken as it), 4 `pgcat:` (the entry, `declared`, `attidentity`,
`atthasdef`), 1 `jdbc:`, 2 `engine-forms:` (`DEFAULT` and `overriding system value` sent to PostgreSQL), and 9 earlier ones rewritten for the new
code (`engine-forms:` an identity column, `gencol:` and `identity:` a value given, five `pgcat:` of 6ej, and `jdbc:` a key's column, whose line
in `getColumns` no longer tests the identity column itself: `tables.not_null` answers for one, and the mutant that took that test away is gone with it).

**Open.** `update` of a `generated by default` column; `DEFAULT` in some rows only; `overriding user value`; `default values`; a value given to a
`serial`; `information_schema.columns`' identity columns; identity options (`start with`, `increment by`) and `alter table ... alter column ...
identity`.

## 6et. pgJDBC's `varchar` parameters: `setString` in an ordinary prepared statement

*Each statement is a choice (marked), a read (with the file), measured (with its command), or open.*

**Why (choice).** In its default mode pgJDBC prepares a statement by `Parse` and declares each `setString` parameter `varchar` (1043). Before this
slice the engine took `varchar` for 6ei's metadata statements alone, and refused every other such statement `parameter-types` (6er 3): an
application's `select ... where name = ?` with a `setString` was refused where the simple mode answered it. pgJDBC's `executeUpdate` then runs the
portal with a row limit of 1, which was refused `row-limit` whatever the statement.

**1. What `varchar` changes beside `text` (measured).** On a throwaway PostgreSQL 16.15 (`sh scripts/pg_throwaway.sh start PORT`, `log_statement =
all`), each statement sent by `Parse` (declared 1043, then 25), `Describe` of the statement, `Bind`, `Describe` of the portal
and `Execute`, by a client written over `tests/engine_jdbcmeta.py`'s messages, on invented tables of each type; and pgJDBC 42.7.15 itself
(`java -cp postgresql-42.7.15.jar tests/clients/JdbcMeta.java PORT main ddl MODE`, the log read):
- A `varchar` parameter compared with a text column (`=`, `<`, `>=`, `like`, `ilike`, `in`, `between`, `is null`), concatenated, given to `upper`,
  `length`, `min`, or stored in a text column: answered as with `text`.
- Compared with an `integer`, `bigint`, `timestamp`, `timestamptz` or `boolean` column, or `$1 + 1`: **42883** at `Parse` (no operator), where
  `text` is the same. Stored into an `integer` or `bigint` column (`insert`, `update ... set`): **42804**. `limit $1`: 42804. pgJDBC prints the
  SQLState; `stringtype=unspecified` (below) and the simple mode answer each, the value then read as the column's type.
- **What `Describe` reports.** A bare `$1` (named `?column?`), `$1 as v`, `returning $1` are `varchar` (1043), where a declared `text` is 25:
  the one difference in a result. `$1::text`, `upper($1)`, `$1 || d` are 25; `length($1)` 23; a parameter's own description is 1043. By the
  rule of an item whose type is its arguments' (`coalesce`, `nullif`, `greatest`, `least`, `CASE`): `coalesce($1, 'z')`, `coalesce($1, d)`,
  `greatest($1, d)` and a `CASE` of `then $1 else 'q'` are 1043; `coalesce(d, $1)`, `nullif($1, 'x')` and a `CASE` of `else d` are 25 (and the
  last is named `d`).
- **`stringtype=unspecified`.** pgJDBC declares each `setString` parameter 0 (unknown): the type is the one the statement gives it, as the
  simple mode's text would be. `JdbcMeta.java` in this mode prints the same 1217 lines as PostgreSQL 16.15, its prepared statements and every
  metadata call (6ei's texts with an untyped filter) among them.
- `numeric` (1700): `select $1` is 1700, `k = $1` taken, `d = $1` 42883. Taken by 6ew.

**2. `varchar` is `text` in a statement (choice; measured).** The engine holds no `varchar` column type of its own: a catalogue's text (6ee) is
answered as `varchar`, a table's text column as `text`. So `wire.typed` writes `::varchar` for a parameter declared 1043, as it writes any
declared type (6cz), and the evaluator reads a cast to `varchar` of a parameter as a cast to `text` (`row.varchar_param`, `eval`'s tag 10): its
value is the bytes, compared and stored as text. A value bound in binary is its bytes (`wire.binary_text`). 6ei's metadata statements keep their
parameters uncast (`messages.parse_message`, `meta`), read by `jdbcmeta.param_of` as before. `Describe` of the statement gives each parameter 1043.

**3. The result's type and name (choice; measured).** `otype.varchar_item`: an item that is a `varchar` parameter, or a `varchar` cast of one, is
answered as `varchar` (1043), on a table or with no `FROM` (`execd.constant_row`). An item whose type follows its arguments' (`coalesce`, `nullif`,
`greatest`, `least`) or its results' (`CASE`) with a `varchar` parameter among them is typed by PostgreSQL's rule (6ex 3). Any other item is typed as before (an operator, a function of a fixed type, a comparison). A cast written by the
client after the parameter names its column by its type (`$3::text` is `text`); the declared one does not (`$1` stays `?column?`): `wire.typed`
writes a blank between `$k` and a `::` the client wrote, so a cast right after `$k` is always the declared one (`parse.declared_cast`, read by
`lower.write_output_name`), and `param_oid` skips the blank. The test program (`build/enginecheck`) makes a Parse of a statement with parameters as
the server's does (`parsed`, 6ey), so that its `$1::int` is named `int4` as PostgreSQL names it.

**4. A row limit on a statement that answers no rows (choice; measured).** `Execute` with a row limit on a statement that answers rows stops its
rows at the limit and suspends the portal (6fe 7); one that answers none (`wire.rows_kind` 0: an `insert`, `update` or `delete` without `returning`)
is run whole, as PostgreSQL runs it, the limit meaning nothing to it. pgJDBC's `executeUpdate` sends such a limit of 1.

**Refused, each answered by PostgreSQL 16.15:**

| What | Tag | PostgreSQL |
|---|---|---|
| a cast to `varchar` of what is not a parameter (`d::varchar`) | `engine-unsupported` (as before) | `varchar` |
| a `bytea`, `json`, `interval` parameter (a `numeric` is 6ew's) | `parameter-types` (as before) | taken |
| a second `Execute` of a portal suspended at its row limit (6fe 7) | `row-limit` | goes on with its rows |
| an error PostgreSQL gives at `Parse` (42883, 42804) | the same code, at `Execute` (as for `text`, 6cz) | at `Parse` |

**Out of scope here.** `varchar(n)` casts and columns; `numeric` parameters (6ew); the statements refused for a `text` parameter as well (a scalar
subquery's item, a `union` of a parameter, `group by` an item that is one, `like ... escape`, `position`, `concat`, `->>`, `string_agg`, `any(array[...])`,
`on conflict do update`).

**Where.** `src/wire.cho` (`declared`, `some_varchar`, `typed`: the blank and the metadata's parameters, `param_oid`, `binary_text`),
`src/messages.cho` (`meta`), `src/row.cho` (`varchar_param`), `src/eval.cho` (the cast), `src/otype.cho` (`varchar_item`, `any_varchar`,
`results_have`), `src/execd.cho` (an item with no `FROM`), `src/codes.cho` (`param_type`), `src/parse.cho` (`declared_cast`), `src/lower.cho`
(`write_output_name`), `src/serve.cho` (the row limit), `proxy/enginecheck.cho` (`parsed`), `tests/clients/JdbcMeta.java` (MODE `unspecified`, the prepared statements in every mode,
two more and an error), `tools/RecordJdbc.java` (a prepared statement by `setString`), `tests/clients/jdbcunspec16.txt` (new).

**Measured.**

1. `PG_E2E_PORT=5921 JDBC_JAR=postgresql-42.7.15.jar python3 tests/engine_jdbcmeta.py build/engine build/enginecheck` (run by `scripts/check.sh`,
   without `JDBC_JAR`), on 6ei's tables:
   - **511 answers equal to PostgreSQL 16.15's recorded ones** (463 before; `tests/clients/jdbcmeta16.json`, written by `--record`): 15 statements
     with `varchar` parameters, each its Describe (parameters and columns), its answer in text and in binary (a write's in text): a text compared by
     `=`, `like`, `in`, `>=`, a null, bare items and `$1 as v` with and without `FROM`, a client's `::text` and `'0'::text`, a `CASE` whose condition
     reads one, `upper`, `length`, `||` and `=` as items, casts to `integer`, `timestamptz` and `boolean`, `$1::varchar` and `cast($2 as varchar)`,
     a derived table, `group by`, a join with `exists`, `insert ... returning $1`, `update`, `delete`; and 7 of PostgreSQL's errors by their code
     (42883 for `integer`, `bigint`, `timestamptz`, `boolean` and `$1 + 1`, 42804 for an `insert` and an `update` of an integer column).
   - **1 refused** (`d::varchar` of a column, `engine-unsupported`), answered by PostgreSQL; with the 48 of 6ei to 6eq and 6er's 46. The 7 of
     `coalesce`, `nullif`, `greatest`, `least` and CASE it refused `parameter-types` are answered by 6ex.
   - **pgJDBC 42.7.15 itself** (`tests/clients/JdbcMeta.java`), in four modes against the server and against PostgreSQL 16.15: the prepared
     statements, now in every mode, with a statement by `setString` run seven times (past `prepareThreshold`, then by name in binary), one with
     `cast(? as bigint)` and `?::integer`, and `where id = ?` of an integer column by `setString` (`42883` printed in the extended modes, a row in
     `simple` and `unspecified`): `extended` and `extendedForPrepared` **1216 lines identical** (`tests/clients/jdbcmeta16.txt`), `simple` **1217**
     (`tests/clients/jdbcsimple16.txt`), `unspecified` **1217** (`tests/clients/jdbcunspec16.txt`).
2. `PG_E2E_PORT=5923 python3 tests/engine_drivers.py build/engine build/enginecheck`: beside PostgreSQL 16.15, message by message, `select $1, $2,
   $3::text, $4 ::bigint, $7::integer, 1::text, t from tp where t = $5 or t = $6` declared 1043, 25, 25, 0, 1043, 1043, 1043, the sixth value in
   binary: the same names (`?column?`, `?column?`, `text`, `int8`, `int4`, `text`, `t`), types (1043, 25, 25, 20, 23, 25, 25) and rows; an `insert` with a row limit of 1, run;
   a row limit on a `select` and on an `insert ... returning`, answered as PostgreSQL answers it (6fe 7). Refused: `bytea`, `parameter-types` (and
   `numeric` until 6ew).
3. The recording (`JDBC_JAR=postgresql-42.7.15.jar sh tools/record_clients.sh PORT`): `tests/clients/pgjdbc.sql` holds **69** statements, the 69th
   `select name, weight from gadget where id = $1 and name = $2 and weight = $3` with `setLong`, `setString` (`it's`) and `setInt`. Through the test
   program (`ENGINE_CHECK_ONLY=pgcat PG_E2E_PORT=5921 python3 tests/engine_check.py build/enginecheck`): pgJDBC's 69, **all answered** (the prepared
   statement with a backslash by 6eu); psql's 94, answered as in 6ep 2.
4. `PG_E2E_PORT=5921 python3 tests/engine_check.py build/enginecheck 3000 S`, S 1 to 3, each statement with parameters parsed by the test program as
   the server parses it: no disagreement.

**Mutants.** `PG_E2E_PORT=5921 MUTANT_ONLY='jdbc: ' MUTANT_FILES=src/codes.cho,src/eval.cho,src/execd.cho,src/lower.cho,src/messages.cho,src/otype.cho,src/parse.cho,src/row.cho,src/serve.cho,src/wire.cho
python3 tests/mutants.py wire $(which cancho)`, and `MUTANT_ONLY` `drivers: `, `bind: ` and three `serve:`: this slice's 25, all killed: 16 `jdbc:`
(a `varchar` declared no type or every statement taken as metadata, the metadata's written as a cast; the evaluator not reading it, a cast of
anything read as one, nested casts; the item `text`; with no `FROM`, the item `text` or a function answered; a cast the client wrote taken as
declared; 8 more, of `coalesce` and CASE, went with the code they guarded and 6ex's mutants of `otype.strings` replace them) and 9 `drivers:` (no
type for `varchar`, its binary value not read, any seven-letter cast read as one, a cast after a blank, a row limit refusing a statement of no rows or
taken where rows are answered, a declared cast naming its item, every cast of a parameter declared, a cast of what is not a parameter declared); and 5
earlier ones rewritten for the code they break (`jdbc:` the metadata's `varchar`, `drivers:` a declared type not written, `serve:` an Execute
with no portal, a row limit ignored, the declared types ignored).

**Open.** PostgreSQL's errors at `Parse` (the engine's at `Execute`, its `Describe` of such a statement answered), but 42P18 and 42P08 (6ey); a
parameter declared no type that the server does not type has its Describe refused (6ey 2); `varchar(n)`; a `varchar` cast of a
column; 1's statements refused for `text` too; PostgreSQL 18's answers (CI's run prints them).

## 6eu. Escape string constants, `E'...'`

**What.** PostgreSQL's escape string constants, `E'...'` and `e'...'`, read as PostgreSQL 16.15 reads them with `standard_conforming_strings` on
(the engine's, which `SET` cannot change: `session-setting`) and the server's encoding UTF8: each answered by its value, and each error PostgreSQL's
lexer raises for one answered as PostgreSQL's, its SQLSTATE, message, hint and position. Clients write them: pgJDBC's simple-protocol mode writes a value
holding a backslash as `(E'...')` (6er), psql writes `E'\n'` in `\l`, `\dn+`, `\df+` and `\dT+` (6ee 3, 6en 4, 6ep) and a pattern holding a `\` as
`E'...'` (6en 1). A text that is not UTF-8 is answered as PostgreSQL answers it too, since the same reading finds it.

**1. PostgreSQL 16.15's reading (measured: `tests/engine_multi.py`, below; the rules read from `src/backend/parser/scan.l`).**
- An `E` or `e` right before a quote begins one, unless it ends a word (`'abc' like'a%'` is `like` and a plain string) or a number (`1.E'x'`,
  42601 `trailing junk`). In it, `\b \f \n \r \t` are the bytes 8, 12, 10, 13, 9; `\` and 1 to 3 octal digits a byte, the value modulo 256 (`\400`
  is 0); `\x` and 1 or 2 hexadecimal digits a byte (`\xg` is `xg`); `\uXXXX` and `\UXXXXXXXX` a character, written in UTF-8, and a first UTF-16
  surrogate then a second, by either form, one character (`\ud83d\U0000de00` is U+1F600); `\` before any other byte that byte (`\v` is `v`, `\'` a
  quote, `\\` a backslash; PostgreSQL 18 reads `\v` as a vertical tab, 11, and on a major other than 16 the test prints, does not judge, an answer
  to a text with a `\v` that differs); `''` a quote. A piece ends at a quote; the string goes on in a next piece after blanks (space, tab, form feed; a vertical
  tab is none in 16), `--` comments and at least one newline (`\n` or `\r`), not after a `/* */` comment.
- Its errors, the first in the text: a string not closed, 42601 `unterminated quoted string at or near "E'..."` (the text from its `E` to the end),
  position its `E`; `\u` or `\U` with fewer digits, 22025 `invalid Unicode escape`, hint `Unicode escapes must be \uXXXX or \UXXXXXXXX.`, position
  its `\`; a code point 0 or past U+10FFFF, 42601 `invalid Unicode escape value at or near "\u0000"`; a second surrogate with no first, or a first
  that no second follows, 42601 `invalid Unicode surrogate pair at or near "X"`, X the escape or the one byte after the first (a quote, a newline,
  the first byte of `é`), or `at end of input` where the text ends (its position one past the last character); a value that is not UTF-8 (a byte
  made by `\x` or an octal escape, `\0`, a character cut short), 22021 `invalid byte sequence for encoding "UTF8": 0xc3 0x28`, as many bytes as the
  first says or as the value has left, no position. A position counts characters, not bytes.
- A byte of the text itself that is not UTF-8 is 22021 before anything is read (`pg_client_to_server`, the client's encoding being the server's), its
  bytes counted to the end of the text: `select E'a\xc3'` (the byte 0xc3 itself) gives `0xc3 0x27`.
- The lexer runs as the grammar asks it for a token: a syntax error before the string is PostgreSQL's answer instead (`selec 1; select E'\u0000'`
  is 42601 `syntax error at or near "selec"`). A message is parsed whole before any statement of it runs: an error in its second statement leaves the
  first unrun, and fails a transaction that is open.

**2. Written as plain strings (choice).** `src/estr.cho`, sans-io, reads the text of a Query or a Parse before anything else does
(`servein.unescaped`, called by `serve.step`), and the test program's line (`proxy/enginecheck.cho`). It checks the text is UTF-8 (`utf8`, as
`pg_verify_mbstr`), then reads each escape string (`string_at`) and writes it in place as the plain string of its value, each quote doubled, the
text shifted back over the bytes that saves and blanks put at its end. The text is read as `src/lex.cho` reads it: comments (nested), plain strings
and quoted names are passed over, and a dollar quote ends the reading (the lexer refuses it). Two passes: the first only reads, and finds the first
error; the second writes, so a text with an error is left as it was. A string's pieces are joined into one (6ev), and a string right after a
string is PostgreSQL's 42601 at the second (`'a'E'b'`, 6ev). Everything after reads plain strings only: the lexer (which still refuses `E'...'`,
for the proxy's guard, `escape-string`), `src/cut.cho`'s cut at `;`, and psql's and pgJDBC's texts recognised whole (6ee 3,
6en 1, 6ep, 6er 2), which hold psql's `E'\n'` as a plain string of a newline.

**3. An error (choice).** A byte that is not UTF-8 is PostgreSQL's 22021 for the whole message. An escape string's error is PostgreSQL's
(`wire.error_at`: severity, SQLSTATE, message, hint, position; `estr.message`, `estr.hint`) when it is the one PostgreSQL raises first: when every
statement of the text before the string parses in the engine, or every statement up to and with the one that holds the string does, each such
string written `''` (`estr.placeholders`, `drive.escape_verdict`; 6ev 3 has the rules whole). Otherwise it is refused `engine-ambiguous-error` (the engine cannot tell which error PostgreSQL gives first). Nothing of the
message is run; an open transaction fails; after a Parse what follows is skipped up to the Sync, as after any error of the extended protocol.

**4. `U&'...'`.** Read in 6ev, with a string's pieces.

**Refused, each answered by PostgreSQL 16.15:**

| What | Tag | PostgreSQL |
|---|---|---|
| an escape string's error where a statement before it does not parse in the engine | `engine-ambiguous-error` | its syntax error, or the string's |

**Out of scope here.** `standard_conforming_strings` off; an escape string in a dollar quote's body (the lexer refuses the dollar quote,
`dollar-quote`).

**Where.** `src/estr.cho` (new); `src/servein.cho` (`unescaped`, `escape_error`), `src/serve.cho` (`step`), `src/everdict.cho` (`escape_verdict`),
`src/wire.cho` (`error_at`), `src/codes.cho` (`e_lex_syntax`, `e_bad_encoding`), `proxy/enginecheck.cho`; what read `E'...'` before, now plain
strings: `src/pgcat.cho` (`calls`: `array_to_string`'s newline), `src/pgpat.cho`, `src/front.cho` (`rewrite`), `src/jdbcmeta.cho` (`written`,
`written_value`), `src/pglists.cho` (psql's `\df+` and `\dT+`); `scripts/check.sh` and `tests/authority.sh` (the builds); `tests/engine_multi.py`,
`tests/engine_pgcat.py`, `tests/engine_pgplus.py`, `tests/engine_pgmore.py`, `tests/engine_jdbcmeta.py`, `tests/engine_check.py`.

**Measured.**

1. `PG_E2E_PORT=5945 python3 tests/engine_multi.py build/engine SEED` (run by `scripts/check.sh` with seed 1), beside PostgreSQL 16.15 in a database
   `encoding 'UTF8' lc_collate 'C' lc_ctype 'C' template template0`:
   - **34 texts answered as PostgreSQL answers them, by a Query and by a Parse** (with a Bind, an Execute and a Sync), byte for byte, every field of an
     error (severity, SQLSTATE, message, hint, position): an error of each kind and where it is; pieces across a newline, after a comment and a
     carriage return; an error after another statement, and after a string left open by `\'`; overlong UTF-8 (C0, E0, F0), a surrogate's bytes (ED
     A0), past U+10FFFF (F4 90), `\0`, a value cut inside a character; pairs by `\u` and `\U`; comments, nested ones, a plain string and a quoted
     name holding `E'\u0000'`, which is none; `$1` before one; `like'a%'`; text that is not UTF-8, whole and cut short at the end.
   - **6 messages of the 42** compared by tag, SQLSTATE and the tables read back: a quote and a `;` in one; an error ending a message before its
     first statement runs; one in a transaction, which fails it. And `begin`, an error, `select 1` (25P02) and `rollback`, every field but the
     failed transaction's message, the engine's own.
   - **2 refused** with their tags: `1.E'x'` `number-junk`, `$$ E'\u0000' $$` `dollar-quote` (`'a'E'b'` and `E'a'` newline `'b'` are answered
     as PostgreSQL answers them, among 6ev's texts).
   - **Random strings** (`escape_case`: 0 to 6 pieces of characters, `é` and `😀`, quotes, `\'`, `\\`, a `\` before any of 18 bytes, octal and
     hexadecimal escapes of every length, `\u` and `\U` of every kind and cut short, bytes past 0x7f not UTF-8; some not closed, some after
     another statement, some with `|| 'k'`), 600 a seed: seeds 1 to 6, **3,600 answered as PostgreSQL answers them, byte for byte, 2,054 of them its
     error**. No input stops the server.
2. `ENGINE_CHECK_ONLY=pgcat PG_E2E_PORT=5945 python3 tests/engine_check.py build/enginecheck`: 6ee's `nspname <> E'\n'` answered (it was refused),
   `array_to_string(d.datacl, E'\n,')` and `E'\t'` refused `catalog-function`; 6en's `\df a\n` and `\dt a\n` answered (no row, as PostgreSQL); 6ep's
   `\dx+` of the oid in an `E'...'` answered; the recordings: psql's 94 as in 6ep 2, **pgJDBC's 69 all answered** (the prepared statement with a
   backslash, 6er 3, among them).
3. `PG_E2E_PORT=5945 python3 tests/engine_jdbcmeta.py build/engine build/enginecheck`: in the simple-protocol mode, **3 more answered as
   PostgreSQL answers them** (`(E'bay\_a')`, a lone backslash pgJDBC does not write; `(E'a\\b')` and `(E'a''\\b')` in an ordinary statement),
   44 refused (46 before).
4. `tests/engine_check.py build/enginecheck 3000 1` (its fixed cases): through the test program, a statement whose text is not UTF-8 is `error
   22021` and the next one runs; `E'a\\b\x41\u00e9'` is `a\bAé`, and `\u12`, `\u0000`, `\xff`, a string not closed are `error` 22025, 42601, 22021,
   42601, and `selec E'\u0000'` `refused engine-ambiguous-error`.

**Mutants.** `PG_E2E_PORT=5941 MUTANT_ONLY='multi: ' python3 tests/mutants.py wire $(which cancho)`, judged by `tests/engine_multi.py`: this
slice's 60 (`src/estr.cho`'s readings, errors, UTF-8 rules, positions, messages and passing over; the server's Parse, transaction and skip;
`wire.error_at`'s hint and position; `drive.escape_verdict`), with the 20 earlier `multi:`; `MUTANT_ONLY='pgcat: array_to_string' ... engine`:
2 (`array_to_string`'s string of one byte, a newline); `MUTANT_ONLY` `jdbc: a doubled quote` and `jdbc: a value` (`MUTANT_FILES=src/jdbcmeta.cho`,
`wire`): 2 rewritten for the code they guard; `MUTANT_ONLY` `cat: ` and `text: ` (`engine`): judged by two cases that took the place of what 6ee 3's marks
let through (`delete ... using pg_catalog.pg_index`, `tests/engine_catalog.py`; a parameter that is not UTF-8, `tests/engine_check.py`); all killed. 11
removed with the code they guarded (6ee 3's marks, `pgpat.plain_strings`, `jdbcmeta`'s `(E'`, and `src/isch.cho`'s reading of a bare name of
`pg_catalog`'s, which only a statement with a `'#nl'` reached past 6ee's).

**Open.** An error PostgreSQL's grammar reaches though the engine does not parse the statements before it (refused); PostgreSQL 18's reading
of `\v` (CI's run judges its other answers, and prints those that differ to a text with a `\v`).

## 6ev. String constants in pieces, and `U&'...'`

**What.** The rest of PostgreSQL 16.15's string constants, beside 6eu's escape strings: a string written in pieces across a newline, joined as
PostgreSQL joins them; a string right after a string where no newline is between, PostgreSQL's syntax error; and `U&'...'`, the string of Unicode
escapes, with `UESCAPE`, each answered by its value or by PostgreSQL's error, its SQLSTATE, message, hint and position. `U&"..."`, the name of
Unicode escapes, is read too. No client the engine is measured with writes these; a hand-written statement may.

**1. PostgreSQL 16.15's reading (measured: `tests/engine_multi.py`'s fixed texts `UNICODES`, each sent by a Query and by a Parse beside PostgreSQL;
the rules read from `src/backend/parser/scan.l` (`quotecontinue`, `xus`, `xui`), `parser.c` (`base_yylex`, `check_uescapechar`, `str_udeescape`)).**
- **Pieces.** A string goes on in a next piece after blanks (space, tab, form feed; not a vertical tab), `--` comments and at least one newline: `'a'`
  newline `'b'` is `ab`, `'a' -- c` newline `'b'` too. Not after a `/* */` comment, nor with no newline: the second piece is then another token, and
  PostgreSQL's grammar takes no string after a string: `select 'a' /* c */ 'b'` is 42601 `syntax error at or near "'b'"`, position 20, the second
  token named whole (its own pieces and its `UESCAPE` clause with it). Only the first piece carries the `E` or the `U&`: `E'a'` newline `'\n'` reads
  the second piece as an escape string too, `U&'a'` newline `'\0041'` the second as Unicode escapes. A piece not closed is 42601 `unterminated
  quoted string at or near` the text from the first piece to the end (`'a'` newline `'b` at 8). An error of the second token (not closed, a Unicode
  escape's) comes before the grammar's.
- **`U&'...'`** (and `u&'...'`; the `&` right after the `U`, the `U` not ending a word or a number): `\XXXX` (4 hexadecimal digits) and `\+XXXXXX`
  (6) are a character, written in UTF-8; a first UTF-16 surrogate then a second, by either form, one character (`\D83D\DE00` is U+1F600); `\\` a
  backslash; `''` a quote; any other byte itself. The escape character is `\` unless `UESCAPE 'c'` follows, after blanks and comments (even `/* */`
  ones and on the next line): `U&'!0041' UESCAPE '!'` is `A`. Its errors, all 42601 with no `at or near`, at the escape's character counted from the
  `U` (the content counted as joined, a doubled quote one character): `\` before what is none of these, `invalid Unicode escape`, hint `Unicode
  escapes must be \XXXX or \+XXXXXX.` (`U&'\12'` at 11); a code point 0 or past U+10FFFF, `invalid Unicode escape value` (`\+110000`; `\110000`
  is U+1100 and `00`); a second surrogate with no first, a first that no second follows (another character, the escape character doubled, the end),
  `invalid Unicode surrogate pair`, at what comes instead (`U&'\D83D'` at 16, one past the content).
- **`UESCAPE`.** PostgreSQL lexes the token after a `U&` string before it decodes it; that token's own error comes first (`U&'\0000' 'b` is
  `'b` not closed). After `UESCAPE` (any case) must come a string, plain or escape, in pieces or not: else 42601 `UESCAPE must be followed by a
  simple string literal at or near "x"` (or `at end of input`), at that token. The string must be one byte that is no hexadecimal digit, `+`, quote,
  double quote, space, tab, newline, carriage return or form feed (a vertical tab is allowed): else 42601 `invalid Unicode escape character at or
  near "'ab'"`, at the string, named as written.
- **A position that falls inside a character.** PostgreSQL 16.15 counts a position's characters with the error's byte offset, which the content's
  doubled quotes have shifted: where it lands inside a character of more than one byte, the error is 22021 `invalid byte sequence for encoding
  "UTF8": 0xc3` (the bytes of that character up to it) with no position (`U&'é''é\00'`; `U&'€''€\00'` gives `0xe2 0x82`).
- **PostgreSQL 18** (CI's; read, not measured: `scan.l`, `parser.c`, `scansup.c` and `mbutils.c` of `REL_16_STABLE` and `REL_18_STABLE` compared).
  In this slice's reading one thing differs: 18 takes a vertical tab (the byte 11) for a blank (`space` and `non_newline_space` in `scan.l`,
  `scanner_isspace` in `scansup.c`), so pieces go on across one, and `UESCAPE` refuses it as the escape character (`check_uescapechar`), which 16
  allows. `str_udeescape`, `base_yylex`'s reading after a `U&` constant and `pg_mbstrlen_with_len` are the same. With 6eu's `\v`, the test prints,
  does not judge, an answer that differs to a text holding a `\v` or a vertical tab on a major other than 16 (`v_differs`, `vt_differs`); on 16 every
  answer is judged.
- **`U&"..."`**, a name of Unicode escapes, read the same way: `U&"\0061"` is the column `a` (42703 where there is none). Empty (`U&""`) is 42601
  `zero-length delimited identifier`.

**2. Written (choice).** `src/estr.cho` reads these as it reads 6eu's escape strings, and writes each in place for the lexer: a string's pieces as
one plain string of the value joined (an escape string's and a `U&` string's decoded, the `UESCAPE` clause with it), each quote doubled; `U&"..."` as
the quoted name of its value. Before a constant it reads the next token as PostgreSQL's lexer would (`lexed`: a string, a quoted name, a word, a
number, `( ) [ ] , ;`) to find a `UESCAPE` clause and that token's error. A string right after a string is 42601 at the second, as PostgreSQL's
grammar, unless an error of that second token's comes first. A name's value that is not ASCII is refused by the lexer (`non-ascii`), an empty one
`empty-identifier`. What the engine cannot lex as PostgreSQL does is left as written, and the lexer refuses it `unicode-escape`: a `U&` string or
name not closed, or after which `UESCAPE` stands before a token `lexed` does not read (an operator, `1.5`, a dollar quote, `$1`, `B'01'`, `N'..'`,
`""`), or a comment not closed. A bit string (`B'...'`, `X'...'`) is left for the lexer (`bit-string`). The lexer itself still refuses `E'...'` and
`U&'...'`, for the proxy's guard, which does not run `src/estr.cho`.

**3. An error (choice).** PostgreSQL raises a constant's error, or the syntax error of a string right after one, when its grammar asks for that token.
It is answered as PostgreSQL's (`drive.escape_verdict`) when the engine can tell the grammar got there without an error of its own: every statement
of the text before the constant parses in the engine (`before_parses`; the last one whole, as `select 1;` before `select E'\u0000'`), or does with
the constant written `''` (a name `"u"`) as its last token (`select U&'\D83D'`), or 6eu's rule: every statement up to the one that holds the
string parses with each such string written `''`. This rests on the engine's grammar taking no statement PostgreSQL's refuses. Otherwise it is
refused `engine-ambiguous-error`: `selec 'a' 'b'` (PostgreSQL's is `syntax error at or near "selec"`).

**Refused, each answered by PostgreSQL 16.15:**

| What | Tag | PostgreSQL |
|---|---|---|
| `UESCAPE` before an operator, a number with a point, a dollar quote, `$1`, `B'...'`, `N'...'`, `""`; a `U&` string or name not closed | `unicode-escape` (the lexer's) | its error, or its value |
| `U&"..."` whose value is not ASCII, or empty | `non-ascii`, `empty-identifier` (the lexer's) | its name; 42601 |
| a string right after `B'...'` | `bit-string` (the lexer's) | 42601 |
| an error where a statement before it does not parse in the engine | `engine-ambiguous-error` | its syntax error, or the constant's |
| a `U&"..."` name before a string, a typed constant (`U&"\0064ate" '2020-01-01'`, `U&"a"` newline `'b'`); a word after a `U&` string that begins `uescape` (`uescapex`, an alias); a name right after a quoted name (`1 as "a"U&"b"`) | `syntax` (the engine's parser) | its value, 42704 or 42601 |

**Out of scope here.** `standard_conforming_strings` off; a constant in a dollar quote's body (the lexer refuses the dollar quote, `dollar-quote`).

**Where.** `src/estr.cho` (`continues`, `constant`, `plain_at`, `uni_at`, `lexed`, `token_end`, `short_value`, `escape_after`, `ufail`, `scan`,
`message`, `hint`); `src/everdict.cho` (`escape_verdict`, `before_parses`); `tests/engine_multi.py` (`UNICODES`, `UNICODE_REFUSED`, `unicode_case`),
`tests/engine_check.py`, `tests/mutants.py`.

**Measured.**

1. `PG_E2E_PORT=5962 python3 tests/engine_multi.py build/engine SEED` (run by `scripts/check.sh` with seed 1), beside PostgreSQL 16.15 in a UTF8
   database:
   - **148 texts answered as PostgreSQL answers them, by a Query and by a Parse**, byte for byte, every field of an error: pieces after blanks, a
     tab, a form feed, a carriage return, `--` comments, `/* */` comments, a vertical tab; plain, escape and `U&` pieces; strings right after strings
     and a typed constant; each `U&` escape and error, at the start, middle and end, after doubled quotes and characters of 2 to 4 bytes; surrogate
     pairs by either form; `UESCAPE` with each escape character refused and allowed, in pieces, after comments, before each token that is not a
     string, at the end; `U&"..."` names; the 22021 of a position inside a character.
   - **16 refused** with their tags, as in the table: 8 `unicode-escape`, 4 `syntax`, one each `non-ascii`, `empty-identifier`, `bit-string` and
     `engine-ambiguous-error`.
   - **Random string constants** (`unicode_case`: one or two plain, `E` and `U&` strings in a row, or a `U&` name, each in pieces cut between
     characters and escapes, separated by each kind of blank and comment; Unicode escapes of every length, value and surrogate, the escape character doubled,
     `UESCAPE` with an escape character drawn from 15; some not closed, some after another statement), 600 a seed, by a Query and by a Parse:
     seeds 1 to 6, **6,612 answered as PostgreSQL answers them, byte for byte, 3,937 of them its error**; with 6eu's 3,600 random escape strings,
     2,054 of them its error. No input stops the server: besides, 40,000 random texts of these pieces by a Query and by a Parse and 4,000 of 300
     bytes (a scratch fuzzer beside the test, seeds 1 to 3), each answered or refused.
2. `tests/engine_check.py build/enginecheck 3000 1` (its fixed cases): through the test program, `u&'d\0061t\+000061'` is `data`, `U&'\D83D'`,
   `'a' 'b'` and `'` are `error` 42601, and `U&'a' UESCAPE 1.5` `refused unicode-escape`.

**Mutants.** `PG_E2E_PORT=5961 MUTANT_ONLY='multi: ' MUTANT_FILES=src/estr.cho,src/everdict.cho python3 tests/mutants.py wire $(which cancho)`, judged by
`tests/engine_multi.py`: this slice's 61 (pieces and where they continue, each kind of constant and the byte before it, the next token's
reading, `UESCAPE` and its character, each Unicode escape and error, positions and the 22021 inside a character, the writing of names and values,
the verdict's rules), with 10 of 6eu's rewritten for the code they guard and the other 70 `multi:`; all killed.

**Open.** A text whose `U&` constant stands before a token the engine does not lex as PostgreSQL does (refused, above); PostgreSQL 18's vertical
tab (CI's run judges its other answers, and prints those that differ to a text with a `\v` or a vertical tab).

## 6ew. pgJDBC's `numeric` parameters: `setBigDecimal`

**What.** pgJDBC's `setBigDecimal` declares its parameter `numeric` (1700) and, in its default mode, sends the value in binary. Before this slice
the engine refused every such statement `parameter-types` (6cz). Now such a parameter is answered as PostgreSQL 16.15 answers it, in text and in
binary, wherever the engine can answer exactly: compared with an integer column or another `numeric`, stored in an integer or text column, used in
`limit` and `offset`, added, subtracted, multiplied and negated, cast, and described. Anything else with a `numeric` in it is refused with a tag.
No column is of type `numeric`.

**1. pgJDBC 42.7.15 (measured: `java -cp postgresql-42.7.15.jar` on a throwaway PostgreSQL 16.15, `log_statement = all`, the log read; a client
over `tests/engine_wire.py`'s messages for the bytes).**
- `setBigDecimal` declares 1700 in `Parse` and binds the value in binary (format code 1). After `prepareThreshold` (five runs) it asks for binary
  results, so a `numeric` item must be sent as `numeric_send` writes it.
- The log gives the value as text: `new BigDecimal("2.5E+1")` is `'25'` (`tests/clients/pgjdbc.sql`, statement 70).
- In the simple mode it writes `('1.5'::numeric)`, and with `stringtype=unspecified` it still declares 1700.

**2. `numeric_in` and `numeric_out` (measured: `select $1` declared 1700, by text values, beside PostgreSQL 16.15).**
- Blanks around the value are dropped. A sign, digits, a point and an `e` exponent are read: ` 2 ` is `2`, `+2.` is `2`, `.5e1` is `5`, `1e3` is
  `1000`, `1.5e-3` is `0.0015`, `1E+2` is `100`, `-0.0` is `0.0`, `001.500` is `1.500`.
- The display scale is the digits after the point less the exponent, at least 0. A value is written with exactly that many digits after the point.
- `NaN`, `Infinity` and `-Infinity` are values. `abc` and an empty text are 22P02, raised at `Bind`.
- The binary form is a u16 count of base-10000 digits, an i16 weight, a u16 sign (0, `0x4000`, NaN `0xC000`), a u16 display scale, then the
  digits, with no leading or trailing zero digit. `1.50` is `0002 0000 0000 0002 0001 1388`. A digit of 10000 is 22P03, and a short value is
  08P01.

**3. Types (measured, the same way).**
- **Comparisons.** An integer compared with a `numeric` is made one (`id = $1` with `1.5` matches nothing; `2.0` matches 2).
- **Errors at `Parse`.** A `text` or `boolean` compared with a `numeric` is 42883. A `numeric` stored in a `boolean` column is 42804. So are
  `not $1` and `$1::boolean` (42804, 42846), and `$1 like '1%'` (42883).
- **Stored in an integer column.** The value is rounded half away from zero (`4.5` to 5, `-5.5` to -6, `2147483647.4999` to 2147483647). Past the
  column's type it is 22003 (`integer out of range`, `smallint ...`, `bigint ...`).
- **Stored in a text column.** It is stored as its text (`001.50` is `1.50`).
- **Arithmetic.** `+` and `-` keep the larger scale and `*` the sum of the scales (`1.25 * -0.75` is `-0.9375`). `/` and `%` have scales of their own
  (`1 / 2` is `0.50000000000000000000`).
- **`limit` and `offset`.** The value is rounded to a `bigint` (`1.5` is 2, `2.4` is 2, `-0.4` is 0). A negative one is 2201W or 2201X. Past a
  `bigint` it is 22003, raised at `Bind`.
- **Items.** A parameter, a sum, a product and a `CASE` of `numeric`s and integers are described 1700 (`?column?`). `$1::integer` is 23.
- `$1::numeric`, with the parameter declared nothing, declares it 1700.

**4. The value (choice).** A `numeric` is a value of the evaluator alone (type 30, `row.t_numeric`), never a column. It is held as its text as
`numeric_out` writes it, in the arena where a text is held (`src/numeric.cho`):
- `read` reads a text as `numeric_in` does; `recv` and `send` read and write the binary form.
- `cmp` compares by value; `arith` and `neg` give `+`, `-`, `*` and the minus sign exactly; `to_int` rounds half away from zero.
- The evaluator (`src/eval.cho`) passes a pair that holds a `numeric` to these: in `convert`, `unify`, `compare`, the arithmetic, a minus sign, an
  `IN` list and a `CASE`. A `numeric` assigned to an integer column is `assignable`.
- `wire.declared(1700)` writes `::numeric` into the kept text, as 6cz writes any declared type. `wire.binary_text` reads a binary value, and
  `wire.binary_value` writes a binary result. A result is described 1700 (`answer.oid`). Before a row is written, an item is made its text
  (`execs`, `execd.constant_row`).
- `bounds.bound` assigns a `limit` or `offset` that is a `numeric` to a `bigint` (6).
- `exec.enc` refuses to write one, which refuses a `group by` of one; `otype.numeric_keys` refuses one as a key of `distinct` or `order by`.

**5. Errors (choice, as 6cz and 6et).**
- An error the value raises (22003) is sent with PostgreSQL's SQLSTATE and the engine's message, `cancho-db: error 22003`.
- PostgreSQL's errors at `Parse` (42883, 42804, 42846) are raised by the engine at `Execute`, with the same code and no position.
- An error computed from constants alone, which PostgreSQL raises as it plans, is refused `engine-unsupported`. A bound parameter is a constant,
  so this covers `select $1::integer` past the range and a text `numeric_in` refuses. A value assigned to a column is not a constant, so its 22003
  is raised.
- 22003 is sent after `BindComplete`, where PostgreSQL sends it at `Bind`. The engine does the same for an `int8` parameter.

**6. The files split (choice).**
- `src/drive.cho` was 1,999 lines. Its escape-string verdict (`escape_verdict`, `before_parses`, 6eu, 6ev) is moved, unchanged, to
  `src/everdict.cho`.
- `src/eval.cho`'s `scalar_fn` is moved to `src/calls.cho`, and `eval.scalar_fn` calls it.
- `src/execs.cho`'s `bound` (a `limit` or `offset`) is moved to `src/bounds.cho`; with this slice's lines `src/execs.cho` would pass 2,000.
- Each new file is in every build line: `scripts/check.sh`, `tests/authority.sh`, and `tests/mutants.py`'s source lists.

**Refused, each answered by PostgreSQL 16.15:**

| What | Tag | PostgreSQL |
|---|---|---|
| `NaN`, `Infinity`, `-Infinity`; a text of more than 1,000 characters, or an exponent past 1,000; any other form (`1_000`) | `engine-unsupported` | its value |
| a text that is no number (`abc`, empty) | `engine-unsupported` | 22P02 at `Bind` |
| `/`, `%` | `engine-unsupported` | its value, at its own scale |
| a function of one but `coalesce`, `greatest` and `least` (6ex) (`upper`, `json_build_object`), a cast to `numeric(5,2)` or `json`, `$1 + now()` | `engine-unsupported` | its value, or 42846 / 42883 |
| a `numeric` constant written in the text (`$1 + 0.5`) | `engine-unsupported` (as before) | its value |
| an aggregate of one but `count` (`sum`, `max`), and an aggregate times one where the statement is Described | `engine-unsupported` | its value |
| a key of `distinct`, `order by` or `group by`; a derived table's column | `engine-unsupported` | its rows |
| `(select $1)` | `subquery` | its value |
| a `union` of one: a parameter alone; an expression (`id * $1`) | `cannot-lower`; `engine-unsupported` | its rows |
| `limit` past a `bigint`; `$1::integer` past the range | `engine-unsupported` | 22003 |
| a binary value with NaN's sign, a digit past 9999, the wrong length, a scale past 1,000 or a weight past 250 groups | `binary-format` | 08P01, 22P03, or its value |
| a Describe of a statement whose `returning` holds one | `describe-statement` (as for any parameter) | its columns |

**Where.**
- New files: `src/numeric.cho`, `src/bounds.cho`, `src/everdict.cho` and `src/calls.cho`.
- Changed: `src/eval.cho`, `src/wire.cho`, `src/answer.cho`, `src/row.cho` (`t_numeric`), `src/exec.cho`, `src/execs.cho`, `src/execd.cho`,
  `src/otype.cho` (`numeric_keys`) and `src/drive.cho` (a `union` of one).
- Tests: `tests/engine_drivers.py` (`NUMERIC`, `NUMERIC_REFUSED`, `numeric_beside`) and `tests/engine_jdbcmeta.py` (`('1.5'::numeric)`
  answered). `tests/engine_wire.py` and `tests/engine_multi.py` now declare `bytea` (17) for their type the engine has not.
- pgJDBC: `tests/clients/JdbcMeta.java` and its three outputs, `tools/RecordJdbc.java` (a statement by `setBigDecimal`) and
  `tests/clients/pgjdbc.sql`.

**Measured.**

1. `PG_E2E_PORT=5985 python3 tests/engine_drivers.py build/engine build/enginecheck`, run by `scripts/check.sh`. Beside PostgreSQL 16.15,
   message by message (the statement's Describe, the parameters it describes, the portal's Describe, the rows and the tag):
   - **91 statements are answered as PostgreSQL answers them.** They cover each of 2's text forms and binary values, comparisons with
     `integer`, `bigint` and `smallint` columns, `in`, `not in`, `between`, a join, an index's key and a scalar subquery. They also cover items and
     arithmetic with nulls, `CASE`, casts to integers and text, `||`, `$1::numeric` declared nothing, `limit` and `offset` with 5 values, comparisons of two
     `numeric`s of either sign, and binary results of 12 values (zero groups at either end among them). Inserts and updates into each integer and text column are among them, binary values included. A `returning`, a `count`
     of one and an aggregate times one are run without the statement's Describe.
   - **15 raise PostgreSQL's SQLSTATE**, with the engine's message: 22003 for `integer`, `smallint` and `bigint` (insert and update); 42883 for
     `text` and `boolean` and for `like`; 42804 for a `boolean` column and `not`; 42846 for `boolean` and `timestamp`; 2201W and 2201X.
   - **31 are refused** with the table's tags (26 `engine-unsupported`, 3 `binary-format`, one each of `subquery` and `cannot-lower`). The server is
     alive after them.
2. `PG_E2E_PORT=5985 JDBC_JAR=postgresql-42.7.15.jar python3 tests/engine_jdbcmeta.py build/engine build/enginecheck`:
   - pgJDBC 42.7.15's `tests/clients/JdbcMeta.java` against the server and against PostgreSQL 16.15. A statement by `setBigDecimal` (a `numeric`
     item, `qty * ?`, `id = ?` of a `bigint`, `qty < ?`, `limit ?`) runs seven times, by name and in binary after five, then an update rounded and
     one out of range (22003).
   - `extended` and `extendedForPrepared` print **1244 lines identical** (`tests/clients/jdbcmeta16.txt`). `simple` and `unspecified` print
     **1245 lines identical** (`tests/clients/jdbcsimple16.txt`, `tests/clients/jdbcunspec16.txt`).
   - In the simple mode, `('1.5'::numeric)` is answered as PostgreSQL answers it. It was refused before; 43 others are still refused.
3. The recording: `JDBC_JAR=postgresql-42.7.15.jar sh tools/record_clients.sh 5987` writes `tests/clients/pgjdbc.sql` with **70** statements.
   The 70th is the `setBigDecimal` statement, its values `'1'` and `'25'`. Through the test program
   (`ENGINE_CHECK_ONLY=pgcat PG_E2E_PORT=5985 python3 tests/engine_check.py build/enginecheck`), **all 70 are answered**.

**Mutants.** `PG_E2E_PORT=5985 MUTANT_ONLY='(6ew)' python3 tests/mutants.py wire $(which cancho)`, each a server held to
`tests/engine_drivers.py`:
- **This slice's 54, all killed.** They cover reading a text (blanks, sign, exponent, scale, leading zeros, a minus zero), comparing (by magnitude,
  by sign), rounding and the range of each integer, the casts, the carry and borrow of `+` and `-`, the scales of `+` and `*`, the product's
  carry, nulls, the minus sign, and the binary form both ways (weight, sign, a digit of 10000, zero groups). They also cover the declaration and
  its cast in the text, the description 1700, the evaluator's assignment, comparison, `IN`, `CASE`, calls and `||`, `limit`, the refusals of
  aggregates and keys, an item made text (with and without `FROM`, grouped, `count`), `exec.enc` and a `union`.
- **4 were equivalent and are removed, with the code they showed was not needed.** Two were in `bound`: its check of the assignment's error (an
  error is refused below it) and its own setting of a null's type (the assignment sets it); one mutant of the simpler branch replaces them. The
  other two were a `group by` check in `otype.numeric_keys` (`exec.enc` refuses the key) and `wire.described`'s wider bound (the kept text always
  names `numeric`).
- **10 earlier mutants were rewritten** for the code they guard, all killed: 8 in the `engine` group (`grouped:`, `assign:`, `times:`,
  `interval:`, two `json:`, `jcol:`, `sib:`) and 2 `jdbc:` in the `wire` group.
- **Moved with their code, all killed:** 7 `multi:` to `src/everdict.cho` (`MUTANT_FILES=src/everdict.cho ... wire`); 8 to `src/calls.cho` and
  3 to `src/bounds.cho` (`MUTANT_FILES=src/calls.cho,src/bounds.cho ... engine`).

**Open.**
- `NaN` and the infinities.
- Division and remainder, functions and aggregates of a `numeric`.
- A `numeric` as a key, a `numeric` constant in the text, and `numeric` columns.
- PostgreSQL's errors at `Bind` (22P02, 22003) and at `Parse`. The engine refuses the first and raises the others at `Execute`, without
  PostgreSQL's message or position.
- PostgreSQL 18's answers: not measured here. CI runs the same test against 18 and judges it; no difference is known.

## 6ex. `coalesce`, `nullif`, `greatest`, `least` and CASE over pgJDBC's parameters

**What.** pgJDBC declares a parameter by its setter: `setString` `varchar` (1043), `setBigDecimal` `numeric` (1700), `setInt` and `setLong` `int4`
and `int8` (23, 20), and with `stringtype=unspecified` a `setString` no type (0). Before this slice an item of `coalesce`, `nullif`, `greatest`,
`least` or a CASE with a `varchar` parameter among its arguments or results was refused `parameter-types` (6et 3), and `coalesce`, `greatest` and
`least` of a `numeric` `engine-unsupported` (6ew). Now they are answered as PostgreSQL 16.15 answers them, in a select list, a WHERE, the values of
an INSERT and an UPDATE, and an ORDER BY: the type the Describe reports, the value, and PostgreSQL's errors by their SQLSTATE. What the engine does
not answer exactly is refused with a tag.

**1. PostgreSQL's rule (read: `src/backend/parser/parse_coerce.c` `select_common_type` and `parse_expr.c` `transformCaseExpr`,
`transformCoalesceExpr`, `transformMinMaxExpr`, `transformAExprNullIf` of `REL_16_STABLE` and `REL_18_STABLE`, fetched from GitHub; the functions
are the same in both but for a message's translation note in `transformAExprNullIf`).**
- The arguments of `coalesce`, `greatest` and `least` are typed together; so are a CASE's results, its ELSE first (`lcons`), a CASE with none having
  a null there. If all have one type, that is the type. If not, the first that has a type (not a string, a null or a parameter of no type) gives
  it; one of another category is 42804 `%s types %s and %s cannot be matched` at the second's place. Within a category, a later type replaces it
  when the first is not the category's preferred type, the first converts to the later implicitly and the later does not convert to the first.
- So for strings, `text` is preferred: `varchar` then `text` is `varchar`, `text` then `varchar` is `text`. For numbers, an integer then a
  `numeric` is a `numeric`, and a `numeric` then an integer too; `integer` then `bigint` is `bigint`.
- All without a type: `text`.
- `nullif(a, b)` is of `a`'s type as the operator `=` takes it: a `varchar` is compared as a `text` (`texteq`), so `nullif` of one is a `text`; an
  integer compared with a `numeric` is a `numeric`; `a` of no type takes `b`'s.
- A simple CASE whose operand has no type (`case $1 when ...`, `case '1' when ...`) makes it a `text` before it compares.

**2. Measured (a client over `tests/engine_wire.py`'s messages, Parse, Describe of the statement, Bind, Describe of the portal and Execute, on a
throwaway PostgreSQL 16.15 started by `sh scripts/pg_throwaway.sh start PORT`, invented tables).**
- `varchar`: `coalesce($1, 'z')`, `coalesce($1, d)`, `greatest($1, d)`, `least($1, d)`, a CASE of `then $1 else 'q'`, `coalesce(coalesce($1, 'a'),
  d)`, `coalesce($1, $2)` of two `varchar`s or of `varchar` then `text`, and a CASE written as a `nullif` is (`case when $1 = 'x' then null else $1
  end`) are 1043. `coalesce(d, $1)`, `coalesce($1::text, d)`, a CASE of `then $1 else d`, `coalesce($2, $1)` of `text` then `varchar`, and
  `nullif($1, 'x')`, `nullif($1, d)`, `nullif(d, $1)`, `nullif($1, $2)` are 25.
- `numeric`: `coalesce($1, 0)`, `coalesce(n, $1)`, `greatest($1, n)`, `least($1, b)`, `coalesce($1, $2)` of an `int4` and a `numeric` either way,
  and `nullif(n, $1)` of an integer `n` are 1700, each value a `numeric`'s text (`coalesce(n, $1)` of 10 is `10`).
- Errors at Parse, each with its place: 42804 for `coalesce($1, n)` of a `varchar` or a `text` and an integer, `coalesce($1, true)`, a CASE of a
  `varchar` and an integer (`CASE types integer and character varying cannot be matched`, the ELSE named first), `coalesce(d, $1)` and
  `greatest($1, d)` of a `numeric` and a `text`, `coalesce($1, now())` of a `numeric`; 42883 for `nullif($1, 1)` of a `varchar`
  (`operator does not exist: character varying = integer`), `case $1 when n` of no type and `case '1' when 1` (`text = integer`). 42804 for an
  INSERT of `coalesce($1, 'k')` (`varchar`) into an integer column. 22P02 for `coalesce($1, 'z')` of an `int4` or a `numeric`, raised as it plans.
- 42P18 `could not determine data type of parameter $1` is not reached by these shapes: of no type, their arguments are `text`
  (`coalesce($1, $2) is null`, `nullif($1, $2) is null`, `case when true then $1 end is null` are answered); `select $1 is null` raises it.

**3. The type of an item (choice).** The evaluator reads a `varchar` parameter as a `text` (6et 2), so the type of an item is the evaluator's but
where `otype.varchar_item` says `varchar`: `otype.strings` reads the item's nodes once and judges them backward, each a kind, `varchar`, of no type
yet (a string, a null, a parameter of no type) or any other; `coalesce`, `greatest`, `least` and a CASE take the first of their arguments or
results (the ELSE first) that has one, as 1 says, and are a `text` when none has; a NULLIF is any other (a `text`, or what the evaluator gives). An
item, a derived table's column, a `group by` and a `distinct` are typed so, with a `FROM` or without (`execd.constant_row`). The evaluator types the
rest: a `numeric` among integers, the category's mismatch (42804).

**4. NULLIF (choice).** NULLIF is lowered to `CASE WHEN a = b THEN NULL ELSE a END` (6ch), which a CASE written so cannot be told from, and which
is not of NULLIF's type (1). The lowering writes its null under a cast to `nullif`, a type no statement can name (a cast's type is one of
`parse.type_name`'s), so `calls.nullif_at` tells the two apart by its first result alone; the evaluator gives the cast's operand as it is. The comparison `=` keeps the type
it compared in its boolean's unused second word, and a NULLIF's CASE takes it where its `a` has none or is an integer compared with a `numeric`. So
`nullif` of a string, a parameter of no type or a null first, refused `cannot-lower` before, is answered.

**5. A simple CASE's operand of no type (choice).** The lowering writes it under a cast to `text`, as PostgreSQL makes it. Before, `case '1' when 1
then 'a' end` was answered `a` where PostgreSQL raises 42883.

**6. `numeric` (choice).** The evaluator takes a `numeric` in `coalesce`, `greatest` and `least`, an integer among `numeric`s made one, as in a CASE
(6ew); a `numeric` beside a type of another category in a CASE or in one of the three is 42804. Any other function of one is still refused.

**7. The files split (choice).** `src/lower.cho` was 1,997 lines. The name of an output column (`write_output_name`, `cast_name`, `put_text`) and
`name_text` are moved, unchanged, to `src/colname.cho`; `lower.name_text` calls it. `src/eval.cho`'s `node` (the size of an IR node) is moved to
`src/calls.cho`, and `eval.node` calls it. `src/colname.cho` is in every build line `src/lower.cho` is in (`scripts/check.sh`, `tests/authority.sh`,
`tests/mutants.py`'s source lists).

**Refused, each answered by PostgreSQL 16.15:**

| What | Tag | PostgreSQL |
|---|---|---|
| a `numeric` key of `order by` or `distinct` (`order by coalesce($1, n)`) | `engine-unsupported` (as 6ew) | its rows |
| an error PostgreSQL raises as it plans, from constants (`coalesce($1, 'z')` of an `int4` or `numeric`, `nullif('q', n)`) | `engine-unsupported` | 22P02 |
| a `union` of one, a scalar subquery of one | `engine-unsupported`, `subquery` (as for `text`) | its rows |
| a cast to `varchar` of one (`coalesce($1, d)::varchar`) | `engine-unsupported` (as 6et) | 1043 |

**Where.**
- New file: `src/colname.cho` (7).
- Changed: `src/lower.cho` (4, 5), `src/eval.cho` (the type `=` keeps, a NULLIF's type, the marker, `numeric` in the three), `src/calls.cho`
  (`nullif_at`, `node`), `src/otype.cho` (`strings`, which replaces 6et's `any_varchar` and `results_have`), `src/execd.cho`, `src/outnames.cho`,
  `src/codes.cho` (`param_type`, no longer used, removed).
- Tests: `tests/engine_drivers.py` (`COMMON`, `COMMON_REFUSED`, `common_beside`, and `beside` and `refused`, which `numeric_beside` uses too),
  `tests/engine_check.py` (NULLIF of a string, a parameter or a null first, a CASE written as one, a simple CASE's operand of no type),
  `tests/engine_jdbcmeta.py` (3 statements by `setString` answered that were refused) and `tests/clients/jdbcmeta16.json` (re-recorded: 9 answers
  added, none changed).
- pgJDBC: `tests/clients/JdbcMeta.java` and its three outputs.

**Measured.**

1. `PG_E2E_PORT=5985 python3 tests/engine_drivers.py build/engine build/enginecheck`, run by `scripts/check.sh`. Beside PostgreSQL 16.15, message
   by message (the statement's Describe, the parameters it describes, the portal's Describe, the rows and the tag), on a table `pc` of an `integer`,
   a `bigint`, a `text` and a `boolean`:
   - **54 statements are answered as PostgreSQL answers them**, each of 2's shapes among them: `varchar` parameters (by text, and in binary),
     `numeric`, `int4` and `int8` ones, in items, nested calls, `upper`, `||`, `length`, a derived table, `group by`, `distinct`, `where`, `order by`,
     `in`, `insert` and `update`; a CASE written as a NULLIF, and one whose THEN is a column of a table named `"nullif"`; 7 with a parameter of no
     type, described as PostgreSQL infers it (6ey), `coalesce($1, n), nullif(n, $1)` among them.
   - **21 raise PostgreSQL's SQLSTATE**: 42804 (13), 42883 (5), 22003 (1) at Execute; `select $1 is null` (42P18) and `select $1, coalesce($1, n)`
     (42P08) at Parse, with PostgreSQL's message (6ey).
   - **8 are refused** with the table's tags (7 `engine-unsupported`, one `subquery`). The server is alive after them. 6ew's statements are
     answered as before (91, 15, and 31 refused: `coalesce($1, 0)` is now this slice's).
2. `PG_E2E_PORT=5985 JDBC_JAR=postgresql-42.7.15.jar python3 tests/engine_jdbcmeta.py build/engine build/enginecheck`:
   - **520 answers equal to PostgreSQL 16.15's recorded ones** (511 before): the 9 added are the 3 statements by `setString` of `coalesce`,
     `greatest`, `least`, `nullif` and CASE, each its Describe and its answer in text and binary. `d::varchar` of a column is still refused.
   - pgJDBC 42.7.15's `tests/clients/JdbcMeta.java` against the server and against PostgreSQL 16.15: a statement of `coalesce`, `nullif`,
     `greatest` and a CASE over `setString` and `setBigDecimal` run seven times (by name and in binary after five), an `update` of `coalesce(?, note)`
     and `greatest(?, qty)`, and `coalesce(?, qty)` by `setString` (42804 printed in the extended modes, rows in the simple one). `extended` and
     `extendedForPrepared` print **1276 lines identical** (`tests/clients/jdbcmeta16.txt`); `simple` and `unspecified` **1279**
     (`tests/clients/jdbcsimple16.txt`, `tests/clients/jdbcunspec16.txt`).
3. `PG_E2E_PORT=5985 python3 tests/engine_check.py build/enginecheck 3000 S`, S 1 to 3 (run by `scripts/check.sh`): no disagreement, NULLIF's new
   cases and the simple CASE's among the fixed ones.

**Mutants.** `PG_E2E_PORT=5985 MUTANT_ONLY='drivers: (6ex)' python3 tests/mutants.py wire $(which cancho)`, each a server held to
`tests/engine_drivers.py`:
- **This slice's 27, all killed.** They cover `otype.strings` (a parameter of no type, a null, a string, a `varchar` parameter, each judged as
  another kind; the three typed as `text`, read by their first argument alone; a NULLIF read as a CASE; the ELSE not first, after the results; the
  conditions read; no argument of a type made none; the last with a type taken; `varchar_item`), `calls.nullif_at` (any CASE, any THEN, any cast),
  the evaluator (the type `=` keeps; a NULLIF's type of no type first and of an integer beside a `numeric`; any CASE taken as a NULLIF; the marker
  read as a cast; `numeric` refused in `coalesce` and `least`; integers and `numeric`s a mismatch, either way) and the lowering (NULLIF's null not
  marked, a simple CASE's operand of no type not made a `text`).
- **2 were equivalent and are removed, with the code they showed was not needed**: `calls.nullif_at`'s check of one pair and an ELSE (only a
  NULLIF has the marker), and `strings`' leaving the ELSE out of the results (it is never among the operands read).
- **3 earlier mutants were rewritten** for the code they guard, all killed: `times:` a CASE of the two types (`engine`) and two `drivers: (6ew)`.
  **10 are removed with their code**: 6et's 8 `jdbc:` of `any_varchar`, `results_have` and `execd`'s refusal, and 2 `nullif:` of the lowering's
  refusal. **11 moved** with their code to `src/colname.cho`.
- The older mutants of every changed file, run again: `MUTANT_FILES=src/eval.cho,src/calls.cho,src/lower.cho,src/colname.cho,src/otype.cho,src/codes.cho,src/execd.cho,src/outnames.cho`
  with `engine`, `wire` and `lower`: 170, 42 (this slice's among them) and 44, all killed.

**Open.**
- PostgreSQL's errors at Parse are raised at Execute, with the engine's message and no place (6cz, 6et, 6ew), but 42P18 and 42P08 (6ey).
- PostgreSQL 18's answers: the functions read are the same; CI runs the same test against 18.

## 6ey. A parameter of no type, typed as PostgreSQL infers it

**What.** A Parse may declare a parameter no type (0, or 705 `unknown`): pg8000 and asyncpg declare none, pgJDBC none for `setString` with
`stringtype=unspecified`. PostgreSQL then gives the parameter the type its place in the statement gives it (`n = $1` is `n`'s type, `limit $1`
`bigint`), describes it so, reads its value by that type's input function at the Bind, and raises 42P18 or 42P08 at the Parse where it cannot
type it. Before this slice the engine described such a parameter `text` (25), refused `select $1` and `select $1 is null`, and refused a parameter of
no type used in two places unless every use met one column type (6cg, 6dp 8). Now the server types it as PostgreSQL 16.15 does where it can follow
the statement, and refuses the Describe of one it cannot type with a tag, `untyped-parameter`.

**1. PostgreSQL's rule (measured: the statements of Measured 1 and 3 below, beside PostgreSQL 16.15).** A parameter of no type is `unknown` where it stands until something
coerces it: an operator to its other operand's type (a string or another `unknown` beside it: `text`), `coalesce`, `greatest`, `least` and a CASE's
results to the type they take together (6ex 1), a column it is assigned or inserted into to the column's type, LIMIT and OFFSET to `bigint`, a cast to
its type, AND, OR, NOT and a condition to `boolean`, `lower`, `upper`, `length`, `char_length` and `strpos` to `text`, an item left `unknown` at the
end to `text`. The first coercion gives the parameter its type, and every later use is a value of it. The order is PostgreSQL's analysis: a SELECT's
FROM, items, WHERE, HAVING, ORDER BY, GROUP BY, DISTINCT, OFFSET and LIMIT; an UPDATE's WHERE and RETURNING, then its SET; each expression from its
operands up. A second coercion to another type is 42P08 `inconsistent types deduced for parameter $k` (`select $1 from t where n = $1`: the item is
`text` first), a use left `unknown` beside a typed one 42P08 `could not determine data type of parameter $k` (`select $1, coalesce($1, n)`), and one
that has no type at the end 42P18 (`select $1 is null`). These are raised at the Parse, before its ParseComplete. At the Bind each text value is read
by its type's input function: `x`, `1.5` and an empty text for an integer, `maybe` for a `boolean`, are 22P02 `invalid input syntax for type integer:
"x"`; `2147483648` for an `integer` is 22003 `value "2147483648" is out of range for type integer`.

**2. Inference at the Parse (choice).** `src/pinfer.cho` follows that over the statement's IR, lowered when the Parse arrives in the tree the session
reads (`pparts.at_parse`, called by `serve.parse_step`): the uses of each parameter in the order above, its type when first coerced, the uses left
`unknown`, and a verdict: typed, 42P18 or 42P08 (raised there, with PostgreSQL's message), or not followed. Each type it gives is written into the
kept text as a declared type is (`$1::integer`, 6cz), so the statement runs with the parameter of PostgreSQL's type, and kept as the statement's
declaration, so the Describe gives it and a binary value is read by it. Not followed, and the statement is as before 6ey (each use meets its place
when it runs), its Describe refused `untyped-parameter`:
- a statement in parts that 6ez does not follow (a parameter of the statement around a derived table or a WITH's query, one in two parts, INTERSECT,
  EXCEPT, ANY, LATERAL), or that does not lower: `insert ... select`, `on conflict`, a call that is not deterministic;
- an operator over a parameter alone (`-$1`: PostgreSQL's 42725), a comparison or an arithmetic with no exact rule for the two types, a function
  other than the eight above with a parameter of no type among its arguments, a type the engine has no name for;
- a cast written by the client to a type of more words, a length or an array (`$1::timestamp with time zone`, `$1::int[]`).
A parameter whose every use is a cast to one type the engine names (`$1::int`, `$1::bigint`, ...) has that type even in such a statement
(`pparts.cast_everywhere`): PostgreSQL gives it that type in whatever order it reads them.

**3. Doubt (choice).** PostgreSQL's Parse raises its own error for many shapes the evaluator reads otherwise (42883 for `chr($1)` of a `text`, 42804
for a string read as a `boolean`, 42803 for an aggregate out of place). Where the statement holds something it may raise for (an operator or a cast
with no exact rule, a string read as a number, a function it does not follow, an aggregate, a grouping or a DISTINCT PostgreSQL may refuse (6ez 3),
a key of a literal), the
types stand for the Describe and for binary values, but are not written into the text (a `text` is: it takes every value) and no value is read at the
Bind (`wire.unread`, a flag over the oid): the statement runs as before 6ey, and the evaluator raises what it raises. A 42P18 or 42P08 found in such a
statement is not raised: PostgreSQL's own error would come first.

**4. Values at the Bind (choice; measured).** `src/pgin.cho` is PostgreSQL 16's `pg_strtoint16_safe`, `pg_strtoint32_safe`, `pg_strtoint64_safe`
(blanks around, a sign, `0x`, `0o`, `0b`, `_` between digits, out of range past the type's) and `boolin`, read from `numutils.c` and `bool.c` of
`REL_16_STABLE`. `messages.bind_message` reads each value of a parameter whose type Parse wrote (`wire.written_oid`) in order and answers PostgreSQL's
22P02 or 22003 with its message; at the first value of another type (a `numeric`, a time) it stops, as PostgreSQL may raise that one's error first;
a null is no value read; in a failed transaction none is read (PostgreSQL's 25P02 comes first). A text it takes in a form the evaluator does not read
(`0x1f`, `1_000`) is refused `engine-unsupported` when it runs, as before.

**5. asyncpg (choice; measured).** asyncpg describes every statement, sends its values by the types described (binary for integers), and binds
binary results to every statement. A statement that answers no rows (an `insert`, `update` or `delete` without `returning`) has no column to write,
so its result formats are taken (`serve.execute_message`; 6ei 4). `executemany` is a pipeline (refused `pipeline`, 6am): an application calls
`execute`. `fetchrow` and `fetchval` (asyncpg 0.32.0) answer as on PostgreSQL 16.15 (6fe 7).

**6. An index read by a cast parameter (choice).** A parameter the Parse typed is a `Cast` of it in the IR, where it was a bare `Param`: a WHERE
that compares a key or an indexed column with one is still read by the key's run or the index (`via.fixed`), and the cast is quiet (`via.cast_quiet`:
the cast of the bound value is computed once, and must raise nothing).

**7. The test program (choice).** `build/enginecheck` has no Parse of its own; a statement with parameters (`!params`) is parsed as the server
parses it (`enginecheck.parsed`: `pparts.at_parse`, `wire.typed`, each value read as at the Bind), so `tests/engine_check.py`'s histories hold the
inference to PostgreSQL. `tests/engine_check.py`'s `as_parsed`, which wrote a declaration-less Parse's text, is removed.

**Refused, each answered by PostgreSQL 16.15:**

| What | Tag | PostgreSQL |
|---|---|---|
| a Describe of a parameter not typed (2): one 6ez does not follow, `-$1`, a cast to `timestamp with time zone` or an array; one compared with a view's column (PostgreSQL's `name`) | `untyped-parameter` | its type; 42725 for `-$1` |
| a statement in doubt (3) the evaluator does not run untyped: `sum(b) + $1` of a `bigint`, `$1 > now()`, `$1 + 2.5` | `engine-unsupported` (as before) | its rows |
| an integer in a form the evaluator does not read (`0x1f`), a time PostgreSQL does not read (`garbage`) | `engine-unsupported` (as before) | its rows; 22007 |
| PostgreSQL's other errors at Parse (42883, 42804, 42725, 42703, 42702) | the evaluator's at Execute, or the Describe refused | at Parse |

**Where.**
- New files: `src/pinfer.cho` (2, 3; its entry at the Parse is `src/pparts.cho`'s since 6ez), `src/pgin.cho` (4).
- Changed: `src/serve.cho` (`parse_step`: the inference and its errors; `describe_statement`: `untyped-parameter`; `execute_message`: binary results of
  a statement that answers no rows), `src/messages.cho` (`parse_message` keeps the types written; `bind_message` reads the values), `src/wire.cho`
  (`untyped`, `written_oid`, `unread`, `cast_oid`: a type of more words, `int4`, `int8`, `int2` and `bool` read in a cast; `bind_types` and
  `described` read a declaration's flag), `src/via.cho` (6), `src/ptype.cho` (`col_type`, `named_type` public), `src/codes.cho` (42P18, 42P08 for the
  test program), `proxy/enginecheck.cho` (7); every build line holds the two new files (`scripts/check.sh`, `tests/authority.sh`, `tests/mutants.py`).
- Tests: `tests/engine_drivers.py` (`UNTYPED`, `UNTYPED_DESCRIBE`, `UNTYPED_REFUSED`, `untyped_beside`; 6ex's statements of no type now beside
  PostgreSQL; asyncpg's), `tests/engine_check.py` and `tests/engine_shapes.py` (18 statements refused on purpose now answered with PostgreSQL's
  outcome, `UNSUPNOW`, whose disagreements fail the run, the rows `DEP_SETUP` wrote before it taken with the salts they are first said to have
  (`compare`'s `outside`); 5 refused on purpose, `UNSUP`: one where a parameter of no type is cast two ways in two arms of a UNION (PostgreSQL
  reads the second use as a value of the first's type, the evaluator would read the text sent; beside an aggregate, DISTINCT or GROUP BY 6ez types it,
  and those 3 are in `UNSUPNOW`), in a statement in doubt (a
  string read as the column's type) a parameter that meets no type (42P18), one tested by IN (42P08; beside an aggregate both are in `UNSUPNOW`) and one the statement does not name (42P18), and a string among integers of two widths (22003); in `FIXED` a
  negative LIMIT written as a string and an UPDATE assigning a parameter compared with the column, beside a subquery and in doubt; in `VIAFIXED` a read
  by an index by a parameter in doubt, not cast; in `STMTUNSUP` `$1 = 1, $1 = 2` beside a string read as a number, a parameter in doubt used twice, refused where PostgreSQL answers (`coalesce($1, $1)`
  beside a subquery, which 6ez answers, in `STMTFIXED`); `as_parsed`
  gone; in `tests/engine_shapes.py`, `chr` of a parameter compared with a string, beside a subquery in doubt, refused
  with PostgreSQL's 42883 beside it), `tests/engine_hard.py` (a parameter that is an item, alone and compared with a text column, in a statement
  with a subquery, and in one whose subquery's UNION has a DISTINCT part, which is not cast), `tests/engine_wire.py` (a Bind's error answered `1EZ`, a Parse's `EZ`; `select $1`
  typed `text`; a binary value of a parameter that is not typed `binary-format`), `tests/engine_jdbcmeta.py` (an oid that is no `int8`, 22P02 at
  the Bind; one the Bind takes in a form the oid's reading does not, `0x14`, refused `catalog-oid`, PostgreSQL answering `int8`'s row), `tests/engine_corr.py` (6dt's Describe of a parameter beside a view's column).

**Measured.**
1. `PG_E2E_PORT=5977 python3 tests/engine_drivers.py build/engine build/enginecheck`, run by `scripts/check.sh`. Beside PostgreSQL 16.15, message
   by message, on a table of every type the engine has, each parameter declared 0:
   - **43 statements answered as PostgreSQL answers them**: the parameters described, the columns, the rows and the tag; comparisons with a column
     and with a typed expression, arithmetic, `coalesce`, `nullif`, `greatest`, `least`, CASE, `like`, `in`, `between`, `lower`, `length`, `limit`
     and `offset`, a bare WHERE, `select $1`, inserts into every column, `update ... set`, `delete`, a parameter in two places of one type, a value in
     binary by the type described, a client's cast in a statement the server does not follow, and binary result formats for an `insert` and a
     `delete`.
   - **16 raising PostgreSQL's SQLSTATE and message**: 42P18 and 42P08 at the Parse (8), 22P02 and 22003 at the Bind (8).
   - **5 Describes refused `untyped-parameter`**, and **3 values refused** `engine-unsupported` (an IN subquery's and a UNION's, refused here before
     6ez, are 6ez's).
   - 6ex's statements: **54 answered as PostgreSQL** (7 of them with a parameter of no type), **21 with its SQLSTATE**, **8 refused**; 6ew's 91, 15
     and 31 as before.
   - **asyncpg** against the engine alone: a table made, rows inserted by parameters, a transaction rolled back, a select by parameter; the rows
     those of psycopg 3, psycopg2 and pg8000.
2. `PG_E2E_PORT=5977 JDBC_JAR=postgresql-42.7.15.jar python3 tests/engine_jdbcmeta.py build/engine build/enginecheck`: **520 answers equal to
   PostgreSQL 16.15's recorded ones**, as before (pgJDBC's metadata statements keep their parameters `text`, 6ei 2); an oid that is no `int8` (`x`,
   `2 3`) answered PostgreSQL's 22P02 and message at the Bind; a metadata statement whose parameters are declared no type described `text`, as
   6ei 2 reads them; pgJDBC 42.7.15 itself: **1276 lines identical** in `extended` and
   `extendedForPrepared`, **1279** in `simple` and in `unspecified`, whose `setString` declares no type.
3. `PG_E2E_PORT=PORT python3 tests/engine_check.py build/enginecheck 3000 S`, S 1 to 3 (run by `scripts/check.sh`): **no disagreement**, the histories'
   statements with parameters (three in ten) parsed as the server parses them; 18 statements of the lists refused on purpose before (6cs, 6w, 6dp 8, 6dk, 6dq) answered
   now with PostgreSQL's outcome, rows or its 22P02, 42P08, 42P18 or 42883.
4. `PG_E2E_PORT=PORT python3 tests/engine_wire.py build/engine build/enginecheck 1500 S ...`, S 1 to 3: the server answers as the test program,
   statement by statement, a Bind's error as PostgreSQL orders its messages (`1EZ`).

**Mutants.**
- **This slice's 19, all killed.** 17 `drivers: (6ey)`, each a server held to `tests/engine_drivers.py`
  (`PG_E2E_PORT=5979 MUTANT_ONLY='(6ey)' python3 tests/mutants.py wire $(which cancho)`): no error at the Parse; a `text` in doubt not written; an
  inferred type not written; a comparison typing its parameter `text`; a use left `unknown` taken for 42P18; a parameter no use types taken as typed;
  an error after one PostgreSQL's Parse may raise said; a cast of more words read as its first; the Bind reading no value; a value out of range read
  as one of no syntax; the Bind reading past a type it does not follow; an integer's top one more; any text a `boolean`; a parameter of no type
  described `text`; two types deduced taken for none; a type written in doubt not described; binary results of a statement that answers no rows
  refused. 2 `via: (6ey)` (`engine`, each a test program held to three seeds of `tests/engine_check.py`): a cast of a bound parameter no constant to
  read an index by, and taken for what can raise.
- **9 earlier mutants rewritten** for the code they guard, all killed: `neg:` (`via.cho`'s quiet conditions), `jdbc:` a write asked in binary,
  `drivers:` a cast after a blank and the two of a row limit, `serve:` a portal outliving its statement, `bind:` the two declared counts and a
  declared type not described.
- The older mutants of the changed files, run again: `PG_E2E_PORT=5979 MUTANT_FILES=src/messages.cho,src/wire.cho python3 tests/mutants.py wire
  $(which cancho)`, 84 (4 of this slice's among them), 81 killed. The 3 that survived are held now, each then killed: `jdbc: a parameter with no
  cast is described as unknown`, by a Describe of a metadata statement declared no type (`tests/engine_jdbcmeta.py`); `drivers: a cast after a blank
  is not the parameter's type`, by the Describe of a statement the server does not follow whose parameter a client's cast after a blank types; and `a
  cast the text writes next to its parameter is the declared one`, moved from `jdbc:` to `drivers:`, by the name of a client's cast's item in such a
  statement (`tests/engine_drivers.py`). Of `src/serve.cho`'s 196, the 9 whose code is within three lines of this slice's changes, all killed; of
  `src/via.cho`'s, the 2 of the conditions this slice changed (`neg:`, `via: a parameter in the WHERE is taken for what can raise`), killed.
  `src/ptype.cho` and `src/codes.cho` change no code a mutant reads (two functions made public, two codes added).
- **12 older mutants whose tests this slice left unreached**, each held again by a statement that reaches its code (a literal, or a parameter in a
  statement 6ey writes no cast into), all killed (`PG_E2E_PORT=PORT MUTANT_ONLY='LABEL' python3 tests/mutants.py engine $(which cancho)`, `wire` for
  `jdbc:`): their tests sent a parameter of no type where 6ey now writes a cast or reads the value at the Bind, so the code met a typed value.
  `params: a parameter used twice may have two casts` by the statement cast two ways in a UNION; `params: a negative LIMIT bound to a parameter is no error`
  by `limit '-1'`; `params: a parameter among integers of two widths is read at the widest` by `n in ('3000000000', k::bigint)`; `params: a parameter
  that met no type is let through` by `... where $1 is null and n = '10'`; `params: a parameter tested by IN is read as a literal` by `... where
  $1 in (k, '1') and n = '10'`, and `params: a statement need not name every parameter bound` by `... where k = $2 and n = '10'` (`tests/engine_check.py`); `hard: a bare parameter item gives no type` by the item compared with a text column beside a subquery whose
  UNION has a DISTINCT part, which the Parse's typing does not follow, and `hard: a bare parameter item is refused` by the item alone there
  (`tests/engine_hard.py`); `statements: a parameter twice with no cast is answered`
  by `select $1 = 1, $1 = 2, 1 + '2'` (`STMTUNSUP`, a parameter in doubt and so not cast); `ptype: a value assigned meets no type` by an UPDATE in doubt (`FIXED`, `... where a = $1 and k = '1'`); `via: a
  parameter is not a constant` by a read by an index in doubt (`VIAFIXED`, `... where a = $1 and f = 't'`); `shape: any call's argument is a text` by `chr($1)` beside a subquery
  that a string read as a column's type puts in doubt (`tests/engine_shapes.py`); `jdbc: an oid with text after it is answered` by the oid `0x14` (`tests/engine_jdbcmeta.py`; `... wire`), which the Bind
  now reads as an `int8` before the oid's reading sees it, so that `2 3` no longer reaches it.

**Open.**
- PostgreSQL's errors at Parse other than 42P18 and 42P08 are the evaluator's at Execute, with its message, or a Describe refused (6cz).
- A statement in doubt (3) is run untyped as before, and one the server does not follow (2) has its Describe refused: 6ez's Open says which.
- A value of a type `src/pgin.cho` does not read (a `numeric`, a time) is read when the statement runs, its error the evaluator's.
- PostgreSQL 18.7's answers: CI runs the same tests against it; not run here.

## 6ez. Parameters of no type in subqueries, UNIONs and beside aggregates

**What.** 6ey typed a parameter of no type in a statement of one SELECT, UPDATE, INSERT or DELETE, and refused the Describe of one in a subquery,
a derived table, a UNION or a WITH (`untyped-parameter`); a parameter beside an aggregate, a GROUP BY, a HAVING or a DISTINCT was typed and described
but run untyped, and `count(*) > $1`, `sum(n) + $1` and `having count(*) > $1` were refused as they ran. Now the server follows the parts of a
statement: a scalar subquery's parameters, an IN's, an EXISTS's (correlated or not), a derived table's and a WITH's own, and the SELECTs of a UNION;
an aggregate has PostgreSQL's type, and a parameter beside aggregates, a GROUP BY, a HAVING or a DISTINCT that PostgreSQL's Parse takes is typed,
written, described and read at the Bind as 6ey's are. What it does not follow keeps 6ey's refusal, with its tag.

**1. PostgreSQL's rule (measured: the statements of Measured 1, beside PostgreSQL 16.15).** A subquery is analysed as a query of its own where
PostgreSQL meets it, and its items left `unknown` at its end are made `text`: `(select $1)` is a `text`, `n in (select $1)` of an integer `n` is
42883 `operator does not exist: integer = text` at the Parse, and an EXISTS's or an IN's WHERE types its parameters as a WHERE does. A derived
table's and a WITH's query are such queries too (their items `text`). The SELECTs of a UNION are not resolved one by one: each column takes the type
of its two sides by `select_common_type`, from the left (`select $1 union select id` is an `integer`, `select $1 union select $2` two `text`s,
`select id union select $1 limit $2` an `integer` and a `bigint`). An aggregate's type is its function's: `count` a `bigint`, `sum` of an `integer`
or a `smallint` a `bigint` and of a `bigint` a `numeric`, `max` and `min` their argument's. Beside aggregates a parameter is typed as anywhere else
(`count(*) > $1` a `bigint`, `having sum(n) > $1` a `bigint`); a grouping PostgreSQL's Parse refuses is 42803 there (`select n from t group by d`),
a DISTINCT whose ORDER BY is no item 42P10, and either comes before any value is read.

**2. The parts (choice).** `src/pparts.cho` cuts the statement's text into its parts (`parts`: the statement, each scalar or IN subquery, each
EXISTS, each derived table and each WITH's query), and follows them from the innermost out (`follow`), each with 6ey's inference
(`pinfer.statement`, `pinfer.select`). A part already followed is written into the one around it as a constant of its type (`cast(null as T)`, or
`true` for an EXISTS: `written`), so the outer part reads it as PostgreSQL reads the subquery's value. A correlated subquery, which names a column of
the statement around it, is followed again with that statement's tables beside it in its FROM (`beside`), when that statement's FROM is a list of
tables. A UNION's SELECTs are followed without making their items `text` (`union_of`), their columns then typed two by two from the left (`pair`),
and its ORDER BY, LIMIT and OFFSET read (`trailing`). A parameter used in two parts, or in a part that names a WITH's query, a derived table's or
a WITH's query whose statement has parameters of its own, INTERSECT, EXCEPT, ANY, SOME, ALL, LATERAL, a recursive WITH or one inside another are
not followed: the Describe refused `untyped-parameter`, as in 6ey.

**3. Aggregates and grouping (choice).** `pinfer` gives `count`, `sum`, `max` and `min` their types (1); `avg` and the others are in doubt (6ey 3). A
statement with an aggregate is in doubt as a whole: PostgreSQL's Parse may raise for it (42803 for one out of place, 42883 for one of no such type),
so its types are described and read in binary but not written, and no value is read at the Bind. `src/pgroup.cho` judges a grouping as
PostgreSQL's `parseCheckAggregates` does: no aggregate in a GROUP BY key, every column of an item, a HAVING and an ORDER BY inside an aggregate or
a key (a key may be an item's number), no aggregate in a WHERE, an ON, a LIMIT or an OFFSET; and a DISTINCT's ORDER BY keys among its items. A
grouping it does not take (PostgreSQL's 42803 or 42P10, or a key that holds by the table's key) puts the statement in doubt; a statement with no
aggregate whose grouping it takes is typed and written as 6ey's are.

**4. A cast the client writes, and a UNION's LIMIT (choice).** A parameter whose every use is the client's cast to the type the inference gives it
(`$1::bigint in (select ... union ...)`) is not written a second time (`$1::bigint ::bigint` is no shape the pass takes): it is described, its
value read by the client's cast. A parameter in a UNION's LIMIT or OFFSET is a `bigint`, described so; the engine's UNION takes no cast there, so
the statement is in doubt (3) and runs untyped as before.

**5. The Describe of an aggregate beside a parameter (choice).** A Describe runs the statement with its parameters null (6da). `count(*) + $1` of a
null is then a constant over an aggregate, which PostgreSQL folds as it plans (`max(1 % c) - null` raises nothing), and which `execs.folded_away`
refuses because the engine computes every aggregate it reads. It is answered now where no aggregate in it can raise (`aggd.quiet`: each of one
argument, a column or `*`, or `distinct` of a column).

**Refused, each answered by PostgreSQL 16.15:**

| What | Tag | PostgreSQL |
|---|---|---|
| a Describe of a parameter not followed (2): of a statement around a derived table or a WITH's query, in two parts, beside a correlated subquery whose statement joins, under ANY, in an INTERSECT or an EXCEPT | `untyped-parameter` | its types |
| a scalar subquery of a parameter alone, `(select $1)` | `subquery` | `text`, its rows |
| a UNION whose first SELECT has no FROM, `select $1 union select id from t` | `cannot-lower` | its rows |
| a UNION with a parameter among its items and a LIMIT; a UNION's LIMIT whose text is no integer | `engine-unsupported` | its rows; 22P02 at the Bind |
| `n in (select $1)`, a HAVING of a column not grouped, a DISTINCT ordered by no item, a grouping in doubt not described | `engine-unsupported` | 42883, 42803, 42P10, 42803 at the Parse |
| `sum(b) + $1` of a `bigint` (a `numeric`) | `engine-unsupported` (as before) | its rows |
| a WITH's Describe | `describe-statement` (as before, 6da) | its types |
| PostgreSQL's other errors at the Parse in a statement in doubt (42883, 42803) | the evaluator's at Execute, with its message | at the Parse |

**Where.**
- New files: `src/pparts.cho` (2, 4; and 6ey's `at_parse`, `cast_everywhere` and `param_number`, moved from `src/pinfer.cho`), `src/pgroup.cho` (3).
- Changed: `src/pinfer.cho` (an aggregate's type, the items kept for a UNION, a grouping judged; its functions the parts use made public),
  `src/aggd.cho` (`quiet`), `src/execs.cho` (`folded_away`), `src/serve.cho` and `proxy/enginecheck.cho` (`pparts.at_parse`); every build line holds
  the two new files (`scripts/check.sh`, `tests/authority.sh`, `tests/mutants.py`).
- Tests: `tests/engine_drivers.py` (`PARTS`, `PARTS_REFUSED`, `PARTS_TYPED`, `PARTS_DESCRIBE`, `parts_beside`; 6ey's `UNTYPED_DESCRIBE` without the
  IN subquery and the UNION it refused), `tests/engine_check.py` (a parameter the statement does not name beside a subquery, 42P18, answered now),
  `tests/engine_nested.py` (a correlation of a parameter of no type, `n.path = g.name || $1`, refused before, answered now).

**Measured.**
1. `PG_E2E_PORT=5965 python3 tests/engine_drivers.py build/engine build/enginecheck`, run by `scripts/check.sh`. Beside PostgreSQL 16.15, message by
   message, each parameter declared 0:
   - **54 statements answered as PostgreSQL answers them** (the parameters described, the columns, the rows, the tag): scalar subqueries in the
     items and the WHERE, IN and NOT IN, EXISTS and NOT EXISTS, correlated and not, derived tables, UNION and UNION ALL typed from the left, a
     UNION's LIMIT and OFFSET, `count(*) > $1`, `sum(n) + $2`, HAVING, GROUP BY by name and by number, `count(distinct n) + $1`, `max(d) = $1`,
     DISTINCT, a value in binary, an UPDATE, an INSERT and a DELETE with a subquery, and a WITH's query run without a Describe.
   - **11 raising its SQLSTATE**: 42P18 at the Parse in a subquery, 22P02 at the Bind in a subquery, beside an aggregate and in a UNION (with
     PostgreSQL's message), 42883 and 42803 at the Parse (the engine's at Execute).
   - **9 refused with their tags**, **2 refused as they run, described as PostgreSQL describes them**, **5 Describes refused
     `untyped-parameter`** (the table above).
2. `PG_E2E_PORT=5965 python3 tests/engine_check.py build/enginecheck 3000 S`, S 1 to 3: no disagreement; 6dw's `$1::bigint in (... union ...)`
   answered as before (4); 6dp's UNIONs with a parameter in their LIMIT answered as before; nine statements refused on purpose before answered now
   with PostgreSQL's outcome (`UNSUPNOW`, `STMTFIXED` and `tests/engine_shapes.py`: a 42P18 and a 42P08 at the Parse, a 42883, and rows), 6ey's
   older mutants they reached killed by statements in doubt or with a DISTINCT part of a UNION, which no cast is written for (6ey's **Mutants**).
3. `PG_E2E_PORT=5965 python3 tests/engine_wire.py build/engine build/enginecheck 1500 S`, S 1 to 3: the server answers as the test program.

**Mutants.**
- **This slice's 22, all killed.** 21 `drivers: (6ez)`, each a server held to `tests/engine_drivers.py` (`PG_E2E_PORT=5965 MUTANT_ONLY='(6ez)'
  python3 tests/mutants.py wire $(which cancho)`): a UNION's left side not typed, its right side not typed, two sides of no type an integer, a
  UNION's LIMIT an integer, a UNION's LIMIT written, a UNION's SELECTs making their items `text`, INTERSECT read as a UNION, an EXISTS a scalar
  subquery, a correlated subquery not followed beside its statement, its statement's tables put after its FROM's as a FROM, a parameter in two parts
  followed, a subquery's type an integer, a `count` an integer, a `sum` of integers an integer, a `max` a `text`, an aggregate's DISTINCT a type
  not followed, a grouping PostgreSQL refuses not in doubt, a column outside an aggregate and the keys grouped, a key that numbers an item not the
  item, an aggregate beside a null never answered, an aggregate of a column taken to raise. 1 `insub: (6ez)` (`engine`, a test program held to
  `ENGINE_CHECK_ONLY=insub`): a parameter its text casts at each use written a second time.
- **1 earlier mutant rewritten** for the code it guards, killed: `grouped: an aggregate that PostgreSQL folds away is computed` (`execs.folded_away`).
  6ey's 8 mutants of the inference keep their code, moved to `src/pparts.cho` where it moved.
- The older mutants of the changed files, run again: `PG_E2E_PORT=5965 MUTANT_FILES=src/pinfer.cho,src/pparts.cho,src/pgroup.cho,src/aggd.cho,src/execs.cho
  python3 tests/mutants.py wire $(which cancho)`, 35, all killed; `MUTANT_FILES=src/aggd.cho,src/pparts.cho,src/pinfer.cho,src/pgroup.cho ... engine`,
  4 (`aggd.cho`'s 3 `functions:` and this slice's `insub:`), all killed; of `src/execs.cho`'s `engine` mutants, the one within three lines of this
  slice's change (`folded_away`), killed. `src/serve.cho` and `proxy/enginecheck.cho` change one call's module, which no mutant reads.

**Open.**
- A parameter of the statement around a derived table or a WITH's query, one used in two parts, one beside a correlated subquery whose statement
  joins, and one under ANY, SOME, ALL, INTERSECT, EXCEPT or LATERAL are not followed: their Describes refused `untyped-parameter`.
- PostgreSQL's errors at the Parse of a subquery's or a grouping's (42883 for `n in (select $1)`, 42803, 42P10) are the evaluator's at Execute, or
  a refusal: such a statement is in doubt.
- A statement with an aggregate is in doubt as a whole: its values are read as it runs, not at the Bind (a text that is no integer is still
  PostgreSQL's 22P02, raised later).
- A `numeric` value (`sum` of a `bigint`, a parameter declared 1700) is not read at the Bind; its 22P02 is the evaluator's when it runs.
- PostgreSQL 18.7's answers: CI runs the same tests against it; not run here.

## 6fa. DBeaver's connect

**What.** DBeaver (26.3.2, its PostgreSQL plugin, default settings) sends thirteen statements through pgJDBC when it opens a connection (the survey's
1.1 to 1.13, `tests/clients/dbeaver.sql`). Four were answered before (`SET application_name`, `SHOW TRANSACTION ISOLATION LEVEL`,
`current_schema(), session_user`, pgJDBC's `getSQLKeywords`) and one with the engine's own version (`version()`, 6eh); the other eight were refused
(`catalog-relation`, `catalog-column`), and 1.12's refusal is the one DBeaver does not catch: its connect fails there (`PostgreDatabase.java:795`,
read). Now each of the eight is recognised whole by its text and answered from a table the server computes, as PostgreSQL 16.15 answers it, or
with a difference stated below that DBeaver reads past.

**Why whole.** The eight read `pg_settings`, `pg_namespace` beside `pg_description`, `pg_database`, `pg_enum`, `pg_class` and `pg_type` joined to
itself, `pg_class` and `pg_description`, relations the room does not hold with PostgreSQL's rows (6ee 5: a statement that could reach them is
refused `catalog-system` or `catalog-relation`). Holding `pg_type`'s 195 rows and `pg_settings`' 300 to answer any statement over them would make
the engine answer for types and settings it does not have. DBeaver's texts are fixed by its source; as pgJDBC's metadata (6ei 2), each is taken in
its own text, white space made one space (`pgfoot.squash`), and anything else over these relations keeps its refusal.

**1. PostgreSQL's answers (measured: `tests/clients/dbeaver16.json`, recorded from 16.15 by `python3 tests/engine_dbeaver.py --record`).**
1.3 `"$user", public`. 1.5 four schemas, `information_schema`, `pg_catalog`, `pg_toast`, `public`, with their owners, `nspacl` and descriptions
(a fifth and sixth, `pg_temp_N` and `pg_toast_temp_N`, while the connection holds a temporary table). 1.6 the database's row, 18 columns
(`oid` twice); every database of a 16.15 cluster, one made from `template0` too, has `datfrozenxid` 722 and `datminmxid` 1. 1.7 one row of
`pg_settings` of the name asked. 1.10, 1.11 and 1.13 no row. 1.12 195 rows of 36 columns, of the 613 types of 16.15's `postgres` database those that are no table's row type
and no array of one.

**2. `pg_type` (choice).** 1.12 is answered with PostgreSQL's rows of the eight types a column of the engine can be declared with: `bool`, `int8`,
`int2`, `int4`, `text`, `json`, `timestamp` and `timestamptz` (measured: `tests/engine_dbeaver.py` creates a table of each of the 195 names, and
those the engine takes, `serial` and `bigserial` among them as integers, are these eight), in PostgreSQL's order, each as 16.15 answers it. A type
the engine cannot store must not appear usable; the other 187 rows are left out. DBeaver reads a type it meets later and has not cached with a
statement of its own and takes a failure as no type (`PostgreDatabase.java` 980 to 1075, read), so a smaller list is no failure of the connect. A
table of the branch adds no row (its row type is `relkind` `r`, excluded by DBeaver's text), so the answer does not depend on the branch.

**3. The rest (choice).** 1.3 is the one value of PostgreSQL's default, and the engine's `search_path` is fixed (6eh). 1.5 is PostgreSQL's four rows,
and is refused `catalog-temporary` while the connection holds a temporary table, whose schemas PostgreSQL lists (6ee 5). 1.6 answers the branch named
(6ee 4's rows of `pg_database`), its oid the engine's (4000000000 and the branch's number, as `\l` answers it), no row for a name that is no
branch's or a null. 1.7 answers `standard_conforming_strings`, the setting DBeaver asks, as 16.15 does; another name is refused
`catalog-system` (PostgreSQL's settings, of which the engine keeps no row), a null answers no row. 1.10, 1.11 and 1.13 answer no row, as
PostgreSQL's: the engine has no enum. The parameter of 1.6 and 1.7, declared `varchar`, is read as its bytes, as pgJDBC's metadata's (6ei 2).

**4. Three types of the room (choice).** `pg_type`'s functions are `regproc`, `pg_database`'s transaction ids `xid`, `typdefaultbin` a
`pg_node_tree`: types of a column of the room alone (`row.room_only`, never a stored table's, `tables.entry_ok`), a text to the evaluator as each is
written, sent with PostgreSQL's oids (24, 28, 194) and sizes. None has a binary form the engine writes: 1.6 and 1.12 asked in binary are refused
`binary-format`. 1.5 in binary is refused too: its `nspacl` is an `aclitem[]` that is not null, which PostgreSQL refuses in binary (42883, no
binary output function for `aclitem`); pgJDBC's metadata's `aclitem[]`, always null, is answered in binary as before (6em).

**Answered and refused, statement by statement (PostgreSQL 16.15 answering each):**

| | DBeaver's statement (its source) | The server |
|---|---|---|
| 1.1 | `SET application_name` (pgJDBC's `setClientInfo`) | as PostgreSQL (6eh) |
| 1.2 | `SHOW TRANSACTION ISOLATION LEVEL` | as PostgreSQL (6eh) |
| 1.3 | `pg_settings`' `reset_val` of `search_path` (`PostgreServerExtension.java:121`) | as PostgreSQL |
| 1.4 | `current_schema(), session_user` | as PostgreSQL (6eh) |
| 1.5 | the schemas (`PostgreDatabase.java:1460`) | as PostgreSQL; `catalog-temporary` while a temporary table is held; `binary-format` in binary (PostgreSQL 42883) |
| 1.6 | the database (`PostgreDatabase.java:191`) | as PostgreSQL but the oid, the engine's; `binary-format` in binary |
| 1.7 | `pg_settings` of a name (`PostgreDataSource.java:943`) | as PostgreSQL for `standard_conforming_strings`; another name `catalog-system` |
| 1.8 | pgJDBC's `getSQLKeywords` | as PostgreSQL (6ei) |
| 1.9 | `version()` | the engine's version (6eh) |
| 1.10, 1.11 | does `pg_enum`, `pg_class.reltype` exist (`PostgreDataSource.java:527`, `:534`) | as PostgreSQL: the columns, no row |
| 1.12 | the types (`PostgreDatabase.java:751`) | PostgreSQL's rows of the eight types a column takes (2); with "show all data types" or another `relkind` `catalog-relation`; `binary-format` in binary |
| 1.13 | the enums' values (`PostgreDatabase.java:1570`) | as PostgreSQL: no row |

**Where.**
- New: `src/dbeaver.cho` (the eight texts, their tables, the statement over each); `tests/engine_dbeaver.py`, `tests/clients/dbeaver.sql` (DBeaver's
  statements, quoted under its licence, Apache 2.0, and pgJDBC's, BSD-2-Clause), `tests/clients/dbeaver16.json`.
- Changed: `src/front.cho` (the rewrite), `src/jdbcmeta.cho` (`recognized`), `src/row.cho`, `src/answer.cho`, `src/isch.cho`, `src/tables.cho`
  and `src/wire.cho` (4), `src/pgcat.cho` (`db_oid` public); every build line holds the new file (`scripts/check.sh`, `tests/authority.sh`,
  `tests/mutants.py`).

**Measured.**
1. `PG_E2E_PORT=5976 python3 tests/engine_dbeaver.py build/engine build/enginecheck`, run by `scripts/check.sh`. The thirteen statements as pgJDBC
   sends them (Parse, Bind, Describe of the portal, Execute; 1.6 and 1.7 with a `varchar` parameter), against the recorded answers, column names,
   oids, sizes, rows and tags: **38 answers held to 16.15's** (the 13; 1.3, 1.5, 1.10 to 1.13 by a Query and in another white space; the
   Describe of each of the eight statements; 1.6 of a name that is no database's, of `Main` and of a null; 1.7 of a null), 1.6's oid
   4000000000 (`main`'s); **8 refused with their tags** (the table: `catalog-system` twice, `catalog-relation` twice, `binary-format` three times,
   `catalog-temporary`), PostgreSQL answering each but 1.5 in binary (42883); **of PostgreSQL's 195 types, the 8 a column takes** (2).
   Where `PG_E2E_PORT`'s server is 16 or 18 the same statements run there too and their answers are compared with the recording.
2. `tests/engine_jdbcmeta.py` and `tests/engine_session.py`: as before (pgJDBC's binary `relacl`, all null, answered).

**Mutants.**
- **This slice's 23, all killed** (`PG_E2E_PORT=5976 MUTANT_ONLY='dbeaver' python3 tests/mutants.py wire $CANCHO`, each a server held to
  `tests/engine_dbeaver.py`): a text not recognised, white space not made one, a column named otherwise, `nspacl` a text, `oid` not named twice,
  `public`'s owner, a schema fewer, a type fewer, `bool`'s namespace, every setting answered, 1.7's parameter not read, every name the branch's, a
  branch's oid the next one's, `datfrozenxid`, the schemas answered beside a temporary table, the statement over the table before, the parameter of
  1.6 cast, an `xid` not a type of the room, a `regproc` sent as text, an `xid` a `regproc`, their sizes not known, an `aclitem` sent in binary, a
  value not null taken for a null.
- The older mutants of the changed files, run again: `PG_E2E_PORT=5976 MUTANT_FILES=src/wire.cho,src/jdbcmeta.cho,src/row.cho,src/answer.cho,src/isch.cho,src/front.cho,src/tables.cho,src/pgcat.cho
  python3 tests/mutants.py wire $CANCHO`, 160 (153 older and 7 of this slice's), all killed; `MUTANT_FILES=src/row.cho,src/answer.cho,src/isch.cho,src/front.cho,src/tables.cho,src/pgcat.cho
  ... engine`, 174, all killed; `... row`, 27, all killed. Three older mutants of `row.columns` keep their text: the room's three types are let
  through beside `pg_catalog`'s, inside the condition they read.

**Open.**
- DBeaver's navigator after the connect: its lists of databases, a database's comment and a schema's relations are 6fb's; a table's columns,
  constraints and DDL 6fc's; the rest below a relation is 6fb's Open.
- pgJDBC's simple-protocol mode writes 1.6's and 1.7's value into the text: that text is not recognised, and is refused as before (6ee).
- DBeaver's other settings change some texts (1.12 with "show all data types", refused `catalog-relation`); only its defaults are answered.
- `version()` is the engine's (6eh), which DBeaver reads as PostgreSQL 16.0.
- DBeaver itself, run against the server: what it shows, and what differs from PostgreSQL 16.15, are 6fe's.
- PostgreSQL 18.7's answers: CI runs the same test against it; not run here.

## 6fb. DBeaver's schema and table lists

**What.** When DBeaver's navigator opens a connection's database and then a schema, DBeaver (26.3.2, its PostgreSQL plugin) sends, through pgJDBC,
the survey's 1.14 (every database, with "show all databases"), 1.15 (their sizes, with "show database statistics"), 2.1 (a database's comment, on its
properties), 4.1 (a schema's relations, `PostgreSchema.java:957`: the table list) and 4.2 (their sizes, when the navigator shows statistics). The
schemas themselves come from 1.5's cache (6fa), so the list of schemas needs no statement of its own. Each of the five was refused (`catalog-column`,
`catalog-size`, `catalog-relation`). Now 1.14, 2.1 and 4.1 are answered as PostgreSQL 16.15 answers them, or with a difference stated below that
DBeaver reads past; 1.15 and 4.2, the sizes, are refused `catalog-size` as before.

**Why whole (choice).** 4.1 reads `c.oid,c.*` of `pg_class`, every one of its 33 columns, beside `pg_description` LEFT-joined by
`'pg_class'::regclass`, and calls `pg_get_expr` and `pg_get_partkeydef`. Answering it in general would take `*` over the room's `pg_class` (6ee 2 refuses
it `catalog-column`), the 16 of its columns that room does not build (`relpages`, `reltuples`, `relfrozenxid`, ...), `::regclass` casts and `pg_catalog.`-qualified calls
inside the frame, and `pg_description` on the side of an outer join that may be null. The `int8` parameter compared with `relnamespace` is not refused
(`relnamespace` is one of PostgreSQL's own oids, 6ee 3), but every other piece is new. Each would widen what the engine answers for statements it
has never been held to, in slices that are 6fc's (`pg_get_expr`) and 6fd's. So, as 6fa did, each of DBeaver's texts is recognised whole
(`src/dbeaver.cho`, white space made one space) and answered from a table the server computes; anything else over these relations keeps its refusal.
4.1's rows are read from the tree (`src/dbvlist.cho`), as 6ee 2's `pg_class` reads them.

**1. PostgreSQL's answers (measured: `tests/clients/dbeaver16.json`, recorded from 16.15 by `python3 tests/engine_dbeaver.py --record`, on the
test's tables: `depot` with a `bigserial` key, `crate` with an identity key and a reference to `depot`, the sequence `part_no`, and `plain` with a
check and a column added later).**
- 1.14: every database of the cluster that takes connections and is no template (`postgres` and the test's), 18 columns as 1.6's, by name.
- 2.1: the column `description`, no row (no database has a comment).
- 4.1: a row for each table and sequence of `public` and each identity column's sequence (`crate_k_seq`, `depot_id_seq`), 37 columns, `oid` twice. For
  a relation just made, `relpages` 0 and `reltuples` -1 (a sequence's 1 and 1), `relallvisible` 0, `relfilenode` its oid, `relnatts` its columns
  (3 for a sequence, 3 for `plain` after its `add column`), `relchecks` its checks, `relhastriggers` true on both tables of a reference,
  `relhasindex` true for a table, `relminmxid` 1 (a sequence's 0), `relacl`, `reloptions`, `relpartbound`, the comment and the partition's two
  columns null. Three are PostgreSQL's own numbers: `reltype` the table's row type (not 0 for each table), `reltoastrelid` its TOAST table (not 0 for
  `crate` and `depot`, which have a `text` or `json` column; 0 for `plain`), `relfrozenxid` the transaction that made it (804, 805, 807 in one
  run; a sequence's 0). Measured: `psql -At -c "select relname, relkind, reltype <> 0, reltoastrelid <> 0, relfrozenxid, relminmxid, relpages,
  reltuples, relfilenode = oid from pg_class where relnamespace = 2200 and relkind in ('r','S')"` on a throwaway 16.15 (`scripts/pg_throwaway.sh`)
  holding the test's tables.
- 1.15 and 4.2: each relation's or the database's size in bytes, PostgreSQL's files' (`pg_database_size`, `pg_total_relation_size`, `pg_relation_size`).

**2. 1.14 and 2.1 (choice).** 1.14 answers a row for each branch, as 1.6 answers one (6ee 4: a branch is a database a client logs in to; each takes
connections and none is a template), ordered by name; PostgreSQL's `postgres` is no branch, and the name bound adds no row. DBeaver's text without
`OR db.datname =$1` (a connection that names no database) is answered the same. 2.1 answers no row: the engine keeps no comment on a database.

**3. 4.1 (choice).** Its parameter is the schema's oid, which pgJDBC binds as an `int8` (`setLong`), so the server's text writes it `$1::bigint`
(6cz); that form and the bare `$1` are recognised. `public` (2200) answers a row for each table, sequence and identity column's sequence of the branch,
the relations 6ee 2 makes rows of `pg_class`, with the values of 1 above; `relhastriggers` and `relchecks` read as 6ef 2 reads them. Five columns
differ from PostgreSQL's:
- `oid` and `relfilenode` are the engine's oid (6ef 1), which its own `pg_class` answers and which DBeaver binds to read the relation's columns later;
- `reltype`, `reltoastrelid` and `relfrozenxid` are 0: the engine has no row type, no TOAST table and no transaction id. DBeaver reads none of the
  three in its table list (`PostgreTableBase.java:80` to `:94`, `PostgreTableReal.java:80`, `PostgreTable.java:89` to `:97`, read).
PostgreSQL's own schemas (11 `pg_catalog`, 99 `pg_toast`, 13256 `information_schema`) hold PostgreSQL's relations, of which the engine has no row:
refused `catalog-system`. Any other oid names no schema of a new database: no row, but while the connection holds a temporary table it may name its
`pg_temp_N`, which PostgreSQL lists: refused `catalog-temporary`. A null answers no row. For `public` the branch's relations must be named as
PostgreSQL would have named them (6ee 5: a table named `pg_...`, an identity's sequence PostgreSQL would have numbered, `bin_id_seq1` beside a table
`bin_id_seq`): else refused `catalog-system`. DBeaver's text that reads one relation again by its name (`AND relname=$2`, `varchar`) is answered
the same, its one row or none.

**4. Binary (choice; measured).** pgJDBC asks binary results, once a statement is prepared on the server, for the types it reads so: 24 types, among
them `int2`, `int4`, `int8`, `float4` and `text[]`, not `oid`, `bool`, `xid` or `"char"` (read: `PgConnection.getSupportedBinaryOids` in the
bytecode of pgJDBC 42.7.15's jar, `javap -c -p`). 4.1 asked so, its `reltuples` binary, is answered: `float4send`'s -1 and 1 are written beside 0
(`wire.float4_bits`). 1.14 asked so is answered. Every column asked in binary is refused `binary-format` for both, as 1.6 (6fa 4): the engine writes no
`xid` in binary.

**5. The sizes (choice).** 1.15 and 4.2 are refused `catalog-size`, as psql's `\dt+` is (6en): PostgreSQL's numbers are its files' and the engine's
pages hold every table's rows together. 4.2's failure is thrown to its caller as a `DBCException`, and `hasStatistics` is set so that it is not
asked again (`PostgreSchema.java:671`, read; what the navigator shows then is in DBeaver's core, which the survey did not read). 1.15 is sent only
with "show database statistics", off unless the connection sets it (`PostgreDataSource.java:99`, read).

**Answered and refused, statement by statement (PostgreSQL 16.15 answering each):**

| | DBeaver's statement (its source) | The server |
|---|---|---|
| 1.14 | every database, with "show all databases" (`PostgreDataSource.java:233`) | a row for each branch, as PostgreSQL's row of its database but the oid; `binary-format` with every column binary |
| 1.15 | the databases' sizes, with "show database statistics" (`PostgreDataSource.java:906`) | `catalog-size` |
| 2.1 | a database's comment (`PostgreDatabase.java:329`) | as PostgreSQL: no row |
| 4.1 | a schema's relations (`PostgreSchema.java:957`) | `public`: as PostgreSQL but the oids and `reltype`, `reltoastrelid`, `relfrozenxid` 0 (3); PostgreSQL's own schemas `catalog-system`; another oid no row, `catalog-temporary` while a temporary table is held; `binary-format` with every column binary |
| 4.2 | the relations' sizes (`PostgreSchema.java:671`) | `catalog-size` |

**Where.**
- New: `src/dbvlist.cho` (4.1's rows: the schema asked, each relation's row from the tree).
- Changed: `src/dbeaver.cho` (the five texts, 4.1's `$1::bigint`, the tables' columns, 1.14's rows, the parameters `$1` and `$2`), `src/front.cho`
  (the hook reads the tree), `src/wire.cho` (`float4_bits`); `tests/engine_dbeaver.py`, `tests/clients/dbeaver.sql`, `tests/clients/dbeaver16.json`;
  every build line holds the new file (`scripts/check.sh`, `tests/authority.sh`, `tests/mutants.py`).

**Measured.**
1. `PG_E2E_PORT=5981 python3 tests/engine_dbeaver.py build/engine build/enginecheck`, run by `scripts/check.sh`: **24 answers held to 16.15's**
   (6fb's, among those it prints: 1.14, 2.1 and 4.1, each described; 1.14 of no database, of a null, without the name, respaced, as pgJDBC asks it in binary; 2.1 of a null; 4.1 respaced, with its value in
   text, of an oid no schema has, of a null, as pgJDBC asks it in binary, while a temporary table is held, and by the name of a table, a sequence, an
   identity's sequence, a name that is none and a null); **9 refused with their tags** (1.15 and 4.2 `catalog-size`, 4.1 of
   `pg_catalog`, `pg_toast`, `information_schema` and beside a sequence PostgreSQL numbers `catalog-system`, 4.1 and 1.14 with every column binary
   `binary-format`, 4.1 of an oid no schema has while a temporary table is held `catalog-temporary`), PostgreSQL answering each. Beside them, 4.1's
   oids are those the engine's own `pg_class` answers (`select c.oid, c.relname from pg_catalog.pg_class c where c.relnamespace = 2200 and
   c.relkind in ('r', 'S')`), and after two forks 1.14 answers `alpha`, `main` and `zed` in that order, each its own oid.
2. pgJDBC 42.7.15 itself, by hand (a program not kept in the repository): a `PreparedStatement` of 4.1 with `setLong(1, 2200)` and one of 1.14 with
   `setString`, each run seven times (from the fifth pgJDBC prepares it on the server and asks its results as 4 says), `relname`, `relkind`,
   `reltuples`, `relnatts`, `relpages`, `relowner` and `relfrozenxid` read with `getString`, `getLong` and `getInt`: against the server and against
   16.15 the same rows each time, `relfrozenxid` aside (0 against 1364), and 1.14 PostgreSQL's databases against the branch.
3. `tests/engine_pgcat.py`, `tests/engine_jdbcmeta.py`: as before.

**Mutants.**
- **This slice's 31, all killed** (`PG_E2E_PORT=5981 MUTANT_ONLY='dbeaver' python3 tests/mutants.py wire $CANCHO`, each a server held to
  `tests/engine_dbeaver.py`, 54 with 6fa's 23).
- The older mutants of the changed files, run again: 6fa's 23 among the 54 above; `PG_E2E_PORT=5981 MUTANT_FILES=src/wire.cho,src/front.cho python3
  tests/mutants.py wire $CANCHO`, 71, all killed; `MUTANT_FILES=src/front.cho ... engine`, 18, all killed. The three adversarial engines of the
  shadow run built from `src/wire.cho` (`shadow-engine:`) keep their texts, and are caught by `tests/shadow_e2e.py` in `scripts/check.sh`.

**Open.**
- The navigator below a relation: a table's columns, constraints, references, inheritance, triggers and DDL are 6fc's; its indexes, the access
  methods and a sequence's properties 6fd's; a schema's functions, aggregates and data types 6fe's; the sizes (1.15, 4.2, 9.3) stay refused
  `catalog-size` by choice (6fd 6); roles and tablespaces 6ff's; a view's source and languages are refused with their tags.
- A schema other than `public` (a branch has none), and comments (`pg_description`): the engine keeps neither.
- pgJDBC's simple-protocol mode writes 4.1's oid into the text: that text is not recognised, and is refused as before (6ee).
- DBeaver's other settings change 1.14's text ("show template databases", "show unavailable databases", a filter on the databases): only the two forms
  above are answered.
- DBeaver itself, run against the server: what it shows, and what differs from PostgreSQL 16.15, are 6fe's.
- PostgreSQL 18.7's answers: CI runs the same test against it; not run here.

## 6fc. DBeaver's columns, constraints and DDL

**What.** When DBeaver (26.3.2, its PostgreSQL plugin) opens a table in its navigator, shows its properties or generates its DDL, it sends, through
pgJDBC, the survey's 5.1 (the relation's columns, `PostgreSchema.java:1001`; 5.3, a referenced table's columns, and 6.3, a view's, are the same
text), 5.2 (the table's constraints, `:1067`), 5.4 and 5.7 (its parents and children, `PostgreTable.java:393`, `:465`), 5.8 (the schemas of the
constraints that reference it, `:282`), 5.9 (every constraint of the schema, `PostgreSchema.java:1067`), 5.10 (its triggers,
`PostgreTableReal.java:276`), 10.1 (each constraint's definition, `PostgreTableConstraintBase.java:165`), 10.4 (its rules, `PostgreTableReal.java:310`,
the table's oid written in the text) and 10.5 (its policies, `PostgreTable.java:588`). Each was refused (`catalog-relation`, `catalog-column`). Now each
is answered as PostgreSQL 16.15 answers it, or with a difference stated below that DBeaver reads past, or refused with a tag. Its indexes (5.5, 5.6,
10.3) and an identity column's sequence (7.2) are 6fd's.

**Why whole (choice).** As 6fa and 6fb: every one of these is a join of PostgreSQL's catalogs with `*` of one of them (`a.*`, `c.*`, `i.*`, `x.*`,
`r.*`), calls (`pg_get_expr`, `pg_get_constraintdef`, `pg_get_ruledef`, `"substring"`) and outer joins on columns the room does not build. Each text is
recognised whole (`src/dbeaver.cho`, white space made one space; an `int8` parameter as the server's text writes it, `$1::bigint`, too), and answered
from a table the server computes: the columns' rows by `src/dbvcols.cho`, the constraints' by `src/dbvcons.cho`, both read from the tree as 6ee's
`pg_class` and psql's `\d` (6eg) read it.

**How DBeaver uses them (read).** The DDL (`SQLTableManager.getTableDDL`, DBeaver's core) is the columns of 5.1, each constraint of 5.2 written as
`CONSTRAINT name` and 10.1's text (`PostgreTableConstraintBase.java:165`), the indexes (a failure caught), then triggers, rules and policies in one
`try` that only logs. A reference's table is found by 5.2's `confrelid` and `refnamespace` among 4.1's relations (`PostgreTableForeignKey`); its
`conindid` is read only for the index it names, and `conbin` not at all. An identity column's DDL asks its sequence's properties (7.2, `pg_sequences`,
6fd's; `PostgreSequence.java:172`, read).

**1. PostgreSQL's answers (measured: `tests/clients/dbeaver16.json`, recorded from 16.15 by `python3 tests/engine_dbeaver.py --record`, on the test's
tables: 6fb's `depot`, `crate`, `part_no` and `plain`, and `pair` with a key of two columns, a unique constraint, two references (`on delete
cascade`, `on delete set null`) and a named check, `tag` with an identity by default, defaults `true` and `now()` and a check of booleans, `span` with
a check of two columns, a range (`between`), a unique index and a column added with a default).**
- 5.1: 30 columns, `a.*` of `pg_attribute` between the relation's name and `def_value`, `description`, `dep.objid`; a row for each of the six system
  columns (`tableoid` -6 to `ctid` -1: `attstattarget` 0) and each column (`attstattarget` -1), by `attnum`. `attlen`, `attbyval`, `attalign` and
  `attstorage` are the type's (`int8` 8 t d p, `int4` 4 t i p, `int2` 2 t s p, `bool` 1 t c p, `timestamp[tz]` 8 t d p, `text` and `json` -1 f i x,
  `ctid` 6 f s p); `attcollation` 100 for `text`, 0 otherwise; `attcacheoff` and `atttypmod` -1, `attndims` 0, `attcompression` empty. `def_value` is
  `pg_get_expr(adbin, adrelid, true)`: `nextval('depot_id_seq'::regclass)` for a `bigserial` (no `attidentity`, its `atthasdef` true), `now()`, `true`,
  `7`; an identity column has `attidentity` `a` or `d`, no default, and its sequence's oid in `dep.objid`. A sequence's columns are `last_value` and
  `log_cnt` (`int8`) and `is_called` (`bool`), not null. A column added by `alter table ... add column ... default 5` has `atthasmissing` true and
  `attmissingval` `{5}`.
- 5.2 and 5.9: 31 columns, `c.oid,c.*` of `pg_constraint`, `tabrelname`, `refnamespace`, `description`, `consrc_copy`. In a table made by one CREATE
  TABLE, by oid, its checks first in the order they were written, then its key, its unique constraints in the order written, its references
  (measured: `select conrelid::regclass, conname, contype from pg_constraint where connamespace = 2200 order by oid`). `conkey` the columns
  (`int2[]`: a check's in the order each first appears in it), `conindid` the key's or unique constraint's index (a reference's: the key it
  references; a check's 0), `confkey` and `conpfeqop`, `conppeqop`, `conffeqop` for a reference (`=` of the key's type and the column's: 96 `int4`,
  410 `int8`; measured over `int2`, `int4`, `int8` both ways: `select conpfeqop, conppeqop, conffeqop from pg_constraint where contype = 'f'`),
  `confupdtype` `a`, `confdeltype` `a`, `c` or `n`, `confmatchtype` `s` (a space each for any other kind), `connoinherit` false for a check only,
  `conbin` the check's node tree, `consrc_copy` its definition from its seventh character. 5.9 of 2200 is every constraint of `public`; 11 has
  `pg_catalog`'s 110, 99 and 13256 none (`select connamespace, count(*) from pg_constraint group by 1`).
- 10.1: `pg_get_constraintdef(oid)`, not pretty: `PRIMARY KEY (a, b)`, `UNIQUE (c)`, `FOREIGN KEY (d) REFERENCES plain(k) ON DELETE CASCADE`, and a
  check with each comparison in parentheses, an AND or OR in parentheses with its left chain flattened and its right not, `(NOT x)`, a boolean column
  bare: `CHECK (((c > 0) AND (a < 100) AND (b <> ''::text)))`, `CHECK (((c <> ''::text) AND ((a > 0) AND (length(c) < 5))))`, `CHECK ((f OR (NOT
  x)))`, `CHECK (((b >= 1) AND (b <= 9)))` for `between`. An oid that is no constraint's: a null.
- 5.8: `2200` once for a table some reference is to, else no row. 5.4, 5.7, 5.10, 10.4 and 10.5: no row for the test's tables. A new database has no
  row of `pg_inherits`, no trigger that is not internal, no policy and no reference to one of PostgreSQL's own relations; its own relations' rules
  other than `_RETURN` are `pg_settings`' two (`select count(*) from pg_inherits; select count(*) from pg_trigger where not tgisinternal; select
  count(*) from pg_policies; select count(*) from pg_constraint where confrelid <> 0 and confrelid < 16384; select ev_class::regclass, rulename from
  pg_rewrite where rulename <> '_RETURN'`).

**2. The columns: 5.1 (choice).** The relation of the oid asked: a table, a sequence or an identity column's sequence of the branch (6ef 1's oids).
Its six system columns and its columns, with 1's values; the default's text where the engine knows it, as psql's `\d` prints it (6ej: 6dt 3's texts,
`now()`, a `serial`'s `nextval`). Refused `catalog-column`: a column whose default's text the engine does not keep (a `bigint`'s small default, 6dt 3),
a generated column (its expression), an identity made before its declaration was kept (6ej 1). One difference: `atthasmissing` false and
`attmissingval` null for a column added with a default, whose value PostgreSQL keeps apart and the engine writes into each row (the engine does not
know which columns were added so); DBeaver reads neither (`PostgreTableColumn`, read). An oid below 16384 is PostgreSQL's own relation's:
`catalog-system`. Any other oid that is no relation of the branch: no row, `catalog-temporary` while the connection holds a temporary table (its
relations have oids too). The relations must be named as PostgreSQL would have named them (6ee 5), else `catalog-system` as 4.1.

**3. The constraints: 5.2, 5.9, 10.1 (choice).** A table's constraints are those psql's `\d` prints (6eg 3, 4): its checks (each a check of the
tree, and each range, named `table_column_check`), its key, its unique constraints, its references. Each has the engine's oid: 3000000000 + its
table's number × 1000 + its place among the table's constraints, past the identity sequences' and below the branches' (6ef 1), so that 10.1 finds it
again. `conindid` is the oid of the index 6fd 2 gives (a key's, a unique constraint's, a reference's key's). The values are 1's but two, which
DBeaver reads past (3 above):
- `conbin` null: the engine keeps its own expression, not PostgreSQL's node tree;
- the order: the checks by their names, then the ranges by their columns; the unique constraints by their names. PostgreSQL's is the order they were
  written in, which the engine does not keep (`create table o2 (a integer primary key, z integer check (z > 0) unique, b integer check (b > 0) unique)`
  answers `o2_b_check` before `o2_z_check` and `o2_b_key` before `o2_z_key`; measured by hand on both). A table made with checks whose names are in the
  order written, as the test's, is answered in PostgreSQL's order.
10.1's text is that of `pg_get_constraintdef(oid)` (1), the reference's as 6eg 4's, a check's printed from the engine's expression of it with the forms
6eg 3 prints; a check of another form is refused `catalog-function`, as `\d`'s. A reference's operators are 1's for `int2`, `int4` and `int8`, `text`,
`bool` and the times with themselves; another pair `catalog-function`. A range whose name a check of the table begins with, and constraints two of
which PostgreSQL would have named alike (`pgfoot.names_once`), are refused `catalog-system`, as 6eg's. 5.9 of 2200 is every table's, by oid; of
`pg_catalog` `catalog-system`; of `pg_toast`, `information_schema` or a null no row; another oid no row, `catalog-temporary` while a temporary table is
held. 5.2 and 10.1 of an oid below 16384 `catalog-system`; of an oid that is none of the branch's no row (10.1: a null), `catalog-temporary` while a
temporary table is held.

**4. The rest (choice).** 5.8 answers `2200` once for a table a reference of the branch is to. 5.4 and 5.7 answer no row (the engine has no
inheritance), 5.10 none (no trigger: the engine checks its references itself, as PostgreSQL's internal triggers do, which 5.10 leaves out), 10.5 none
(no policy), 10.4 none (no rule), but of an oid below 16384 `catalog-system` (`pg_settings` has two).

**5. Binary (choice).** pgJDBC asks `int2[]` (1005) and `oid[]` (1028) in binary, as 6fb 4 says (`getSupportedBinaryOids`, read): 5.2's and 5.9's
`conkey`, `confkey` and the three operators are written as `array_send` writes them (one dimension, no null, the element's type, lower bound 1;
`wire.int_array`), so that 5.2 and 5.9 asked so are answered, and 5.1 asked so (its `int2` and `int4`). Four types of the room are new, of these
statements' columns: `int2[]`, `int2vector` (`tgattr`), `anyarray` (`attmissingval`) and `name[]` (`pg_policies.roles`), with `bytea` (`tgargs`).

**Answered and refused, statement by statement (PostgreSQL 16.15 answering each):**

| | DBeaver's statement (its source) | The server |
|---|---|---|
| 5.1 (5.3, 6.3) | a relation's columns (`PostgreSchema.java:1001`) | as PostgreSQL but the oids and `atthasmissing`, `attmissingval` (2); a default the engine does not print `catalog-column`; PostgreSQL's own relations `catalog-system`; another oid no row, `catalog-temporary` while a temporary table is held |
| 5.2 | a table's constraints (`PostgreSchema.java:1067`) | as PostgreSQL but the oids, `conbin` null and the order (3); PostgreSQL's own `catalog-system`; another oid no row, `catalog-temporary` while a temporary table is held |
| 5.4, 5.7 | a table's parents and children (`PostgreTable.java:393`, `:465`) | as PostgreSQL: no row |
| 5.8 | the schemas referencing a table (`PostgreTable.java:282`) | as PostgreSQL: `2200` or no row; `catalog-temporary` of an oid none of the branch's while a temporary table is held |
| 5.9 | a schema's constraints (`PostgreSchema.java:1067`) | `public`: as 5.2; `pg_catalog` `catalog-system`; `pg_toast`, `information_schema` no row; another oid no row, `catalog-temporary` while a temporary table is held |
| 5.10 | a table's triggers (`PostgreTableReal.java:276`) | as PostgreSQL: no row |
| 10.1 | a constraint's definition (`PostgreTableConstraintBase.java:165`) | as PostgreSQL; PostgreSQL's own `catalog-system`; a check printed otherwise `catalog-function`; an oid none of the branch's a null, `catalog-temporary` while a temporary table is held |
| 10.4 | a table's rules (`PostgreTableReal.java:310`) | as PostgreSQL: no row; PostgreSQL's own relations `catalog-system` |
| 10.5 | a table's policies (`PostgreTable.java:588`) | as PostgreSQL: no row |
| 5.5, 5.6, 10.3, 7.2 | a table's indexes, the access methods, an index's definition, a sequence's properties | 6fd |

**Where.**
- New: `src/dbvcols.cho` (5.1's rows), `src/dbvcons.cho` (the constraints, their oids and definitions: 5.2, 5.8, 5.9, 10.1).
- Changed: `src/dbeaver.cho` (the ten texts, 10.4's oid read from its text, the tables' columns, the `int8` parameters), `src/wire.cho`
  (`int_array`, `int2[]` in binary), `src/row.cho`, `src/answer.cho`, `src/isch.cho` (the room's four new types and `bytea`), `src/pgexpr.cho`
  (`skip`) and `src/pgfoot.cho` (`starts_so`, `fkey_def`) public; `tests/engine_dbeaver.py`, `tests/clients/dbeaver.sql`,
  `tests/clients/dbeaver16.json`; every build line holds the new files (`scripts/check.sh`, `tests/authority.sh`, `tests/mutants.py`).

**Measured.**
1. `PG_E2E_PORT=5986 python3 tests/engine_dbeaver.py build/engine build/enginecheck`, run by `scripts/check.sh`: **76 answers held to 16.15's** (6fc's,
   among the 190 it prints: the ten statements, each described; 5.1 of each table, sequence and identity's sequence, respaced, with its value in text,
   in binary as pgJDBC asks it, of a null and of an oid that is nothing's; 5.2 and 5.8 of each table; 5.2, 5.8, 5.9 and 10.1 of a null and of an
   oid that is nothing's; 5.9 of `pg_toast` and `information_schema`, 5.2 and 5.9 in binary; 10.1 of each of the 16 constraints of `public`; 10.4 with
   `pair`'s oid; 10.5 of a table there is none of), **14 refused with their tags** (5.1 and 5.2 of `pg_class`, 5.9 of `pg_catalog`, 10.1 of
   `pg_class`'s key, 10.4 of `pg_settings`, and 5.1 and 5.2 beside a sequence PostgreSQL numbers `catalog-system`; 5.1 of a generated column and of a
   `bigint`'s default `catalog-column`; 5.1, 5.2, 5.8, 5.9 and 10.1 of an oid that is nothing's while a temporary table is held
   `catalog-temporary`), PostgreSQL answering each.
2. `tests/engine_pgcat.py`, `tests/engine_jdbcmeta.py`: as before.

**Mutants.**
- **This slice's 66, all killed** (`dbeaver:`, each a server held to `tests/engine_dbeaver.py`), among the 189 of `PG_E2E_PORT=5986
  MUTANT_FILES=src/dbvcols.cho,src/dbvcons.cho,src/dbeaver.cho,src/answer.cho,src/isch.cho,src/row.cho,src/wire.cho,src/pgfoot.cho python3
  tests/mutants.py wire $CANCHO`, all killed.
- The older mutants of the changed files, run again: the other 123 of those 189 (6fa's and 6fb's among them, and `src/wire.cho`'s held to
  `tests/engine_wire.py`); `MUTANT_FILES=src/answer.cho,src/isch.cho,src/row.cho,src/pgexpr.cho,src/pgfoot.cho ... engine`, 137, all killed. The
  older mutants' texts are kept: `row.room_only` keeps `ty >= 31 && ty <= 33` and takes the four new types beside it, `wire.binary_type` ends as it
  did, and 4.1's cast is taken away by its own line.

**Open.**
- A table's indexes and a sequence's properties are 6fd's; the sizes (1.15, 4.2, 9.3) stay refused `catalog-size` by choice (6fd 6).
- The order of a table's checks and unique constraints where it is not their names' (3), `conbin`, `atthasmissing` (2).
- The owner and privileges in the DDL (an option of DBeaver's); views (6.2) and languages (8.x); a schema's functions and aggregates are 6fe's,
  roles and tablespaces (9.1, 9.2) 6ff's.
- A schema other than `public`, comments (`pg_description`), inheritance, triggers, rules and policies: the engine keeps none.
- pgJDBC's simple-protocol mode writes the oids into the texts: they are not recognised, and are refused as before (6ee).
- DBeaver itself, run against the server: what it shows, and what differs from PostgreSQL 16.15, are 6fe's.
- PostgreSQL 18.7's answers: CI runs the same test against it; not run here.

## 6fd. DBeaver's indexes and sequences

**What.** When DBeaver (26.3.2, its PostgreSQL plugin) opens a table, shows its indexes or generates its DDL, it sends, through pgJDBC, the survey's
5.5 (the table's indexes, `PostgreSchema.java:1256`; the same text with `WHERE c.relnamespace=$1` reads every index of a schema), 5.6 (the access
methods, `PostgreDatabase.java:1170`) and 10.3 (an index's definition, `PostgreIndex.java:286`); for a sequence, and for an identity column's sequence
in a table's DDL, 7.2 (its properties, `PostgreSequence.java:172`). Each was refused (`catalog-size`, `catalog-column`, `syntax`, `catalog-relation`).
Now each is answered as PostgreSQL 16.15 answers it, or with a difference stated below that DBeaver reads past, or refused with a tag. The sizes of
databases and relations (1.15, 4.2, 9.3, and `pg_relation_size` or `pg_total_relation_size` anywhere else) stay refused `catalog-size`, by choice (6).

**Why whole (choice).** As 6fa to 6fc: 5.5 is `i.*` of `pg_index` joined twice to `pg_class` and LEFT-joined to `pg_description`, with
`pg_get_expr` of two node trees, `pg_relation_size` and `pg_stat_get_numscans`; 5.6 is `am.oid,am.*`; 10.3 calls `pg_get_indexdef`; 7.2 is `*` of the
view `pg_sequences`. Each text is recognised whole (`src/dbeaver.cho`, white space made one space; 5.5's and 10.3's `int8` parameter as the server's
text writes it, `$1::bigint`, too) and answered from a table the server computes: the indexes' rows by `src/dbvidx.cho`, read from the tree as psql's
`\d` reads them (6eg 2), the sequences' by `src/dbvseq.cho`.

**How DBeaver uses them (read).** 5.5's rows are the table's indexes (`PostgreIndex.java:73` to `:98`): `indkey` and `indclass` read as vectors
(`PostgreSchema.java:1319`), `pred_expr` the predicate shown (not `indpred`), `index_rel_size` and `index_num_scans` read with `safeGetLong` (a null
reads 0), `relam` looked up among 5.6's rows. A key's or unique constraint's index is the constraint's (`conindid`, 6fc). The DDL of an index is
10.3's text. 7.2's `start_value`, `min_value`, `max_value`, `increment_by`, `cache_size` and `cycle` are read with `safeGetLong` and `safeGetBoolean`,
`last_value` with `safeGetLongNullable`, into the sequence's properties and the DDL of an identity column.

**1. PostgreSQL's answers (measured: `tests/clients/dbeaver16.json`, recorded from 16.15 by `python3 tests/engine_dbeaver.py --record`, on 6fc's
tables with three indexes more: `tag_part` on `tag (x, y, w) where f`, `crate_made` on `crate (made, depot_id)`, `plain_m` on `plain (m)`; a sequence
`ranged minvalue 3 maxvalue 99`, and `wee` with a `smallint` identity key; and by hand, `psql` on a throwaway 16.15, `scripts/pg_throwaway.sh`).**
- 5.5: 32 columns, `i.*` of `pg_index`, `keys`, `relname`, `relnamespace`, `relam`, `reltablespace`, `tabrelname`, `description`, `pred_expr`, `expr`,
  `index_rel_size`, `index_num_scans`; a row for each index of the table (its key's, each unique constraint's, each made by CREATE INDEX), by the
  table's name and the index's. `indnatts` and `indnkeyatts` its columns, `indisunique`, `indisprimary`, `indimmediate`, `indisvalid`, `indisready`
  and `indislive` as they say, the rest false; `indkey` the columns' numbers (`int2vector`, `2 3`), `indcollation` 100 for a `text` and 0 otherwise,
  `indclass` btree's default operator class of each column's type, `indoption` 0 each (`oidvector`, `int2vector`); `indexprs` null, `indpred` a
  node tree for a partial index, `pred_expr` its text (`f` for `where f`); `relnamespace` 2200, `relam` 403, `reltablespace` 0; `description` and
  `expr` null; `index_rel_size` 8192 and `index_num_scans` 0 for an index just made. Measured: `select indexrelid::regclass, indkey, indcollation,
  indclass, indoption, pg_get_indexdef(indexrelid), pg_get_expr(indpred, indrelid) from pg_index where indrelid = 't'::regclass` on
  `create table t (a integer primary key, b text, f boolean, u integer unique); create index t_bf on t (b, f) where f`.
- btree's default operator classes: `int4` 1978, `int2` 1979, `int8` 3124, `text` 3126, `timestamptz` 3127, `timestamp` 3128, `bool` 10003
  (`select opcintype::regtype, oid from pg_opclass where opcmethod = 403 and opcdefault`).
- 5.5 by a schema: `pg_catalog` holds 124 indexes and `pg_toast` 40 in a new database (more with each TOAST table), `information_schema` none
  (`select c.relnamespace, count(*) from pg_index i join pg_class c on c.oid = i.indexrelid group by 1`). PostgreSQL's own indexes have its oids
  (`pg_class_oid_index` 2662), and their sizes and scans are its files' (32768 and 353 in one run).
- 5.6: seven rows, `oid` twice, `amname`, `amhandler` (`regproc`), `amtype`: `2 heap heap_tableam_handler t`, `403 btree bthandler i`, `405 hash`,
  `783 gist`, `2742 gin`, `3580 brin`, `4000 spgist` (`select oid, amname, amhandler, amtype from pg_am order by oid`).
- 10.3: `pg_get_indexdef(oid)`, not pretty: `CREATE UNIQUE INDEX t_pkey ON public.t USING btree (a)`, `CREATE INDEX t_bf ON public.t USING btree (b,
  f) WHERE f`; a null for an oid that is no index's (a table's, 0).
- 7.2: 11 columns (`data_type` a `regtype`, the values `int8`), a row for the sequence of the schema and name, else none. An identity column's or a
  `serial`'s sequence is of the column's type: `integer` to 2147483647, `smallint` to 32767, `bigint` to 9223372036854775807; start and least value
  1, increment 1, `cycle` false, `cache_size` 1, `sequenceowner` `postgres`; `last_value` null until it has given a value, then the last given.
  `create sequence s5 start 5` gives `start_value` 5 and `min_value` 1; `minvalue 3 maxvalue 99` gives 3, 3, 99. A new database has no sequence
  outside `public` (`select sequencename, data_type, start_value, min_value, max_value, last_value from pg_sequences`).

**2. The indexes: 5.5 and 10.3 (choice).** A table's indexes are those psql's `\d` prints (6eg 2): its key's, named `table_pkey`, then each index of
the tree on it (a unique constraint's and each made by CREATE INDEX, with its columns, whether unique, and the column of its condition). Each has the
engine's oid, 4,100,000,000 plus a number: a key's its table's number, any other its own (from the tables' numbers, 6bo), past the branches' (6ef 1).
6fc's `conindid` is the same oid: a key's and a unique constraint's index, a reference's the key it references. The values are 1's but four, which
DBeaver reads past:
- the oids;
- `indpred` null: the engine keeps no node tree (`pred_expr`, which DBeaver reads, is PostgreSQL's text, the condition's column);
- `index_rel_size` and `index_num_scans` null, which DBeaver reads as 0: the engine's pages hold every table's rows together and it counts no scan
  (a choice, beside the sizes' refusal, 6: refusing 5.5 for them would refuse a table's indexes whole, and DBeaver sends them always);
- the order of a table's indexes is its name's and the indexes', as PostgreSQL's.
A column of a type btree is not given here (`json`) is refused `catalog-function`, and so is an index kept as one was before indexes were built (6bo:
a name and no columns). 10.3 is `CREATE [UNIQUE] INDEX name ON public.table USING btree (columns)[ WHERE column]`, names quoted as `quote_ident` quotes
them; an oid no index of the branch's has answers a null. 5.5 and 10.3 of an oid below 16384 are PostgreSQL's own relations' and indexes'
(`catalog-system`); another oid that is no table's of the branch: no row (10.3: a null), `catalog-temporary` while a temporary table is held. 5.5 by a
schema: `public` every table's, by table and name; `pg_catalog` and `pg_toast` `catalog-system`; `information_schema`, a null and another oid no row,
`catalog-temporary` while a temporary table is held. The relations and constraints must be named as PostgreSQL would have named them (6ee 5, 6eg 4),
else `catalog-system`.

**3. The access methods: 5.6 (choice).** PostgreSQL's seven rows, as 6ee 2's `pg_am` answers psql: the engine has one way to keep a table and one to
index it, and DBeaver looks up 5.5's `relam` among them.

**4. The sequences: 7.2 (choice).** `public`'s sequence of the name: one the schema made (6ad, 6dn) is a `bigint`'s, its least value its start, its
greatest the one said or 9223372036854775807; an identity column's or a `serial`'s (6y, 6ej: `table_column_seq`) is of its column's type, from 1. The
rest is 1's, `sequenceowner` `postgres` (the engine has no owner). `last_value` null if its counter is at its start, else the value before the counter.
A sequence the schema made whose counter is not its least value is refused `catalog-column`: it has given values, or was made with a start above its
least (`start 5`), and the engine does not keep its start. Another schema: no row, `catalog-temporary` while a temporary table is held (its
`pg_temp_N` may hold one); a null no row.

**5. Binary (choice).** pgJDBC asks none of 5.5's, 5.6's, 10.3's or 7.2's columns in binary but `int2`, `int8` and `text` (6fb 4), which are answered
so. `int2vector` and `oidvector` asked in binary, which pgJDBC does not, are refused `binary-format` (a column with a value): the engine writes
neither so. `regtype` is new among the room's types, 4 bytes, written as its name.

**6. The sizes (choice).** 1.15, 4.2, 9.3, and `pg_relation_size` or `pg_total_relation_size` anywhere, stay refused `catalog-size`. A branch is
one copy-on-write B+tree shared by every table, index, history entry and out-of-line part (D-M3-8; 6bo; 6dh): no page belongs to one table, so a
table's or an index's bytes on disk cannot be computed, only estimated, and the engine gives no estimate as PostgreSQL's number (6en 4, 6fb 5).

**Answered and refused, statement by statement (PostgreSQL 16.15 answering each):**

| | DBeaver's statement (its source) | The server |
|---|---|---|
| 5.5 | a table's indexes (`PostgreSchema.java:1256`) | as PostgreSQL but the oids, `indpred`, `index_rel_size` and `index_num_scans` null (2); PostgreSQL's own relations `catalog-system`; another oid no row, `catalog-temporary` while a temporary table is held; `binary-format` with its vectors binary |
| 5.5 by a schema | a schema's indexes (the same) | `public`: as 5.5; `pg_catalog`, `pg_toast` `catalog-system`; `information_schema`, another oid no row, `catalog-temporary` while a temporary table is held |
| 5.6 | the access methods (`PostgreDatabase.java:1170`) | as PostgreSQL |
| 10.3 | an index's definition (`PostgreIndex.java:286`) | as PostgreSQL; PostgreSQL's own `catalog-system`; an oid none of the branch's a null, `catalog-temporary` while a temporary table is held |
| 7.2 | a sequence's properties (`PostgreSequence.java:172`) | as PostgreSQL; a made sequence that has given a value or starts above its least `catalog-column`; another schema no row, `catalog-temporary` while a temporary table is held |
| 1.15, 4.2, 9.3 | the sizes | `catalog-size`, by choice (6) |

**Where.**
- New: `src/dbvidx.cho` (5.5, 5.6, 10.3: the texts, the indexes' rows, oids and definitions), `src/dbvseq.cho` (7.2's row).
- Changed: `src/dbeaver.cho` (the five texts, their parameters, read before the table is begun), `src/dbvcons.cho` (`conindid`), `src/row.cho`,
  `src/answer.cho`, `src/isch.cho`, `src/wire.cho` (the room's `regtype`; `oidvector` in binary refused); `tests/engine_dbeaver.py`,
  `tests/clients/dbeaver.sql`, `tests/clients/dbeaver16.json`; every build line holds the new files (`scripts/check.sh`, `tests/authority.sh`,
  `tests/mutants.py`).

**Measured.**
1. `PG_E2E_PORT=5991 python3 tests/engine_dbeaver.py build/engine build/enginecheck`, run by `scripts/check.sh`: **52 answers held to 16.15's**
   (6fd's, among the 190 it prints: the four statements and 5.5 by a schema, each described; 5.5 of each table, of a sequence and an identity's
   sequence, respaced, with its value in text, as pgJDBC asks it in binary, of a null and of an oid that is nothing's; 5.5 by a schema of `public`,
   `information_schema`, a null and an oid that is nothing's; 5.6 respaced and by a Query; 10.3 of 11 of the 12 indexes of `public`, of a table, a
   null and an oid that is nothing's; 7.2 of each of six sequences, of a name that is none, a null, `pg_catalog`, in binary as pgJDBC asks it, and of
   an identity's sequence that has given two), **11 refused with their tags** (5.5 of `pg_class`, 5.5 by a schema of `pg_catalog` and `pg_toast`,
   10.3 of `pg_class`'s index `catalog-system`; 5.5 with every column binary and with its two `oidvector`s binary `binary-format`; 7.2 of a
   sequence that has given one `catalog-column`; 5.5, 5.5 by a schema, 10.3 and 7.2 of an oid or schema that is nothing's while a temporary table
   is held `catalog-temporary`), PostgreSQL answering each. 6fc's `conindid` is held to PostgreSQL's, each index's oid written as its name on both sides.
2. `tests/engine_pgcat.py`, `tests/engine_jdbcmeta.py`: as before.

**Mutants.**
- **This slice's 54, all killed** (`dbeaver:`, each a server held to `tests/engine_dbeaver.py`), among the 226 of `PG_E2E_PORT=5991
  MUTANT_FILES=src/dbvidx.cho,src/dbvseq.cho,src/dbeaver.cho,src/dbvcons.cho,src/row.cho,src/answer.cho,src/isch.cho,src/wire.cho python3
  tests/mutants.py wire $CANCHO`, all killed.
- The older mutants of the changed files, run again: the other 172 of those (6fa's to 6fc's among them, and `src/wire.cho`'s held to
  `tests/engine_wire.py`); `MUTANT_FILES=src/row.cho,src/answer.cho,src/isch.cho ... engine`, 75, all killed. The older mutants' texts are kept.

**Open.**
- The sizes (1.15, 4.2, 9.3, `pg_relation_size`, `pg_total_relation_size`) are not open: they stay refused `catalog-size` by choice (6); 5.5's
  `index_rel_size` and `index_num_scans` are null (2).
- A sequence the schema made with a start above its least value, or that has given values: refused (4), as the engine does not keep its start.
- Indexes on expressions, descending or with included columns, and methods other than btree: the engine builds none.
- An index has no row of `pg_class` and no columns of `pg_attribute` (6ef 1).
- Views (6.2) and languages (8.x); a schema's functions and aggregates are 6fe's, roles and tablespaces (9.1, 9.2) 6ff's.
- pgJDBC's simple-protocol mode writes the oids into the texts: they are not recognised, and are refused as before (6ee).
- DBeaver itself, run against the server: what it shows, and what differs from PostgreSQL 16.15, are 6fe's.
- PostgreSQL 18.7's answers: CI runs the same test against it; not run here.

## 6fe. DBeaver run

**What.** DBeaver itself, run against the server: its navigator browsed as a user browses it, every statement it sent recorded, and the same browse
done against PostgreSQL 16.15 with the same invented schema. 6fa to 6fd answered the statements read from DBeaver's source; this slice runs the program,
lists what it shows and what differs, and answers the differences that are small: a schema's columns (5.1 by a schema), its data types, functions
and aggregates, the database's collations, event triggers, publications and subscriptions, a row limit on an `Execute`, and a table named with its
schema (`public.t`) where a query reads it. The rest is listed under Open. R1 to R7 are the ids `tests/clients/dbeaver.sql` gives the new statements.

**1. How DBeaver was run (measured).** DBeaver Community 26.3.0 for Linux x86-64 (`dbeaver-ce-26.3.0-linux-x86_64.tar.gz`, the latest release tag of
github.com/dbeaver/dbeaver, `git ls-remote --tags`; its PostgreSQL plugin `org.jkiss.dbeaver.ext.postgresql_2.1.265`, where 6fa's source, commit
1627234, is 2.1.267), its own Java, the GUI under `Xvfb :77 -screen 0 1600x1000x24`, driven by `xdotool` (clicks and keys) and photographed with
ImageMagick's `import -window root`. Its driver is pgJDBC 42.7.15 (`postgresql-42.7.15.jar`, set as the PostgreSQL driver's one library: the
download from Maven Central was refused, 429). Two connections of its default settings, `sslmode=disable`, user `postgres`, database `main`: one to
a throwaway PostgreSQL 16.15 (`sh scripts/pg_throwaway.sh start 5996`), one to `build/engine e.db 6102` (no key); each through a proxy that logs every
message (Parse, Bind, Execute, RowDescription, CommandComplete, ErrorResponse) as a line of JSON. Both databases hold `tests/engine_dbeaver.py`'s
schema (`DDL`) and a few rows. On each: connect; expand the database, Schemas, `public`, Tables; expand `pair` (Columns, Constraints, Foreign Keys,
Indexes, References, Triggers, Rules, Policies); open `pair`, `depot` and `crate` (Properties, DDL, Data); Sequences, open `ranged` and `depot_id_seq`;
Views, Materialized Views, Foreign Tables, Indexes, Functions, Aggregate functions, Data types, Table dependencies; the database's Extensions,
Event triggers, Publications, Subscriptions; Roles and Tablespaces. Nothing of the run is kept in the repository but what the tests below hold.

**2. What DBeaver shows as on PostgreSQL (measured: the run, the two logs compared).** The connect (1.1 to 1.13, 6fa); the databases, `main`, its
schemas and `public`'s folders; Tables (seven) and Sequences (six), without the size columns (4.2 refused `catalog-size`, by choice, 6fd 6: no
dialog); Views, Materialized Views and Foreign Tables empty; `pair`'s Columns, Constraints (`pair_c_key`, `pair_pkey`, `pos`), Foreign Keys
(`pair_d_fkey`, `pair_e_fkey`), Indexes, References, Triggers, Rules and Policies; its DDL, character for character; a sequence's editor and DDL,
but its oid (the engine's); its owner, `postgres` as on PostgreSQL, once the roles are answered (6ff).

**3. What differed (measured: the run's logs; each statement then sent alone to both, as below).** Each was refused where PostgreSQL 16.15 answers:
| | DBeaver's statement (its source, commit 1627234) | PostgreSQL 16.15 | Before | Now |
|---|---|---|---|---|
| 5.1 by a schema | the columns of every relation of a schema, for the Indexes folder (`PostgreSchema.java:1012`) | 122 rows for `public` | `catalog-relation`, a dialog | answered (4) |
| R1 | a schema's data types (`PostgreDataTypeCache.java:200`, 1.12 with `AND t.typnamespace=$1`) | 185 rows for `pg_catalog`, 10 for `information_schema`, none for `public` | `catalog-relation`, a dialog | answered (5) |
| R2 | a schema's functions (`PostgreSchema.java:1386`) | 3286 for `pg_catalog`, 11 for `information_schema`, none for `public` | `catalog-relation`, a dialog | answered (5) |
| R3 | a schema's aggregates (`PostgreSchema.java:818`) | 157 for `pg_catalog`, none for the others | `catalog-relation`, a dialog | answered (5) |
| R4 | the collations (`PostgreDatabase.java:1208`), for a table's properties | 858 rows (the libc and ICU locales of the machine; four made by every `initdb`) | `catalog-relation`, sent again about seven times a second while the properties are shown | answered (6) |
| R5, R6, R7 | event triggers, publications, subscriptions of the database (`PostgreDatabase.java:1326`, `:1367`, `:1399`) | none | `catalog-relation`, a dialog | answered (6) |
| 9.4 | a table's data (`SELECT p.* FROM public.pair AS p`, `ResultSetViewer`) with pgJDBC's `maxRows` of 200 as the `Execute`'s row limit | the rows | `row-limit` (and without the limit, `unknown-construct`: `public.pair`), a dialog | answered (7, 8) |
| extensions | the extensions (`PostgreDatabase.java`, `ExtensionCache`) | one, `plpgsql` | `catalog-relation`, a dialog | answered (6ff) |
| dependencies | a table's dependencies (`pg_depend`, the Dependencies tab) | 9 rows for `pair` | `catalog-relation`, a dialog | as before (6ff: Open) |
| 9.1, 9.2 | roles and tablespaces, for a table's or sequence's properties and its Permissions tab | `postgres` and its roles; two tablespaces | `catalog-relation`, a dialog | answered (6ff) |
| pgJDBC's types | pgJDBC's own `TypeInfoCache` (`pg_type_is_visible`, `typinput = 'array_in'::regproc`) for an oid it has not cached (1034 `aclitem[]`, 22, 30) | a row | `catalog-relation`, no dialog | as before: Open |
| DBeaver's types | DBeaver's `pg_type` by oid and by name, for the types of the system columns (`tid`, `xid`, `cid`, `oid`: 26 to 29) and `varchar` | a row | `catalog-relation`, no dialog | as before: Open |
| 1.15, 4.2 | the sizes | numbers | `catalog-size` | as before, by choice (6fd 6) |

**4. 5.1 by a schema (choice).** 5.1's text with `c.relnamespace=$1` for `c.oid=$1`: for `public` the rows of 5.1 (6fc) of each relation 4.1 lists
(each table, sequence and identity column's sequence), ordered by `attnum` as the text orders them. Among rows of one `attnum` (every relation's
`tableoid`, for one) PostgreSQL's order is its plan's, which the text does not fix: the engine's is the tree's (the test orders both). PostgreSQL's
own schemas (`pg_catalog`, `pg_toast`, `information_schema`) `catalog-system`; a null and another oid no row, `catalog-temporary` while a temporary
table is held; the relations named as PostgreSQL would have named them (6ee 5), else `catalog-system`, as 4.1.

**5. Data types, functions and aggregates by a schema (choice).** The engine has no type, function or aggregate of its own: `public` has none, as
PostgreSQL's new database. R1 of `pg_catalog` is 1.12's eight rows (6fa 2: the types a column of the engine can be declared with), of
`information_schema` (its five domains and their arrays) `catalog-system`; R2 of `pg_catalog` and `information_schema`, R3 of `pg_catalog`
`catalog-system`. Any other oid, a null, `pg_toast`: no row (a temporary table's schema holds no type the text keeps, no function and no aggregate).

**6. Collations, event triggers, publications, subscriptions (choice).** R4 answers the four collations every PostgreSQL 16.15 `initdb` makes,
whatever the machine: `default` (100, provider `d`), `C` (950), `POSIX` (951), `ucs_basic` (962, encoding 6), with PostgreSQL's values (measured:
`select oid, * from pg_collation where collprovider <> 'i' order by oid` on the throwaway); the machine's locales (`C.utf8`, 12344 here) and ICU's
are not. R5 to R7: none, the engine has no event trigger, publication or subscription.

**7. A row limit (choice; measured).** `Execute` with a row limit N (pgJDBC sends its `maxRows`, and asyncpg's `fetchrow` 1) on a statement that answers
rows now answers as PostgreSQL 16.15 does (measured on the throwaway by a client of the extended protocol): if it has N rows or more, the first N and
`PortalSuspended` (`s`) for `CommandComplete`; fewer, the rows and `CommandComplete`. An `insert`, `update` or `delete` with `returning` runs whole
and answers its first N rows and `PortalSuspended`; one without runs whole, the limit meaning nothing (6et 4). The difference: PostgreSQL continues
a suspended portal at the next `Execute`; the engine keeps no portal open and refuses that `Execute` `row-limit`. A statement of a form that may
answer rows that writes (`with ... insert` without `returning`), given a limit, is refused `row-limit` as before, as it would run whole.

**8. A table named with its schema (choice).** `public.t` where a table is read (after `FROM`, `JOIN`, or a comma among `FROM`'s tables) is read as
`t`: `public` is the engine's one schema (6ee 2), and a temporary table of the name does not hide it, as PostgreSQL's `public.t` (6dt 4). Where it
is written (`insert into public.t`, `update public.t`) and as a column's qualifier (`public.t.c`) it is read the same way (6ff 4).

**Where.** New: `src/dbvfold.cho` (the texts of 5.1 by a schema and R1 to R7, their columns and rows, and the oids of `public`'s relations). Changed: `src/dbeaver.cho`
(the new texts recognised and answered), `src/serve.cho` and `src/layout.cho` (the row
limit), `src/front.cho` (`public.t`); `tests/engine_dbeaver.py`, `tests/clients/dbeaver.sql`, `tests/clients/dbeaver16.json`, `tests/engine_wire.py`,
`tests/engine_drivers.py`, `tests/engine_sibling.py`, `tests/mutants.py`; every build line holds the new file.

**Measured.**
1. `PG_E2E_PORT=5996 python3 tests/engine_dbeaver.py build/engine build/enginecheck`: 241 answers of the server held to PostgreSQL 16.15's
   (DBeaver's 37 statements answered, 13 of its connect and 24 of its navigator and of a table opened, R1 to R7 and 5.1 by a schema among them, and
   204 beside them: respaced, Described, in binary, by a Query, of each schema, 9.4 with row limits of 200, 2 and 3, a `returning` and a `delete` with
   a limit); 49 refused with their tags (5.1 by a schema of `pg_catalog`, `pg_toast` and `information_schema`, R1 of `information_schema`, R2 of
   `pg_catalog` and `information_schema`, R3 of `pg_catalog` `catalog-system`; a second `Execute` of a suspended portal and a `with ... insert` with a
   limit `row-limit`, PostgreSQL answering both). 5.1 by a schema is compared ordered by `attnum` and relation, the server's own order checked
   non-decreasing in `attnum`; R1 to the eight types of 1.12, R4 to the four collations of 6. `tests/clients/dbeaver16.json` re-recorded with
   `--record` against the throwaway: 280 answers, none of the earlier ones changed.
2. `PG_E2E_PORT=5996 python3 tests/engine_drivers.py build/engine build/enginecheck`: a row limit of 2, 100 and 3 on a `select`, of 1 on an
   `insert ... returning` and a `delete ... returning`, and the rows left after each, the same messages as PostgreSQL 16.15's, `PortalSuspended`
   where its are; asyncpg 0.32.0's `fetchrow` and `fetchval` answered as on PostgreSQL. `tests/engine_wire.py`: two `Execute`s of a portal with a
   limit of 2, the second refused `row-limit` (`12DDsEZ`).
3. PostgreSQL 16.15's numbers in 3, by hand on the throwaway: `select count(*) from pg_type where typnamespace = N` (185 for 11, 0 for 2200 and 99,
   10 for 13256), the same of `pg_proc` (3286, 0, 0, 11) and of `pg_proc where prokind = 'a'` (157, 0, 0, 0), `pg_event_trigger`,
   `pg_publication` and `pg_subscription` (0), `select collprovider, count(*) from pg_collation group by 1` (853 `i`, 4 `c`, 1 `d`).
4. DBeaver run again against the server built with this slice (1): the Indexes folder lists the schema's indexes; Functions, Aggregate functions,
   Data types, Event triggers, Publications and Subscriptions are empty, without a dialog; a table's properties ask the collations once (4 rows);
   `depot`'s Data tab shows its 2 rows (`SELECT d.* FROM public.depot AS d`, `SELECT 2`). A table's properties, which ask the roles and
   tablespaces, are 6ff's.
5. Mutants: 40 new (`dbeaver:`, held to `tests/engine_dbeaver.py`; 25 of `src/dbvfold.cho`, 6 of `src/dbeaver.cho`, 6 of `src/serve.cho`, 3 of
   `src/front.cho`), all killed; with the older ones of the files changed, `PG_E2E_PORT=5996 MUTANT_FILES=src/dbvfold.cho,src/dbeaver.cho,src/front.cho,src/messages.cho
   python3 tests/mutants.py wire $CANCHO` 111 of 111 killed, `MUTANT_FILES=src/serve.cho` 204 of 204, and `MUTANT_FILES=src/front.cho ... engine` 18 of
   18, `sib: public.N is the temporary table` killed by `tests/engine_sibling.py`'s `insert into public.hid` and `update public.hid` while a temporary
   `hid` is held (6dr), as reading `public.hid` now takes 8's way.

**Open.** The extensions, roles and tablespaces, and `public.t` written, are answered by 6ff; what is still open is 6ff's Open list.

## 6ff. DBeaver's table properties and data editor

**What.** The two things 6fe's run of DBeaver found that a user meets at once: a table's Properties showed an error dialog, because the roles and
tablespaces it asks (9.1, 9.2 of the survey) were refused `catalog-relation`; and the data editor's writes (`insert`, `update` and `delete` into
`public.t`) were refused `unknown-construct`. Both are answered as PostgreSQL 16.15 answers them, and the database's extensions with them. DBeaver
was run again, a cell edited, a row added and a row deleted, against the server and PostgreSQL 16.15 alike.

**1. How DBeaver was run (measured).** As 6fe 1: DBeaver Community 26.3.0 and pgJDBC 42.7.15, under `Xvfb :78 -screen 0 1600x1000x24`, driven by
`xdotool`, photographed with `import -window root`; one connection to a throwaway PostgreSQL 16.15 (`sh scripts/pg_throwaway.sh start 6001`, a
database `main`), one to `build/engine e.db 6010`, each through a proxy logging every message as JSON. Both hold `tests/engine_dbeaver.py`'s schema
(`DDL`) and two rows of `depot`. On each: `depot`'s Data tab, the `label` of its first row edited and saved; a row added, its `label` typed, saved;
that row deleted, saved; then its Properties, Permissions and Dependencies tabs; the database's Extensions, Storage and Roles folders; the sequence
`ranged` opened.

**2. What DBeaver sends, and what it shows (measured: the two logs compared, message by message).** The same statements, Parse for Parse, to both:

| | DBeaver's statement (as pgJDBC sends it) | parameters | PostgreSQL 16.15 | the server |
|---|---|---|---|---|
| a cell saved | `UPDATE public.depot SET "label"=$1 WHERE id=$2`, then `SELECT d.* FROM public.depot AS d WHERE id = 1` | `varchar` in text, `int8` in binary | `UPDATE 1`, `SELECT 1` | the same |
| a row added and saved | `INSERT INTO public.depot ("label") VALUES ($1) RETURNING *`, then the row read again | `varchar` | `INSERT 0 1` and the row (`id` 3, `qty` 0) | the same |
| a row deleted and saved | `DELETE FROM public.depot WHERE id=$1` | `int8` in binary | `DELETE 1` | the same |
| a table's Properties | 9.1 `SELECT a.oid,a.*,pd.description FROM pg_catalog.pg_roles a left join pg_catalog.pg_shdescription pd on a.oid = pd.objoid ORDER BY a.rolname`; 9.2 `SELECT t.oid,t.*,pg_tablespace_location(t.oid) loc FROM pg_catalog.pg_tablespace t ORDER BY t.oid`; R4 | none | 15 rows, 2 rows | the same; before, `catalog-relation` and a dialog |
| the Extensions folder | R8, `pg_extension` beside its configuration tables (`PostgreDatabase.java:1424`) | none | one row, `plpgsql` | the same; before, `catalog-relation` and a dialog |
| the Dependencies tab | R9, `pg_depend` and twenty joins (`PostgreDependency.java:303`) | `int8` | 8 rows for `depot` (its columns, its key, two references to it, its sequence, its TOAST table, its type) | `catalog-relation`, a dialog (Open) |

`RETURNING *` is pgJDBC's: DBeaver asks the generated keys, and pgJDBC appends it (read: the string `RETURNING ` of pgJDBC 42.7.15's
`org/postgresql/core/Parser.class`). DBeaver then shows on the server what it shows on PostgreSQL: the edited value and "Updated: 1", the added
row with its `id` and `qty`, the row gone; a table's Properties without a dialog, its owner `postgres` and tablespace `pg_default`; the
Permissions tab's Roles; a sequence's owner `postgres` (6fe showed N/A: the same cause, the roles); the Roles folder's 15 roles and DBeaver's own
`public` (which it adds, `PostgreDatabase.java:1142`); the Extensions folder's `plpgsql`; Storage's tablespaces. The other statements refused in the
run are those 6fe lists as Open (pgJDBC's and DBeaver's `pg_type` by oid or name; the sizes).

**3. Roles, tablespaces and extensions (choice; measured).** The engine has no role, tablespace or extension of its own. 9.1 answers the 15 roles of
a cluster made by `initdb -U postgres`, as `\du` does (6ek 3, `src/pglists.cho` `roles`): `postgres` (oid 10), the superuser that owns every relation
and branch (6ee), and the 14 predefined roles, each with PostgreSQL 16.15's oid, inheriting and nothing more; every role with no connection limit, the
password `********`, no expiry, no settings, no description (`pg_shdescription` holds only the three databases' comments of a new cluster), the
same whatever user a client logs in as (measured: `select oid, * from pg_roles` and `select objoid, classoid::regclass from pg_shdescription` on the
throwaway). 9.2: `pg_default` (1663) and `pg_global` (1664), owned by `postgres`, no ACL, no options, a location of `''` (measured:
`select oid, pg_tablespace_location(oid) is null from pg_tablespace`: false). R8: `plpgsql` (13608, as `\dx`, 6ek), owned by `postgres`, in
`pg_catalog`, not relocatable, version 1.0, no configuration tables. Each is recognised whole by its text (`src/dbvfold.cho`, statements 36 to 38 of
`src/dbeaver.cho`), white space made one space, and answered from a table of the room; by a Query, Described, and in binary as pgJDBC asks.

**4. `public.t` written (choice).** `public.N` after `UPDATE`, after `INSERT INTO` (a columns' list after it or none), and `public.N.C`, a column's
qualifier, are written `N` and `N.C` before the statement is prepared (`src/front.cho` `schema_named`), as 6fe 8 writes `public.N` where a table is
read: `public` is the engine's one schema (6ee 2). `DELETE FROM public.N` was read so already (`FROM`). While the connection holds a temporary table
of the name, 6dr's rule writes it, as before: `public.N` is the permanent table wherever it stands. `public.f(...)` and `public.N.C.D` are left as
they were.

**5. A result's table oid (choice).** Left 0. With a table's oid in the RowDescription, pgJDBC's `fetchFieldMetaData` asks the result's columns by a
text of its own, `pg_attribute` joined to a `VALUES` list of the oids and column numbers, which the engine does not answer; and the engine does not
know, for an item of a result, the table and column it comes from. A table's Data tab does not need it: DBeaver edits the rows of the table it
opened (2). Open.

**Where.** Changed: `src/dbvfold.cho` (the three texts, their columns and rows), `src/dbeaver.cho` (their rows read), `src/pglists.cho` (`roles`
public), `src/front.cho` (`schema_named`); `tests/engine_dbeaver.py`, `tests/clients/dbeaver.sql` (9.1, 9.2, R8, R9), `tests/clients/dbeaver16.json`,
`tests/engine_sibling.py`, `tests/mutants.py`.

**Measured.**
1. `PG_E2E_PORT=6001 python3 tests/engine_dbeaver.py build/engine build/enginecheck`: 275 answers of the server held to PostgreSQL 16.15's (40 of
   DBeaver's statements answered, 9.1, 9.2 and R8 among them, each also respaced, Described, by a Query and in binary as pgJDBC asks; DBeaver's
   insert, update and delete of `depot` with the row read after each; `public.depot.qty` in a `set`, a `where` and a `returning`; an `insert into
   public.t` with its columns and without; the same writes and `public.t.c` on a connection holding a temporary table `depot`, which write the
   permanent table, and that temporary table's row); 50 refused with their tags, R9 among them (`catalog-relation`, PostgreSQL answering).
   `tests/clients/dbeaver16.json` re-recorded with `--record` against the throwaway: 315 answers, none of the earlier 280 changed.
2. `PG_E2E_PORT=6001 ENGINE_CHECK_ONLY=sibling python3 tests/engine_check.py build/enginecheck`: `update public.hid ... where public.hid.id = 2`
   while a temporary `hid` is held, as PostgreSQL 16.15.
3. DBeaver run against the server built with this slice (1, 2): the three writes and the reads after them, message for message as on PostgreSQL;
   no dialog but the Dependencies tab's.
4. Mutants: 21 new (`dbeaver:`, held to `tests/engine_dbeaver.py`; 17 of `src/dbvfold.cho`, 1 of `src/dbeaver.cho`, 3 of `src/front.cho`), all
   killed; the older ones of the files changed, as section 6fe's measure 5 runs them, all killed: `MUTANT_FILES=src/dbvfold.cho,src/dbeaver.cho,src/front.cho,src/pglists.cho
   python3 tests/mutants.py wire $CANCHO` (112 mutants, the 21 new among them, 0 not killed) and `MUTANT_FILES=src/front.cho,src/pglists.cho
   python3 tests/mutants.py engine $CANCHO` (105 mutants, 0 not killed).

**Open.**
- A table's dependencies (R9, `pg_depend`): refused `catalog-relation`, a dialog on the Dependencies tab. PostgreSQL's rows name the table's TOAST
  table, its row type and its constraints' and defaults' oids, which the engine does not keep.
- A result's table oid (5): 0, so DBeaver's SQL editor does not offer to edit a query's rows as PostgreSQL's.
- pgJDBC's `TypeInfoCache` and DBeaver's `pg_type` by oid or name for a type not among 1.12's rows (6fe 3): refused, silently.
- A suspended portal is not continued (6fe 7); a named portal is refused `named-portal` (6am).
- An explicit value into a `serial` or `bigserial` column is refused `engine-unsupported` (as before this slice); DBeaver's editor leaves it to
  its default.
- The sizes stay refused `catalog-size` by choice (6fd 6).
- PostgreSQL 18.7's answers: CI runs the same test against it; not run here.

## 6fg. A narrowed engine: `main` narrows the filesystem and the network, then calls `run`

**What.** The server is `enginerun.run` (`src/enginerun.cho`), and a program's `main` gives it its capabilities, generic over their bounds, with the
seeds it drew. Two programs are built from it: `build/engine` (`proxy/engine.cho`), whose `main` lends the whole filesystem and every port as before,
and `build/enginenarrow` (`proxy/enginenarrow.cho`), whose `main` narrows the filesystem to `/tmp/cancho-db-narrowed`, `/dev/urandom` and `/dev/null`
and the network to port 6079. For running the server as a program on cancho-os, where a person approves a program's row before it runs and the
kernel refuses one that names every port or the whole disk (alpibrusl/cancho-os#203, its `docs/db.md` section 3c, option A, the owner's choice;
read from issue #155, not from that repository).

**1. Before (measured).** `cancho authority --std --output json` of the server's sources at `8b7ea80` (the files `scripts/check.sh` builds
`build/engine` with): `"bounded": false`, `"unbounded_by": ["net_in(\"\")"]`, and the labels `fs_read("")`, `fs_write("")` and `net_in("")` beside
the eleven of no argument (`args`, `clock`, `conn_accept`, `conn_read`, `conn_write`, `dir_read`, `err_write`, `file_read`, `file_write`, `heap`,
`poll`). The compiler of `cancho.toml` (0.1.4) marks `fs_read("")` and `fs_write("")` `bounded`, and only the network unbounded.

**2. What the language takes (measured, with programs of about twenty lines, `cancho check` and `cancho authority`, 0.1.4).**
- `narrow` takes a literal only: `narrow(fs, d)` with `var d = "/tmp/x"`, and `narrow(fs, arg(a, 1))`, are refused ("the target must be ... spelled
  as a literal so it can be checked where it is written"). So a `main` whose operator names the directory and the port on its command line cannot
  narrow to them, and `build/engine`, whose tests start it on a free port in a temporary directory, keeps the whole filesystem and every port.
- A function may be generic over the capability it is lent: `fn up[N, &n](net: &n N, port: int) -> [net_in] int` calls `tcp_listen(net, ...)`, and
  lent a `Net` narrowed to `"6071"` it listens on 6071 and traps (`SIGILL`, status 132) on 6072; the report says `net_in("6071")` and nothing
  else. Its row must name the label bare: `[net_in("")]` adds an unbounded `net_in("")` to the report, `[net_in(N)]` is refused `type-mismatch`,
  `[]` is refused `effect-not-declared`. So for `Fs` (`open_new`, `open_rw`, `fs_covers`: the report says `fs_read` and `fs_write` of the
  narrowed directory; a path outside it is answered false by `fs_covers`).
- A call from a generic function to another generic function loses the callee's labels from the caller's row: `mid[N, &n](net: &n N, ...)`
  calling `up` above is refused `effect-declared-not-performed` when it declares `[net_in]` and accepted when it declares `[]`. The report is
  right either way (it unions what each instance performs: `net_in("6071")`); the row check is not. **Open:** this is the compiler's to answer.
  Neither the generic capability nor this loss is written in the compiler's documents or held by its fixtures: measured on 0.1.4 only.

**3. The shape (choice).**
- `pub fn run[F, N, ...](heap, io, fs: &F, net: &N, clk, args, salt, tls_seed, nothing: File, here: Dir)` does what `main` and `listen_on` did:
  the command line (unchanged), the paths asked of `fs` (6eo), the key and root files, the page file, the list of revoked tokens, the
  certificate's directory, the load and the listener. Every operation on `fs` and `net` is in `run` itself, and the functions it calls take
  handles (`hex_of` a `File`, `loaded` the pager, `serving` the `Listener`), so that, by 2's third point, every row in the file is checked
  exactly; `run`'s row names `fs_read`, `fs_write` and `net_in` bare.
- The seeds are `run`'s parameters, 32 bytes each: `salt` (6ag) and `tls_seed` (6bq). `build/engine`'s `main` reads 64 bytes of `/dev/urandom` and
  gives both, or none (then there is no server, status 3, or with `tls=` status 2, as before). A board's `main` draws them from its generator.
- `nothing` (read as the list of revoked tokens when none is named) and `here` (given to the server in place of the certificate's directory
  without `tls=`, never read) are handles `main` opens: `run` cannot open `/dev/null` or `.` through an `Fs` that does not cover them.
  `build/engine` opens `/dev/null` and `.`, as before; `build/enginenarrow` opens `/dev/null` through its own child and its directory.
- The order of a start is the one before: paths, key, root, page file, seeds, revoked list, certificate, load, listener. A page file that is not a
  database is status 5 whatever the port.
- `build/enginenarrow` refuses a PORT that is not `6079` (`narrowed-port`, status 2) before anything is opened, since listening on another is
  the language's trap; a path outside its directory is refused `path-unusable` (status 2, by `fs_covers`, 6eo), and a missing directory
  `narrowed-directory` (status 3). Its directory is under `/tmp` so that the gate can run it; a program for another machine writes its own `main`
  with its own two literals.

**4. After (measured).** `sh tests/authority.sh` (a stage of `scripts/check.sh`): `build/engine`'s report is the same as in 1 (unnarrowed: its
operator names the files and the port). `build/enginenarrow`'s, `cancho authority --std --output json` of `proxy/enginenarrow.cho` and the same
sources: `"bounded": true`, `"unbounded_by": []`, and the labels `fs_read("/dev/null")`, `fs_read("/dev/urandom")`,
`fs_read("/tmp/cancho-db-narrowed")`, `fs_write("/tmp/cancho-db-narrowed")` and `net_in("6079")` beside the same eleven. The test holds it to
exactly that list, and holds the check to two programs it must refuse, made from `proxy/enginenarrow.cho` by `sed`: its `main` narrowing to
`/tmp` (the list differs) and lending the unnarrowed network (`net_in("")`, unbounded); both are refused.

**5. Tests (measured).** Every existing test of the server runs `build/engine` unchanged and passes (`scripts/check.sh checks`);
`tests/engine_wire.py` gains one check, that a REVOKEDFILE named which cannot be opened is no server (status 3), which no test held before.
`python3 tests/engine_narrow.py build/enginenarrow build/enginecheck` (a stage of `scripts/check.sh`): five ports refused `narrowed-port` with status
2, not a signal; the missing directory `narrowed-directory`, status 3; a page file, KEYFILE, ROOTFILE, REVOKEDFILE and `tls=` outside the
directory (and `/tmp/cancho-db-narrowedx/...`, beside its name) refused `path-unusable`, status 2, and nothing made; inside, the server starts with
a KEYFILE beneath the directory, makes a table, writes and reads two rows, and after a restart on the same file counts them. Mutants: 6 of
`proxy/enginenarrow.cho` (group `narrow`, shard `k`, one at a time since the port is fixed) and 4 of `src/enginerun.cho` (group `wire`: a
REVOKEDFILE named and not read, one that cannot be opened served without, the certificate's directory not the one given, a page file that is
not a database not status 5); the 6 mutants of 6eo's `paths` group and `shadow-mode: shadow with a key file is served` move to
`src/enginerun.cho` with the code they break.

**Not done.** `build/engine` stays unbounded: its operator names the files and the port, and the language takes a literal only (2). The
narrowed program's directory and port are this repository's choice for its gate, not a deployment's. The board's `main` (its generator for the
seeds, its own directory and port) is cancho-os's.

## 6fh. A client's grants and its setup: `call` and `nondet`, `client_min_messages`, `DROP ROLE`

**What.** A private sibling project ran its own end-to-end checks against the engine at `a2ffec0` (counts only, 6bx's rule): 49 scripts, 5,362 checks, all
passing on PostgreSQL 16.15. With a login minted as the README's example then was, `--grants 'read:*,write:*,ddl:*'`, 540 passed: its migrations stopped
at the 17th of 21 with `42501 effect-denied`, and an aggregate such as `count(*)` was refused `effect-denied`. With `call:*,nondet:*` added, all 21
migrations apply and 4,699 pass (6df (b)). One script (164 checks) stopped in its setup: `set client_min_messages = warning` was refused
`session-setting` and `drop role if exists` of a role that does not exist `unsupported-statement`. This slice says why an aggregate needs `call`, makes
the README's and the landing page's login one an application can use, and answers those two statements as PostgreSQL 16.15 does.

**1. The grant an aggregate needs: by design (read).** `docs/spec/ir.md` section 3: a `Call fn`, statement or expression, has the effect `call fn`,
and section 6: "A `Call` is `call fn` as before, so an aggregate (`count`, `sum`) or a builtin (`lower`) is a `call` the token must grant (`call *` for
all of them)". The reason is in section 3: a `Call` effect names the function and is **not expanded** into what the function does, and the IR does not
tell a builtin from any other function (`cancho_fork('name')` is a `Call` too, `docs/m2-branches.md` D23), so what a token allows to be called is
said by name: `call:count` allows a count and not `upper` (measured, 2). A `now()` is the expression `Nondet now`, the effect `nondet now`: its value is
one the log records and a replay takes from the record, not one it recomputes. Making `read` suffice for an aggregate would change the effects every
statement infers, the three verifiers that check them (`effects-mismatch`, `docs/spec/ir.md` section 4) and the effects of every log already written; it
is not a bug, and it is kept. So the README's example and the landing page's login grant all five kinds, and both say which statements need `call` and
`nondet`. Such a password is 270 characters (6dv), over the 255 `cancho-hooks` takes; it logs in with `read:*,write:*,call:*` on the database `*` (255, 6at),
as before.

**2. Which statements need `call` or `nondet` (measured).** Over `widget (part_no bigint primary key, name text, note text)` holding
`(1, 'bolt', 'x 1 y'), (2, 'nut', 'x 2 y'), (3, 'cog', 'z')`, each statement sent by four logins in turn (`read:*,write:*,ddl:*`, it with `call:*`, it
with `nondet:*`, all five) until one runs it; every login of fewer kinds is refused `42501 effect-denied`. PostgreSQL 16.15 has no grant kinds: its
column is its answer.

| statement | PostgreSQL 16.15 | the engine: kinds beyond `read`, `write`, `ddl` |
|---|---|---|
| `create table`, `create index`, `create sequence`, `alter table ... add column ... default 0`, `drop table` | done | none |
| `insert into widget values (...)`, `update widget set note = note \|\| '.' where ...`, `delete ...` | done | none |
| `select name from widget where note like 'x%' order by part_no`, `select name \|\| '!', part_no::text from widget` (an operator, a cast) | rows | none |
| `select ... where part_no in (select ...)`, `select exists (select 1 from widget)` | rows | none |
| `select count(*) from widget`, `count(name)`, `min(part_no), max(part_no)`, `name, count(*) ... group by name`, `string_agg(name, ',' order by name)` | rows | `call` |
| `select upper(name)`, `length(name)`, `coalesce(note, '-')`, `json_build_object('n', name)`; `where lower(name) = 'bolt'` | rows | `call` |
| `update widget set note = lower(note) ...`, `insert into widget values (4, upper('pin'), null)` | done | `call` |
| `select nextval('widget_seq')` | 1 | `call` |
| `insert into gadget (id, made) values (2, now())`, `update gadget set made = now() ...`, `select id from gadget where made <= now()` | done, rows | `nondet` |
| `select count(*) from gadget where made <= now()` | 2 | `call` and `nondet` |
| `insert into gadget (id) values (1)`, `made` of default `now()`; `insert into thing (label) values ('a') returning id`, `id` a `bigserial`; an identity column's insert | done | none: a default is not the statement's expression |
| `select sum(part_no)`, `select avg(part_no)` | 6, 2.5 | `call`, then refused `engine-unsupported` |
| `select now()` alone, `select random() < 2`, `select gen_random_uuid() is not null` | a row | refused `engine-unsupported` (no FROM: 6dk) |
| `select current_timestamp ...`, `select current_date` | a row | refused `reserved-word` |
| `select clock_timestamp() ... from widget` | rows | refused `nondeterministic` |
| `create table ... (id uuid ... default gen_random_uuid())`; `... default nextval('s')` | done | refused `unknown-type`; `unknown-construct` |

**3. `client_min_messages` (choice; measured).** PostgreSQL 16.15, measured message by message on `scripts/pg_throwaway.sh`'s cluster by both
protocols: `SET [SESSION] client_min_messages {= | TO} value` answers `SET`, `RESET client_min_messages` `RESET`, no ParameterStatus (it is not a
setting PostgreSQL reports); `SHOW` answers one `text` column of its own name; the value is read in any case, a word, a quoted name or a string
(`'NOTICE'`, `"error"`), `DEFAULT` is `notice`; an unknown value is 22023 with the list of values, two values 22023; at `debug5` PostgreSQL sends DEBUG
notices of its own (`StartTransaction(1) ...`); `SET LOCAL` outside a transaction is a WARNING and `SET`. The engine:
- takes `notice`, `log`, `info`, `warning` and `error`, kept for the connection (`st[42]`, `src/layout.cho`; a new connection's is `notice`) and
  answered by `SHOW` (`sessq.which`, `sessq.level_name`, `serve.session_step`);
- refuses `session-setting`: the `debug` levels (it has no DEBUG messages to send), a value PostgreSQL refuses (22023), `SET LOCAL`; and, as 6eh 4, a
  `SET` or `RESET` in a transaction `session-in-transaction` (PostgreSQL undoes it at a rollback);
- honours the level for the NOTICEs it sends as PostgreSQL's: since this slice, `DROP ROLE IF EXISTS`'s (4). PostgreSQL sends a NOTICE at `notice`,
  `log` and `info` and none at `warning` and `error` (`src/backend/utils/error/elog.c`, `should_output_to_client`; measured for each level). The
  notice of a shadow run's commit (6dy J5c, `01000`, `cancho-shadow images ...`) is the run's own channel and is sent whatever the level. PostgreSQL's
  NOTICE for `create table if not exists` of a table that is there (`relation "widget" already exists, skipping`, 42P07) is not sent by the engine at
  any level: at `warning`, as the sibling's scripts set it, the two answers are the same. Open below.

**4. `DROP ROLE` (choice; measured).** PostgreSQL 16.15: `DROP {ROLE | USER | GROUP} [IF EXISTS] name [, ...]` of roles that do not exist answers, with
`IF EXISTS`, a NoticeResponse for each name, `S` and `V` `NOTICE`, `C` `00000`, `M` `role "widget_reader" does not exist, skipping` (and `F` `user.c`,
`L` `1140`, `R` `DropRole`, its source's place, which no answer of the engine carries), then the tag `DROP ROLE`; without it, 42704 `role "widget_reader"
does not exist` for the first. A name is a word folded to lower case or a quoted name as written. A role that exists: 2BP01 `cannot drop role pg_monitor
because it is required by the database system` for a predefined role, 55006 `current user cannot be dropped` for `postgres`. The engine has no roles of
its own; it answers `pg_roles` with the 15 of a new cluster (6ff 3) and drops none. So:
- a `DROP ROLE` none of whose names is one of the 15 is answered as PostgreSQL answers it, the NOTICEs as the level says (3), by the simple protocol, by
  Parse, Bind, Describe, Execute (NoData first) and by a Describe of the statement (NoData); in a transaction too (it changes nothing), where its
  42704 fails the transaction and 25P02 follows; it needs no grant, answered before a statement is lowered, as 6eh's `SET`;
- one that names one of the 15 is refused `role-held` (`codes.role_held`), whole: PostgreSQL's NOTICEs for the names before it are not sent;
- a special role (`public`, `current_user`, `current_role`, `session_user`, `none`: 22023 on PostgreSQL), a list ending in a comma or with names
  without one, `cascade` (42601), and a statement over 1,024 bytes are left to the rest: `unsupported-statement`, as before;
- `CREATE ROLE`, `CREATE USER`, `ALTER ROLE`, `GRANT`, `REVOKE`, `ALTER DEFAULT PRIVILEGES`, `REASSIGN OWNED`, `DROP OWNED` and `RESET ALL` stay
  refused `unsupported-statement`: the engine has no roles to make and no privileges to give; what a login may do is its token's grants (1).

**5. What it changes for the sibling (expected, not measured).** The script whose setup stopped (164 checks) now passes its two setup statements;
whether its other statements run is for its next run, which measures it. The numbers of 6df (b) are those of the run at `a2ffec0`.

**Where.** `src/sessq.cho` (`set_level`, `drop_role`, `show_level`, the levels, `level_of`, `is_reset`, `dropped`, `role_name`, `held`,
`drop_if_exists`, `drop_name`), `src/serve.cho` (`session_step`, `roles_dropped`), `src/wire.cho` (`notice_of`), `src/codes.cho` (`role_held`),
`src/layout.cho` (`st[42]`, a connection's 43 ints where it was 42), `proxy/enginecheck.cho` (`session_line`); `tests/engine_session.py` (`SETUP`,
`SETUP_REFUSED`), `tests/engine_keys.py` (`NEEDS`), `tests/mutants.py`; the README and `docs/index.html` (the login, the statements that need `call`
and `nondet`, the sibling's numbers).

**Measured.**
1. `PG_E2E_PORT=6101 python3 tests/engine_session.py build/engine build/enginecheck`: 40 steps of a client's setup answered as PostgreSQL 16.15
   answers them, held to its answers recorded in the test (`SETUP`; the fields `S`, `V`, `C` and `M` of each notice and error) and to its live ones:
   `SHOW`, `SET` in five spellings, `RESET`, `DEFAULT`; `DROP ROLE IF EXISTS` at `notice`, `info`, `log` (a NOTICE) and `warning`, `error` (none),
   two names, a quoted one with a doubled quote, `DROP USER`, `DROP GROUP`, in capitals with a `;`; 42704 without `IF EXISTS`; by Parse, Bind,
   Describe, Execute, by Parse, Bind, Execute and by a Describe of the statement; in a Query of several; in a transaction, its 42704 failing it, 25P02
   after. 20 refused with their tags, PostgreSQL's answer beside each (`session-setting` 6, `role-held` 4, `unsupported-statement` 10); a refused
   `SET` leaves the level; a `SET` in a transaction is refused; a new connection's level is `notice`.
2. `python3 tests/engine_keys.py build/engine build/enginecheck` (`needs`): the 35 statements of the table's first eleven rows (2) need the kinds
   written there, each refused `42501 effect-denied` by every login with fewer; `read:*,call:count` runs `count(*)` and is refused `upper`. The
   table's last five rows by hand with `psql` against `build/engine` of this slice and the throwaway PostgreSQL 16.15 (not a check that runs again).
3. Mutants: 33 new (`sesq:`, held to `tests/engine_session.py`; 21 of `src/sessq.cho`, 10 of `src/serve.cho`, 1 of `src/wire.cho`, 1 of
   `src/codes.cho`), all killed, with the 38 older `sesq:` mutants (one rewritten for the comment it names): `PG_E2E_PORT=6101 MUTANT_ONLY='sesq:'
   python3 tests/mutants.py wire $CANCHO` (71 mutants, 0 not killed); and `PG_E2E_PORT=6101 MUTANT_FILES=src/codes.cho python3 tests/mutants.py
   engine $CANCHO` (7 mutants, 0 not killed).

**Open.**
- PostgreSQL's NOTICE for `create table if not exists`, `create index if not exists` and `create sequence if not exists` of a name that is taken
  (42P07, `... already exists, skipping`): not sent at any level (3).
- A `SET` of `client_min_messages` in a transaction: refused, as every `SET` there (6eh 4).
- A `DROP ROLE` naming a role the engine holds after others: refused whole, PostgreSQL's NOTICEs for the names before it not sent.
- A column default's `now()` or sequence is not among the statement's effects (2): the IR's effects are those of the statement's own expressions
  (`docs/spec/ir.md` section 3).

## 7. Taking over, safely

The risk table of `design.md` says the largest risk is losing data, and the mitigation is staying on PostgreSQL storage until the crash tests pass. So:

* **The default is PostgreSQL.** Nothing serves from the engine unless its server, `build/engine` (6al), is the program a database's clients are given;
  it is a server of its own, not an option of the proxy.
* **A shadow run comes first** (6dy). The proxy is started with `shadow=PORT`, or, for an application whose statements the guard refuses, the tee-only
  proxy (`... shadow=PORT tee-only`, 6dy J5g). Its operator starts the comparator beside it, `build/shadow TEE_PORT ENGINE ENGINE_PORT REPORT_DIR
  pg=PORT/ROLE/DATABASE`, which loads PostgreSQL's tables into an engine of its own, replays every transaction in the order the proxy ended them, and
  compares each answer and, at each commit, a root of the unsalted row images (not the `changes` root, which each side's salts make different, 6ag).
  PostgreSQL's answer is always the one served. Only transactions with no other open beside them are held against the engine. A difference is a line of
  the comparator's report, `engine-divergence` with a reason, never in the commit log, and the run then waits for its operator (6dy Q1).
  `shadow.counts` gives gate 5's measure: how much of the workload the engine answered, and answered right.
* **Where it stands.** The eight end-to-end suites pass under the comparator with `divergent=0` (6dy J5f, 6ey). No real application has been shadowed: a sibling's workload for 24 hours (6dy Q9) has not been run.
* **Serving from the engine** is an owner's decision on that measure (6dy Q9). No commit says which engine made it: the proxy and the engine both leave
  the commit's `code` field empty (`src/commitpath.cho` `conclude`, `src/facts.cho` `seal`); open, 6dy Q8.

## 8. Open questions, answered at a default (the owner's to overturn)

* **Q1. B+tree or LSM?** *COW B+tree* (D-M3-1). An LSM is reconsidered only if the write amplification of the tree is measured to matter, which it cannot be while the signature costs 6 times the storage.
* **Q2. History as deltas or as page versions?** *Deltas* (D-M3-2): it is what erasure and replay already expect.
* **Q3. Which types first?** *bigint, integer, smallint, boolean, text, varchar, bytea* (D-M3-5); the rest when a client on the list needs them.
* **Q4. Collation.** *C*, byte order, stated (D-M3-5). PostgreSQL's locale ordering is not claimed.
* **Q5. Row image.** *The capture's `to_jsonb` text* (D-M3-6). The shadow run compares hashes of the images without their salts, made by each side for the comparison and never logged; the log's own hashes are salted and differ (6ag).
* **Q6. Platforms.** *Durability claims for Linux only*, as the language's own documents say.
* **Q7. Directory layout.** *One directory* beside the log directory: `pages`, `super`, `deltas/`; opened and locked as the log directory is (`flock` on `super`).
* **Q8. Can PostgreSQL and the engine run together?** *Yes, in a shadow run* (section 7, 6dy): PostgreSQL behind the proxy, the engine's server behind a comparator the proxy copies to.
* **Q9. A page size.** *4 KiB.* A text over 512 bytes is stored out of line, up to 65,535 bytes (6dh, `src/large.cho`); a row whose values are more than 64 KiB together is refused `engine-too-big` (`src/codes.cho`).

## 9. What this page does not show

* The numbers of sections 1 to 4 are measurements of the disk and of the proxy, made before the engine existed; the engine's are in 6b and after.
* The 0.6 ms is for one disk in a sandbox. It is not a claim about production hardware.
* Section 5's gates are a plan. A gate that is not run is not a claim.
* That the declared subset is *enough* for any client is M4's question; M3 only makes the subset real and checked.
