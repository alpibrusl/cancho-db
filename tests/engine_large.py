#!/usr/bin/env python3
"""Large values (docs/m3-engine.md 6dh): a text longer than 512 bytes is stored out of line, in parts of the tree, and is whole wherever a statement reads it.

    PG_E2E_PORT=5532 python3 tests/engine_large.py build/enginecheck [STATEMENTS] [SEED]

  * The differential (`tests/engine_check.py`'s harness): a random history over a table whose texts are 0 to 60,000 bytes long, many around 512 and the
    768-byte part, through inserts, updates of the large column and of another, `||`, a key changed, deletes, RETURNING, transactions committed and rolled
    back, a check with `length`, and selects with `length`, `octet_length`, `=`, `like`, `~`, `||`, `coalesce`. Every answer, every change (its images
    hashed whole) and every commit's facts are PostgreSQL's; the only refusals are of what this part refuses: a large value in a key, in an indexed or a
    unique column, and a value over the buffers (`engine-too-big`), each beside what PostgreSQL answers.
  * The page file: a value let go is taken out of it. A version written over in its own transaction, a trimmed one, a rolled back one, an erased one with
    every version it had (the erase test of 6bf with a 50 kB value): two commits and a sweep later no part of it is in the file, in this process and after a
    restart; a value two versions share stays while one names it.
  * The past and branches: AS OF before and after an update of a large value, after a restart and a sweep; a fork written on each side, where the two trees
    give one id to two values.
"""
import os
import random
import re
import subprocess
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import engine_check as ec  # noqa: E402  (its harness: the client of PostgreSQL, the run of the engine, and `compare`)

EXE = sys.argv[1]
N = int(sys.argv[2]) if len(sys.argv) > 2 else 400
SEED = int(sys.argv[3]) if len(sys.argv) > 3 else 1
DB = os.environ.get("E2E_DB", "cdb_enginecheck") + "_large"
FAILED = []
LETTERS = "bcdfghjklmnpqrstvwxz"


def check(name, ok, detail=""):
    print(("ok   " if ok else "FAIL ") + name + ("" if ok else "   " + str(detail)[:600]))
    if not ok:
        FAILED.append(name)


def word(rng, n):
    """A text of exactly `n` bytes: letters, and now and then a character of two bytes, a quote or a backslash (each an escape in an image; the test program reads a statement a line)."""
    out = []
    left = n
    while left > 0:
        r = rng.random()
        if r < 0.01 and left >= 2:
            out.append("é")
            left -= 2
        elif r < 0.015:
            out.append(rng.choice(["'", '"', "\\", "%"]))
            left -= 1
        else:
            out.append(rng.choice(LETTERS))
            left -= 1
    return "".join(out)


def lit(s):
    return "'" + s.replace("'", "''") + "'"


SIZES = [0, 1, 17, 255, 511, 512, 513, 514, 767, 768, 769, 1023, 1535, 1536, 1537, 2303, 2304, 2305, 3840, 7680, 10000, 50000, 59999, 60000]


def size(rng):
    if rng.random() < 0.6:
        return rng.choice(SIZES)
    return rng.randrange(0, 60001)


def small(rng):
    # (the second text of a row stays in it or is large: two values of 500 bytes each are more than a row of the tree holds, and refused as before; and the
    # values of a row together are at most 65,536 bytes, so it is at most 4,000 beside the first's 60,800)
    return rng.choice([0, 3, 100, 200] if rng.random() < 0.6 else [513, 768, 769, 1600, 2999, 3000, 4000])


def generate(rng, n):
    """(sql, how it is compared, table, whether the engine may refuse it)."""
    st = [("create table lv (k integer primary key, a text, n integer, c text, check (length(c) < 3000))", "ddl", "lv", False),
          ("create table lk (k text primary key, v integer)", "ddl", "lk", False),
          ("create table lu (k integer primary key, s text unique, t text)", "ddl", "lu", False),
          ("create index lu_t on lu (t)", "ddl", "lu", False)]
    # one large value twice in a unique column: PostgreSQL's second is 23505, the engine refuses both
    same = word(rng, 700)
    st += [("insert into lu values (%d, %s, 'x')" % (k, lit(same)), "write", "lu", True) for k in (90, 91)]
    seen = set()
    values = []          # texts that were written, to be asked for by value
    intxn = False
    while len(st) < n:
        r = rng.random()
        if not intxn and r < 0.05:
            st.append(("begin", "ddl", "lv", False))
            intxn = True
            continue
        if intxn and r < 0.15:
            st.append((rng.choice(["commit", "commit", "rollback"]), "ddl", "lv", False))
            intxn = False
            continue
        k = rng.randrange(1, 25)
        if r < 0.33:
            rows = []
            many = rng.choice([1, 1, 1, 2, 3])
            for _ in range(many):
                # (a statement is at most 65,536 bytes once lowered: several rows are of smaller values)
                a = word(rng, size(rng) if many == 1 else rng.choice(SIZES[:16]))
                values.append(a)
                kk = rng.randrange(1, 25)
                rows.append("(%d, %s, %d, %s)" % (kk, "null" if rng.random() < 0.05 else lit(a), rng.randrange(100), lit(word(rng, small(rng)))))
            ret = rng.choice(["", "", "", " returning k, a, n"])
            if many == 1 and rng.random() < 0.25:
                # an insert that finds its key there takes the new value over the row's (6ce), or leaves the row as it is
                ret = rng.choice([" on conflict (k) do update set a = excluded.a, n = excluded.n", " on conflict do nothing"]) + ret
            st.append(("insert into lv values %s%s" % (", ".join(rows), ret), "write", "lv", False))
        elif r < 0.45:
            a = word(rng, size(rng))
            values.append(a)
            ret = rng.choice(["", "", " returning k, a"])
            st.append(("update lv set a = %s where k = %d%s" % (lit(a), k, ret), "write", "lv", False))
        elif r < 0.53:
            st.append(("update lv set n = n + 1 where k %s %d" % (rng.choice(["=", "=", "<"]), k), "write", "lv", False))
        elif r < 0.57:
            # (which may make it more than 65,535 bytes, after a few)
            st.append(("update lv set a = a || %s where k = %d" % (lit(word(rng, rng.choice([1, 300, 800]))), k), "write", "lv", True))
        elif r < 0.6:
            st.append(("update lv set c = %s where k = %d" % (lit(word(rng, rng.choice([10, 600, 2999, 3000, 4000]))), k), "write", "lv", False))
        elif r < 0.62:
            st.append(("update lv set a = a where k = %d" % k, "write", "lv", False))
        elif r < 0.65:
            # a key changed: the row is another row, its values written again under ids of their own
            st.append(("update lv set k = k + 100 where k = %d" % k, "write", "lv", False))
        elif r < 0.71:
            st.append(("delete from lv where k %s %d%s" % (rng.choice(["=", "=", ">"]), k, rng.choice(["", " returning k, a"])), "write", "lv", False))
        elif r < 0.74:
            # a key, a unique column, an indexed column: a large value there is refused (and a key of more than 184 bytes was before)
            v = word(rng, rng.choice([100, 600, 3000]))
            st.append(("insert into lk values (%s, %d)" % (lit(v), k), "write", "lk", len(v.encode()) > 180))
        elif r < 0.77:
            v = word(rng, rng.choice([20, 700, 5000]))
            if rng.random() < 0.5:
                st.append(("insert into lu values (%d, %s, 'x%d')" % (k, lit(v), k), "write", "lu", len(v.encode()) > 512))
            else:
                st.append(("insert into lu values (%d, 'y%d', %s)" % (k, k, lit(v)), "write", "lu", len(v.encode()) > 512))
        elif r < 0.8:
            # more than the buffers hold: a value of more than 65,535 bytes
            st.append(("select k, length(a || a) from lv order by k", "order", "lv", True))
        else:
            q = rng.choice([
                "select k, length(a), octet_length(a) from lv order by k",
                "select k, a from lv order by k",
                "select k, a, c from lv where k = %d" % k,
                "select k, a || '!' from lv order by k",
                "select k, coalesce(a, 'none'), n from lv order by k",
                "select k, a like '%%b%%' from lv order by k",
                "select k, a ~ 'bc' from lv order by k",
                "select count(*), sum(length(a)), max(octet_length(c)) from lv",
                "select k from lv where length(a) > 768 order by k",
                "select k from lv where a like '%%z%%' order by k",
            ])
            if values and rng.random() < 0.3:
                q = "select k, n from lv where a = %s order by k" % lit(rng.choice(values))
            st.append((q, "order", "lv", False))
    if intxn:
        st.append(("commit", "ddl", "lv", False))
    return st


def differential(pg):
    stmts = generate(random.Random(SEED), N)
    with tempfile.TemporaryDirectory() as d:
        path = os.path.join(d, "large.db")
        half = len(stmts) // 2
        inside = False
        for j, s in enumerate(stmts):
            if j >= half and not inside:
                half = j
                break
            if s[0] == "begin":
                inside = True
            elif s[0] in ("commit", "rollback"):
                inside = False
        eng = ec.run_engine(path, [s[0] for s in stmts[:half]] + ["!commit", "!sweep"])
        eng += ec.run_engine(path, [s[0] for s in stmts[half:]] + ["!commit"])
    # what is refused is only what may be
    wrong = [(i, s[0][:80], eng[i][0]) for i, s in enumerate(stmts) if eng[i] and eng[i][0].startswith("refused") and not s[3]]
    check("of %d statements, the engine refuses none but those it may (a large value in a key, a unique or an indexed column; a value over 65,535 bytes)" % len(stmts), not wrong, wrong[:4])
    tags = sorted(set(eng[i][0] for i, s in enumerate(stmts) if s[3] and eng[i] and eng[i][0].startswith("refused")))
    check("what it refuses of those it refuses engine-too-big (%s)" % tags, tags == ["refused engine-too-big"], tags)
    counts, fails, _, _ = ec.compare(pg, [(s[0], s[1], s[2]) for s in stmts], eng, False)
    big = sum(1 for s in stmts if s[1] == "write" and re.search(r"'[^']{513,}", s[0]))
    check("every answer, change and fact is PostgreSQL's (%s; %d statements write a value over 512 bytes)" % (", ".join("%s=%d" % kv for kv in sorted(counts.items())), big),
          fails == 0 and counts.get("agree-changes", 0) > N // 5 and counts.get("agree-facts", 0) > N // 10 and counts.get("agree-returning", 0) > 0, counts)


def run(path, lines, seed=1):
    r = subprocess.run([EXE, path], input="\n".join(["!seed %064x" % seed] + lines) + "\n", capture_output=True, text=True)
    if r.returncode != 0:
        check("the engine ran", False, "status %d: %s %s" % (r.returncode, r.stdout[-300:], r.stderr[-300:]))
    return r.stdout.split("\n")


def heads(out):
    """The first line of each statement's answer."""
    blocks, cur = [], []
    for line in out:
        if line == ".":
            blocks.append(cur[0] if cur else "")
            cur = []
        elif line and not line.startswith(("seeded", "committed", "swept", "forked", "branch", "asof", "S ")):
            cur.append(line)
    return blocks


def texts(out):
    """Every value of every row answered, in order."""
    return [bytes.fromhex(x).decode() if x != "." else "" for l in out if l.startswith("R ") for x in l.split()[1:]]


def pieces(v):
    """What is looked for in the page file: the first 16 bytes of every part of the value and of each 256 bytes between."""
    b = v.encode()
    return [b[i:i + 16] for i in range(0, len(b) - 16, 256)]


def left_in(path, values):
    data = open(path, "rb").read()
    return [(name, i) for name, v in values for i, p in enumerate(pieces(v)) if p in data]


def page_file():
    rng = random.Random(SEED * 31)
    settle = ["!commit", "!commit", "!sweep"]
    with tempfile.TemporaryDirectory() as d:
        path = os.path.join(d, "pages.db")
        v = {name: word(rng, 50000).replace("'", "q").replace("\\", "w").replace("\n", "x") for name in
             ("v0", "v1", "v2a", "v2b", "keep", "w1", "w2", "w3", "r1", "f1", "t0", "t1", "s0", "d0", "m0", "h0", "h1")}
        lines = ["create table e (k integer primary key, v text, n integer)",
                 # (a statement is at most 65,536 bytes once lowered: a row each)
                 "insert into e values (1, '%s', 0)" % v["v0"], "insert into e values (2, '%s', 0)" % v["keep"], "insert into e values (3, '%s', 0)" % v["s0"],
                 "update e set n = 1 where k = 1",                                        # v0 shared by two versions
                 "update e set v = '%s' where k = 1" % v["v1"],
                 "update e set n = 2 where k = 1",
                 "begin", "update e set v = '%s' where k = 1" % v["v2a"], "update e set v = '%s' where k = 1" % v["v2b"], "commit",
                 # a version written over in its own transaction: no record names it
                 "begin", "insert into e values (4, '%s', 0)" % v["w1"], "update e set v = '%s' where k = 4" % v["w2"], "update e set n = 5 where k = 4",
                 "update e set v = '%s' where k = 4" % v["w3"], "commit",
                 # rolled back, and a statement that failed after it wrote
                 "begin", "insert into e values (5, '%s', 0)" % v["r1"], "rollback",
                 "insert into e values (6, '%s', 0), (1, 'dup', 0)" % v["f1"],
                 "update e set n = n + 10 where k = 3", "update e set n = n + 10 where k = 3",
                 # a version let go in a transaction that shares its value with the transaction's record of the row before (12, 13)
                 "insert into e values (8, '%s', 0)" % v["h0"], "begin", "update e set n = 7 where k = 8", "update e set v = '%s' where k = 8" % v["h1"], "commit",
                 # a row moved to another key: its value is written again there (14, 15)
                 "insert into e values (9, '%s', 0)" % v["m0"], "update e set k = 10 where k = 9"] + settle
        out = run(path, lines)
        bad = [h for h in heads(out) if not h.startswith("ok ")]
        check("a history of large values written, shared, written over in a transaction, rolled back and failed: done", bad == ["error 23505"], bad)
        gone = left_in(path, [(n, v[n]) for n in ("v2a", "w1", "w2", "r1", "f1")])
        named = ("v0", "v1", "v2b", "keep", "w3", "s0", "h0", "h1", "m0")
        there = left_in(path, [(n, v[n]) for n in named])
        check("a value no version names (written over in its transaction, twice; rolled back; of a statement that failed) is not in the page file, and every other is whole in it",
              not gone and len(there) == sum(len(pieces(v[n])) for n in named), (gone[:4], len(there)))
        out = run(path, ["select k, v, n from e order by k", "!asof 2", "select v from e where k = 1", "!asof 6", "select v from e where k = 1", "!asof 12", "select v from e where k = 8",
                         "!asof -"])
        got = [l for l in out if l.startswith("R ")]
        want = ["R " + " ".join(x.encode().hex() for x in row) for row in [("1", v["v2b"], "2"), ("2", v["keep"], "0"), ("3", v["s0"], "20"), ("4", v["w3"], "5"), ("8", v["h1"], "7"),
                                                                       ("10", v["m0"], "0")]]
        check("after a restart the rows are read whole, and AS OF before and after an update of the large value reads what it was (the value two versions share)",
              got[:6] == want and texts(out)[18:] == [v["v0"], v["v1"], v["h0"]], ([(g[:40], g[-12:]) for g in got[:6]], [(w[:40], w[-12:]) for w in want], len(texts(out))))
        # an erase: the row, its past, every version's value (6bf), with a value of another row that stays
        out = run(path, ["!erase delete from e where k = 1", "!erase delete from e where k = 4"] + settle + ["select k, v from e order by k"])
        check("the erases answer the row and its past", heads(out)[:2] == ["ok ERASE 6", "ok ERASE 2"], heads(out)[:2])
        gone = left_in(path, [(n, v[n]) for n in ("v0", "v1", "v2a", "v2b", "w1", "w2", "w3")])
        check("no byte of an erased row's values, of any version it had, is in the page file after two commits and a sweep", not gone, gone[:4])
        check("the rows not erased are read whole", texts(out) == ["2", v["keep"], "3", v["s0"], "8", v["h1"], "10", v["m0"]], len(texts(out)))
        out = run(path, ["!commit", "!sweep", "select v from e order by k"])
        gone = left_in(path, [(n, v[n]) for n in ("v0", "v1", "v2a", "v2b", "w1", "w2", "w3")])
        check("and after a restart, a commit and a sweep, still none of them, and the rest whole", not gone and texts(out) == [v["keep"], v["s0"], v["h1"], v["m0"]], gone[:4])
        # a trim: the past goes, and with it each value only the past named; one the row still shares stays
        out = run(path, ["insert into e values (7, '%s', 0)" % v["t0"], "update e set n = 1 where k = 7", "update e set v = '%s' where k = 7" % v["t1"],
                         "update e set n = 2 where k = 2", "delete from e where k = 3"]
                  + ["select cancho_history_trim()"] * 3 + settle + ["select k, v, n from e order by k"])
        gone = left_in(path, [(n, v[n]) for n in ("t0", "s0", "h0")])
        check("a trim takes out the values only the past it took named (an older value, a deleted row's), and the sweep their pages", not gone, gone[:4])
        check("and leaves those a row still names, shared with the past it took, and a moved row's own", texts(out)[-12:] == ["2", v["keep"], "2", "7", v["t1"], "1", "8", v["h1"], "7", "10", v["m0"], "0"],
              [t[:20] for t in texts(out)[-12:]])
        # a table dropped: its rows are history; a trim then takes their values
        out = run(path, ["create table dz (k integer primary key, v text)", "insert into dz values (1, '%s')" % v["d0"], "drop table dz", "!commit", "!commit", "!sweep"])
        check("a dropped table's values stay with its past", len(left_in(path, [("d0", v["d0"])])) == len(pieces(v["d0"])), "")
        run(path, ["select cancho_history_trim()"] * 3 + settle)
        check("and go with it when it is trimmed", not left_in(path, [("d0", v["d0"])]), "")


def past_and_branches():
    rng = random.Random(SEED * 37)
    v = [word(rng, rng.choice([600, 3000, 40000])).replace("'", "q") for _ in range(6)]
    with tempfile.TemporaryDirectory() as d:
        path = os.path.join(d, "past.db")
        out = run(path, ["create table p (k integer primary key, v text, n integer)",
                         "insert into p values (1, '%s', 0)" % v[0],                   # 2
                         "update p set v = '%s' where k = 1" % v[1],                    # 3
                         "update p set n = 1 where k = 1",                              # 4
                         "!commit", "!sweep",
                         "!asof 2", "select v, n from p", "!asof 3", "select v, n from p", "!asof 4", "select v, n from p", "!asof -"])
        check("AS OF before and after an update of a large value, and after an update of another column", texts(out) == [v[0], "0", v[1], "0", v[1], "1"], [t[:16] for t in texts(out)])
        # a fork: the two trees share what was, and each gives the next id to a value of its own
        out = run(path, ["!fork 1", "update p set v = '%s' where k = 1" % v[2], "insert into p values (2, '%s', 2)" % v[3], "!commit",
                         "!branch 1", "update p set v = '%s' where k = 1" % v[4], "insert into p values (3, '%s', 3)" % v[5], "!commit",
                         "select k, v from p order by k", "!branch 0", "select k, v from p order by k", "!commit", "!sweep"])
        check("a fork written on each side: each reads its own values, one id given on both", texts(out) == ["1", v[4], "3", v[5], "1", v[2], "2", v[3]], [t[:16] for t in texts(out)])
        out = run(path, ["select k, v from p order by k", "!asof 3", "select v from p", "!asof -"])
        check("after a restart and a sweep, the branch and its past are whole", texts(out) == ["1", v[2], "2", v[3], v[1]], [t[:16] for t in texts(out)])


def main():
    ec.admin("drop database if exists %s" % DB)
    r = ec.admin("create database %s encoding 'UTF8' lc_collate 'C' lc_ctype 'C' template template0" % DB)
    if r.returncode != 0:
        raise SystemExit("engine_large: " + r.stderr)
    ec.admin("alter database %s set timezone to 'UTC'" % DB)
    pg = ec.Pg(DB)
    ec.PGMAJOR[0] = int(pg.query("show server_version")[2][0][0].decode().split()[0].split(".")[0])
    differential(pg)
    page_file()
    past_and_branches()
    if FAILED:
        print("FAIL engine large: %d failed" % len(FAILED))
        return 1
    print("PASS engine large")
    return 0


if __name__ == "__main__":
    sys.exit(main())
