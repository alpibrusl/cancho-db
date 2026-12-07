#!/usr/bin/env python3
"""What the post-quantum key exchange costs the engine's server (docs/m3-engine.md 6ec): a connection, to ReadyForQuery, with X25519MLKEM768 and with X25519.

    python3 scripts/measure_pq.py ENGINE_SERVER ENGINECHECK [N]

One server with a certificate made for the run and no `pq=` word (so `offer`); N connections a row, the rows taken in turn so that the machine's drift falls
on each alike. Rows: Python's `ssl` left to its groups (the hybrid, with a share), and held to X25519; and in clear, for the floor. It prints the median and
the quartiles of each, the server's CPU time a connection (from /proc, over a block of N more of the row), and the bytes of each first flight (the
records of the ClientHello and of the ServerHello), read by tests/engine_pq.py's relay. Python's `ssl` must be on OpenSSL 3.5 or later.
"""
import os
import ssl
import statistics
import sys
import tempfile
import time

N = int(sys.argv[3]) if len(sys.argv) > 3 else 1000
sys.argv = [sys.argv[0], sys.argv[1], sys.argv[2], "10", "1"]
sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "tests"))
import engine_pq as ep  # noqa: E402
from cryptography.hazmat.primitives.asymmetric import ec as curves  # noqa: E402

et, ew = ep.et, ep.ew


def cpu(pid):
    """The process's user and system time, in seconds."""
    f = open("/proc/%d/stat" % pid).read().rsplit(")", 1)[1].split()
    return (int(f[11]) + int(f[12])) / os.sysconf("SC_CLK_TCK")


def flights(relay, ctx):
    """The bytes of the ClientHello's records and of the ServerHello's, and the group agreed, for one connection through the relay."""
    c = ew.Client(relay.at, tls=ctx)
    c.close()
    kept, done = relay.conns[-1]
    for e in done:
        e.wait(5)

    def clear(stream, skip):
        at = skip
        while at + 5 <= len(stream) and stream[at] == 22 and (skip == 8 or at == skip):
            at += 5 + int.from_bytes(stream[at + 3:at + 5], "big")
        return at - skip
    return clear(bytes(kept[0]), 8), clear(bytes(kept[1]), 1), ep.agreed(relay.last())


def main():
    if ep.python_hybrid():
        raise SystemExit("measure_pq: " + ep.python_hybrid())
    with tempfile.TemporaryDirectory() as d:
        key = curves.generate_private_key(curves.SECP256R1())
        ident = et.identity(d, "id", key, et.certificate(key))
        hybrid = et.context(ident)
        classical = et.context(ident)
        classical.set_ecdh_curve("X25519")
        srv = ew.Server(os.path.join(d, "m.db"), key=False, tls=ident)
        rows = (("X25519MLKEM768", hybrid), ("X25519", classical), ("in clear", None))
        times = {name: [] for name, _ in rows}
        spent = {name: 0.0 for name, _ in rows}
        for _ in range(20):
            for _, ctx in rows:
                ew.Client(srv.port, tls=ctx).close()
        for _ in range(N):
            for name, ctx in rows:
                t = time.perf_counter()
                c = ew.Client(srv.port, tls=ctx)
                times[name].append((time.perf_counter() - t) * 1000)
                c.close()
        # the server's CPU: a block of N connections a row (the kernel counts it in ticks, so one connection's is not seen)
        for name, ctx in rows:
            before = cpu(srv.p.pid)
            for _ in range(N):
                ew.Client(srv.port, tls=ctx).close()
            spent[name] = cpu(srv.p.pid) - before
        relay = ep.Relay(srv.port)
        sizes = {name: flights(relay, ctx) for name, ctx in rows if ctx is not None}
        relay.close()
        srv.stop()
    print("%d connections a row, to ReadyForQuery, Python's ssl on %s, one server, the client on the same machine" % (N, ssl.OPENSSL_VERSION))
    for name, _ in rows:
        q = statistics.quantiles(times[name], n=4)
        line = "%-15s median %.3f ms (quartiles %.3f, %.3f); the server's CPU %.3f ms a connection" % (name, statistics.median(times[name]), q[0], q[2], spent[name] * 1000 / N)
        if name in sizes:
            ch, sf, g = sizes[name]
            line += "; ClientHello %d bytes, ServerHello %d bytes (group %s)" % (ch, sf, ep.NAMES.get(g, g))
        print(line)


if __name__ == "__main__":
    main()
