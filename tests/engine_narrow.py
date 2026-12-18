#!/usr/bin/env python3
"""The engine's server narrowed (docs/m3-engine.md 6fg): `proxy/enginenarrow.cho`, built as build/enginenarrow, is `enginerun.run` given the directory
/tmp/cancho-db-narrowed and the port 6079 alone.

    python3 tests/engine_narrow.py ENGINENARROW ENGINECHECK

  * A PORT that is not 6079 is refused `narrowed-port`, status 2, not the language's trap (the directory there, so that one let through would reach it).
  * A path outside the directory (the page file, a KEYFILE, a ROOTFILE, a REVOKEDFILE, `tls=`) is refused `path-unusable`, status 2, and nothing is made.
  * With the directory missing it is refused `narrowed-directory`, status 3 (run only when this test made the directory, so did not find it).
  * Inside it the server is the host's: it starts, answers a client by the simple protocol, keeps what was committed across a restart, and logs with a KEYFILE
    beneath the directory.

The port is fixed, so this test runs one server at a time. It removes only the files it made, and the directory only if it made it.
"""
import os
import subprocess
import sys

ENGINE, HARNESS = sys.argv[1], sys.argv[2]
sys.argv = ["engine_wire.py", ENGINE, HARNESS, "1", "1"]
HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import engine_wire as ew  # noqa: E402

check, Client = ew.check, ew.Client
DIR = "/tmp/cancho-db-narrowed"
PORT = 6079


def refused(args, tag, status):
    r = subprocess.run([ENGINE] + args, capture_output=True, text=True, timeout=60)
    return r.returncode == status and tag in r.stderr, (r.returncode, r.stderr.strip()[-200:])


def started(args):
    p = subprocess.Popen([ENGINE] + args, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)
    ew.STARTED.append(p)
    line = p.stderr.readline()
    if line != b"listening\n":
        p.kill()
        p.wait()
        return None, (line, p.returncode)
    return p, None


def stop(p):
    p.terminate()
    p.wait()
    p.stderr.close()


def main():
    made_dir = not os.path.isdir(DIR)
    tag = "narrow%d" % os.getpid()
    page = os.path.join(DIR, tag + ".db")
    key = os.path.join(DIR, tag + ".key")
    made = [page, key]
    if made_dir:
        ok, detail = refused([page, str(PORT)], "narrowed-directory", 3)
        check("a missing directory is refused narrowed-directory, status 3", ok, detail)
        os.mkdir(DIR)
    try:
        # with the directory there, so that a port let through would reach the listener (and the language's trap)
        for word in ("6078", "60790", "679", "x079", "0"):
            ok, detail = refused([page, word], "narrowed-port", 2)
            check("a port of %s is refused narrowed-port, status 2" % word, ok, detail)
        with open(key, "w") as f:
            f.write(bytes(range(32)).hex() + "\n")
        outside = "/tmp/cancho-db-elsewhere/%s.db" % tag
        for label, args in (("the page file", [outside, str(PORT)]),
                            ("a page file beside the directory's name", [DIR + "x/" + tag + ".db", str(PORT)]),
                            ("a KEYFILE", [page, str(PORT), "/tmp/" + tag + ".key"]),
                            ("a ROOTFILE", [page, str(PORT), key, "/tmp/" + tag + ".root"]),
                            ("a REVOKEDFILE", [page, str(PORT), key, "-", "1000", "1000", "/tmp/" + tag + ".revoked"]),
                            ("a tls= directory", [page, str(PORT), "tls=/tmp"])):
            ok, detail = refused(args, "path-unusable", 2)
            check("%s outside the directory is refused path-unusable, status 2" % label, ok, detail)
        check("nothing was made by a refusal", not os.path.exists(page) and not os.path.exists(outside), os.listdir(DIR))
        p, why = started([page, str(PORT), key])
        check("the server starts beneath the directory, on its port", p is not None, why)
        if p is not None:
            c = Client(PORT)
            answers = [c.query(s) for s in ("create table t (k integer primary key, v text)", "insert into t values (1, 'one'), (2, 'two')", "select v from t order by k")]
            c.close()
            stop(p)
            check("it answers a client: a table made, two rows written and read", answers[2][0] is None and answers[2][4] == [[b"one"], [b"two"]], answers)
            p, why = started([page, str(PORT), key])
            check("it starts again on the same file", p is not None, why)
            if p is not None:
                c = Client(PORT)
                again = c.query("select count(*) from t")
                c.close()
                stop(p)
                check("what was committed is there after the restart", again[0] is None and again[4] == [[b"2"]], again)
    finally:
        for f in made:
            if os.path.exists(f):
                os.remove(f)
        if made_dir:
            os.rmdir(DIR)
    if ew.FAILED:
        print("FAIL engine narrow: %d failed" % len(ew.FAILED))
        return 1
    print("PASS engine narrow")
    return 0


if __name__ == "__main__":
    sys.exit(main())
