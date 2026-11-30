#!/usr/bin/env python3
"""What a merge of the engine's server costs (docs/m3-engine.md 6dd).

    python3 scripts/measure_merge.py build/engine [ROWS] [CHANGED]

A table of ROWS rows (default 20,000) on `main`, a fork, CHANGED rows (default 100) updated on the fork, one updated on `main`, then
`select cancho_merge(...)` on `main`: the time of the merge (the walk of both trees, the rows put, the references held, the commit signed and synced),
in milliseconds, three times on three servers. The client is tests/engine_wire.py's.
"""
import os
import sys
import tempfile
import time

ENGINE = sys.argv[1]
ROWS = int(sys.argv[2]) if len(sys.argv) > 2 else 20000
CHANGED = int(sys.argv[3]) if len(sys.argv) > 3 else 100
sys.argv = ["engine_wire.py", ENGINE, "build/enginecheck", "1", "1"]
sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "tests"))
import engine_wire as ew  # noqa: E402

ALL = "r:*,w:*,d:*,c:*,n:*"


def one(d, run):
    srv = ew.Server(os.path.join(d, "m%d.db" % run), login=True)
    m = ew.Client(srv.port, password=ew.mint("password", "--effects", ALL), database="main")
    m.query("create table t (k integer primary key, v integer)")
    for lo in range(0, ROWS, 200):
        m.query("insert into t values " + ", ".join("(%d, %d)" % (k, k) for k in range(lo, min(lo + 200, ROWS))))
    m.query("select cancho_fork('side')")
    s = ew.Client(srv.port, password=ew.mint("password", "--effects", ALL), database="side")
    step = max(1, ROWS // max(1, CHANGED))
    for i in range(CHANGED):
        s.query("update t set v = -1 where k = %d" % (i * step))
    m.query("update t set v = -2 where k = %d" % (ROWS - 1))
    t = time.time()
    r = m.query("select cancho_merge('side')")
    ms = (time.time() - t) * 1000
    if r[0] is not None or r[4] != [[str(CHANGED).encode()]]:
        raise SystemExit("the merge did not take %d rows: %r" % (CHANGED, r[:5]))
    m.close()
    s.close()
    srv.stop()
    return ms


with tempfile.TemporaryDirectory() as d:
    times = [one(d, run) for run in range(3)]
    print("a merge of %d changed rows of %d: %s ms" % (CHANGED, ROWS, ", ".join("%.1f" % t for t in times)))
