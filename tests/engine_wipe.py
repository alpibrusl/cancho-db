#!/usr/bin/env python3
"""A server whose DELETEs and UPDATEs erase (docs/m3-engine.md 6du), started with `deletes=erase`, beside PostgreSQL 16.

    PG_E2E_PORT=5532 python3 tests/engine_wipe.py ENGINE_SERVER ENGINECHECK [N [SEED]]

  * The differential: random transactions over three tables (a key of text, a key of an integer with an index on a text column, a reference with `on delete
    cascade` and one with `on delete set null`, a text of 20 to 60 kB) erase a "person" as a client does, by DELETEs chosen by conditions and UPDATEs that set
    columns to null, with rows written over in an indexed column, `on conflict do update`, rows inserted and deleted in one transaction, some rolled back, some in
    one Query of several statements; every answer and every table after each transaction PostgreSQL's.
  * The file: after each commit that erased, every value the test ever wrote that no row holds now is in no byte of the page file (whole, or its first 12 bytes;
    of a large one, a piece of its middle too), and every value a row holds is found there. At the end the same of every output of the export tool.
  * Rollback keeps them; `AS OF` a commit before an erasure has no row deleted and the rows updated as they are now; a server without the mode leaves them.
  * TRUNCATE and DROP TABLE; the refusals (a fork: `erase-branches`; a transaction beside the others: `erase-beside-transaction`; a tree whose history is not
    findable by key: `erase-unindexed`), each leaving the values and the rows.
  * A crash: each sync of the run failed in turn (tests/shim/fsync_fail.c); after a start without the fault, an erasure that is there left no value of it.
Every value is this file's invention: `shelf`, `crate`, `box_77`, and random letters.
"""
import os
import random
import re
import subprocess
import sys
import tempfile

ENGINE, HARNESS = sys.argv[1], sys.argv[2]
N = int(sys.argv[3]) if len(sys.argv) > 3 else 300
SEED = int(sys.argv[4]) if len(sys.argv) > 4 else 1
sys.argv = ["engine_wire.py", ENGINE, HARNESS, "1", "1"]
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import engine_wire as ew  # noqa: E402  (the server, the client, the checks)

check, Server, Client, ec = ew.check, ew.Server, ew.Client, ew.ec
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DB = "cdb_wipe" + os.environ.get("E2E_DB", "")
rnd = random.Random(SEED)
SCHEMA = ["create table shelf (k integer primary key, owner text, note text, tag text)",
          "create index shelf_tag on shelf (tag)",
          "create table crate (k text primary key, shelf integer references shelf (k) on delete cascade, label text, big text)",
          "create table box_77 (k integer primary key, crate text references crate (k) on delete set null, memo text)"]


def word(n=16):
    return "w" + "".join(rnd.choice("abcdefghijklmnopqrstuvwxyz") for _ in range(n - 1))


def needles(v):
    """What of a value is searched for: its first 12 bytes, and of a large one a piece of its middle."""
    b = v.encode()
    out = [b[:12]]
    if len(b) > 1000:
        out.append(b[len(b) // 2:len(b) // 2 + 16])
    return out


def found(blob, values, hexed=False):
    """The values of which a piece is in `blob` (`hexed`: as it is, or in hexadecimal, as the export tool writes a row)."""
    pieces = {}
    for v in values:
        for p in needles(v):
            pieces[p] = v
            if hexed:
                pieces[p.hex().encode()] = v
    if not pieces:
        return set()
    rx = re.compile(b"|".join(re.escape(p) for p in pieces))
    return {pieces[m.group(0)] for m in rx.finditer(blob)}


def texts(rows):
    return {x.decode() for r in rows for x in r if x is not None and not x.isdigit() and not x.lstrip(b"-").isdigit()}


class Both:
    """The engine's server and PostgreSQL, each statement on both."""

    def __init__(self, srv, pc):
        self.c, self.p, self.srv, self.bad, self.n = Client(srv.port), pc, srv, [], 0

    def run(self, sql):
        self.n += 1
        a, b = self.c.query(sql), self.p.query(sql)
        if (a[0], a[5], a[4]) != (b[0], b[5], b[4]):
            self.bad.append((sql[:120], (a[0], a[1], a[5], a[4][:3]), (b[0], b[5], b[4][:3])))
        return a

    def tables(self):
        rows = []
        for t in ("shelf", "crate", "box_77"):
            rows += self.run("select * from %s order by k" % t)[4]
        return rows


def pg():
    ec.admin("drop database if exists " + DB)
    ec.admin("create database " + DB + " encoding 'UTF8' lc_collate 'C' lc_ctype 'C' template template0")
    pc = Client(ec.PORT, database=DB, user="postgres")
    pc.strict = False
    return pc


def big():
    return "L" + word(15) + "".join(rnd.choice("abcdefghijklmnopqrstuvwxyz0123456789") for _ in range(rnd.randint(20000, 60000)))


def seed_rows(b, written, shelves=range(1, 25)):
    for k in shelves:
        o, n, t = word(), word(), word()
        written.update((o, n, t))
        b.run("insert into shelf values (%d, '%s', '%s', '%s')" % (k, o, n, t))
        for i in range(2):
            ck, lb = "c%d_%d_%s" % (k, i, word(10)), word()
            bg = big() if rnd.random() < 0.25 else word()
            written.update((ck, lb, bg))
            b.run("insert into crate values ('%s', %d, '%s', '%s')" % (ck, k, lb, bg))
            m = word()
            written.add(m)
            b.run("insert into box_77 values (%d, '%s', '%s')" % (k * 10 + i, ck, m))


def erasure(b, written, x, alive):
    """The statements of one erasure of the shelf `x`, as a client writes them, with something written over beside it."""
    st = ["delete from crate where shelf = %d" % x, "update shelf set owner = null, note = null where k = %d" % x]
    if rnd.random() < 0.5 and len(alive) > 1:
        y, t = rnd.choice(alive), word()
        written.add(t)
        st.append("update shelf set tag = '%s' where k = %d" % (t, y))
    if rnd.random() < 0.4:
        z, o, n = 1000 + rnd.randint(0, 10 ** 6), word(), word()
        written.update((o, n))
        st += ["insert into shelf values (%d, '%s', '%s', null)" % (z, o, n), "update shelf set owner = '%s' where k = %d" % (word(), z), "delete from shelf where k = %d" % z]
        written.add(st[-2].split("'")[1])
    if rnd.random() < 0.4 and alive:
        y, n = rnd.choice(alive), word()
        written.add(n)
        st.append("insert into shelf values (%d, null, '%s', null) on conflict (k) do update set note = excluded.note" % (y, n))
    if rnd.random() < 0.3:
        st.append("update crate set big = null where shelf = %d" % rnd.choice(alive or [x]))
    return st


def search(path, written, present, what):
    data = open(path, "rb").read()
    gone = set(written) - present
    left = found(data, gone)
    here = found(data, present)
    return left, set(present) - here, len(gone)


def differential(d):
    pc = pg()
    srv = Server(os.path.join(d, "diff.db"), erasing=True)
    b, written = Both(srv, pc), set()
    for s in SCHEMA:
        b.run(s)
    seed_rows(b, written)
    alive = list(range(1, 25))
    nxt, odd, commits, rollbacks, checked, lingered = 25, [], 0, 0, 0, 0
    T = max(30, N // 6)
    for t in range(T):
        if (not alive or rnd.random() < 0.25) and t < T - 1:
            # a client's other work: rows put in, nothing written over
            seed_rows(b, written, [nxt])
            alive.append(nxt)
            nxt += 1
            continue
        x = rnd.choice(alive)
        st = erasure(b, written, x, [a for a in alive if a != x])
        # the last is committed: what a rolled-back transaction itself wrote stays in pages it freed until the next commit that erases (a limit, 6du)
        back = t % 5 == 3 and t < T - 1
        before = b.tables()
        if rnd.random() < 0.3:
            b.run("; ".join(["begin"] + st + ["rollback" if back else "commit"]))
        else:
            for s in ["begin"] + st + ["rollback" if back else "commit"]:
                b.run(s)
        rows = b.tables()
        present = texts(rows)
        if back:
            rollbacks += 1
            if rows != before:
                odd.append(("rolled back, and the rows moved", t))
            left, missing, _ = search(srv.path, written, present, "rollback")
            lingered += len(left)
            if missing:
                odd.append(("a value a row holds is not in the file after a rollback", sorted(missing)[:3]))
            continue
        commits += 1
        alive.remove(x)
        left, missing, ngone = search(srv.path, written, present, "commit")
        checked += ngone
        if left:
            odd.append(("after the commit of an erasure, values no row holds are in the file", t, sorted(left)[:3]))
        if missing:
            odd.append(("a value a row holds is not in the file", t, sorted(missing)[:3]))
    check("6du: %d erasing transactions committed and %d rolled back, each statement and every table after each PostgreSQL's (%d statements)" % (commits, rollbacks, b.n),
          not b.bad, b.bad[:3])
    check("6du: after each commit no value the test wrote that no row holds is in the page file (%d searched in all), every value a row holds is; after a rollback every one a row holds is (and %d values only the rolled-back transactions wrote were still in the file until the next commit)" % (checked, lingered),
          not odd and commits >= 5 and rollbacks >= 1, odd[:4])
    # every output of the export tool, at the end
    rows = b.tables()
    present = texts(rows)
    gone = set(written) - present
    bad = []
    for what in ("log", "facts", "tokens", "stmts", "live", "pages"):
        r = subprocess.run([os.path.join(ROOT, "build", "logexport"), srv.path, what], capture_output=True)
        if r.returncode != 0:
            bad.append((what, r.returncode, r.stderr[:100]))
        elif found(r.stdout, gone, True):
            bad.append((what, sorted(found(r.stdout, gone, True))[:2]))
        elif what == "live" and found(r.stdout, present, True) != present:
            bad.append((what, "a value a row holds is not in the dump"))
    check("6du: no value no row holds is in any output of the export tool (log, facts, tokens, statements, the live dump, the pages); the dump has values the rows hold",
          not bad, bad)
    b.c.close()
    srv.stop()
    pc.close()


def setup(d, name, erasing=True, key=True):
    srv = Server(os.path.join(d, name), erasing=erasing, key=key)
    c = Client(srv.port)
    vals = {"owner": word(), "note": word(), "crate": "c1_" + word(12), "label": word(), "big": big(), "memo": word(), "other": word()}
    for s in SCHEMA + ["insert into shelf values (1, '%s', '%s', 'tag1'), (2, '%s', 'n2', 'tag2')" % (vals["owner"], vals["note"], vals["other"]),
                       "insert into crate values ('%s', 1, '%s', '%s')" % (vals["crate"], vals["label"], vals["big"]),
                       "insert into box_77 values (1, '%s', '%s')" % (vals["crate"], vals["memo"])]:
        c.query(s)
    return srv, c, vals


GONE = ("note", "crate", "label", "big", "memo", "owner")
ERASE = ["begin", "delete from box_77 where k = 1", "delete from crate where shelf = 1", "update shelf set owner = null, note = null where k = 1", "commit"]


def fixed(d):
    # AS OF a commit before the erasure, and the values gone
    srv, c, v = setup(d, "asof.db")
    c1 = c.query("select cancho_last_commit()")[4][0][1].decode()
    got = [c.query(s)[5] for s in ERASE]
    left = found(open(srv.path, "rb").read(), [v[k] for k in GONE])
    past = [c.query("select k, owner, note from shelf as of '%s' order by k" % c1)[4], c.query("select k from crate as of '%s'" % c1)[4],
            c.query("select k from box_77 as of '%s'" % c1)[4]]
    check("6du: the erasure answered as PostgreSQL's (BEGIN, DELETE 1, DELETE 1, UPDATE 1, COMMIT); none of its values in the page file; as of a commit before it, the crate and the box "
          "are not there and the shelf is as it is now",
          got == ["BEGIN", "DELETE 1", "DELETE 1", "UPDATE 1", "COMMIT"] and not left and past == [[[b"1", None, None], [b"2", v["other"].encode(), b"n2"]], [], []],
          (got, sorted(left), past))
    c.close()
    srv.stop()
    # without the mode, the same erasure leaves them (the server's default is as it was)
    srv, c, v = setup(d, "plain.db", erasing=False)
    for s in ERASE:
        c.query(s)
    left = found(open(srv.path, "rb").read(), [v[k] for k in GONE])
    check("6du: a server without `deletes=erase` leaves the values of the same erasure in the page file (the gate can fail)", len(left) == len(GONE), sorted(left))
    c.close()
    srv.stop()
    # TRUNCATE and DROP TABLE
    srv, c, v = setup(d, "drop.db")
    got = [c.query(s)[5] for s in ("truncate box_77", "begin", "drop table box_77", "delete from crate", "commit")]
    left = found(open(srv.path, "rb").read(), [v[k] for k in ("memo", "crate", "label", "big")])
    here = found(open(srv.path, "rb").read(), [v["owner"], v["note"]])
    check("6du: TRUNCATE, then DROP TABLE and a DELETE of every row in a transaction: none of their values in the page file, the values of the rows kept found",
          got == ["TRUNCATE TABLE", "BEGIN", "DROP TABLE", "DELETE 1", "COMMIT"] and not left and len(here) == 2, (got, sorted(left), sorted(here)))
    c.close()
    srv.stop()
    # a rollback keeps them, and a statement of its own erases as a transaction does
    srv, c, v = setup(d, "back.db")
    got = [c.query(s)[5] for s in ERASE[:-1] + ["rollback"]]
    kept = found(open(srv.path, "rb").read(), [v[k] for k in GONE])
    one = c.query("delete from box_77 where memo = '%s'" % v["memo"])[5]
    left = found(open(srv.path, "rb").read(), [v["memo"]])
    check("6du: the erasure rolled back leaves every value in the file and the rows as they were; a DELETE of its own erases what it removes",
          got[-1] == "ROLLBACK" and len(kept) == len(GONE) and c.query("select count(*) from crate")[4] == [[b"1"]] and one == "DELETE 1" and not left, (got, sorted(kept), one, left))
    c.close()
    srv.stop()
    indexes(d)
    refusals(d)
    crash(d)


def indexes(d):
    """The entries of a table's indexes and the keys of its history, in the internal pages too (6bc, 6bo): enough rows that many entries are the bounds
    of a leaf, two indexes, rows put in and written over in one transaction (the values they were put in with are in no history entry), a history written
    by a server without the mode, erased by one with it (its versions are in no note), and half the rows of a table of text keys deleted, so that the
    leaves of its keys, its history and its entries by key stay, with the bounds of what was deleted in them."""
    path = os.path.join(d, "ix.db")
    srv = Server(path)
    c = Client(srv.port)
    R = 1500
    val = lambda tag, i: "%s%04d%s" % (tag, i, word(19))
    va = [val("a", i) for i in range(R)]
    vb = [val("b", i) for i in range(R)]
    c.query("create table crate (k integer primary key, label text, shelf text)")
    c.query("create index crate_label on crate (label)")
    c.query("create index crate_shelf on crate (shelf)")
    kb = [val("k", i) for i in range(R)]
    c.query("create table box_77 (k text primary key, n integer, memo text)")
    for i in range(0, R, 300):
        c.query("insert into box_77 values " + ", ".join("('%s', %d, '%s')" % (kb[j], j, "m" + kb[j]) for j in range(i, i + 300)))
    c.query("update box_77 set memo = 'w' || memo")
    for i in range(0, R, 300):
        c.query("insert into crate values " + ", ".join("(%d, '%s', '%s')" % (j, va[j], "s" + va[j]) for j in range(i, i + 300)))
    # without the mode: every row written over, so that its first values are in the history only. Each value written over keeps its place in the index
    # (its first five or six bytes are kept), so that a leaf's first entry, a bound in the internal page above it, is deleted from the leaf and the bound stays
    c.query("update crate set label = substr(label, 1, 5) || '_' || k || 'qqqqqqqq', shelf = substr(shelf, 1, 6) || '_' || k || 'qqqqqqqq'")
    c.close()
    srv.stop()
    srv = Server(path, erasing=True)
    c = Client(srv.port)
    got = [c.query("begin")[5]]
    # rows put in and written over in one transaction: the values they were put in with are in no history entry, only in the notes
    for i in range(0, R, 300):
        got.append(c.query("insert into crate values " + ", ".join("(%d, '%s', '%s')" % (R + j, vb[j], "s" + vb[j]) for j in range(i, i + 300)))[5])
    got.append(c.query("update crate set label = substr(label, 1, 5) || '~' || k || 'qqqqqqqq', shelf = substr(shelf, 1, 6) || '~' || k || 'qqqqqqqq'")[5])
    got.append(c.query("delete from box_77 where n % 2 = 0")[5])
    got.append(c.query("commit")[5])
    data = open(path, "rb").read()
    mid = ["%s%04d_%dqqqqqqqq" % (p, i, i) for i in range(R) for p in ("a", "sa")]
    left = found(data, va + vb + ["s" + v for v in va + vb] + mid + kb[0::2] + ["m" + v for v in kb[0::2]] + ["wm" + v for v in kb[0::2]])
    kept = found(data, kb[1::2])
    rows = c.query("select count(*) from crate where label = 'a0007~7qqqqqqqq' and shelf = 'sa0007~7qqqqqqqq'")[4]
    check("6du: %d rows of a table of two indexes written over by a server without the mode and then by one with it, and %d put in and written over in one transaction, half of %d rows of text keys deleted: "
          "none of their earlier values, nor their 12 first bytes, in the page file, its internal pages included" % (R, R, R),
          got == ["BEGIN"] + ["INSERT 0 300"] * (R // 300) + ["UPDATE %d" % (2 * R), "DELETE %d" % (R // 2), "COMMIT"] and not left and len(kept) == R // 2 and rows == [[b"1"]],
          (got, len(left), sorted(left)[:3], len(kept), rows))
    c.close()
    srv.stop()


def refusals(d):
    # a fork shares the pages: the commit is refused, and rolled back
    srv, c, v = setup(d, "fork.db")
    fk = c.query("select cancho_fork('side_77')")
    got = [c.query(s) for s in ERASE]
    alone = c.query("delete from box_77 where k = 1")
    kept = found(open(srv.path, "rb").read(), [v[k] for k in GONE])
    check("6du: with a fork, the COMMIT of an erasure is refused erase-branches (55000) and rolled back, a DELETE of its own too; the rows and their values are there",
          fk[0] is None and (got[-1][0], got[-1][1]) == ("55000", "cancho-db: refused erase-branches") and (alone[0], alone[1]) == ("55000", "cancho-db: refused erase-branches")
          and c.query("select count(*) from box_77")[4] == [[b"1"]] and len(kept) == len(GONE), (fk[:2], [(g[0], g[1], g[5]) for g in got], alone[:2], sorted(kept)))
    c.close()
    srv.stop()
    # a transaction beside the others, open meanwhile, or the erasure's own
    srv, c, v = setup(d, "side.db")
    s2 = Client(srv.port)
    s2.query("begin isolation level repeatable read")
    s2.query("select count(*) from shelf")
    got = [c.query(s) for s in ERASE]
    alone = c.query("delete from box_77 where k = 1")
    s2.query("commit")
    own = [c.query(s) for s in ["begin isolation level repeatable read"] + ERASE[1:]]
    kept = found(open(srv.path, "rb").read(), [v[k] for k in GONE])
    after = [c.query(s)[5] for s in ERASE]
    left = found(open(srv.path, "rb").read(), [v[k] for k in GONE])
    want = ("25001", "cancho-db: refused erase-beside-transaction")
    check("6du: while a transaction beside the others is open, the COMMIT of an erasure and a DELETE of its own are refused erase-beside-transaction (25001); an erasure that is one "
          "beside the others too; the rows and their values are there, and once none is open the erasure commits and leaves none",
          (got[-1][0], got[-1][1]) == want and (alone[0], alone[1]) == want and (own[-1][0], own[-1][1]) == want and len(kept) == len(GONE) and after[-1] == "COMMIT" and not left,
          ([(g[0], g[1]) for g in got], alone[:2], [(g[0], g[1]) for g in own], sorted(kept), after, sorted(left)))
    s2.close()
    c.close()
    srv.stop()
    # what a transaction rolled back wrote over is not counted against the next one, nor is a merge's writing over (its own, 6dd)
    srv, c, v = setup(d, "next.db")
    back = [c.query(s)[5] for s in ERASE[:-1] + ["rollback"]]
    s2 = Client(srv.port)
    s2.query("begin isolation level repeatable read")
    s2.query("select count(*) from shelf")
    nxt = [(lambda a: (a[0], a[5]))(c.query(s)) for s in ["begin", "insert into shelf values (9, 'q', 'q', 'q')", "commit", "insert into shelf values (10, 'q', 'q', 'q')"]]
    s2.query("commit")
    s2.close()
    c.close()
    srv.stop()
    # the branch and its writing over by a server without the mode (with it, a write over a row is refused while there is a fork), the merge by one with it
    srv = Server(srv.path)
    c = Client(srv.port)
    fk = c.query("select cancho_fork('feat')")
    f = Client(srv.port, database="feat")
    fu = f.query("update shelf set note = 'n2_feat' where k = 2")
    f.close()
    c.close()
    srv.stop()
    srv = Server(srv.path, erasing=True)
    c = Client(srv.port)
    f = Client(srv.port, database="feat")
    mg = c.query("select cancho_merge('feat')")
    now = c.query("select note from shelf where k = 2")[4]
    check("6du: a transaction rolled back after writing over rows, then (a transaction beside the others open) a transaction of inserts and an insert of its own: answered "
          "as without the mode; a merge that writes over a row is not refused (its writes are its own, 6dd)",
          back[-1] == "ROLLBACK" and nxt == [(None, "BEGIN"), (None, "INSERT 0 1"), (None, "COMMIT"), (None, "INSERT 0 1")] and fk[0] is None and fu[5] == "UPDATE 1"
          and mg[0] is None and now == [[b"n2_feat"]], (back, nxt, fk[:2], fu[:2], mg[:2], now))
    f.close()
    c.close()
    srv.stop()
    # a tree whose history is not all findable by key (a file from before 6bi, made so by the test program)
    srv, c, v = setup(d, "old.db")
    c.close()
    srv.stop()
    r = subprocess.run([HARNESS, srv.path], input="!unindex\n!commit\n", capture_output=True, text=True)
    srv = Server(srv.path, erasing=True)
    c = Client(srv.port)
    got = c.query("delete from box_77 where k = 1")
    kept = found(open(srv.path, "rb").read(), [v["memo"]])
    check("6du: on a tree whose history is not findable by key a DELETE is refused erase-unindexed, and the row and its value are there",
          "unindexed" in r.stdout and (got[0], got[1]) == ("0A000", "cancho-db: refused erase-unindexed") and kept == {v["memo"]} and c.query("select count(*) from box_77")[4] == [[b"1"]],
          (r.stdout[-80:], got[:2], kept))
    c.close()
    srv.stop()


def crash(d):
    """Each sync of a run that erases, failed in turn (6bm's shim): after a start without the fault, an erasure that is there left no value of it in the file."""
    lib = os.path.join(d, "fsync_fail.so")
    built = subprocess.run(["cc", "-shared", "-fPIC", "-O1", "-o", lib, os.path.join(ROOT, "tests", "shim", "fsync_fail.c"), "-ldl"], capture_output=True, text=True)
    if built.returncode != 0:
        check("6du: the shim that makes a sync fail is built", False, built.stderr[:300])
        return
    vals = [word() for _ in range(4)]
    plan = ["create table shelf (k integer primary key, owner text, note text)", "create index shelf_note on shelf (note)",
            "insert into shelf values (1, '%s', '%s'), (2, '%s', '%s')" % tuple(vals),
            "begin", "update shelf set owner = null, note = null where k = 1", "delete from shelf where k = 2", "commit", "insert into shelf values (3, 'x', 'y')"]
    n, hit, odd = 0, 0, []
    while n < 80:
        n += 1
        path = os.path.join(d, "crash%d.db" % n)
        os.environ.update(LD_PRELOAD=lib, FSYNC_FAIL_AT=str(n), FSYNC_COUNT_FILE=path + ".calls")
        flight = None
        try:
            try:
                srv = Server(path, erasing=True)
            except SystemExit:
                flight = "start"
            if flight is None:
                c = Client(srv.port)
                for i, q in enumerate(plan):
                    got = c.query(q)
                    if got[0] or c.status == "closed":
                        flight = i
                        break
                c.close(flight is None)
                if flight is None:
                    srv.stop()
                else:
                    try:
                        srv.p.wait(timeout=10)
                    except subprocess.TimeoutExpired:
                        srv.stop(9)
        finally:
            for k in ("LD_PRELOAD", "FSYNC_FAIL_AT", "FSYNC_COUNT_FILE"):
                os.environ.pop(k, None)
        if flight is None:
            break
        if flight == "start" or not isinstance(flight, int) or flight < 4:
            continue
        hit += 1
        try:
            srv = Server(path, erasing=True)
        except SystemExit:
            odd.append((n, "does not start again"))
            continue
        c = Client(srv.port)
        rows = c.query("select k, owner, note from shelf order by k")[4]
        c.close()
        srv.stop()
        left = found(open(path, "rb").read(), vals)
        if rows[:1] == [[b"1", None, None]]:
            # the erasure is there: nothing of what it erased is
            if left or [b"2", vals[2].encode(), vals[3].encode()] in rows:
                odd.append((n, "the erasure is there and so are", sorted(left), rows))
        elif rows[:2] != [[b"1", vals[0].encode(), vals[1].encode()], [b"2", vals[2].encode(), vals[3].encode()]]:
            odd.append((n, "the erasure is not there and the rows are not as before it", rows))
    check("6du: a sync failed at each of %d places of a run that erases (%d during the erasure or after it): after a start without the fault, the erasure is there and none of its "
          "values is in the page file, or it is not and the rows are as before" % (n - 1, hit), not odd and hit >= 3, odd[:3])


def bigmerge(d):
    # a merge under the mode of as many rows as a commit takes (4,000: one of 6,000 is refused commit-too-large, with or without the mode, 6du as built):
    # it is answered, its writes its own (6dd), not erased and not refused
    n = 4000
    srv = Server(os.path.join(d, "bigmerge.db"))
    c = Client(srv.port)
    made = [c.query(s)[5] for s in ["create table crate_77 (k bigint primary key, tag text)", "create index crate_77_tag on crate_77 (tag)",
                                    ] + ["insert into crate_77 select g, 'a' from generate_series(%d, %d) g" % (i + 1, i + 2000) for i in range(0, n, 2000)]]
    fk = c.query("select cancho_fork('wide')")
    f = Client(srv.port, database="wide")
    fu = [f.query("update crate_77 set tag = 'b' where k > %d and k <= %d" % (i, i + 2000))[5] for i in range(0, n, 2000)]
    f.close()
    c.close()
    srv.stop()
    srv = Server(srv.path, erasing=True)
    c = Client(srv.port)
    mg = c.query("select cancho_merge('wide')")
    now = c.query("select tag, count(*) from crate_77 group by tag")[4]
    check("6du: a merge under the mode that writes over %d rows of a table and its index is answered as without the mode" % n,
          made[2:] == ["INSERT 0 2000"] * (n // 2000) and fk[0] is None and fu == ["UPDATE 2000"] * (n // 2000) and mg[0] is None and now == [[b"b", str(n).encode()]],
          (made[:3], fk[:2], fu[:2], mg[:2], now))
    c.close()
    srv.stop()


with tempfile.TemporaryDirectory() as d:
    differential(d)
    fixed(d)
    bigmerge(d)
    ec.admin("drop database if exists " + DB)

if ew.FAILED:
    print("FAILED: %d checks" % len(ew.FAILED))
    sys.exit(1)
print("engine_wipe: all checks passed")
