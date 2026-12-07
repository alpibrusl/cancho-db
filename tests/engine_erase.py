#!/usr/bin/env python3
"""An erased row leaves nothing of itself in the page file, wherever the tree had put it (docs/m3-engine.md 6bc).

    python3 tests/engine_erase.py ENGINECHECK_BINARY [SEED]

The older check of this (tests/engine_log.py, tests/engine_check.py) erased one row and looked for its value. It passed for months by where a page happened to be
split: the key of a row is copied into an internal page of the tree when a leaf is split there, and stayed when the row was deleted and erased. This test does not
leave it to chance. Rows with keys and values that occur nowhere else, enough of them and long enough that the tree splits at many of them (text keys, so that
the key itself is in the internal pages; a second table with an index on a text column, so that a value is a key too); they are written, updated (a history),
some deleted first, and then half are erased, in an order of the seed (on an even seed in a file made one from before 6bi, so that both ways an erase finds a row's history are held to this). After two commits and a sweep the whole file is searched for every erased row's key and
values, and every row that was not erased must still be read whole.
"""
import hashlib
import os
import random
import subprocess
import sys
import tempfile

EXE = sys.argv[1]
SEED = int(sys.argv[2]) if len(sys.argv) > 2 else 1
FAILED = []
KEY = bytes(range(32)).hex()


def check(name, ok, detail=""):
    print(("ok   " if ok else "FAIL ") + name + ("" if ok else "   " + str(detail)[:500]))
    if not ok:
        FAILED.append(name)


RUNS = [0]


def run(path, lines):
    # The salts of the facts are seeded, a different seed for each run of the program and the same ones for a seed of this test. Without it they are the system's, a
    # commit's id is made of them, and the tree keeps a key under each commit's id (6be): two runs of one seed wrote different trees, and a check that failed in CI
    # failed here once in nine runs (6bi). A failure of this test is now one that comes again.
    RUNS[0] += 1
    lines = ["!seed " + hashlib.sha256(b"%d:%d" % (SEED, RUNS[0])).hexdigest()] + lines
    # (and every run ends by holding each built index to its table's rows, docs/m3-engine.md 6bo)
    r = subprocess.run([EXE, path], input="\n".join(lines + ["!indexes"]) + "\n", capture_output=True, text=True)
    if r.returncode != 0:
        check("the engine ran", False, "status %d: %s" % (r.returncode, r.stderr[:200]))
    wrong = [l for l in r.stdout.split("\n") if l.startswith("indexes ") and not l.endswith(" ok")]
    if wrong:
        check("every built index has the entries its table's rows say", False, wrong[:3])
    return r.stdout.split("\n")


def purging(rng):
    """An erase's garbage found from what was written since the last sweep or erase, not by walking the file (docs/m3-engine.md 6bh). `!purge` runs it and holds it to the
    sweep's walk before it writes: `purge-unsafe` if it would zero a page a tree names, `purge-incomplete` if it would leave a page no tree names that is not zeros."""
    def word(tag, i):
        return "%s%05d%s" % (tag, i, "".join(rng.choice("bcdfghjklmnpqrstvwxz") for _ in range(30)))
    with tempfile.TemporaryDirectory() as tmp:
        path = os.path.join(tmp, "pages")
        model, erased, serial = {}, [], [0]
        writes, counts = {}, []            # how many transactions wrote each key; what each erase must answer: the row and one history entry for each of them
        lines = ["!log " + KEY, "create table person (name text primary key, note text)", "create index person_note on person (note)"]

        def fresh():
            serial[0] += 1
            return word("kz", serial[0]), word("vz", serial[0])

        def op(state, touched=None):
            """One statement on `state` (a copy of the model inside a transaction, whose keys written are `touched`): its text."""
            r = rng.random()
            if r < 0.5 or len(state) < 20:
                k, v = fresh()
                state[k] = [v]
                if touched is None:
                    writes[k] = 1
                else:
                    touched.add(k)
                return "insert into person values ('%s', '%s')" % (k, v)
            k = rng.choice(sorted(state))
            if touched is None:
                writes[k] += 1
            else:
                touched.add(k)
            if r < 0.8:
                v = fresh()[1]
                state[k] = state[k] + [v]
                return "update person set note = '%s' where name = '%s'" % (v, k)
            del state[k]
            return "delete from person where name = '%s'" % k

        for _ in range(300):
            lines.append(op(model))
        # a base: the file is one tree and zeroed pages
        lines += ["!commit", "!commit", "!sweep"]
        purges = kinds = 0
        seen = {"rollback": 0, "failed": 0, "asof": 0, "erase": 0, "txn": 0}
        for step in range(500):
            r = rng.random()
            if r < 0.45:
                lines.append(op(model))
            elif r < 0.6:
                # a transaction, committed or rolled back
                state = {k: list(v) for k, v in model.items()}
                touched = set()
                lines.append("begin")
                for _ in range(rng.randrange(1, 6)):
                    lines.append(op(state, touched))
                if rng.random() < 0.5:
                    lines.append("commit")
                    model.clear()
                    model.update(state)
                    for k in touched:
                        writes[k] = writes.get(k, 0) + 1          # a key written twice in a transaction has one entry of it
                    seen["txn"] += 1
                else:
                    lines.append("rollback")
                    seen["rollback"] += 1
            elif r < 0.7:
                # a statement that fails after it has written: the last of its rows has a key that is there
                rows = [fresh() for _ in range(12)] + [(rng.choice(sorted(model)), "dup")]
                lines.append("insert into person values " + ", ".join("('%s', '%s')" % kv for kv in rows))
                seen["failed"] += 1
            elif r < 0.8:
                # the tree as it was, built to be read and left
                lines += ["!asof %d" % rng.randrange(1, 200), "select count(*) from person", "!asof -"]
                seen["asof"] += 1
            else:
                k = rng.choice(sorted(model))
                erased.append((k, model.pop(k)))
                counts.append("ok ERASE %d" % (1 + writes[k]))
                lines.append("!erase delete from person where name = '%s'" % k)
                seen["erase"] += 1
            if step % 4 == 3:
                lines += ["!commit", "!commit", "!purge"]
                purges += 1
        lines += ["!commit", "!commit", "!purge", "select name, note from person order by name"]
        purges += 1
        out = run(path, lines)
        got = [l for l in out if l.startswith("purge")]
        bad = [l for l in got if not l.startswith("purged ")]
        check("%d times, after %d erases, %d transactions, %d rollbacks, %d statements that failed half-way and %d reads of the past: the garbage found from what was written "
              "since is no page a tree names, and leaves no page that is not zeros (%d pages zeroed in all, never a fall back to the sweep)"
              % (purges, seen["erase"], seen["txn"], seen["rollback"], seen["failed"], seen["asof"], sum(int(l.split()[1]) for l in got if l.startswith("purged "))),
              len(got) == purges and not bad and min(seen.values()) > 5, (len(got), purges, bad[:3], seen))
        said = [l for l in out if l.startswith("ok ERASE")]
        check("each of the %d erases answers the row and one history entry for every transaction that wrote it, no more and no fewer (the row's history found by its key, 6bi)"
              % len(counts), said == counts, [(a, b) for a, b in zip(said, counts) if a != b][:3])
        rows = [l for l in out if l.startswith("R ")][-len(model):]
        want = ["R %s %s" % (k.encode().hex(), model[k][-1].encode().hex()) for k in sorted(model)]
        check("the %d rows that were not erased are read whole after it" % len(model), rows == want, [(a, b) for a, b in zip(rows, want) if a != b][:2])
        data = open(path, "rb").read()
        found = [(k[:8], len(n)) for k, vs in erased for t in [k] + vs for n in (t.encode(), t.encode()[:12]) if n in data]
        check("no byte of the %d erased rows is in the page file: their keys and every value they had, whole or the first 12 bytes" % len(erased), not found, (len(found), found[:5]))
        again = [l for l in run(path, ["!commit", "!commit", "!sweep", "update person set note = 'zz' where name = '%s'" % sorted(model)[0], "!commit", "!commit", "!purge", "select count(*) from person"])
                 if l.startswith(("purge", "err", "R "))]
        check("in a process of its own: after a sweep that leaves a base it is used", len(again) == 2 and again[0].startswith("purged ") and again[0] != "purged 0", again)
        # when it must not be done this way, it says so and touches nothing
        cases = [("no sweep has left a base", ["insert into person values ('a1', 'b1')", "!commit", "!commit", "!purge"]),
                 ("the two superblocks do not name the same tree", ["!commit", "!commit", "!sweep", "insert into person values ('a2', 'b2')", "!commit", "!purge"]),
                 ("a sweep that ran after one commit left no base", ["insert into person values ('a3', 'b3')", "!commit", "!sweep", "!commit", "!commit", "!purge"]),
                 ("the tree is not committed", ["!commit", "!commit", "!sweep", "insert into person values ('a4', 'b4')", "!purge"]),
                 ("there is a second tree", ["!commit", "!commit", "!sweep", "!fork 1", "!commit", "!commit", "!purge"])]
        said = [[l for l in run(path, c[1]) if l.startswith(("purge", "err"))] for c in cases]
        check("it falls back, and writes nothing, when: " + "; ".join(c[0] for c in cases), said == [["purge-fallback"]] * len(cases), said)

def after_a_trim(rng):
    """A row erased after a trim took some of the history and left the rest (docs/m3-engine.md 6bi). The trim removed entries whose keys hold the row's key, and an
    internal page of the tree may keep such a key as the bound of a child. The erase that comes later has no entry left to know that key by, so the trim has to take it
    from the internal pages itself. It did not, before this test: one or two of 300 erased keys were left in the file, and up to nine once every entry had a second
    by its key."""
    n = 600
    def word(tag, i):
        return "%s%04d%s" % (tag, i, "".join(rng.choice("bcdfghjklmnpqrstvwxz") for _ in range(40)))
    rows = [(word("kt", i), word("vt", i), word("wt", i)) for i in range(n)]
    order = list(range(n))
    rng.shuffle(order)
    left, bad = [], []
    for calls in (1, 3):
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "pages")
            lines = ["!log " + KEY, "create table person (name text primary key, note text)"]
            lines += ["insert into person values ('%s', '%s')" % (rows[i][0], rows[i][1]) for i in order]
            lines += ["update person set note = '%s' where name = '%s'" % (rows[i][2], rows[i][0]) for i in order[::2]]
            run(path, lines + ["!commit"])
            out = run(path, ["!log " + KEY] + ["select cancho_history_trim()"] * calls + ["!commit", "!commit", "!sweep"])
            took = [l for l in out if l.startswith("R ")]
            gone = sorted(rng.sample(range(n), n // 2))
            out = run(path, ["!log " + KEY] + ["!erase delete from person where name = '%s'" % rows[i][0] for i in gone] + ["!commit", "!sweep", "!commit", "!sweep", "select count(*) from person"])
            bad += [l for l in out if l.startswith(("refused", "err"))] + [l for l in out if l.startswith("R ")][-1:] + took[-1:]
            data = open(path, "rb").read()
            left += [(calls, i, w, data[data.index(t.encode()) // 4096 * 4096]) for i in gone for w, t in zip(("key", "value", "later value"), rows[i]) if t.encode() in data]
    check("600 rows, half of them updated; a trim of 256 entries of the history (and, in a second file, of 768) that leaves the rest; then 300 rows erased: no key or "
          "value of an erased row is in either file", not left and bad[0::2] == ["R " + b"300".hex()] * 2 and all(l.startswith("R " + b"256".hex()) for l in bad[1::2]), (len(left), left[:4], bad))


def lengths(rng):
    """Keys of many lengths, and rows erased whose neighbours are erased after them (docs/m3-engine.md 6bi). When a key goes from an internal page of the tree its place is
    taken by the beginning of the least key the child now holds, cut to the length of the key that went: a piece of a NEIGHBOUR's key, shorter than it when the neighbour's key is
    longer. The erase of that neighbour looked only for all of its key and left the piece. Every key in the older test of this is of one length, so it never had such a piece."""
    n = 500
    with tempfile.TemporaryDirectory() as tmp:
        path = os.path.join(tmp, "pages")
        keys = ["kv%04d%s" % (i, "".join(rng.choice("bcdfghjklmnpqrstvwxz") for _ in range(rng.randrange(8, 60)))) for i in range(n)]
        order = list(range(n))
        rng.shuffle(order)
        lines = ["!log " + KEY, "create table person (name text primary key, note text)"]
        lines += ["insert into person values ('%s', 'n%d')" % (keys[i], i) for i in order]
        lines += ["update person set note = 'm%d' where name = '%s'" % (i, keys[i]) for i in order[::2]]
        run(path, lines + ["!commit"])
        # nine in ten erased, in an order of the seed: most rows that are erased have a neighbour in key order that is erased before or after them
        gone = [i for i in order if i % 10 != 0]
        out = run(path, ["!log " + KEY] + ["!erase delete from person where name = '%s'" % keys[i] for i in gone] + ["!commit", "!commit", "!sweep", "select count(*) from person"])
        bad = [l for l in out if l.startswith(("refused", "err"))]
        left = [l for l in out if l.startswith("R ")][-1:]
        data = open(path, "rb").read()
        # (the first 14 bytes: the number in the key and 8 letters, which no other key has)
        found = [(i, len(keys[i]), data[data.index(keys[i].encode()[:14]) // 4096 * 4096]) for i in gone if keys[i].encode()[:14] in data]
        check("%d rows with keys of 14 to 65 bytes, %d of them erased in an order of the seed: no erased key is in the file, nor the first 14 bytes of one" % (n, len(gone)),
              not bad and not found and left == ["R " + str(n - len(gone)).encode().hex()], (len(found), found[:5], bad[:2], left))


def beside_an_index(rng):
    """What else removes keys (docs/m3-engine.md 6bi): rows with names and indexed values of many lengths, half of them updated in the indexed column, a third deleted by an
    ordinary statement before they are erased. Nothing of an erased row is in the file: not its name, not the value it had, not the one before."""
    n = 500
    def word(tag, i):
        return "%s%04d%s" % (tag, i, "".join(rng.choice("bcdfghjklmnpqrstvwxz") for _ in range(rng.randrange(8, 60))))
    names, first, later = [word("kn", i) for i in range(n)], [word("ma", i) for i in range(n)], [word("mb", i) for i in range(n)]
    order = list(range(n))
    rng.shuffle(order)
    with tempfile.TemporaryDirectory() as tmp:
        path = os.path.join(tmp, "pages")
        lines = ["!log " + KEY, "create table person (name text primary key, mail text)", "create index person_mail on person (mail)"]
        lines += ["insert into person values ('%s', '%s')" % (names[i], first[i]) for i in order]
        lines += ["update person set mail = '%s' where name = '%s'" % (later[i], names[i]) for i in order[::2]]
        run(path, lines + ["!commit"])
        gone = [i for i in order if i % 10 != 0]
        lines = ["!log " + KEY]
        for j, i in enumerate(gone):
            if j % 3 == 0:
                lines.append("delete from person where name = '%s'" % names[i])
            lines.append("!erase delete from person where name = '%s'" % names[i])
        out = run(path, lines + ["!commit", "!commit", "!sweep", "select count(*) from person"])
        bad = [l for l in out if l.startswith(("refused", "err"))]
        left = [l for l in out if l.startswith("R ")][-1:]
        data = open(path, "rb").read()
        found = [(w, i) for w, arr in (("name", names), ("value", first), ("later value", later)) for i in gone if arr[i].encode()[:14] in data]
        check("%d rows with an index on a column, names and values of 14 to 65 bytes; half updated in that column, a third deleted first; %d erased: no name, value or "
              "earlier value of an erased row is in the file, nor the first 14 bytes of one" % (n, len(gone)),
              not bad and not found and left == ["R " + str(n - len(gone)).encode().hex()], (len(found), found[:5], bad[:2], left))


def by_key(rng):
    """A row's history found by its key (docs/m3-engine.md 6bi): not another row's whose key begins the same; and in a file from before there were such entries (the test
    program takes them and the tree's mark out: `!unindex`) an erase reads all of the history as it did, until a trim has left none and the tree has its mark again."""
    def word(tag, i):
        return "%s%04d%s" % (tag, i, "".join(rng.choice("bcdfghjklmnpqrstvwxz") for _ in range(30)))
    with tempfile.TemporaryDirectory() as tmp:
        path = os.path.join(tmp, "pages")
        n = 120
        keys = [word("kw", i) for i in range(n)]
        vals = {k: [word("vw", i)] for i, k in enumerate(keys)}
        lines = ["!log " + KEY, "create table person (name text primary key, note text)"]
        for k in keys:
            # a second row whose key is this one and more: its history is not this row's
            lines += ["insert into person values ('%s', '%s')" % (k, vals[k][0]), "insert into person values ('%sx', 'longer')" % k]
        for r in range(2):
            for i, k in enumerate(keys):
                vals[k].append(word("uw%d" % r, i))
                lines.append("update person set note = '%s' where name = '%s'" % (vals[k][-1], k))
                lines.append("update person set note = 'longer %d' where name = '%sx'" % (r, k))
        out = run(path, lines + ["!indexed", "!commit"] + ["!erase delete from person where name = '%s'" % k for k in keys[:30]]
                  + ["!erase delete from person where name = '%sx'" % k for k in keys[:5]] + ["select count(*) from person", "!commit", "!commit", "!sweep"])
        said = [l for l in out if l.startswith(("ok ERASE", "indexed", "unindexed", "err", "refused"))]
        left = [l for l in out if l.startswith("R ")][-1:]
        check("a new tree says its history is findable by key; 30 rows erased, each written by 3 transactions: each erase answers 4 (the row and its 3 entries), and the rows "
              "whose keys are theirs and one letter more are all there, with their own history: 5 of those erased after them answer 4 as well",
              said == ["indexed"] + ["ok ERASE 4"] * 35 and left == ["R " + str(2 * n - 35).encode().hex()], (said[:3], said[-2:], left))
        # a file from before: no mark, no entries by key for what is in it; what is written from here has them, and an erase must not go by them alone
        lines = ["!log " + KEY, "!unindex"]
        for i, k in enumerate(keys[30:90]):
            vals[k].append(word("xw", i))
            lines.append("update person set note = '%s' where name = '%s'" % (vals[k][-1], k))
        out = run(path, lines + ["!erase delete from person where name = '%s'" % k for k in keys[30:60]] + ["!indexed", "!commit", "!commit", "!sweep"])
        said = [l for l in out if l.startswith(("ok ERASE", "indexed", "unindexed", "err", "refused"))]
        check("the same file made one from before (no mark, no entries by key), 60 rows updated once more and 30 of them erased: each erase answers 5, all of the row's "
              "history and not only what was written since", said == ["unindexed"] + ["ok ERASE 5"] * 30 + ["unindexed"], said[:4] + said[-2:])
        # brought over by a trim that leaves no history, and not by one that leaves some: then the mark is back, and an erase goes by the entries again
        part = [l for l in run(path, ["!log " + KEY, "select cancho_history_trim()", "!indexed", "!commit"]) if l.startswith(("R ", "indexed", "unindexed"))]
        check("a trim that takes 256 entries and leaves others does not give the tree its mark", part == ["R " + b"256".hex() + " " + part[0].split()[-1], "unindexed"], part)
        lines = ["!log " + KEY] + ["select cancho_history_trim()"] * 12 + ["!indexed"]
        for i, k in enumerate(keys[60:]):
            vals[k].append(word("yw", i))
            lines.append("update person set note = '%s' where name = '%s'" % (vals[k][-1], k))
        out = run(path, lines + ["!erase delete from person where name = '%s'" % k for k in keys[60:90]] + ["!commit", "!commit", "!sweep"])
        said = [l for l in out if l.startswith(("ok ERASE", "indexed", "unindexed", "err", "refused"))]
        check("after a trim that finds no history left the tree has its mark; 30 more rows updated and erased: each answers 2 (the row and the one entry since the trim)",
              said == ["indexed"] + ["ok ERASE 2"] * 30, said[:4])
        data = open(path, "rb").read()
        found = [(k[:8], len(t)) for k in keys[:90] for t in vals[k] if t.encode() in data]
        # (an erased key is in the file only where the longer key is: as often as that, and no more)
        found += [(k[:8], "key") for k in keys[:90] if data.count(k.encode()) != data.count((k + "x").encode())] + [(k[:8], "longer") for k in keys[:5] if k.encode() in data]
        check("no value any of the 90 erased rows ever had is in the page file, and no erased key but as the beginning of the longer one's", not found, (len(found), found[:4]))
        out = [l for l in run(path, ["select count(*) from person", "select note from person where name = '%sx'" % keys[5], "select note from person where name = '%s'" % keys[100]])
               if l.startswith("R ")]
        check("the %d rows not erased are there: the longer keys' rows and the 30 never erased" % (n + 25),
              out == ["R " + str(n + 25).encode().hex(), "R " + b"longer 1".hex(), "R " + vals[keys[100]][-1].encode().hex()], out)
        # and the longer keys' own history was left to them by the erases of the shorter: written again, each has that entry to give up (the ones from before the trim went with it)
        lines = ["!log " + KEY] + ["update person set note = 'longer 2' where name = '%sx'" % k for k in keys[5:90]] + ["!erase delete from person where name = '%sx'" % k for k in keys[5:90]]
        said = [l for l in run(path, lines) if l.startswith(("ok ERASE", "err", "refused"))]
        check("85 more of the longer keys' rows, updated and erased in their turn, each answer 2", said == ["ok ERASE 2"] * 85, said[:3])


def main():
    rng = random.Random(SEED)
    n = 600
    # each row: a key, a value and a later value, none a part of another, each long enough to split pages often
    def word(tag, i):
        return "%s%04d%s" % (tag, i, "".join(rng.choice("bcdfghjklmnpqrstvwxz") for _ in range(40)))
    rows = [(word("kq", i), word("vq", i), word("wq", i), word("eq", i)) for i in range(n)]
    order = list(range(n))
    rng.shuffle(order)
    with tempfile.TemporaryDirectory() as tmp:
        path = os.path.join(tmp, "pages")
        lines = ["!log " + KEY, "create table person (name text primary key, note text)", "create table contact (id integer primary key, mail text, who text)",
                 "create index contact_mail on contact (mail)"]
        for i in order:
            k, v, w2, e = rows[i]
            lines.append("insert into person values ('%s', '%s')" % (k, v))
            lines.append("insert into contact values (%d, '%s', '%s')" % (i, e, k))
        for i in order[::3]:
            lines.append("update person set note = '%s' where name = '%s'" % (rows[i][2], rows[i][0]))
        out = run(path, lines + ["!commit"])
        check("%d rows in each of two tables, a third of them updated: every statement done" % n, not [l for l in out if l.startswith(("refused", "err"))],
              [l for l in out if l.startswith(("refused", "err"))][:3])
        data = open(path, "rb").read()
        inner = sum(1 for p in range(len(data) // 4096) if data[p * 4096] == 2)
        if os.environ.get("ENGINE_CHECK_SEALED") == "1":
            # a sealed file (docs/m3-engine.md 6ed X2) does not show a page's type: the same rows of the same seed have them on a plain file
            check("the tree's pages are sealed: no page shows its type (the plain run of this seed shows the internal pages)", inner == 0, inner)
        else:
            check("the tree has internal pages (%d of them), so keys have been copied up" % inner, inner >= 3, inner)
        gone = sorted(rng.sample(range(n), n // 2))
        lines = ["!log " + KEY]
        if SEED % 2 == 0:
            # on the even seeds the file is one from before the history was findable by key (6bi): the erases read all of it, the way that is still there for such files
            lines.append("!unindex")
        for j, i in enumerate(gone):
            k, v, w2, e = rows[i]
            if j % 3 == 0:
                # deleted by an ordinary statement first, then erased: the row is not there when the erase comes
                lines.append("delete from person where name = '%s'" % k)
            lines.append("!erase delete from person where name = '%s'" % k)
            if j % 3 == 1:
                lines.append("delete from contact where id = %d" % i)
            lines.append("!erase delete from contact where id = %d" % i)
        out = run(path, lines + ["!commit", "!sweep", "!commit", "!sweep", "select count(*) from person", "select count(*) from contact"])
        bad = [l for l in out if l.startswith(("refused", "err"))]
        counts = [l for l in out if l.startswith("R ")][-2:]
        check("%d rows of each erased, some after an ordinary delete: every statement done, %d left in each table" % (len(gone), n - len(gone)),
              not bad and counts == ["R " + str(n - len(gone)).encode().hex()] * 2, (bad[:3], counts))
        data = open(path, "rb").read()
        found = []
        for i in gone:
            for what, text in zip(("key", "value", "later value", "indexed value"), rows[i]):
                # (the whole text, and its first 12 bytes: a key cut short is still the person's)
                for needle in (text.encode(), text.encode()[:12]):
                    if needle in data:
                        at = data.index(needle)
                        found.append((i, what, len(needle), at // 4096, data[at // 4096 * 4096]))
        check("no byte of an erased row is in the page file: of %d keys, values, later values and indexed values, whole or their first 12 bytes" % (4 * len(gone)),
              not found, (len(found), found[:6]))
        # the rows that were not erased are whole, and found by key and by the index
        kept = [i for i in range(n) if i not in set(gone)]
        probe = rng.sample(kept, 40)
        lines = []
        for i in probe:
            lines.append("select note from person where name = '%s'" % rows[i][0])
            lines.append("select who from contact where mail = '%s'" % rows[i][3])
        out = [l for l in run(path, lines) if l.startswith("R ")]
        want = []
        for i in probe:
            want.append("R " + (rows[i][2] if i in set(order[::3]) else rows[i][1]).encode().hex())
            want.append("R " + rows[i][0].encode().hex())
        check("the rows not erased are read whole, by key and by the index (40 of %d tried)" % len(kept), out == want, [(a, b) for a, b in zip(out, want) if a != b][:2])
    purging(random.Random(SEED * 101))
    by_key(random.Random(SEED * 211))
    after_a_trim(random.Random(SEED * 307))
    lengths(random.Random(SEED * 401))
    beside_an_index(random.Random(SEED * 503))
    if FAILED:
        print("FAIL engine erase: %d failed" % len(FAILED))
        return 1
    print("PASS engine erase")
    return 0


if __name__ == "__main__":
    sys.exit(main())
