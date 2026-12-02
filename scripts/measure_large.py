#!/usr/bin/env python3
"""What a large value costs on the engine's server (docs/m3-engine.md 6dh).

    python3 scripts/measure_large.py build/engine [N] [UPDATES]

Against a server with a signing key (every commit recorded and signed), one client, each statement its own transaction: N inserts of a row with a 50 kB
text, against N of a row with a text of 100 bytes; N updates of another column of a row with a 50 kB text, against N of a row with a text of 100 bytes;
then UPDATES (default 1,000) more updates of that column, and how much the page file and what the tree holds grew (`build/logexport FILE usage`): with the
value's parts shared by every version, the growth is the history's entries and not a copy of the value each. The mean of each, in milliseconds.
"""
import os
import subprocess
import sys
import tempfile
import time

ENGINE = sys.argv[1]
N = int(sys.argv[2]) if len(sys.argv) > 2 else 100
UPDATES = int(sys.argv[3]) if len(sys.argv) > 3 else 1000
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.argv = ["engine_wire.py", ENGINE, "build/enginecheck", "1", "1"]
sys.path.insert(0, os.path.join(ROOT, "tests"))
import engine_wire as ew  # noqa: E402


def text(i, n):
    return "".join("value %d, %d; " % (i, j) for j in range(n // 8 + 1))[:n]


def usage(path):
    out = subprocess.run([os.path.join(ROOT, "build/logexport"), path, "usage"], capture_output=True, text=True).stdout
    return {l.split()[1]: (int(l.split()[2]), int(l.split()[3])) for l in out.strip().split("\n") if l.startswith("usage ")}


def timed(c, sqls):
    t = time.time()
    for s in sqls:
        a = c.query(s)
        if a[0] is not None:
            raise SystemExit("measure_large: %s: %s" % (s[:60], a[:2]))
    return (time.time() - t) / len(sqls) * 1000


with tempfile.TemporaryDirectory() as d:
    os.environ["PURGE_CHECK"] = "0"
    path = os.path.join(d, "large.db")
    srv = ew.Server(path, key=True)
    c = ew.Client(srv.port)
    c.query("create table b (k integer primary key, v text, n integer)")
    c.query("insert into b values (-1, 'warm', 0)")
    small = timed(c, ["insert into b values (%d, '%s', 0)" % (i, text(i, 100)) for i in range(N)])
    big = timed(c, ["insert into b values (%d, '%s', 0)" % (N + i, text(N + i, 50000)) for i in range(N)])
    print("%d commits of an insert: %.2f ms each with a text of 100 bytes, %.2f ms with one of 50 kB" % (N, small, big))
    small = timed(c, ["update b set n = n + 1 where k = 0"] * N)
    big = timed(c, ["update b set n = n + 1 where k = %d" % N] * N)
    print("%d commits of an update of another column: %.2f ms each of a row with a text of 100 bytes, %.2f ms of one with a text of 50 kB" % (N, small, big))
    c.close()
    srv.stop()
    u0, s0 = usage(path), os.path.getsize(path)
    srv = ew.Server(path, key=True)
    c = ew.Client(srv.port)
    ms = timed(c, ["update b set n = n + 1 where k = %d" % N] * UPDATES)
    c.close()
    srv.stop()
    u1, s1 = usage(path), os.path.getsize(path)
    print("%d more updates of another column of the row with a text of 50 kB (%.2f ms each): the page file %.1f to %.1f MiB (+%.1f MiB); the parts of large values "
          "%d entries, %d bytes, and %d entries, %d bytes after; the history %d entries, %d bytes, and %d entries, %d bytes after"
          % (UPDATES, ms, s0 / 1048576, s1 / 1048576, (s1 - s0) / 1048576, u0["large"][0], u0["large"][1], u1["large"][0], u1["large"][1],
             u0["history"][0], u0["history"][1], u1["history"][0], u1["history"][1]))
    if u1["large"] != u0["large"]:
        raise SystemExit("measure_large: an update of another column wrote the large value again")
