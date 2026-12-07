#!/usr/bin/env python3
"""What sealing the engine's pages would cost, beside what a page costs today (docs/m3-engine.md 6ed, "What it costs").

    cancho build --std scripts/measure_pagecipher.cho -o build/measure_pagecipher
    python3 scripts/measure_pagecipher.py build/measure_pagecipher [build/engine [N]]

First, each mode of the benchmark: the median of 7 runs of n pages, less the median of 7 runs of none, over n, in microseconds a page (the pwrite and pread
modes on a file of 64 MiB in a temporary directory, which the page cache holds). Then, given the engine's server: N inserts of one row (default 300), each its
own commit, with the log on, timed; and, in a second server, the same N with `strace` attached after a warm-up of 200 commits, counting the pwrite64,
pread64 and fsync calls of those N commits. Every write the engine makes to its page file is one page (src/pager.cho `store`), so the pwrite64 count is pages.
"""
import os
import signal
import statistics
import subprocess
import sys
import tempfile
import time

BENCH = sys.argv[1]
ENGINE = sys.argv[2] if len(sys.argv) > 2 else None
N = int(sys.argv[3]) if len(sys.argv) > 3 else 300
MODES = [("crc", 100000), ("copy", 100000), ("gcm_seal", 50000), ("gcm_open", 50000), ("gcm_sw_seal", 5000), ("gcm_sw_open", 5000), ("cc_seal", 20000),
         ("cc_open", 20000), ("prepare", 20000), ("xaes_seal", 20000), ("pwrite", 100000), ("pread", 100000)]


def run(path, mode, n):
    t = time.perf_counter()
    out = subprocess.run([BENCH, mode, str(n), path], capture_output=True, text=True, check=True).stdout.strip()
    return time.perf_counter() - t, out


with tempfile.TemporaryDirectory() as d:
    path = os.path.join(d, "pages")
    with open(path, "wb") as f:
        f.write(bytes(64 << 20))
    for mode, n in MODES:
        empty = statistics.median(run(path, mode, 0)[0] for _ in range(7))
        full = [run(path, mode, n) for _ in range(7)]
        print("%-12s %8.2f us a page  (n=%d, sum %s)" % (mode, (statistics.median(t for t, _ in full) - empty) / n * 1e6, n, full[0][1]))

if ENGINE is None:
    sys.exit(0)

sys.argv = ["engine_wire.py", ENGINE, "build/enginecheck", "1", "1"]
sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "tests"))
import engine_wire as ew  # noqa: E402

os.environ["PURGE_CHECK"] = "0"


def commits(d, name, traced):
    srv = ew.Server(os.path.join(d, name), key=True)
    c = ew.Client(srv.port)
    c.query("create table b (k integer primary key, v text)")
    for i in range(200):
        c.query("insert into b values (%d, 'warm')" % (100000 + i))
    trace, tracer = os.path.join(d, name + ".trace"), None
    if traced:
        tracer = subprocess.Popen(["strace", "-f", "-p", str(srv.p.pid), "-e", "trace=pwrite64,pread64,fsync", "-o", trace], stderr=subprocess.PIPE)
        tracer.stderr.readline()  # "strace: Process N attached"
        time.sleep(0.5)
    t = time.time()
    for i in range(N):
        c.query("insert into b values (%d, 'x')" % i)
    ms = (time.time() - t) / N * 1000
    if tracer is not None:
        tracer.send_signal(signal.SIGINT)
        tracer.wait()
    c.close()
    srv.stop()
    if tracer is None:
        return ms, None
    # a commit is two fsyncs (the pages and the catalog, then the superblock, src/pstore.cho `commit`): the writes of each pair of them, so that the
    # commits with a sweep in them (6aw: the pages it frees zeroed, each a write) can be told from the others
    lines = open(trace).read().splitlines()
    calls = tuple(sum(1 for line in lines if call + "(" in line) for call in ("pwrite64", "pread64", "fsync"))
    per, cur, syncs = [], 0, 0
    for line in lines:
        cur += "pwrite64(" in line
        if "fsync(" in line:
            syncs += 1
            if syncs % 2 == 0:
                per.append(cur)
                cur = 0
    return ms, calls + (statistics.median(per), sum(1 for x in per if x > 100))


with tempfile.TemporaryDirectory() as d:
    ms, _ = commits(d, "timed.db", False)
    print("%d commits of one row, the log on: %.2f ms each" % (N, ms))
    _, (w, r, s, median, swept) = commits(d, "traced.db", True)
    print("the same under strace: %.1f page writes, %.1f page reads, %.1f fsyncs a commit; the median commit %d page writes; %d commits with a sweep in them"
          % (w / N, r / N, s / N, median, swept))
