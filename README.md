# cancho-db

A database that speaks PostgreSQL's protocol and whose every write is checkable: each transaction is a signed, hash-chained
commit that records who wrote, under which capability, and what the statements did, and independent verifiers re-check the
log, the authority and the rows. *The database you can let agents write to.* Working name. The design is
[`docs/design.md`](docs/design.md); what is claimed, what each claim rests on and what it does not show is
[`docs/claims.md`](docs/claims.md).

**See it run:** [eight short recorded clips](https://alpibrusl.github.io/cancho-db/#story) of AI agents running a shop on it, one of
them fed a poisoned feed: branches, refusals, merges, the verified log, agent-signed commits, erasure, the same attack on PostgreSQL,
and the shadow run beside it. They are recorded from [`demo/`](demo/README.md), and can be recorded again from it.

It comes in two forms that write the same log:

- **The engine** (M3): its own storage and SQL executor, served over PostgreSQL's wire protocol with no PostgreSQL anywhere.
  This is where the work is now.
- **The proxy** (M1, M2): a guard in front of a stock PostgreSQL, which still stores the data.

## Status

| Milestone | State |
|---|---|
| M0 Spec and verifier | **Built.** Four specs, 467 golden vectors, three verifiers (cancho, Python, Go) that agree on every one. |
| M1 The proxy | **Built.** psql and five drivers connect with a capability token as the password; every statement is checked before PostgreSQL sees it. |
| M2 Branches and replay | **Built.** Row-change capture, branches, `AS OF`, a checked merge, the replay verifier (L3a), erasure. |
| M3 The engine | **Built and served.** What is left is taking over a database PostgreSQL already holds: the shadow run that does it is built and passes the end-to-end suites; it has not yet followed a real application for 24 hours. |
| M4 PostgreSQL removed | **Started, client by client.** One sibling project runs on the engine; a second is being measured. |

### The engine

A page file holding a copy-on-write B+tree and two superblocks, crash-tested at every durable step, with a provoked failing
`fsync` (the server refuses and ends; what it acknowledged is there after a restart). Its server speaks PostgreSQL's
protocol, simple and extended, to psql and to ordinary drivers (a simple query of several statements too, as one implicit
transaction):

- **The log is in the page file.** Every commit that changed rows is signed and chained with what it wrote, and the
  three verifiers read it through `logexport`, the export tool. A client logs in with a capability token, and the log
  records who wrote and which statements ran.
- **SQL**, each statement answered as PostgreSQL answers it (16 here, 18 in CI) or refused with a rule tag:
  - `create table`, `insert`, `update`, `delete`, `select` with joins, aggregates, `group by`, `having`, `order by`,
    `limit`, `distinct`, `case`, `cast`, `like`, `union` and `union all`, and a `select` with no `from` (a `where`, parameters, calls and
    subqueries in it);
  - `insert ... select ... from` (the tables read as they were, each row assigned as a `values` row is), and `with`: CTEs that read, and one
    that writes, its returned rows read by the `select` after it;
  - subqueries in `in`, `exists` and as a scalar, correlated by equality or not (an `exists` or `in` whose correlation is no equality, in a
    `select`, an `update` or a `delete` of one table, over an inner table of up to 64 rows), a scalar one with `order by ... limit` (`21000` where PostgreSQL
    raises it); subqueries in `from`, with or without an alias, with `union` or `distinct on` inside; subqueries within subqueries, four deep;
    `distinct on`;
  - a table joined with itself, by two aliases (`from t a join t b`), three times or beside other tables; `count`, `sum`, `min` and `max` of
    `distinct` values; `md5` (lowercase hex, PostgreSQL's digest), `left` and `right`, `split_part`, `string_agg` with its own `order by`, and a
    text joined to an integer with `||`;
  - building JSON: `json_build_object`, `json_agg` with its own `order by`, the casts `::json` and `::jsonb` (a `jsonb` value in
    PostgreSQL's canonical text), `json::text`, `jsonb_pretty`, `lower` and `upper` (ASCII letters, the C locale), all of them composed with
    scalar subqueries and `coalesce`; scalar subqueries added, multiplied and compared with each other;
  - `json` columns: stored as written, checked on every write (`22P02` for a text that is not JSON), PostgreSQL's `42883` for a key of one
    and `42704` for an index of one (6ec);
  - `returning`, `on conflict do nothing` and `do update` by the key, `truncate`, `alter table add column` and `rename`;
  - indexes, unique ones too, used by `select`, `update` and `delete`;
  - identity columns, `serial` and sequences;
  - `timestamp`, `timestamptz` and `now()`; intervals (`interval '1 day'`, `'00:10'::interval`, a parameter cast to one) added to and
    subtracted from times as PostgreSQL does it in UTC, a difference of times, an integer times an interval, intervals compared; `at time zone`
    for UTC; `to_char` of a time with PostgreSQL's common patterns;
  - texts of up to 65,535 bytes: a text longer than 512 bytes is stored out of line, as parts of the tree that the
    versions of its row share, and every expression reads it whole;
  - advisory locks by key, `pg_advisory_xact_lock` for a transaction and `pg_advisory_lock` and `pg_advisory_unlock` for a
    connection, with their waits and deadlocks;
  - `~`, `!~`, `~*` and `!~*` (a subset of PostgreSQL's regular expressions: no group, an alternation only at the top), `like` and `ilike`,
    `substr` and `repeat`, in a join's conditions too where the pattern is written in the statement;
  - `information_schema.tables` and `information_schema.columns`, read-only, for the branch's tables, wherever a table is read (6dt);
  - psql's `\d`, `\dt`, `\dn` and `\l`: `pg_class`, `pg_namespace`, `pg_am` and `pg_database` as far as they read them, read-only, `\l`
    listing the branches (6ee); and `\d TABLE` whole, as psql 16 prints it against PostgreSQL 16: its lookup, its row of `pg_class` and
    its columns in `pg_attribute`, with a relation's oid the engine's own (6ef), then its indexes, checks, references both ways and the
    relations a branch has nothing in (policies, statistics, publications, triggers, inheritance; 6eg); and `\di` (the branch's indexes),
    `\du` (the one role, `postgres`) and `\df` (no function), each in psql 16's text (6ek); and their `+` forms and name patterns (`\d+ TABLE`,
    `\dn+`, `\du+`, `\dg`, `\df+`, `\dt gad*`, `\d gad?et`, `\di public.*`, `\df foo`, `\l main`), PostgreSQL's own relations, functions and
    roles listed where a pattern lets them through as far as an exact answer can be given (6en); and `\dv` (no view), `\ds` (the
    sequences), `\dT` (no type of the branch's) and `\dx` (`plpgsql`), with `\dT+`, `\dx+` and their patterns (6ep): 86 of the 94 statements
    psql's recording holds, the other 8 refused because they ask for sizes or for every relation of PostgreSQL's own;
  - what pgJDBC asks when it connects, as PostgreSQL 16 answers it: `SET application_name`, `SHOW` of ten settings and the isolation level,
    `version()`, `current_schema()`, `current_database()`, `current_catalog`, `current_user` and `session_user`, so that
    `DriverManager.getConnection`, `getMetaData().getCatalogs()` and a plain `select` work (6eh);
  - what a GUI's schema browser asks through pgJDBC, printed as against PostgreSQL 16: `getSchemas`, `getTables`, `getColumns`,
    `getPrimaryKeys`, `getIndexInfo`, `getImportedKeys`, `getExportedKeys`, `getCrossReference`, `getProcedures`, `getFunctions`,
    `getProcedureColumns`, `getFunctionColumns` (the engine has no routine: no row, 6eq), `getTypeInfo`, `getTablePrivileges`,
    `getColumnPrivileges`, `getBestRowIdentifier`, `getVersionColumns`, `getUDTs`, `getSQLKeywords`, `getDefaultTransactionIsolation` and the
    name lengths, recognized by their text, and results in binary where a driver asks them so, for the integers, booleans, times and texts
    (6ei, 6ej, 6el, 6em, 6eq); a `serial`, `bigserial`, `smallserial` or `generated always as identity` column is shown as it was declared, there
    and in psql's `\d TABLE` (6ej);
  - the same in pgJDBC's `extendedForPrepared` mode and its simple-protocol mode (`preferQueryMode=simple`), which writes each value into the
    text, and in the simple mode the statements an application prepares with integers (cast as `int2`, `int4`, `int8`, PostgreSQL's names,
    taken wherever a type is named), booleans, texts and nulls (6er);
  - `check` constraints of any expression it computes, including `~`, `!~` and `length`;
  - references to another table's key, with `on delete cascade` and `set null`.
- **History**: `AS OF` a commit, and an erase that removes a row and every past version of it from the file,
  while the log still verifies.
- **Branches**: `cancho_fork` makes one in constant time, a client logs in to it by its name, and `cancho_merge` brings
  one branch's changes into another: a three-way merge by key, refused whole on a conflict (naming the keys), a unique
  value taken or a reference broken, one commit with two parents. Up to 16 branches.
- **Connections**: up to 128 at once. Clients from other machines are served through TLS (the server ends it itself)
  with a login. Reads go on beside a transaction. Transactions can run side by side at `serializable` or `repeatable
  read`, a loser is refused `40001`.
- **The agent keeps its key**: a client can log in by signing a challenge, so that its key never reaches the server,
  and every commit made in its name can then be attested by it, so that a commit it did not make is visible to the
  verifier. Drivers do this, unchanged, through the sidecar (`build/sidecar`), which runs on the agent's machine.
- **Operations**: a copy of the page file taken while the server runs, the log's oldest part archived out of the file, a
  soak of ten minutes under kills (52,292 commits through 18 kills, its invariants held throughout).

How it is held to that: a differential against PostgreSQL (random histories of 3,000 statements on several seeds, over a
thousand fixed statements, and a list of what is refused on purpose with PostgreSQL's answer beside it), the crash and
fault tests, and over 3,000 mutants. Each mutant is a deliberate fault that some test must catch.

**Drivers on the engine alone:** psql, psycopg2, psycopg 3 and pg8000; asyncpg not yet (it reads the types of a statement's parameters, which the
engine does not infer). Through the proxy, all five.

**Its clients.** [`cancho-hooks`](https://github.com/alpibrusl/cancho-hooks) runs on it: its own history test passes 43
checks across its 11 scenarios (seven statements that make PostgreSQL roles cut from a copy of the test, nothing else
changed). A second, private sibling project runs on it too (counts only, [`docs/m3-engine.md`](docs/m3-engine.md) 6bx and 6df):
all 49 of its migration statements run as written, and its own end-to-end check passed all 1,599 checks with its database on
the engine. Its later checks are to be counted again.

**What the engine does not do yet:**
- a correlated subquery in `from` (`lateral`), `with recursive`, two CTEs that write, `intersect` and `except`, window functions;
- a table joined with itself `AS OF` a commit, `string_agg(distinct ...)`, a `sum(distinct ...)` of `bigint`, and a correlated scalar subquery
  whose body holds further subqueries (6dl);
- a `jsonb` column, `jsonb` compared, sorted or grouped, `json_agg` with no `order by`, `json_build_object` of an interval or a bytea,
  JSON operators (`->`, `->>`, `@>`) and the other JSON functions, `lower` and `upper` beyond ASCII, `nulls first` and `nulls last` in a
  statement's `order by` (6dm); a `json` column read by `insert ... select` or a temporary table, `in` or `union` of one (6ec);
- `drop table if exists`;
- `on conflict do update` by a unique index other than the key, or in an `insert ... select`;
- a reference of several columns, `on update` actions;
- a temporary table other than `create temp table ... as select` (columns written, `on commit delete rows`), written to, or joined
  with itself; `generate_series` of a column (`lateral`), of times or of `smallint`s; FILTER on `json_agg` and the boolean aggregates;
  the DETAIL of a broken constraint (its primary message is PostgreSQL's), and its message where two rows or two unique indexes could
  name another (6dr);
- a correlated `exists` or `in` whose correlation is no equality, over a join, with `group by`, `limit` or `union`, in a frame of several
  tables (where a `select` is not answered as a join against the room), or in a write over an inner table of more than 64 rows
  (`engine-too-big`); an `exists` of an aggregate (`exists (select count(*) ...)`, refused `subquery`); `is [not] distinct from`; in a join's
  conditions, a pattern that is a column or a parameter, a cast from a text, `chr` or `decode` (6ds);
- past 48 values, an `in` of a UNION one of whose parts has GROUP BY, HAVING, an aggregate, ORDER BY or LIMIT or names the statement around
  it, or whose left side is a cast column; a write's `in` past 63 values or 16 KiB of values (refused `engine-too-big`,
  `engine-unsupported` for the cast, `subquery` for a part that names the statement around it; 6dw);
- the rest of the catalogue: in `\d TABLE`, a table with an identity column made by an engine before 6ej, which did not keep how it was
  declared (its default, `catalog-column`), a check written with a function other than `length` or an `in` of a `bigint` column
  (`catalog-function`), a constraint's name PostgreSQL would have numbered (`catalog-system`), and psql 18's text of it (6eg); `\di` where
  a name is not the one PostgreSQL would have given or a temporary table is named as an index (`catalog-system`, `catalog-temporary`; 6ek);
  sizes, so `\dt+`, `\di+`, `\d+` and `\l+` (`catalog-size`: PostgreSQL's numbers are its files'), a pattern that lets through a relation or
  function of PostgreSQL's own (`\dt *`, `\df lower`: `catalog-system`), and one psql passes on that is no name or `*` and `?`
  (`\dt gad|wid`: `catalog-pattern`; 6en); a pgJDBC call that could reach PostgreSQL's own relations or routines (`catalog-system`;
  6ei, 6eq), one whose answer's order would be PostgreSQL's plan's (`engine-order-dependent`), a type looked up while a temporary table is held (`catalog-temporary`), `getColumns` of such an
  identity column (`catalog-column`), `getTypeInfo` while a table's name begins with `_` or is 63 bytes long (`catalog-system`), a pattern
  ending in its escape (`catalog-pattern`), binary results of other types (`binary-format`; 6ei); in pgJDBC's simple-protocol mode a value
  with a backslash (`escape-string`: no `E'...'` string is read) and a `float4`, `float8`, `numeric`, `date` or `bytea` value, and by the extended
  protocol a prepared statement's text, which pgJDBC declares `varchar` (`parameter-types`; 6er); any other `SET` or `SHOW`
  (`session-setting`), a `SET` in a transaction (`session-in-transaction`), a time zone other than UTC (one given at login is not read),
  and an `application_name` given at login (6eh); `pg_catalog`'s other relations
  (`pg_index`, `pg_tables`), a relation's oid as PostgreSQL numbers it, every other view of `information_schema`, the views' `..._catalog`
  columns, PostgreSQL's own rows in them (a statement they could reach is refused `catalog-system`), a temporary table's rows (a view read
  while one is held is refused `catalog-temporary`), `column_default` where it depends on how a default was written, an identity's columns,
  `generation_expression`, `coalesce` or a CASE of a view's column (6dt); a Describe gives `text` for an uncast parameter compared with a
  view's column where PostgreSQL gives `name`;
- a join whose nested loop passes a bound of work (refused after 2 to 9 seconds, measured: three derived tables of 303 rows or four views
  of 301 joined by a comma, two tables of 7,400 rows joined by an `on`) is refused `engine-too-big` where PostgreSQL's hash join answers:
  no join method but the nested loop, with two shortcuts: the first table filtered by its own conditions first (6dt 8, 6dw 2), and a later
  stored table searched by the integer or text columns its ON (or an inner join's quiet WHERE) equates to values of the tables before it
  (6dx: linear in the rows, 100,000 rows of the first table left joined to 50,000 by their key in 0.5 s); a join by no such equality (an OR,
  a range, a derived table's rows) still reads the table whole for each row;
- a merge that carries a schema change, or merges counters;
- a record of what was read (reads make no commit);
- an `interval` column, an interval sorted, grouped or made distinct, a zone other than UTC (named zones would come from
  `cancho-tz`, an IANA zone library in cancho), `extract` and `date_trunc`, `date` and `time`;
- a text longer than 65,535 bytes, a row whose values are more than 64 KiB together, a row of several texts of 500 bytes
  (each is refused `engine-too-big`), and `bytea` columns;
- taking over a database PostgreSQL holds. The shadow run that will do it is built: the proxy copies every client's bytes
  (`shadow=PORT`, or `tee-only` to follow an application unchanged) to a comparator, `build/shadow`, which loads what PostgreSQL
  holds into an engine of its own, replays each transaction there and reports any answer or committed row that differs. Under the
  eight end-to-end suites nothing differs but the engine's description of a parameter with no type, which is open. It has not
  yet followed a real application for 24 hours.

It is not a speed project: a commit costs about 2.1 to 2.4 ms with its log signed and recorded, 1.4 to 1.5 ms without, on the test
machine, and about 4 ms through the sidecar (`scripts/measure_commit.py`, 6dg). A commit that inserts a 50 kB text costs
about 5.4 to 5.9 ms, against 2.1 to 2.8 ms for a 100-byte one (`scripts/measure_large.py`, 6dh). A merge reads every row of both branches: about 0.23 s for 100 changed rows of
20,000 (`scripts/measure_merge.py`).

### The proxy

psql, psycopg 2 and 3, pg8000, asyncpg and node-postgres connect with a capability token as the password. Every statement
is parsed, lowered to the statement IR and its effects checked against the token before PostgreSQL sees it; a refusal has a
rule tag and never reaches the database. Every transaction is one commit, made durable before PostgreSQL commits (a
two-phase commit, settled by recovery after a crash). Triggers capture every row change, so each commit carries its real
`changes` and `state`. Branches are `cancho_fork`, `AS OF` reads a table as a commit left it, `cancho_merge` is a three-way
merge by key (nothing if there is a conflict), and `cancho_erase` removes a person's rows, the capture's copies and the
statements that name them while the log still verifies. Loopback clients only, one commit at a time, the same SQL subset.

### The specs and the verifiers

- [`docs/spec/commit.md`](docs/spec/commit.md): the commit and log format and **L1 (integrity)**, needing only SHA-256 and Ed25519.
- [`docs/spec/token.md`](docs/spec/token.md): **L2 (authority)**, each commit held to its capability token. The token's format (signed blocks that can
  only narrow) and its code are [cancho-token](https://github.com/alpibrusl/cancho-token), which cancho-os uses too.
- [`docs/spec/ir.md`](docs/spec/ir.md): the **statement IR** and effect inference, so L2 checks that a commit's effects are what its statements do.
- [`docs/spec/state.md`](docs/spec/state.md) and [`docs/spec/l3a.md`](docs/spec/l3a.md): the facts a commit changed, and **L3a**, the replay of them against the tables.
- Three verifiers that must agree on every vector:
  - [`src/`](src) in cancho;
  - [`tools/verify.py`](tools/verify.py) in Python;
  - [`verifiers/go/`](verifiers/go) in Go, written from the specs alone by a separate agent session.

Not built: recording of the values a client binds (L3b), and snapshots.

## Run the engine

`sh scripts/check.sh checks` builds it as `build/engine`, with the export tool as `build/logexport` (the build lines are in
the script; the server needs the compiler's TLS package, and everything that reads a token needs cancho-token checked out beside this repository). Then:

```console
$ build/keys root root.key root.pub                   # a root from /dev/urandom: root.key (mode 0600, never printed), root.pub (the server's form)
$ build/keys root signing.key signing.pub             # the same form serves as the log's signing seed
$ build/engine pages 5450 signing.key root.pub        # page file, port, the log's signing seed, the root that signs tokens (hex files)
listening
$ PGPASSWORD=$(build/keys mint --key root.key --grants 'read:*,write:*,ddl:*' --expires-in 86400) psql -h 127.0.0.1 -p 5450 -U agent -d main
keys: token 3f0c...                                   # the token's id, on standard error: what `revoke --id` takes
```

`build/keys` ([`proxy/keys.cho`](proxy/keys.cho), [`docs/m3-engine.md`](docs/m3-engine.md) 6dv) makes everything a login needs:

```console
$ build/keys mint --key root.key --grants read:orders,write:orders --database main --expires-in 3600 --out agent.pw   # a file made with mode 0600
$ build/keys mint --key root.key --grants 'read:*' --no-expiry --principal <64 hex digits: the agent's public key>     # an expiry, or --no-expiry, must be said
$ build/keys mint --from issuer.pw --grants 'read:*' --expires-in 600     # a block added under an issuing token's key: the root's file can stay offline
$ printf CHODBRV1 > revoked; build/engine pages 5450 signing.key root.pub 30000 10000 revoked
$ build/keys revoke --key root.key --list revoked --id 3f0c...           # or --password-file agent.pw; from now, or --since MS
```

A grant is `KIND:TARGET`, KIND one of `read`, `write`, `ddl` (a table made, altered or dropped), `call` and `nondet` (or `r w d c n`), the
target a table, `table.column`, or a pattern ending in `*`. A private key whose mode lets the group or others in is refused (`keys-key-mode`); a
key, a password or a list is never written over; every refusal has a `keys-...` tag. The root itself cannot be rotated while the server runs: it
takes one root, read when it starts (6dv). A password for `read:*,write:*` on `main` is 254 characters; more grants pass the 255 that
`cancho-hooks` takes (6at, 6dv).

Trailing options: `tls=DIRECTORY` (a `chain.pem` and `key.pem`), `places=N` (connections at once), `logins=challenge`
(only a login by challenge: no password that carries the key), `deletes=erase` (every statement that removes or writes over a
row erases that row's past, as `cancho_erase` does; 6du). Without a root file there is no login; without a signing
key nothing is recorded. The rest are in [`proxy/engine.cho`](proxy/engine.cho).

A driver that should keep its key goes through the sidecar, on the agent's machine:

```console
$ build/keys mint --key root.key --grants 'read:*,write:*' --expires-in 86400 --out agent.pw
$ build/sidecar 6432 127.0.0.1 5450 agent.pw        # listens on 127.0.0.1:6432, logs in by challenge, attests every commit
sidecar: listening
$ psql -h 127.0.0.1 -p 6432 -U agent -d main
```

The log, read out of the page file and verified:

```console
$ build/logexport pages log > log; build/logexport pages tokens > tokens; build/logexport pages stmts > stmts
$ python3 tools/verify.py log --root $(cat root.pub) --tokens tokens --stmts stmts
ok commits=5 branches=1 level=2+ir
$ build/logexport pages attest > attest
$ python3 tools/verify.py log --root $(cat root.pub) --tokens tokens --stmts stmts --attest attest --require-attest
ok commits=5 branches=1 level=2+ir attested=5
```

With `--require-attest` a commit that its agent did not attest is refused (`commit-unattested`). Only `tools/verify.py`
reads the attestations yet; the cancho and Go verifiers follow.

`tools/mint.py` makes tokens for the test keys only: their keys are derived from fixed strings. `build/keys` is the one for anything else.

## Verify a log

```console
$ git clone https://github.com/alpibrusl/cancho-token ../cancho-token
$ cancho build --std src/commit.cho src/l1.cho ../cancho-token/src/token.cho src/ir.cho src/l2.cho src/verify.cho -o verify
$ ./verify vectors/ok_chain3.log
ok commits=3 branches=1
$ ./verify vectors/seq_skips.log
reject rule=seq-gap record=1
$ ./verify vectors/truncated_tail_pinned.log --expect eace04f4...671d   # the last id you were given
reject rule=expected-missing record=-1
```

The exit status is 0 for `ok`, 1 for `reject`, and 2 for a usage error or a file that cannot be read. `python3
tools/verify.py` takes the same arguments.

A log is *not* shown to be complete by verifying it. Pass `--expect` with the last commit id you were given, or a removed
tail goes unnoticed ([spec §5](docs/spec/commit.md)). L2 needs `--root` and `--tokens`. With `--stmts`, the recorded
effects are shown to be what the statements do: a server that hides a write passes without it and is refused with it
(`vectors/ir_gap_*`).

## The proxy, by hand

```console
$ proxy 5440 127.0.0.1 5432 main $ROOT postgres postgres ./log ./signing.key   # listen port, upstream, first branch, root key, role, database, log directory, signing key
$ proxy 5440 127.0.0.1 5432 main $ROOT postgres postgres ./log ./signing.key shadow=5441   # and a copy of every client's bytes for the comparator, build/shadow (6dy)
$ PGPASSWORD=$(python3 tools/mint.py password) psql -h 127.0.0.1 -p 5440 -U agent -d main -c 'select 1'
$ PGPASSWORD=... psql -h 127.0.0.1 -p 5440 -U agent -d main -c "select cancho_fork('feature')"   # the database name is the branch
```

For shadowing only, `proxy 5440 127.0.0.1 5432 postgres app shadow=5441 tee-only` forwards every client message to PostgreSQL
unchanged, with PostgreSQL's own login and no guard, capability or log, and copies the traffic to the comparator on 5441
([`docs/m3-engine.md`](docs/m3-engine.md) 6dy J5g).

The upstream role must be allowed to create triggers and event triggers, and every table needs a primary key. The build
line is in `scripts/check.sh`. Its documents are [`docs/m1-proxy.md`](docs/m1-proxy.md),
[`docs/m1-commit-path.md`](docs/m1-commit-path.md) and [`docs/m2-branches.md`](docs/m2-branches.md).

## Test

```console
$ CANCHO=/path/to/cancho sh scripts/check.sh
```

This runs what CI runs:

- formatting, and the vectors regenerated byte for byte;
- the three verifiers on every vector, and fuzzed inputs that none may crash on;
- the differentials of the parser, the lowering, the evaluator and the engine against PostgreSQL;
- the crash, fault, wire, TLS, side-by-side and soak tests;
- the end-to-end tests of the proxy;
- every mutant.

It needs:
- `python3` with `cryptography`;
- the cancho compiler at the revision in [`cancho.toml`](cancho.toml), and its repository, for the TLS package (found
  two directories above the compiler's, or named by `CANCHO_REPO`);
- `go`, `strace` and `psql`;
- `node` and `npm`: `scripts/drivers_setup.sh` installs node-postgres and the Python drivers under `build/`, which needs the network
  the first time;
- a PostgreSQL server (16 here; CI runs 18). The script starts a throwaway one.

`checks` runs everything but the mutants; `mutants-a` to `mutants-p` run a shard of them each. CI runs the seventeen at once, once per pull request head (and for `main`), and a newer push to a pull request cancels the run it makes stale.

## Landing page

`docs/index.html`, one self-contained page, served by GitHub Pages from branch `main`, folder `/docs`. Its counts (vectors,
mutants, claims) are written by `python3 scripts/site.py` and checked by `scripts/check.sh`. The replayed session in it is a
recording of a real run of the engine, trimmed; it is not generated.

## Licence

European Union Public Licence v. 1.2 (EUPL-1.2), [`LICENSE`](LICENSE), as the other cancho repositories. Copyright
Alpibru S.L. ([`NOTICE`](NOTICE)).
