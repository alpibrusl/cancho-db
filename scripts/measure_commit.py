#!/usr/bin/env python3
"""What one durable commit of the engine's server costs, with the log and without it (docs/m3-engine.md 6db), and attested by its agent (6de).

    python3 scripts/measure_commit.py build/engine [N]

N inserts (default 300), each its own transaction, one client, against a server with a signing key (every commit is recorded and signed) and one
without (nothing is recorded); then, with a login, by the password and through the sidecar (build/sidecar), which logs in by challenge and attests
every commit. The mean of each, in milliseconds. The client is tests/engine_wire.py's.
"""
import os
import subprocess
import sys
import tempfile
import time

ENGINE = sys.argv[1]
N = int(sys.argv[2]) if len(sys.argv) > 2 else 300
sys.argv = ["engine_wire.py", ENGINE, "build/enginecheck", "1", "1"]
sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "tests"))
import engine_wire as ew  # noqa: E402


def per_commit(d, keyed, how=None):
    srv = ew.Server(os.path.join(d, "%s%s.db" % ("keyed" if keyed else "bare", how or "")), key=keyed, login=how is not None)
    pw = ew.mint("password", "--effects", ew.ALL)
    sidecar = None
    if how == "sidecar":
        with open(os.path.join(d, "pw"), "w") as f:
            f.write(pw)
        port = ew.free_port()
        sidecar = subprocess.Popen([os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "build/sidecar"), str(port), "127.0.0.1", str(srv.port),
                                    os.path.join(d, "pw")], stderr=subprocess.PIPE)
        sidecar.stderr.readline()
        c = ew.Client(port, database="main")
    elif how == "password":
        c = ew.Client(srv.port, password=pw, database="main")
    else:
        c = ew.Client(srv.port)
    c.query("create table b (k integer primary key, v text)")
    c.query("insert into b values (-1, 'warm')")
    t = time.time()
    for i in range(N):
        c.query("insert into b values (%d, 'x')" % i)
    ms = (time.time() - t) / N * 1000
    c.close()
    if sidecar is not None:
        sidecar.kill()
    srv.stop()
    return ms


with tempfile.TemporaryDirectory() as d:
    os.environ["PURGE_CHECK"] = "0"
    bare, keyed = per_commit(d, False), per_commit(d, True)
    print("%d commits: %.2f ms each without the log, %.2f ms with it (signed and recorded)" % (N, bare, keyed))
    password, attested = per_commit(d, True, "password"), per_commit(d, True, "sidecar")
    print("%d commits with a login: %.2f ms each with the password, %.2f ms through the sidecar, each attested" % (N, password, attested))
