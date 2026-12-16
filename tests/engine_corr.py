#!/usr/bin/env python3
"""Correlated subqueries through the engine's server (docs/m3-engine.md 6do): joins against the room, by the extended protocol.

    PG_E2E_PORT=5532 python3 tests/engine_corr.py ENGINE_SERVER ENGINECHECK

  * Beside PostgreSQL (each statement run on both, the rows the same): a correlated EXISTS with a parameter among the kept conjuncts, a count by a key, a NOT
    EXISTS whose WHERE is an OR of conjunctions with a parameter used twice, `in` with nulls on both sides, the latest value of a key by ORDER BY ... LIMIT 1,
    each past the text forms (200 rows, ~130 keys).
  * Refused with their tags: a join of the room past the rows it may visit (`engine-too-big`); a token that may not read the subquery's table, 42501.
  * Long statements the pass refuses (`engine_check.corr_long`: many scalar subqueries, EXISTS, `in`s and items, long text, deep nesting), by the simple and
    the extended protocol: each answered or refused with a SQLSTATE, the connection kept and the server answering after them (found after the build: a region
    of src/corr.cho trapped at 1,044 bytes and the server's process ended).
  * 6dp's shapes (`engine_shapes`) by the extended protocol with parameters, their rows, types and names as PostgreSQL gives them; their long and deep forms
    (`engine_shapes.shapes_long`) by both protocols, each answered or refused with a SQLSTATE and the server going on. Found after the build: a UNION ordered as a
    whole whose items share a name, `strpos` with a parameter used twice (one use beside `''`), and an ambiguous name refused by its tag (PostgreSQL's 42702).
  * 6dq: a Bind of more or fewer values than the statement's parameters (08P01 at the Bind, no BindComplete, the transaction failed and the connection kept, as
    PostgreSQL's), a declared type the text does not use described; statements that begin with a parenthesis by both protocols, and their long and deep forms
    (`engine_hard.hard_long`), each answered or refused with a SQLSTATE and the server going on.
  * 6dr: the transaction of a temporary table made by a SELECT (made, read, two DELETEs that use it, committed, gone) by the simple protocol, in one Query of
    several statements and by the extended protocol, beside PostgreSQL's answers; another connection does not see it and makes its own of that name; a
    connection that ends holding one, and another that makes one of its name; `cancho_erase` refused while one is held; the four constraint codes' messages
    (the `M` field) beside PostgreSQL's, single-row and multi-row; 6dr's long and deep forms (`engine_sibling.sib_long`), each answered or refused with a
    SQLSTATE and the server going on.
  * 6ds: the sibling-shaped transaction (temporary tables made by a SELECT, a DELETE whose WHERE is an OR of EXISTS whose correlation is no equality of
    columns) by the simple protocol, in one Query of several statements and by the extended protocol, beside PostgreSQL's answers; 6ds's long and deep forms
    (`engine_nested.nest_long`), each answered or refused with a SQLSTATE and the server going on.
  * 6dt: `information_schema.tables` and `information_schema.columns` as a client's tests read them, by the simple protocol and by the extended one with
    and without parameters, beside PostgreSQL's answers: the rows, the names and the types of the RowDescription (19 for `name`, 1043 for `character
    varying`, 23, 20), a parameter compared with `table_name` described as `text` (PostgreSQL: `name`); what is refused, refused with its tag; 6dt's long and deep forms
    (`engine_catalog.cat_long`), each answered or refused with a SQLSTATE and the server going on.
  * 6dw: the shape of an `in` of a UNION past 48 values beside a correlated NOT EXISTS at 70 and 3,000 rows, by the simple protocol and by the extended one
    with parameters, beside PostgreSQL's answers; a write past 63 values refused `engine-too-big`.
  * The server's log, whose commits are the tables' rows, verified (the reads through the room are no commits, and leave the log as it was).
"""
import os
import sys
import tempfile

ENGINE, HARNESS = sys.argv[1], sys.argv[2]
sys.argv = ["engine_wire.py", ENGINE, HARNESS, "1", "1"]
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import engine_wire as ew  # noqa: E402  (the server, the client, the checks)
import engine_hard  # noqa: E402  (6dq's statements)
import engine_sibling  # noqa: E402  (6dr's statements)
import engine_nested  # noqa: E402  (6ds's statements)
import engine_catalog  # noqa: E402  (6dt's statements)
import engine_insub  # noqa: E402  (6dw's statements)
import struct  # noqa: E402

check, Server, Client, mint, ec = ew.check, ew.Server, ew.Client, ew.mint, ew.ec

SETUP = ["create table cq1 (k integer primary key, y integer, s integer)",
         "create table cq2 (k integer primary key, j integer, z integer, t text)",
         "insert into cq1 values " + ", ".join("(%d, %s, %s)" % (k, "null" if k % 31 == 0 else k % 89, k % 4) for k in range(1, 201)),
         "insert into cq2 values " + ", ".join("(%d, %s, %d, %s)" % (k, "null" if k % 43 == 0 else (k * 3) % 131, k % 4, "null" if k % 17 == 0 else "'u%d'" % (k % 7)) for k in range(1, 201))]

ASKED = [("select count(*) from cq1 o where exists (select 1 from cq2 w where w.j = o.y and w.z <> $1)", ["1"]),
         ("select o.k, (select count(*) from cq2 w where w.j = o.y) from cq1 o where o.k > $1 order by 1", ["150"]),
         ("select count(*) from cq1 o where not exists (select 1 from cq2 w where (w.j = $1 and w.z = o.s) or (w.z = $1 and w.j = o.y))", ["2"]),
         ("select o.k, o.y in (select w.j from cq2 w where w.z = o.s), o.y not in (select j from cq2) from cq1 o where o.k < $1 order by 1", ["60"]),
         ("select o.k, (select w.t from cq2 w where w.j = o.y order by w.k desc limit 1) from cq1 o order by 1", [])]
# 6dp's shapes by the extended protocol, with parameters (gate 4): a UNION ordered and cut by $2, a two-level count, a multi-key json_agg, a cast of a scalar
# subquery and one in parentheses, all of them inside jsonb_pretty; each with the names PostgreSQL gives its columns (RowDescription), measured with psql
SHAPED = [("select id, nm from sha where g = $1 union all select id, nm from shb where w = $1 order by 2, 1 limit $2", ["1", "4"], [b"id", b"nm"]),
          ("select a.id, (select count(*) from shb f where f.p in (select id from sha q where q.g = a.g and q.id <> $1)) as n from sha a order by 1", ["5"], [b"id", b"n"]),
          ("select g, json_agg(nm order by p desc nulls last, id) from sha where id > $1 group by g order by 1", ["2"], [b"g", b"json_agg"]),
          ("select (select count(*) from sha where g = $1)::text, ((select max(nm) from shb where w = $2))", ["1", "2"], [b"count", b"max"]),
          ("select jsonb_pretty(json_build_object('n', (select count(*) from shb f where f.p in (select id from sha q where q.g = $1))::text, 'j', "
           "(select json_agg(nm order by g, id) from sha where id < $2))::jsonb)", ["2", "6"], [b"jsonb_pretty"]),
          ("select o.id from sha o where exists (select 1 from shb l where l.nm = o.nm || $1) union select id from shc where g = $2 order by 1 desc", [".x", "2"], [b"id"]),
          # found after the build (6dp 7, 8): a UNION ordered as a whole whose items share a name; strpos with a parameter used twice, empty and not
          ("select id, nm, nm from sha where g = $1 union all select id, 'y', 'z' from shb order by 1, 2 limit $2", ["1", "6"], [b"id", b"nm", b"nm"]),
          ("select id from shb where ($1 = '' or strpos(lower(nm), lower($1)) > 0) and w = $2 order by id", ["", "1"], [b"id"]),
          ("select id, strpos(nm, $2) from shb where ($1 = '' or strpos(lower(nm), lower($1)) > 0) order by id", ["X", "."], [b"id", b"strpos"]),
          # (6dp 9: quiet calls in a left join's WHERE, in a derived table of DISTINCT ON under correlated counts, ordered by the items' aliases)
          ("select x.id as k, x.nm as n, (select count(*) from shb f where f.p = x.id) as c1, (select count(*) from shc c where c.g = x.g) as c2 from (select distinct on (a.id) a.id, a.nm, a.g, b.nm as bn"
           " from sha a left join shb b on b.id = a.p where ($1 = '' or strpos(lower(a.nm), lower($1)) > 0 or b.nm = upper($1)) and a.id between $2 and $3 order by a.id, b.nm) x order by n, k",
           ["", "2", "7"], [b"k", b"n", b"c1", b"c2"]),
          ("select x.id as k, x.nm as n, (select count(*) from shb f where f.p = x.id) as c1 from (select distinct on (a.id) a.id, a.nm, a.g from sha a left join shb b on b.id = a.p"
           " where ($1 = '' or strpos(lower(a.nm), lower($1)) > 0 or b.nm = upper($1)) and a.id between $2 and $3 order by a.id, b.nm) x order by c1 desc, k", ["X", "1", "8"], [b"k", b"n", b"c1"])]
# (6dp 7: a name two output columns have is PostgreSQL's 42702, and refused by its name, as any ambiguous name is by the engine's server)
AMBIG = "select id, nm, nm from sha union all select id, nm, nm from shb order by nm"
BOUND = "select count(*) from cq1 o where not exists (select 1 from cq2 w join cq2 v on v.z = w.z where w.j > o.s and v.k > o.k)"


# 6dq 1: Bind's count. Each case a run of messages; what is held to PostgreSQL's: the codes of the errors, the message of an 08P01, whether a BindComplete came,
# and the transaction's state at the Sync. (25P02 comes at the Parse from PostgreSQL and at the Execute from the engine: only its code is held.)
def _p(name, sql, types=()):
    return ew.message(b"P", name + b"\0" + sql.encode() + b"\0" + struct.pack(">H", len(types)) + b"".join(struct.pack(">I", x) for x in types))


_D, _E, _S = ew.message(b"D", b"P\0"), ew.message(b"E", b"\0" + struct.pack(">I", 0)), ew.message(b"S", b"")
BINDS = [("more", _p(b"", "select 1") + Client.bind(b"", ["5"]) + _D + _E + _S),
         ("fewer", _p(b"", "select $1::int + $2::int") + Client.bind(b"", ["5"]) + _D + _E + _S),
         ("after", _p(b"", "select 2") + Client.bind(b"", []) + _D + _E + _S),
         ("unnamed, two declared, one bound", _p(b"", "select $1::text", (25, 23)) + Client.bind(b"", ["a"]) + _D + _E + _S),
         ("begin", _p(b"", "begin") + Client.bind(b"", []) + _E + _S),
         ("more in a transaction", _p(b"", "select 1") + Client.bind(b"", ["5"]) + _D + _E + _S),
         ("after, in the failed transaction", _p(b"", "select 3") + Client.bind(b"", []) + _D + _E + _S),
         ("rollback", _p(b"", "rollback") + Client.bind(b"", []) + _E + _S),
         ("named", _p(b"h1", "select $1::int") + _S),
         ("named, more", Client.bind(b"h1", ["1", "2"]) + _E + _S),
         ("named, fewer", Client.bind(b"h1", []) + _E + _S),
         ("named, as many", Client.bind(b"h1", ["7"]) + _D + _E + _S),
         ("two declared, one used", _p(b"h2", "select $1::text", (25, 23)) + _S),
         ("two declared, one bound", Client.bind(b"h2", ["a"]) + _E + _S),
         ("two declared, two bound", Client.bind(b"h2", ["a", "4"]) + _D + _E + _S),
         ("begin again", _p(b"", "begin") + Client.bind(b"", []) + _E + _S),
         ("no such statement in a transaction", Client.bind(b"zz", []) + _E + _S),
         ("rollback again", _p(b"", "rollback") + Client.bind(b"", []) + _E + _S)]


def bind_counts(c):
    out = []
    for name, data in BINDS:
        a = c.raw(data)
        out.append((name, a[0], a[1] if a[0] == "08P01" else None, b"2" in a[6] if a[0] in (None, "08P01") else None, a[4], c.status))
    return out


def hardening(pg, d):
    """6dq: Bind's count (1) and statements that begin with a parenthesis (7), through the server, beside PostgreSQL 16."""
    pc = Client(ec.PORT, database=CORRDB, user="postgres")
    pc.strict = False  # (PostgreSQL's errors have more fields than the engine's)
    pwant = bind_counts(pc)
    pc.s.sendall(_p(b"h3", "select $1::text", (25, 23)) + ew.message(b"D", b"Sh3\0") + _S)
    pc.answer(pc.until_ready())
    pparams = pc.last_params
    # (a statement that begins with a parenthesis described before it is bound: its rows' names and types, 6dq 7)
    PDESC = _p(b"h4", "((select 1 as a, 'x' as b))") + ew.message(b"D", b"Sh4\0") + _S
    pc.s.sendall(PDESC)
    pdesc = pc.answer(pc.until_ready())
    psimple = pc.query("select $1")
    pc.close()
    fixed, _ = engine_hard.lists(ec.P)
    # (hta's six rows, htb's six, htn's three, the tables of the two steps)
    setup = engine_hard._setup(fixed)
    paren = [x for x in fixed if str(x[0]).startswith("(")]
    for s in setup:
        pg.query(s)
    pwant7 = [pg.query(x[0]) for x in paren]
    srv = Server(os.path.join(d, "hard.db"), login=True)
    c = Client(srv.port, password=mint("password", "--effects", ew.ALL), database="main")
    egot = bind_counts(c)
    c.s.sendall(_p(b"h3", "select $1::text", (25, 23)) + ew.message(b"D", b"Sh3\0") + _S)
    c.answer(c.until_ready())
    eparams = c.last_params
    c.s.sendall(PDESC)
    edesc = c.answer(c.until_ready())
    esimple = c.query("select $1")
    made = [c.query(s) for s in setup]
    simple = [c.query(str(x[0])) if not getattr(x[0], "params", None) else c.extended(str(x[0]), x[0].params) for x in paren]
    ext = [c.extended(str(x[0]), getattr(x[0], "params", None) or []) for x in paren]

    def tried(f):
        try:
            return f()
        except OSError as x:
            return (None, type(x).__name__, None, None, [], None, None)
    longs = engine_hard.hard_long()
    lsimple = [tried(lambda: c.query(s)) for s in longs]
    lext = [tried(lambda: c.extended(s, [])) for s in longs]
    kept = c.status
    alive = tried(lambda: Client(srv.port, password=mint("password", "--effects", ew.ALL), database="main"))
    after = tried(lambda: alive.query("select count(*) from hta")) if isinstance(alive, Client) else alive
    if isinstance(alive, Client):
        tried(lambda: alive.close())
    tried(lambda: c.close())
    tried(lambda: srv.stop())
    for t in ("hta", "htb", "htn", "hja", "hjb", "hjc"):
        pg.query("drop table " + t)
    # (a value bound to a declared parameter the text does not name: PostgreSQL ignores it; the engine refuses it, 6w's rule that the statement names every value)
    pinned = [(e, w) for e, w in zip(egot, pwant) if e[0] == "two declared, two bound"]
    check("a Bind of more or fewer values than the statement's parameters, unnamed and named, out of and in a transaction: 08P01 at the Bind with PostgreSQL's message, "
          "no BindComplete, the rest skipped to the Sync, the transaction failed, the connection kept; a declared type the text does not use counted and described; "
          "a value for it refused engine-unsupported where PostgreSQL ignores it",
          [e for e in egot if e[0] != "two declared, two bound"] == [w for w in pwant if w[0] != "two declared, two bound"] and eparams == pparams == [25, 23]
          and len(pinned) == 1 and pinned[0][0][1] == "0A000" and pinned[0][1][1] is None and pinned[0][0][5] == pinned[0][1][5],
          [(e, w) for e, w in zip(egot, pwant) if e != w] + [(eparams, pparams)])
    check("a statement that begins with a parenthesis, described by a Describe of the statement: its columns' names and types PostgreSQL's",
          edesc[0] is None and edesc[2:4] == pdesc[2:4] == ([b"a", b"b"], [23, 25]), (edesc[:4], pdesc[:4]))
    check("the simple protocol's `select $1`, a parameter with no value: refused with a SQLSTATE, where PostgreSQL says 42P02, the connection kept",
          psimple[0] == "42P02" and esimple[0] is not None, (psimple[:2], esimple[:2]))

    def same(g, w, how):
        return g[0] is None and w[0] is None and g[3] == w[1] and (g[4] == w[2] if how == "order" else sorted(g[4]) == sorted(w[2]))
    check("%d statements that begin with a parenthesis, by the simple and the extended protocol: the rows and types PostgreSQL gives" % len(paren),
          all(m[0] is None for m in made) and all(same(g, w, x[1]) for g, w, x in zip(simple, pwant7, paren)) and all(same(g, w, x[1]) for g, w, x in zip(ext, pwant7, paren)),
          [(str(x[0])[:60], g[:2], e[:2], g[4][:3], w[2][:3]) for g, e, w, x in zip(simple, ext, pwant7, paren) if not (same(g, w, x[1]) and same(e, w, x[1]))][:4])
    check("%d long and deep forms of 6dq, by the simple and the extended protocol: each answered or refused with a SQLSTATE, none engine-malformed, the connection kept, "
          "and the server answering a new connection after them" % len(longs),
          all((a[0] is not None) != (a[5] is not None) and "engine-malformed" not in (a[1] or "") for a in lsimple + lext) and kept != "closed" and after[0] is None and after[4] == [[b"6"]],
          ([(a[0], a[1]) for a in lsimple + lext if (a[0] is not None) == (a[5] is not None) or "engine-malformed" in (a[1] or "")][:4], kept, after[:1], after[4]))


SIBSET = [x[0] for x in engine_sibling.SETUP if x[0].startswith(("create table own", "insert into own", "create table itm", "insert into itm", "create table tg",
                                                                    "insert into tg", "create table note0"))]
# the PostgreSQL databases, one per run (the mutants run four at once)
SIBDB = "cdb_sib" + os.environ.get("E2E_DB", "")
CORRDB = "cdb_corr" + os.environ.get("E2E_DB", "")
NESTDB = "cdb_nest" + os.environ.get("E2E_DB", "")
CATDB = "cdb_cat" + os.environ.get("E2E_DB", "")
INSUBDB = "cdb_insub" + os.environ.get("E2E_DB", "")
SIBTX = ["begin", engine_sibling.GONE, "select * from gone order by id", "select count(*) from itm where own_id in (select id from gone)",
         "delete from itm where own_id in (select id from gone)", "delete from tg t where exists (select 1 from gone g where g.id = t.own_id)", "commit",
         "select * from gone", "select id from itm order by id", "select id from tg order by id"]
SIBMSG = ["create table ck (id bigint primary key, code text check (length(code) < 3), n integer not null, u integer unique, r bigint references own(id))",
          "insert into ck values (1, 'ab', 1, 1, 1), (2, 'cd', 2, 2, 2)",
          "insert into ck values (3, 'abcd', 1, 3, 1)", "insert into ck values (3, 'ab', null, 3, 1)", "insert into ck values (3, 'ab', 1, 3, 99)",
          "insert into ck values (1, 'ab', 1, 3, 1)", "insert into ck values (3, 'ab', 1, 3, 1), (4, 'abcd', 1, 4, 1)",
          "insert into ck values (3, 'ab', 1, 5, 1), (4, 'ab', 1, 5, 1)", "update ck set code = code || 'xyz'", "update ck set n = null",
          "update ck set r = 77 where id = 2", "update ck set u = 1 where id = 2", "delete from own where id = 1"]


def sibling(d):
    """6dr through the server: temporary tables, connections apart, the erase beside one, the constraints' messages, the long and deep forms."""
    ec.admin("drop database if exists " + SIBDB)
    ec.admin("create database " + SIBDB + " encoding 'UTF8' lc_collate 'C' lc_ctype 'C' template template0")
    pc = Client(ec.PORT, database=SIBDB, user="postgres")
    pc.strict = False
    srv = Server(os.path.join(d, "sib.db"), login=True)
    tok = mint("password", "--effects", ew.ALL)
    c = Client(srv.port, password=tok, database="main")

    def both(f):
        return f(c), f(pc)
    for s in SIBSET:
        both(lambda x: x.query(s))

    def key(a):
        return (a[0], a[4], a[5])
    pairs = [both(lambda x: x.query(s)) for s in SIBTX]
    # the same again, by the extended protocol, and in one Query of several statements (the tables made again)
    for s in ("delete from itm", "delete from tg", "insert into itm values (1, 3, 'x'), (2, 4, 'y'), (3, 1, 'z')", "insert into tg values (1, 3, 'p'), (2, 4, 'q')"):
        both(lambda x: x.query(s))
    pairs += [both(lambda x: x.extended(s, [])) for s in SIBTX]
    for s in ("insert into itm values (1, 3, 'x'), (2, 4, 'y')", "insert into tg values (1, 3, 'p')"):
        both(lambda x: x.query(s))
    pairs.append(both(lambda x: x.query("; ".join(SIBTX[:7]))))
    pairs.append(both(lambda x: x.query("select * from gone")))
    # a table made in a transaction rolled back is gone with it, though it is not `on commit drop`
    pairs += [both(lambda x: x.query(s)) for s in ("begin", "create temp table rb as select id from own", "rollback", "select * from rb")]
    check("6dr: a temporary table made by a SELECT in a transaction, read in FROM, `in` and EXISTS, two DELETEs that use it, committed and gone, and one made in a transaction rolled back gone with it; by the simple "
          "protocol, the extended one and in one Query of several statements: each answer PostgreSQL's (42P01 the engine's `unknown-table` refusal)",
          all(key(e) == key(p) or (p[0] == "42P01" and e[0] is not None and "unknown-table" in (e[1] or "")) for e, p in pairs),
          [(i, e[:2], p[:2], e[4][:3], p[4][:3], e[5], p[5]) for i, (e, p) in enumerate(pairs) if not (key(e) == key(p) or (p[0] == "42P01" and "unknown-table" in (e[1] or "")))][:4])
    # (whatever the Query of several left open is ended: a transaction open on one connection holds the others' statements back)
    both(lambda x: x.query("rollback"))
    # another connection does not see the first's table, and makes its own of that name
    mine = both(lambda x: x.query("create temp table kept as select id, nm from own where id < 3"))
    c2 = Client(srv.port, password=tok, database="main")
    p2 = Client(ec.PORT, database=SIBDB, user="postgres")
    p2.strict = False
    other = (c2.query("select * from kept"), p2.query("select * from kept"))
    own2 = (c2.query("create temp table kept as select id from own where id > 3"), p2.query("create temp table kept as select id from own where id > 3"))
    read2 = (c2.query("select * from kept order by 1"), p2.query("select * from kept order by 1"))
    read1 = both(lambda x: x.query("select * from kept order by 1"))
    c2.close()
    p2.close()
    c3 = Client(srv.port, password=tok, database="main")
    again = c3.query("create temp table kept as select 1 as a")
    erase = c3.query("select cancho_erase('own', '[5]')")
    c3.close()
    check("6dr: another connection does not see a temporary table (42P01, the engine's `unknown-table`) and makes its own of its name; a connection that ended "
          "holding one, and another that makes one of that name; `cancho_erase` refused while one is held",
          mine[0][0] is None and mine[0][5] == mine[1][5] and other[1][0] == "42P01" and "unknown-table" in (other[0][1] or "")
          and key(own2[0]) == key(own2[1]) and key(read2[0]) == key(read2[1]) and key(read1[0]) == key(read1[1]) and again[0] is None
          and "erase-beside-temporary" in (erase[1] or ""), (mine[0][:2], other[0][:2], own2[0][:2], read2[0][4], read1[0][4], again[:2], erase[:2]))
    # the constraints' messages, through the wire
    msgs = [both(lambda x: x.query(s)) for s in SIBMSG]
    check("6dr: %d writes that break a CHECK, a NOT NULL, a REFERENCES, a key or a UNIQUE, single-row and multi-row: the code and the message PostgreSQL 16 sends" % len(msgs),
          all(e[0] == p[0] and e[1] == p[1] for e, p in msgs), [(e[:2], p[:2]) for e, p in msgs if not (e[0] == p[0] and e[1] == p[1])][:4])
    pc.close()

    def tried(f):
        try:
            return f()
        except OSError as x:
            return (None, type(x).__name__, None, None, [], None, None)
    longs = engine_sibling.sib_long()
    lsimple = [tried(lambda: c.query(s)) for s in longs]
    lext = [tried(lambda: c.extended(s, [])) for s in longs]
    kept = c.status
    alive = tried(lambda: Client(srv.port, password=tok, database="main"))
    after = tried(lambda: alive.query("select count(*) from own")) if isinstance(alive, Client) else alive
    if isinstance(alive, Client):
        tried(lambda: alive.close())
    tried(lambda: c.close())
    tried(lambda: srv.stop())
    ec.admin("drop database if exists " + SIBDB)
    check("%d long and deep forms of 6dr, by the simple and the extended protocol: each answered or refused with a SQLSTATE, none engine-malformed, the connection "
          "kept, and the server answering a new connection after them" % len(longs),
          all((a[0] is not None) != (a[5] is not None) and "engine-malformed" not in (a[1] or "") for a in lsimple + lext) and kept != "closed" and after[0] is None,
          ([(a[0], a[1]) for a in lsimple + lext if (a[0] is not None) == (a[5] is not None) or "engine-malformed" in (a[1] or "")][:4], kept, after[:2]))


def nested(d):
    """6ds through the server: the sibling-shaped transaction (temporary tables made by a SELECT, a DELETE whose WHERE is an OR of correlated EXISTS
    whose correlation is no equality of columns, committed) by the simple protocol, in one Query of several statements and by the extended protocol, beside
    PostgreSQL's answers; then 6ds's long and deep forms by both protocols, each answered or refused with a SQLSTATE and the server going on."""
    ec.admin("drop database if exists " + NESTDB)
    ec.admin("create database " + NESTDB + " encoding 'UTF8' lc_collate 'C' lc_ctype 'C' template template0")
    pc = Client(ec.PORT, database=NESTDB, user="postgres")
    pc.strict = False
    srv = Server(os.path.join(d, "nest.db"), login=True)
    tok = mint("password", "--effects", ew.ALL)
    c = Client(srv.port, password=tok, database="main")

    def both(f):
        return f(c), f(pc)

    def key(a):
        return (a[0], a[4], a[5])
    for s, _ in engine_nested.SETUP:
        both(lambda x: x.query(s))
    tx = [x[0] for x in engine_nested.TX]
    again = ["delete from node", engine_nested.SETUP[1][0]]
    pairs = [both(lambda x: x.query(s)) for s in tx + ["select id, path from node order by id", "select * from ntk"]]
    for s in again:
        both(lambda x: x.query(s))
    pairs += [both(lambda x: x.extended(s, [])) for s in tx + ["select id, path from node order by id"]]
    for s in again:
        both(lambda x: x.query(s))
    pairs.append(both(lambda x: x.query("; ".join(tx))))
    pairs.append(both(lambda x: x.query("select id, path from node order by id")))
    check("6ds: the sibling-shaped transaction (two temporary tables made by a SELECT, a count and a DELETE whose WHERE is an OR of EXISTS whose correlation is no "
          "equality of columns, committed and gone) by the simple protocol, the extended one and in one Query of several statements: each answer PostgreSQL's "
          "(42P01 the engine's `unknown-table` refusal)",
          all(key(e) == key(p) or (p[0] == "42P01" and e[0] is not None and "unknown-table" in (e[1] or "")) for e, p in pairs),
          [(i, e[:2], p[:2], e[4][:3], p[4][:3], e[5], p[5]) for i, (e, p) in enumerate(pairs) if not (key(e) == key(p) or (p[0] == "42P01" and "unknown-table" in (e[1] or "")))][:4])
    both(lambda x: x.query("rollback"))
    pc.close()

    def tried(f):
        try:
            return f()
        except OSError as x:
            return (None, type(x).__name__, None, None, [], None, None)
    made = [tried(lambda: c.query(s)) for s in engine_nested.LONG_SETUP]
    longs = engine_nested.nest_long()
    lsimple = [tried(lambda: c.query(s)) for s in longs]
    lext = [tried(lambda: c.extended(s, [])) for s in longs]
    kept = c.status
    alive = tried(lambda: Client(srv.port, password=tok, database="main"))
    after = tried(lambda: alive.query("select count(*) from nl")) if isinstance(alive, Client) else alive
    if isinstance(alive, Client):
        tried(lambda: alive.close())
    tried(lambda: c.close())
    tried(lambda: srv.stop())
    ec.admin("drop database if exists " + NESTDB)
    check("%d long and deep forms of 6ds, by the simple and the extended protocol: each answered or refused with a SQLSTATE, none engine-malformed, the connection "
          "kept, and the server answering a new connection after them" % len(longs),
          all(m[0] is None for m in made) and all((a[0] is not None) != (a[5] is not None) and "engine-malformed" not in (a[1] or "") for a in lsimple + lext)
          and kept != "closed" and after[0] is None and after[4] == [[b"200"]],
          ([(a[0], a[1]) for a in lsimple + lext if (a[0] is not None) == (a[5] is not None) or "engine-malformed" in (a[1] or "")][:4], kept, after[:2]))


CATSET = ["create table gadget (id bigint primary key, name text not null, size integer default 5, flag boolean default true, at timestamptz, note text default 'it''s')",
          "create table widget_part (k1 integer, k2 text, qty integer not null default 0, primary key (k1, k2))",
          "insert into gadget (id, name) values (1, 'one'), (2, 'two')"]
CATASK = [("select count(*) from information_schema.tables where table_schema = 'public' and table_name like '%widget%'", []),
          ("select count(*) from information_schema.columns where column_name like '%widget%'", []),
          ("select count(*) from information_schema.columns where table_name = 'gadget' and column_name ~ 'size|weight|count'", []),
          ("select column_name, data_type, is_nullable, ordinal_position, column_default, character_octet_length from information_schema.columns "
           "where table_name = 'gadget' order by ordinal_position", []),
          ("select table_name, table_schema, table_type from information_schema.tables where table_schema = 'public' order by 1", []),
          ("select exists (select 1 from information_schema.tables where table_name = 'gadget')", []),
          ("select d.c from (select column_name as c from information_schema.columns where table_name = 'widget_part') d order by 1", []),
          ("select column_name, udt_name from information_schema.columns where table_name = $1 order by ordinal_position", ["gadget"]),
          ("select count(*) from information_schema.tables where table_schema = $1 and table_name = $2", ["public", "widget_part"]),
          ("select count(*) from information_schema.tables", []),
          ("select coalesce(table_name, 'x') from information_schema.tables where table_schema = 'public'", []),
          ("select count(*) from pg_index", [])]


def catalog(d):
    """6dt through the server: the views by the simple and the extended protocol, their types, a parameter's described type, the refusals, the long forms."""
    ec.admin("drop database if exists " + CATDB)
    ec.admin("create database " + CATDB + " encoding 'UTF8' lc_collate 'C' lc_ctype 'C' template template0")
    pc = Client(ec.PORT, database=CATDB, user="postgres")
    pc.strict = False
    srv = Server(os.path.join(d, "cat.db"), login=True)
    tok = mint("password", "--effects", ew.ALL)
    c = Client(srv.port, password=tok, database="main")

    def both(f):
        return f(c), f(pc)

    def key(a):
        return (a[0], a[2], a[3], a[4], a[5])
    for s in CATSET:
        both(lambda x: x.query(s))
    simple = [both(lambda x: x.query(s)) for s, params in CATASK if not params]
    ext = [both(lambda x: x.extended(s, params)) for s, params in CATASK]
    answered = [(e, p) for e, p in simple + ext if p[2] is not None and "refused" not in (e[1] or "")]
    refused = [(e, p) for e, p in simple + ext if "refused" in (e[1] or "")]
    check("6dt: %d statements of the views by the simple and the extended protocol (with parameters too): the rows, the names and the types PostgreSQL 16 sends "
          "(19, 1043, 23, 20)" % len(answered),
          len(answered) == 16 and all(key(e) == key(p) for e, p in answered) and any(19 in (e[3] or []) and 1043 in (e[3] or []) for e, _ in answered),
          [(e[:4], p[:4], e[4][:3], p[4][:3]) for e, p in answered if key(e) != key(p)][:3] or len(answered))
    check("6dt: what is refused through the server is refused with its tag (catalog-system, catalog-type, catalog-relation), where PostgreSQL answers",
          sorted(e[1] for e, _ in refused) == sorted(["cancho-db: refused catalog-system"] * 2 + ["cancho-db: refused catalog-type"] * 2 + ["cancho-db: refused catalog-relation"] * 2)
          and all(p[0] is None for _, p in refused), [(e[:2], p[:2]) for e, p in refused])
    # the type of a parameter of no type compared with `table_name`: PostgreSQL's `name`, which src/pinfer.cho does not infer over a view of the catalogue, so
    # the Describe is refused `untyped-parameter` (6ey); declared `text`, the columns' type as PostgreSQL's (19)
    desc = "select column_name from information_schema.columns where table_name = $1"
    pd = both(lambda x: (x.raw(_p(b"", desc) + ew.message(b"D", b"S\0") + _S), getattr(x, "last_params", None)))
    pt = both(lambda x: (x.raw(_p(b"", desc, [25]) + ew.message(b"D", b"S\0") + _S), getattr(x, "last_params", None)))
    check("6dt: Describe of a statement comparing a parameter of no type with `table_name`: refused untyped-parameter (PostgreSQL 19); declared text, the "
          "columns' type as PostgreSQL's (19)", pd[0][0][:2] == ("0A000", "cancho-db: refused untyped-parameter") and pd[1][1] == [19]
          and pt[0][0][0] is None and pt[0][1] == pt[1][1] == [25] and pt[0][0][3] == pt[1][0][3] == [19], (pd[0][0][:4], pd[1][1], pt[0][0][:4], pt[0][1], pt[1][0][:4]))
    pc.close()

    def tried(f):
        try:
            return f()
        except OSError as x:
            return (None, type(x).__name__, None, None, [], None, None)
    made = [tried(lambda: c.query(s)) for s in engine_catalog.LONG_SETUP]
    longs = engine_catalog.cat_long()
    lsimple = [tried(lambda: c.query(s)) for s in longs]
    lext = [tried(lambda: c.extended(s, [])) for s in longs if not s.startswith("create")]
    kept = c.status
    alive = tried(lambda: Client(srv.port, password=tok, database="main"))
    after = tried(lambda: alive.query("select count(*) from information_schema.tables where table_schema = 'public'")) if isinstance(alive, Client) else alive
    if isinstance(alive, Client):
        tried(lambda: alive.close())
    tried(lambda: c.close())
    tried(lambda: srv.stop())
    ec.admin("drop database if exists " + CATDB)
    check("%d long and deep forms of 6dt, by the simple and the extended protocol: each answered or refused with a SQLSTATE, none engine-malformed, the connection "
          "kept, and the server answering a new connection after them" % len(longs),
          all(m[0] is None for m in made) and all((a[0] is not None) != (a[5] is not None) and "engine-malformed" not in (a[1] or "") for a in lsimple + lext)
          and kept != "closed" and after[0] is None and after[4] == [[b"303"]],
          ([(a[0], a[1]) for a in lsimple + lext if (a[0] is not None) == (a[5] is not None) or "engine-malformed" in (a[1] or "")][:4], kept, after[:2], after[4]))


def insub(d):
    """6dw through the server: the shape of an `in` of a UNION past 48 values beside a correlated NOT EXISTS, at 70 and at 3,000 rows, by the simple protocol
    and by the extended one with its sizes as parameters; beside a LEFT JOIN by the extended protocol; a write past 63 values refused engine-too-big; each beside
    PostgreSQL's answer."""
    ec.admin("drop database if exists " + INSUBDB)
    ec.admin("create database " + INSUBDB + " encoding 'UTF8' lc_collate 'C' lc_ctype 'C' template template0")
    pc = Client(ec.PORT, database=INSUBDB, user="postgres")
    pc.strict = False
    srv = Server(os.path.join(d, "insub.db"), login=True)
    c = Client(srv.port, password=mint("password", "--effects", ew.ALL), database="main")

    def both(f):
        return f(c), f(pc)

    def key(a):
        return (a[0], a[4], a[5])
    made = [both(lambda x: x.query(s)) for s, _ in engine_insub.SETUP]
    shape = ("select p.id from pal p where (p.id = $3::bigint or p.id in (select m2.id from crew m1 join crew m2 on m1.team = m2.team where m1.id = $3::bigint and m2.id <= $1::bigint "
             "union select a2.id from seat a1 join seat a2 on a1.box = a2.box where a1.id = $3::bigint and a2.id <= $2::bigint)) " + engine_insub.NOTEX + "order by p.id limit 200")
    pairs = []
    for n in (70, 3000):
        pairs.append(both(lambda x: x.query(engine_insub.SHAPE % (n, n // 2, engine_insub.NOTEX))))
        pairs.append(both(lambda x: x.extended(shape, [str(n), str(n // 2), "1"])))
    pairs.append(both(lambda x: x.extended("select count(*) from pal p where p.id not in (select v from nul where id <= $1::bigint union all select id from seat where box = $2::bigint)", ["300", "1"])))
    # beside a LEFT JOIN (6dw 4), the shape's literals as parameters, the joined table's columns under coalesce
    lshape = (engine_insub.LSHAPE.replace("m1.id = 1", "m1.id = $1::bigint").replace("a1.id = 1", "a1.id = $1::bigint").replace("p.id = 1 or", "p.id = $1::bigint or")
              % (3000, 1500, engine_insub.NOTEX.replace("b.a = 1", "b.a = $1::bigint").replace("b.b = 1", "b.b = $1::bigint")))
    for one in ("1", "5"):
        pairs.append(both(lambda x: x.extended(lshape, [one])))
    written = both(lambda x: x.extended("delete from gone where id in (select id from crew where team = 'u' and id <= $1::bigint union select id from seat where box = 1)", ["600"]))
    pc.close()
    c.close()
    srv.stop()
    ec.admin("drop database if exists " + INSUBDB)
    check("6dw: the shape of an `in` of a UNION of two self-joins past 48 values, under an OR beside a correlated NOT EXISTS, at 70 and 3,000 rows, by the simple "
          "protocol and by the extended one with its sizes as parameters, beside a LEFT JOIN with its literals as parameters, and a `not in` of a UNION ALL with "
          "nulls: each answer PostgreSQL's; a DELETE past 63 "
          "values refused engine-too-big where PostgreSQL deletes",
          all(e[0] is None and p[0] is None for e, p in made) and all(key(e) == key(p) and e[0] is None for e, p in pairs)
          and written[0][0] == "0A000" and "engine-too-big" in (written[0][1] or "") and written[1][0] is None,
          ([(i, e[:2], p[:2], len(e[4] or []), len(p[4] or [])) for i, (e, p) in enumerate(pairs) if key(e) != key(p)][:4], written[0][:2], written[1][:2]))


def main():
    ec.admin("drop database if exists " + CORRDB)
    ec.admin("create database " + CORRDB + " encoding 'UTF8' lc_collate 'C' lc_ctype 'C' template template0")
    pg = ec.Pg(CORRDB)
    for s in SETUP:
        pg.query(s)
    want = []
    for sql, params in ASKED:
        err, _, rows, _ = pg.query(ec.P(sql, *params) if params else sql)
        want.append((err, rows))
    shsetup = [x[0] for x in ec.engine_shapes.lists(ec.P)[0] if str(x[0]).startswith(("create table", "insert into"))]
    for s in shsetup:
        pg.query(s)
    swant = [pg.query(ec.P(sql, *params)) for sql, params, _ in SHAPED]
    perr = pg.query(BOUND)[0]
    pmine = pg.query("select k, y from cq1 where k = 40")[2]
    with tempfile.TemporaryDirectory() as d:
        path = os.path.join(d, "corr.db")
        srv = Server(path, login=True)
        c = Client(srv.port, password=mint("password", "--effects", ew.ALL), database="main")
        made = [c.query(s) for s in SETUP]
        got = [c.extended(sql, params) for sql, params in ASKED]
        bound = c.extended(BOUND, [])
        reader = Client(srv.port, password=mint("password", "--effects", "r:cq1,r:cq1.*"), database="main")
        denied = reader.extended(ASKED[0][0], ASKED[0][1])
        mine = reader.extended("select k, y from cq1 where k = $1", ["40"])
        reader.close()
        c.close()
        srv.stop()
        check("correlated subqueries through the server by the extended protocol, past the text forms: EXISTS with a parameter kept, a count by a key, NOT EXISTS of an OR of "
              "conjunctions with a parameter used twice, `in` with nulls on both sides, the latest value of a key; each as PostgreSQL answers it",
              [m[0] for m in made] == [None] * len(SETUP) and all(g[0] is None and g[4] == w[1] for g, w in zip(got, want)) and all(w[0] is None for w in want),
              [(g[0], g[4][:4], w[1][:4]) for g, w in zip(got, want)])
        check("past the rows its joins may visit, a statement refused engine-too-big (PostgreSQL answers it); a token that may not read the subquery's table refused 42501, "
              "and the one table it may read answered",
              perr is None and bound[0] == "0A000" and "engine-too-big" in (bound[1] or "") and denied[0] == "42501" and mine[0] is None and mine[4] == pmine,
              (perr, bound[:2], denied[:2], mine[:1], mine[4]))
        ew.verified(d, path, SETUP, "a server that answered correlated subqueries", login=True)
        # long statements the pass refuses, on the gate's own tables, in a server of their own (6do As built, found after the build)
        srv = Server(os.path.join(d, "long.db"), login=True)
        c = Client(srv.port, password=mint("password", "--effects", ew.ALL), database="main")
        longs = ec.corr_long()
        made_l = [c.query(s) for s in [x[0] for x in ec.CORRFIXED if str(x[0]).startswith(("create table", "insert into"))]]
        def tried(f):
            # a server whose process ended answers nothing: the connection's error stands for the answer, and fails the check
            try:
                return f()
            except OSError as x:
                return (None, type(x).__name__, None, None, [], None, None)
        simple = [tried(lambda: c.query(s)) for s in longs]
        ext = [tried(lambda: c.extended(s, [])) for s in longs]
        kept = c.status
        alive = tried(lambda: Client(srv.port, password=mint("password", "--effects", ew.ALL), database="main"))
        after = tried(lambda: alive.query("select count(*) from cro")) if isinstance(alive, Client) else alive
        if isinstance(alive, Client):
            tried(lambda: alive.close())
        tried(lambda: c.close())
        tried(lambda: srv.stop())
        # 6dp: the shapes by the extended protocol, and their long and deep forms by both protocols, in a server of their own
        srv = Server(os.path.join(d, "shapes.db"), login=True)
        c = Client(srv.port, password=mint("password", "--effects", ew.ALL), database="main")
        made_s = [c.query(s) for s in shsetup]
        sgot = [c.extended(sql, params) for sql, params, _ in SHAPED]
        sambig = c.extended(AMBIG, [])
        slongs = ec.engine_shapes.shapes_long()
        ssimple = [tried(lambda: c.query(s)) for s in slongs]
        sext = [tried(lambda: c.extended(s, [])) for s in slongs]
        skept = c.status
        salive = tried(lambda: Client(srv.port, password=mint("password", "--effects", ew.ALL), database="main"))
        safter = tried(lambda: salive.query("select count(*) from shw")) if isinstance(salive, Client) else salive
        if isinstance(salive, Client):
            tried(lambda: salive.close())
        tried(lambda: c.close())
        tried(lambda: srv.stop())
        check("6dp's shapes by the extended protocol with parameters (a UNION ordered and cut by a parameter, a two-level count, a json_agg of two keys, a cast of a "
              "scalar subquery and one in parentheses, inside jsonb_pretty, an EXISTS keyed by `||`; a UNION ordered whose items share a name, strpos with a parameter used twice, quiet calls in a left join's WHERE under DISTINCT ON and correlated counts): the rows, the types and the names PostgreSQL gives",
              all(m[0] is None for m in made_s) and all(g[0] is None and w[0] is None and g[4] == w[2] and g[3] == w[1] and g[2] == names for g, w, (_, _, names) in zip(sgot, swant, SHAPED)),
              [(g[0], g[1], g[2], g[3], w[1], g[4][:3], w[2][:3]) for g, w in zip(sgot, swant)])
        check("a UNION ordered as a whole by a name two of its columns have: refused `ambiguous-column`, where PostgreSQL says 42702",
              sambig[0] == "0A000" and sambig[1] == "cancho-db: refused ambiguous-column" and pg.query(AMBIG)[0] == "42702", (sambig[:2], pg.query(AMBIG)[0]))
        check("%d long and deep forms of 6dp's shapes, by the simple and the extended protocol: each answered or refused with a SQLSTATE, the connection kept, and the "
              "server answering a new connection after them" % len(slongs),
              all((a[0] is not None) != (a[5] is not None) for a in ssimple + sext) and skept != "closed" and safter[0] is None and safter[4] == [[b"300"]],
              ([(a[0], a[5]) for a in ssimple + sext if (a[0] is not None) == (a[5] is not None)][:4], skept, safter[:1], safter[4]))
        check("%d long statements the pass refuses, by the simple and the extended protocol: each answered or refused with a SQLSTATE, the connection kept, and the "
              "server answering a new connection after them" % len(longs),
              all(m[0] is None for m in made_l) and all((a[0] is not None) != (a[5] is not None) for a in simple + ext) and kept != "closed"
              and after[0] is None and after[4] == [[b"300"]],
              ([(a[0], a[5]) for a in simple + ext if (a[0] is not None) == (a[5] is not None)][:4], kept, after[:1], after[4]))
        hardening(pg, d)
        sibling(d)
        nested(d)
        catalog(d)
        insub(d)
    ec.admin("drop database if exists " + CORRDB)
    if ew.FAILED:
        print("FAIL engine corr: %d failed" % len(ew.FAILED))
        return 1
    print("PASS engine corr")
    return 0


if __name__ == "__main__":
    sys.exit(main())
