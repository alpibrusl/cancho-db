#!/usr/bin/env python3
"""A read by the first column of a key of several (docs/m3-engine.md 6cu): the time of a statement over the engine's server, against a key of one column.

    python3 scripts/measure_key.py build/engine

A server on a page file of its own is given a table `kg` of 20,000 rows whose key is two columns (a text of 200 values, then an integer), and one `kk` of
20,000 whose key is one integer; each statement is run 20 times by the simple protocol and the mean is printed in milliseconds. Nothing is asserted: it is the
table the design note reads.

    python3 scripts/measure_key.py build/engine times

The same, for docs/m3-engine.md 6di: a table `kt` of 10,000 rows with a `timestamptz`, and a select of all of them with `to_char`, with a time plus an interval,
with `at time zone`, and a count by a window back from now(), each beside the same select without it.
"""
import os
import socket
import struct
import subprocess
import sys
import tempfile
import time


def message(t, body):
    return t + struct.pack(">I", len(body) + 4) + body


def main():
    server = sys.argv[1]
    with tempfile.TemporaryDirectory() as d:
        s = socket.socket()
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
        s.close()
        p = subprocess.Popen([server, os.path.join(d, "key.db"), str(port)], stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)
        try:
            if p.stderr.readline() != b"listening\n":
                raise SystemExit("measure_key: the server did not start")
            c = socket.create_connection(("127.0.0.1", port))
            buf = [b""]

            def ready():
                while True:
                    while len(buf[0]) < 5 or len(buf[0]) < 1 + struct.unpack(">I", buf[0][1:5])[0]:
                        buf[0] += c.recv(65536)
                    n = struct.unpack(">I", buf[0][1:5])[0]
                    t, buf[0] = buf[0][0:1], buf[0][1 + n:]
                    if t == b"Z":
                        return

            def q(sql):
                c.sendall(message(b"Q", sql.encode() + b"\0"))
                ready()

            body = struct.pack(">I", 196608) + b"user\0x\0database\0x\0\0"
            c.sendall(struct.pack(">I", len(body) + 4) + body)
            ready()
            if sys.argv[2:] == ["times"]:
                q("create table kt (k integer primary key, t timestamptz not null)")
                for b in range(50):
                    q("insert into kt values " + ",".join("(%d, '2026-%02d-%02d %02d:%02d:%02d.%03d+00')" % (b * 200 + i, 1 + i % 12, 1 + i % 28, i % 24, b % 60, i % 60, b * 7 % 1000)
                                                          for i in range(200)))
                for sql in ["select k, t from kt", "select k, to_char(t, 'YYYY-MM-DD HH24:MI:SS.MS Dy') from kt", "select k, t + interval '1 month 2 days 03:00' from kt",
                            "select k, t at time zone 'utc' from kt", "select count(*) from kt where t > '2026-06-01'", "select count(*) from kt where t > now() - interval '30 days'",
                            "select count(*) from kt where t - interval '1 mon' > '2026-05-01'"]:
                    t = time.time()
                    for _ in range(20):
                        q(sql)
                    print("%7.2f ms  %s" % ((time.time() - t) / 20 * 1000, sql))
                return
            q("create table kg (g text not null, n integer not null, v text, primary key (g, n))")
            q("create table kk (k integer primary key, v text)")
            for b in range(100):
                q("insert into kg values " + ",".join("('g%d', %d, 'v')" % ((b * 200 + i) % 200, b * 200 + i) for i in range(200)))
                q("insert into kk values " + ",".join("(%d, 'v')" % (b * 200 + i) for i in range(200)))
            for sql in ["select v from kg where g = 'g5' order by n", "select v from kg where g = 'g5' and n = 205",
                        "select v from kg where g > 'g98'", "select v from kk where k = 77", "select count(*) from kg"]:
                t = time.time()
                for _ in range(20):
                    q(sql)
                print("%7.2f ms  %s" % ((time.time() - t) / 20 * 1000, sql))
        finally:
            p.kill()
            p.wait()


if __name__ == "__main__":
    main()
