#!/usr/bin/env python3
"""A stub comparator for tests/tee_e2e.py only (docs/m3-engine.md 6dy J5a): it connects to the proxy's tee and keeps every byte it is sent.

    python3 tests/tee_stub.py PORT OUT MODE [ARG]

It connects to 127.0.0.1:PORT (trying for 10 s), appends every byte it receives to OUT as it comes, and when the proxy ends the stream writes
`eof` to OUT.end and exits 0. It reads nothing of what it keeps: the test parses OUT. MODE says how it reads:

  read          everything, as fast as it comes
  pause FILE    nothing until FILE exists (a comparator that never reads, for as long as the test likes), then everything; its
                receive buffer is small (4 KiB asked), so that what the proxy sends waits in the proxy's queue, not in the kernels
  slow          4 KiB every 2 ms
  close N       N bytes, then it closes the connection itself (OUT.end says `closed`)
  send          one byte TO the proxy (which a comparator never sends), then everything
  drain         everything, as fast as it comes, keeping only the first 64 bytes in OUT (H and the start of what follows) and the count in OUT.end
                (`eof N`, or `stopped N` on SIGTERM): the lightest reader, for scripts/measure_shadow.py, so that what it measures is the proxy's work, not the stub's writes
"""
import os
import signal
import socket
import sys
import time

port, out, mode = int(sys.argv[1]), sys.argv[2], sys.argv[3]
arg = sys.argv[4] if len(sys.argv) > 4 else None
s = None
for _ in range(200):
    try:
        s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        if mode == "pause":
            # a small receive buffer, so that the kernels hold little of what the proxy sends and the tee's own queue is what fills
            s.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, 4096)
        s.settimeout(5)
        s.connect(("127.0.0.1", port))
        break
    except OSError:
        s.close()
        s = None
        time.sleep(0.05)
if s is None:
    sys.exit("tee_stub: cannot connect")
s.settimeout(None)
f = open(out, "ab", buffering=0)
Path_end = out + ".end"
if mode == "pause":
    while not os.path.exists(arg):
        time.sleep(0.05)
if mode == "send":
    s.sendall(b"!")
got = 0
if mode == "drain":
    def stopped(sig, frame):
        with open(Path_end, "w") as e:
            e.write("stopped %d" % got)
        os._exit(0)
    signal.signal(signal.SIGTERM, stopped)
how = "eof"
while True:
    want = 65536
    if mode == "slow":
        want = 4096
    if mode == "close":
        want = min(65536, int(arg) - got)
        if want <= 0:
            how = "closed"
            break
    try:
        d = s.recv(want)
    except OSError:
        d = b""
    if not d:
        break
    if mode != "drain" or got < 64:
        f.write(d if mode != "drain" else d[:64 - got])
    got += len(d)
    if mode == "slow":
        time.sleep(0.002)
s.close()
f.close()
with open(Path_end, "w") as e:
    e.write(how if mode != "drain" else "%s %d" % (how, got))
