#!/usr/bin/env python3
"""A path on a command line that the language would trap on is refused, never a trap (docs/m3-engine.md 6eo).

    python3 tests/paths_check.py [BUILD_DIR] [NAME=EXE ...]

Every operation of an `Fs` ends the process with SIGILL on a path with two dots in a row or of 4,096 bytes or more. Each program of 6eo's table is
run with each path it takes made `d/../x`, `x..y` and one of 4,096 bytes, in a directory of its own: every run must end with status 2 and
`path-unusable` on standard error, not on a signal, and leave the directory as it found it. Each case is run once more with a path the language
takes (`ok`, a file or directory that is not there), which must not be refused so. BUILD_DIR is `build` by default; with NAME=EXE, only those
programs are run, EXE in place of BUILD_DIR/NAME (the group `paths` of tests/mutants.py).
"""
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
HEX = "ab" * 32
LONG = "d/" + "a" * 4094
BAD = {"dotdot": "d/../x", "dots": "x..y", "long": LONG}

# (program, its arguments with {P} where the path goes, standard input). {A} is the path after the directory of the run, {D} that directory's `d` (so that
# the comparator's page files are looked for there, not in /dev/shm). The ports are never opened: each run ends before a listener is made.
CASES = [
    ("verify", ["{P}"], ""),
    ("verify", ["log", "--root", HEX, "--tokens", "{P}"], ""),
    ("verify", ["log", "--root", HEX, "--tokens", "t", "--stmts", "{P}"], ""),
    ("verify", ["log", "--root", HEX, "--tokens", "t", "--revoked", "{P}"], ""),
    ("l3averify", ["{P}", "--deltas", "t"], ""),
    ("l3averify", ["log", "--deltas", "{P}"], ""),
    ("l3averify", ["log", "--deltas", "t", "--base", "{P}"], ""),
    ("l3averify", ["log", "--deltas", "t", "--live-dump", "{P}"], ""),
    ("logexport", ["{P}", "anchor"], ""),
    ("btcheck", ["{P}"], ""),
    ("enginecheck", ["{P}"], "select 1\n"),
    ("erasecheck", ["{P}", "3"], ""),
    ("storecheck", ["{P}", "t", "main", "show"], ""),
    ("storecheck", ["d", "{P}", "main", "show"], ""),
    ("keys", ["root", "{P}", "pub"], ""),
    ("keys", ["root", "priv", "{P}"], ""),
    ("keys", ["mint", "--key", "{P}", "--grants", "r:x", "--no-expiry"], ""),
    ("keys", ["mint", "--from", "{P}", "--grants", "r:x", "--no-expiry"], ""),
    ("keys", ["mint", "--key", "t", "--grants", "r:x", "--no-expiry", "--out", "{P}"], ""),
    ("keys", ["revoke", "--key", "{P}", "--list", "t", "--id", HEX], ""),
    ("keys", ["revoke", "--key", "t", "--list", "{P}", "--id", HEX], ""),
    ("keys", ["revoke", "--key", "t", "--list", "t", "--password-file", "{P}"], ""),
    ("sidecar", ["5801", "127.0.0.1", "5802", "{P}"], ""),
    ("engine", ["{P}", "5803", "t"], ""),
    ("engine", ["pg", "5803", "{P}"], ""),
    ("engine", ["pg", "5803", "-", "{P}"], ""),
    ("engine", ["pg", "5803", "t", "t", "1000", "1000", "{P}"], ""),
    ("engine", ["pg", "5803", "t", "tls={P}"], ""),
    ("proxy", ["5804", "127.0.0.1", "5805", "main", HEX, "u", "db", "{P}", "t"], ""),
    ("proxy", ["5804", "127.0.0.1", "5805", "main", HEX, "u", "db", "d", "{P}"], ""),
    ("shadow", ["5806", "{P}", "5807", "d", "pages={D}"], ""),
    ("shadow", ["5806", "d/engine", "5807", "{P}", "pages={D}"], ""),
    ("shadow", ["5806", "d/engine", "5807", "d", "pages={A}"], ""),
]

FAILED = []


def check(name, ok, detail=""):
    if not ok:
        print("FAIL %s   %s" % (name, str(detail)[:300]))
        FAILED.append(name)


def tree(d):
    return sorted(str(p.relative_to(d)) for p in d.rglob("*"))


def run(exe, args, stdin, cwd):
    try:
        r = subprocess.run([exe] + args, input=stdin.encode(), capture_output=True, cwd=cwd, timeout=30)
        return r.returncode, r.stderr.decode(errors="replace")
    except subprocess.TimeoutExpired:
        return None, "timed out (a server started?)"


def main():
    build = ROOT / "build"
    chosen = {}
    for a in sys.argv[1:]:
        if "=" in a:
            name, exe = a.split("=", 1)
            chosen[name] = str(Path(exe).resolve())
        else:
            build = Path(a).resolve()
    names = sorted({c[0] for c in CASES})
    for n in chosen:
        if n not in names:
            print("paths_check.py: no program %s" % n)
            return 2
    exes = chosen or {n: str(build / n) for n in names}
    runs = 0
    base = Path(tempfile.mkdtemp(prefix="cdb_paths_"))
    try:
        for i, (name, args, stdin) in enumerate(CASES):
            if name not in exes:
                continue
            for kind, bad in list(BAD.items()) + [("taken", "ok")]:
                cwd = base / ("%d-%s" % (i, kind))
                (cwd / "d").mkdir(parents=True)
                for f in ("log", "t"):
                    (cwd / f).write_bytes(b"")
                before = tree(cwd)
                absolute = "%s/%s" % (cwd, bad)
                argv = [a.replace("{P}", bad).replace("{A}", absolute).replace("{D}", "%s/d" % cwd) for a in args]
                rc, err = run(exes[name], argv, stdin, cwd)
                runs += 1
                label = "%s %s (%s)" % (name, " ".join(args), kind)
                check(label + ": not a signal", rc is not None and rc >= 0 and rc < 128, "status %s; %s" % (rc, err.strip()[-160:]))
                if kind == "taken":
                    check(label + ": a path the language takes is not refused path-unusable", "path-unusable" not in err, err.strip()[-160:])
                else:
                    check(label + ": status 2", rc == 2, "status %s; %s" % (rc, err.strip()[-160:]))
                    check(label + ": the tag path-unusable", "path-unusable" in err, err.strip()[-160:])
                    check(label + ": nothing made or removed", tree(cwd) == before, sorted(set(tree(cwd)) ^ set(before))[:6])
                shutil.rmtree(cwd, ignore_errors=True)
        # (6eo) erasecheck's STOP is one digit: an empty one was read at [0], a trap
        if "erasecheck" in exes:
            cwd = base / "stop"
            (cwd / "d").mkdir(parents=True)
            rc, err = run(exes["erasecheck"], ["d", ""], "", cwd)
            runs += 1
            check("erasecheck d '': status 2, not a signal", rc == 2, "status %s; %s" % (rc, err.strip()[-160:]))
    finally:
        shutil.rmtree(base, ignore_errors=True)
    print("paths: %d programs, %d runs, %d failed" % (len(exes), runs, len(FAILED)))
    return 1 if FAILED else 0


if __name__ == "__main__":
    sys.exit(main())
