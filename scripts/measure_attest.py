#!/usr/bin/env python3
"""What attesting each commit costs (docs/m3-engine.md 6de).

    python3 scripts/measure_attest.py build/engine [N]

N single-row commits (default 300), one client: logged in with the password, and through the sidecar (tools/sidecar.py), which logs in by challenge, relays
the client's messages and attests every commit. The mean of each, in milliseconds, on a server with a signing key (every commit recorded and signed).
"""
import os
import subprocess
import sys
import tempfile
import time

ENGINE = sys.argv[1]
N = int(sys.argv[2]) if len(sys.argv) > 2 else 300
HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.argv = ["engine_wire.py", ENGINE, "build/enginecheck", "1", "1"]
sys.path.insert(0, os.path.join(HERE, "tests"))
import engine_wire as ew  # noqa: E402


def per_commit(c):
    c.query("create table b (k integer primary key, v text)")
    c.query("insert into b values (-1, 'warm')")
    t = time.time()
    for i in range(N):
        c.query("insert into b values (%d, 'x')" % i)
    return (time.time() - t) / N * 1000


with tempfile.TemporaryDirectory() as d:
    os.environ["PURGE_CHECK"] = "0"
    pw = ew.mint("password", "--effects", ew.ALL)
    srv = ew.Server(os.path.join(d, "p.db"), login=True)
    direct = per_commit(ew.Client(srv.port, password=pw, database="main"))
    srv.stop()
    srv = ew.Server(os.path.join(d, "s.db"), login=True)
    pwf = os.path.join(d, "pw")
    with open(pwf, "w") as f:
        f.write(pw)
    port = ew.free_port()
    sc = subprocess.Popen([sys.executable, os.path.join(HERE, "tools/sidecar.py"), "--listen", str(port), "--server", "127.0.0.1:%d" % srv.port,
                           "--password", pwf], stderr=subprocess.PIPE, text=True)
    sc.stderr.readline()
    attested = per_commit(ew.Client(port, database="main"))
    sc.kill()
    srv.stop()
    print("%d commits: %.2f ms each with the password, %.2f ms through the sidecar, each attested" % (N, direct, attested))
