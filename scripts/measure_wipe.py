#!/usr/bin/env python3
"""What a server whose DELETEs and UPDATEs erase costs (docs/m3-engine.md 6du), against the same server without `deletes=erase`.

    python3 scripts/measure_wipe.py build/engine [N [ROWS]]

A table of ROWS rows (default 2000, each with two texts of 40 bytes and an index on one), then, each its own transaction, one client: N inserts (nothing is
written over: the mode has nothing to do), N UPDATEs of one row (each erases the value it writes over, with its past), and N transactions of an erasure as a
client makes one (a DELETE of a row, an UPDATE setting another's columns to null). The mean of each, in milliseconds, and the size of the page file at the end.
The client is tests/engine_wire.py's; the server is run as it is run (PURGE_CHECK=0: no check of each purge against a walk).
"""
import os
import sys
import tempfile
import time

ENGINE = sys.argv[1]
N = int(sys.argv[2]) if len(sys.argv) > 2 else 200
ROWS = int(sys.argv[3]) if len(sys.argv) > 3 else 2000
sys.argv = ["engine_wire.py", ENGINE, "build/enginecheck", "1", "1"]
sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "tests"))
import engine_wire as ew  # noqa: E402


def mean(c, statements):
    t = time.time()
    for s in statements:
        for q in s:
            got = c.query(q)
            if got[0] is not None:
                raise SystemExit("measure_wipe: %s: %s %s" % (q, got[0], got[1]))
    return (time.time() - t) / len(statements) * 1000


def run(d, erasing):
    path = os.path.join(d, "%s.db" % ("erase" if erasing else "plain"))
    srv = ew.Server(path, erasing=erasing)
    c = ew.Client(srv.port)
    c.query("create table crate (k integer primary key, label text, shelf text)")
    c.query("create index crate_shelf on crate (shelf)")
    for i in range(0, ROWS, 500):
        c.query("insert into crate values " + ", ".join("(%d, 'label_%034d', 'shelf_%034d')" % (j, j, j) for j in range(i, min(i + 500, ROWS))))
    ins = mean(c, [["insert into crate values (%d, 'new_%036d', 'new_%036d')" % (ROWS + i, i, i)] for i in range(N)])
    upd = mean(c, [["update crate set label = 'over_%035d' where k = %d" % (i, i)] for i in range(N)])
    era = mean(c, [["begin", "delete from crate where k = %d" % (N + 2 * i), "update crate set label = null, shelf = null where k = %d" % (N + 2 * i + 1), "commit"]
                   for i in range(N)])
    c.close()
    srv.stop()
    return ins, upd, era, os.path.getsize(path)


with tempfile.TemporaryDirectory() as d:
    os.environ["PURGE_CHECK"] = "0"
    for erasing in (False, True):
        ins, upd, era, size = run(d, erasing)
        print("%s, %d rows, %d of each: %.2f ms an insert, %.2f ms an UPDATE of one row, %.2f ms an erasure (BEGIN, DELETE, UPDATE, COMMIT); the file %d kB"
              % ("deletes=erase" if erasing else "without the mode", ROWS, N, ins, upd, era, size // 1024))
