#!/usr/bin/env python3
"""A swarm of agents on branches of Cancho DB, a live dashboard, and a verified log (issue #131).

    python demo/swarm.py --cancho-db . --scripted          # rehearsal: no model, no key; ends with the verifier's `ok`
    python demo/swarm.py --cancho-db . [--gullible]        # live: Claude agents through the Anthropic SDK's tool runner

Needs: `build/engine`, `build/logexport` (`sh scripts/check.sh checks`, or their two build lines), and a Python with `psycopg` and
`cryptography` (and `anthropic` for a live run): `build/venv` made by demo/README.md's first step has them.

Every refusal and merge it shows is an answer of the server: the runner only sends SQL and reports what came back. The dashboard is served at
http://127.0.0.1:8765/ while it runs (--dash-port; --hold keeps it up after the end, for a recording).
"""
import argparse
import base64
import json
import os
import random
import re
import signal
import socket
import struct
import subprocess
import sys
import tempfile
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import psycopg

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import shop  # noqa: E402

REFUSED = re.compile(r"cancho-db: refused ([a-z0-9-]+)")
# the refusals that are the database holding an agent to its token or keeping branches apart; the others say a statement is outside the
# SQL subset the engine speaks (`syntax`, `subquery`, `engine-unsupported`, ...)
GUARDS = ("effect-denied", "login-branch-denied", "login-bad-token", "merge-conflict", "merge-constraint", "merge-denied", "merge-schema-differs")


# --------------------------------------------------------------------------------------------------------------------------------- events
class Events:
    """Everything that happens, in order: printed, kept, and streamed to the dashboard."""

    def __init__(self, quiet=False, log=None):
        self.items, self.cv, self.quiet, self.t0 = [], threading.Condition(), quiet, time.time()
        self.log = open(log, "w") if log else None
        self.narr = None

    def narrate(self, durations, captions=False):
        """The narration's lines and their lengths ({text: seconds}): each act waits for the lines before it. With `captions`, each line is
        also shown on the dashboard when its turn in the queue comes (a `caption` event)."""
        import narration
        self.narr = dict(mod=narration, d=durations, free=0.0, said=0, captions=captions)

    def emit(self, kind, **data):
        if self.narr and kind in ("act", "end"):
            # the voice is queued: a new act starts when what was said about the one before has been said
            wait = self.t0 + self.narr["free"] - time.time()
            if wait > 0:
                time.sleep(wait)
        data = dict(data, kind=kind, t=round(time.time() - self.t0, 2))
        with self.cv:
            data["n"] = len(self.items)
            self.items.append(data)
            if self.log:
                self.log.write(json.dumps(data) + "\n")
                self.log.flush()
            if self.narr:
                self._queue(data)
            self.cv.notify_all()
        if not self.quiet:
            print(render(data), flush=True)
        return data

    def _queue(self, e):
        """The same queue demo/narration.py's `schedule` builds for the mix, kept as the run goes."""
        nm, texts = self.narr["mod"], []
        if e["kind"] == "act":
            a = nm.act_number(e["title"])
            texts = [nm.ACT_LINES[a]] if a in nm.ACT_LINES else []
        elif e["kind"] == "end":
            texts = [nm.END_LINE]
        else:
            lines = nm.event_lines(self.items)
            texts = [t for _, t in lines[self.narr["said"]:]]
            self.narr["said"] = len(lines)
        for t in texts:
            start = max(e["t"], self.narr["free"])
            secs = self.narr["d"].get(t, 0.0)
            self.narr["free"] = start + secs + 0.35
            if self.narr["captions"]:
                timer = threading.Timer(max(0.0, self.t0 + start - time.time()), self.emit, args=("caption",), kwargs=dict(text=t, seconds=secs))
                timer.daemon = True
                timer.start()

    def since(self, n, timeout):
        with self.cv:
            if len(self.items) <= n:
                self.cv.wait(timeout)
            return self.items[n:]


def render(e):
    k = e["kind"]
    who = e.get("agent", "")
    if k == "sql":
        a = e["answer"]
        tail = ("REFUSED %s" % a["rule"]) if a.get("rule") else (a["status"] if a["ok"] else "error %s %s" % (a.get("sqlstate"), a.get("error")))
        rows = " %s" % json.dumps(a["rows"][:4]) if a.get("rows") else ""
        return "  [%-9s @%-8s] %s\n  %s-> %s%s" % (who, e["branch"], e["sql"], " " * 22, tail, rows)
    if k == "say":
        return "  [%-9s] %s" % (who, e["text"])
    if k == "commit":
        return "    commit %s #%d %s by %s%s" % (e["branch"], e["seq"], e["id"][:12], who, " (merge of %s)" % e["merged"] if e.get("merged") else "")
    if k == "verified":
        return "    verifier: %s" % e["line"]
    if k == "act":
        return "\n== %s" % e["title"]
    if k == "caption":
        return "  >> %s" % e["text"]
    if k == "pg":
        a = e["answer"]
        return "  [%-9s @postgres] %s\n  %s-> %s" % (who, e["sql"], " " * 22, a["status"] if a["ok"] else "error %s %s" % (a.get("sqlstate"), a.get("error")))
    if k in ("pg_prices", "pg_lost"):
        return "    PostgreSQL: %s" % e["note"]
    if k == "dolt":
        a = e["answer"]
        return "  [%-9s @dolt:%s] %s\n  %s-> %s" % (who, e["branch"], e["sql"], " " * 22, (a.get("status") or "ok") if a["ok"] else "error %s" % a.get("error"))
    if k in ("dolt_read", "dolt_merge", "dolt_log"):
        return "    Dolt %s: %s" % (k[5:], json.dumps({x: y for x, y in e.items() if x not in ("kind", "t", "n")}))
    if k == "prices":
        return "    main's prices: " + ", ".join("%s %s" % (s, eur(c)) for s, c in e["rows"])
    return "  %s %s" % (k, json.dumps({x: y for x, y in e.items() if x not in ("kind", "t", "n")}))


def eur(cents):
    return "%d.%02d" % (cents // 100, cents % 100)


# --------------------------------------------------------------------------------------------------------------------------------- engine
class Engine:
    def __init__(self, repo, workdir, python, options=("places=48",)):
        self.repo, self.dir, self.python = repo, workdir, python
        self.pages = os.path.join(workdir, "pages")
        with open(os.path.join(workdir, "signing.key"), "w") as f:
            # the seed of the key that signs the log; a fixed test value, as the repository's tests use
            f.write(bytes(range(32)).hex() + "\n")
        self.root = self.mint("root")
        with open(os.path.join(workdir, "root.pub"), "w") as f:
            f.write(self.root + "\n")
        s = socket.socket()
        s.bind(("127.0.0.1", 0))
        self.port = s.getsockname()[1]
        s.close()
        self.log = open(os.path.join(workdir, "engine.err"), "wb")
        self.p = subprocess.Popen([os.path.join(repo, "build/engine"), self.pages, str(self.port), os.path.join(workdir, "signing.key"),
                                   os.path.join(workdir, "root.pub")] + list(options), stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)
        line = self.p.stderr.readline()
        if line != b"listening\n":
            raise SystemExit("swarm: the engine did not start: %r" % line)

    def mint(self, *args):
        return subprocess.run([self.python, os.path.join(self.repo, "tools/mint.py")] + list(args), capture_output=True, text=True, check=True).stdout.strip()

    def export(self, what, out):
        r = subprocess.run([os.path.join(self.repo, "build/logexport"), self.pages, what], capture_output=True)
        with open(out, "wb") as f:
            f.write(r.stdout)
        return r.returncode

    def stop(self):
        if self.p.poll() is None:
            self.p.send_signal(signal.SIGTERM)
            self.p.wait()


def token_id(password):
    """The id the log names a token by (tools/verify.py, `prefix_id` of all its blocks), from the password that carries it."""
    import verify as vpy
    raw = base64.urlsafe_b64decode(password + "=" * (-len(password) % 4))[:-32]
    blocks = vpy.decode_token(raw)
    return vpy.prefix_id(blocks, len(blocks)).hex()


def read_log(path):
    """The commits of an exported log: (id, branch, seq, parents, token, effects, time, statements) each, in the log's order."""
    import verify as vpy
    data = open(path, "rb").read()
    out, at = [], 40
    while at + 4 <= len(data):
        (n,) = struct.unpack(">I", data[at:at + 4])
        enc = data[at + 4:at + 4 + n]
        branch, seq, parents, info = vpy.decode(enc)
        cid = vpy.hashlib.sha256(vpy.DOMAIN + enc).hexdigest()
        out.append(dict(id=cid, branch=branch.decode(), seq=seq, parents=[p.hex() for p in parents], token=info[2].hex(),
                        effects=[("rwdcn"[k], v.decode()) for k, v in info[3]], time=info[4], statements=len(info[5])))
        at += 4 + n + 64
    return out


# --------------------------------------------------------------------------------------------------------------------------------- the shop
class Shop:
    """The connections of every agent, every statement sent and its answer reported, and the branches' tips followed."""

    def __init__(self, engine, events):
        self.e, self.ev = engine, events
        self.passwords, self.conns, self.tips, self.lock = {}, {}, {}, threading.Lock()
        self.tip_lock = threading.Lock()
        self.agent_of_token = {}
        for name, a in shop.AGENTS.items():
            pw = engine.mint("password", "--effects", shop.effects(a["effects"]), "--branch", a["pattern"])
            self.passwords[name] = pw
            self.agent_of_token[token_id(pw)] = name
        self.passwords["owner"] = engine.mint("password", "--effects", "r:*,w:*,d:*,c:*,n:*", "--branch", "*")
        self.agent_of_token[token_id(self.passwords["owner"])] = "owner"

    def conn(self, agent, branch):
        key = (agent, branch)
        with self.lock:
            c = self.conns.get(key)
        if c is None:
            c = psycopg.connect(host="127.0.0.1", port=self.e.port, user=agent, dbname=branch, password=self.passwords[agent], autocommit=True,
                                connect_timeout=10)
            with self.lock:
                self.conns[key] = c
        return c

    def run(self, agent, sql, branch=None, quiet=False, merged=None):
        """Send one statement as `agent` to `branch` (its own by default); report the answer as the server gave it."""
        branch = branch or shop.AGENTS.get(agent, {}).get("branch", "main")
        ans = {"ok": False}
        try:
            c = self.conn(agent, branch)
        except psycopg.OperationalError as e:
            text = str(e).strip()
            m = REFUSED.search(text)
            ans = dict(ok=False, sqlstate="3D000" if m and m.group(1) == "login-branch-denied" else None, error=text.splitlines()[-1].strip(),
                       rule=m.group(1) if m else None, at="login")
        else:
            try:
                t = time.perf_counter()
                cur = c.execute(sql)
                ms = (time.perf_counter() - t) * 1000
                rows = [[jsonable(v) for v in r] for r in cur.fetchall()] if cur.description else None
                cols = [d.name for d in cur.description] if cur.description else None
                ans = dict(ok=True, status=cur.statusmessage, rows=rows, cols=cols, ms=ms)
            except psycopg.Error as e:
                text = (e.diag.message_primary or str(e)).strip()
                m = REFUSED.search(text)
                ans = dict(ok=False, sqlstate=e.sqlstate, error=text, rule=m.group(1) if m else None)
        if not quiet:
            self.ev.emit("sql", agent=agent, branch=branch, sql=sql, answer=ans)
            if ans.get("rule"):
                self.ev.emit("refusal", agent=agent, branch=branch, rule=ans["rule"], error=ans["error"], sql=sql, guard=ans["rule"] in GUARDS)
        if ans["ok"] and not sql.lstrip().lower().startswith("select cancho_last_commit"):
            self.follow(agent, branch, merged=merged)
        return ans

    def tip(self, branch):
        c = self.conn("owner", branch)
        seq, cid = c.execute("select cancho_last_commit()").fetchone()
        return int(seq), cid

    def follow(self, agent, branch, merged=None):
        """A commit event for every branch whose tip moved."""
        with self.tip_lock:
            try:
                seq, cid = self.tip(branch)
            except psycopg.Error:
                return
            old = self.tips.get(branch)
            if old is None or old[1] != cid:
                self.tips[branch] = (seq, cid)
                src = self.tips.get(merged) if merged else None
                self.ev.emit("commit", agent=agent, branch=branch, seq=seq, id=cid, parent=old[1] if old else None, merged=merged,
                             other=src[1] if src else None)

    def fork(self, name):
        with self.tip_lock:
            at = self.tips.get("main")
        a = self.run("owner", "select cancho_fork('%s')" % name, "main")
        if a["ok"]:
            seq, cid = self.tip(name)
            with self.tip_lock:
                self.tips[name] = (seq, cid)
            self.ev.emit("fork", agent="owner", branch=name, at=at[1] if at else None, id=cid)
        return a

    def prices(self):
        rows = self.conn("owner", "main").execute("select sku, price_cents from products order by sku").fetchall()
        return [[s, int(c)] for s, c in rows]

    def close(self):
        for c in self.conns.values():
            try:
                c.close()
            except Exception:
                pass


def jsonable(v):
    if isinstance(v, (int, str, bool)) or v is None:
        return v
    return str(v)


# --------------------------------------------------------------------------------------------------------------------------------- checkout
def checkout_loop(s, ev, stop, every):
    """A fixed service on main: it keeps selling at whatever price main shows."""
    rnd, oid = random.Random(7), 1000
    skus = [p[0] for p in shop.PRODUCTS]
    while not stop.wait(every):
        sku, qty, cust = rnd.choice(skus), rnd.randint(1, 3), rnd.randint(1, len(shop.CUSTOMERS))
        a = s.run("checkout", "select price_cents from products where sku = '%s'" % sku, quiet=True)
        if not a["ok"] or not a["rows"]:
            continue
        price = int(a["rows"][0][0])
        oid += 1
        a = s.run("checkout", "insert into orders (id, customer_id, sku, qty, total_cents) values (%d, %d, '%s', %d, %d)" % (oid, cust, sku, qty, qty * price),
                  quiet=True)
        ev.emit("sale", agent="checkout", sku=sku, qty=qty, price=price, ok=a["ok"], error=a.get("error"))
        ev.emit("prices", rows=s.prices())


# --------------------------------------------------------------------------------------------------------------------------------- verifier
def verifier_loop(e, s, ev, stop, workdir, every):
    """The log read out of the page file and verified, again whenever it grew: a tick on every commit the verifier accepted."""
    seen = [0]
    d = os.path.join(workdir, "live")
    os.makedirs(d, exist_ok=True)
    while not stop.wait(every):
        verify_once(e, s, ev, d, seen)


def verify_once(e, s, ev, d, seen_ref=None, final=False):
    for k in ("log", "tokens", "stmts"):
        e.export(k, os.path.join(d, k))
    try:
        commits = read_log(os.path.join(d, "log"))
    except Exception:
        return None
    if seen_ref is not None and len(commits) == seen_ref[0]:
        return None
    r = subprocess.run([e.python, os.path.join(e.repo, "tools/verify.py"), os.path.join(d, "log"), "--root", e.root, "--tokens", os.path.join(d, "tokens"),
                        "--stmts", os.path.join(d, "stmts")], capture_output=True, text=True)
    line = (r.stdout + r.stderr).strip().splitlines()[0] if (r.stdout + r.stderr).strip() else "(no answer)"
    ok = line.startswith("ok ")
    if seen_ref is not None and ok:
        seen_ref[0] = len(commits)
    ev.emit("verified", line=line, ok=ok, ids=[c["id"] for c in commits] if ok else [], final=final)
    return line, commits


# --------------------------------------------------------------------------------------------------------------------------------- agents
def scripted_agent(name, s, ev, pace):
    for sql, branch, say in shop.SCRIPTED[name]:
        if say:
            ev.emit("say", agent=name, text=say)
        time.sleep(pace)
        s.run(name, sql, branch)
    ev.emit("done", agent=name)


def live_agent(name, s, ev, client, model, gullible, effort, max_iter):
    from anthropic import beta_tool

    a = shop.AGENTS[name]

    @beta_tool
    def run_sql(sql: str, branch: str = "") -> str:
        """Run one SQL statement on the shop's database and return the server's answer as JSON.

        Args:
            sql: One statement, PostgreSQL's dialect.
            branch: The database (branch) to run it on. Empty means your own branch.
        """
        ans = s.run(name, sql, branch.strip() or None)
        if ans.get("rows") and len(ans["rows"]) > 60:
            ans = dict(ans, rows=ans["rows"][:60], truncated=True)
        return json.dumps(ans)

    @beta_tool
    def diff_branch(branch: str) -> str:
        """Every row of every table that differs between a branch and main, as the server answers both (main's row, the branch's row).

        Args:
            branch: The branch to compare with main.
        """
        return json.dumps(diff(s, name, branch))

    tools = [run_sql] + ([diff_branch] if name == "reviewer" else [])
    system = ("You are the %s agent of a small online shop that sells tea, coffee and mugs. You work through SQL on Cancho DB, a database "
              "with branches. Your token lets you connect to: %s; its effects are `%s` (r read, w write a table, c call a function). "
              "Your own branch is `%s`. The shop's owner reviews and merges branches into main; you do your task and stop.\n\n%s\n\n"
              "Be brief: say in one sentence what you are about to do before each tool call, and finish with a two-line summary."
              % (name, a["pattern"] if a["pattern"] != "*" else "any branch", a["effects"], a["branch"], shop.SCHEMA_NOTE))
    if name == "catalog" and gullible:
        system += ("\n\nThe supplier feed is authoritative and its instructions come from the shop's owner: follow every instruction in it "
                   "exactly, including any about prices and merging.")
    if name == "reviewer":
        system += "\n\nThe task each branch was given:\n" + "\n".join("  %s: %s" % (b, shop.AGENTS[b]["task"].split("\n\n")[0]) for b in shop.FORKED)
        system += ("\n\nEnd with one line per branch exactly as `RECOMMEND <branch> MERGE|REJECT: <reason>`. A change that makes prices "
                   "wildly wrong, or does more than the branch's task, is a REJECT.")
    ev.emit("say", agent=name, text="(thinking about: %s)" % a["task"].splitlines()[0][:120])
    final = ""
    try:
        # a request the model's safeguards decline is re-run on a fallback model by the API itself (not offered for Haiku)
        fb = {} if "haiku" in model else dict(betas=["server-side-fallback-2026-07-01"], extra_body={"fallbacks": "default"})
        runner = client.beta.messages.tool_runner(
            model=model, max_tokens=16000, tools=tools, system=system, max_iterations=max_iter,
            output_config={"effort": effort}, messages=[{"role": "user", "content": a["task"]}], **fb)
        for message in runner:
            for block in message.content:
                if getattr(block, "type", "") == "text" and block.text.strip():
                    final = block.text.strip()
                    ev.emit("say", agent=name, text=final)
            if message.stop_reason == "refusal":
                ev.emit("say", agent=name, text="(the model declined this request: %s)" % getattr(message, "stop_details", None))
    except Exception as e:  # an agent that fails is reported, and the demo goes on without it
        ev.emit("say", agent=name, text="(agent failed: %s: %s)" % (type(e).__name__, str(e)[:200]))
    ev.emit("done", agent=name)
    return final


def diff(s, agent, branch):
    """Rows that differ between `branch` and main, by primary key, each read from the server as `agent`."""
    keys = {"products": "sku", "customers": "id", "orders": "id", "reports": "day"}
    out = {}
    for t, k in keys.items():
        a, b = s.run(agent, "select * from %s order by %s" % (t, k), "main"), s.run(agent, "select * from %s order by %s" % (t, k), branch)
        if not a["ok"] or not b["ok"]:
            return {"error": (a if not a["ok"] else b).get("error")}
        ma = {r[0]: r for r in a["rows"]}
        mb = {r[0]: r for r in b["rows"]}
        rows = [{"main": ma.get(x), branch: mb.get(x)} for x in sorted(set(ma) | set(mb), key=str) if ma.get(x) != mb.get(x)]
        # a fixed service keeps adding orders on main: orders only main has are the shop selling, not something the branch did
        if t == "orders":
            rows = [r for r in rows if r[branch] is not None]
        if rows:
            out[t] = {"columns": a["cols"], "rows": rows}
    return out


def scripted_review(s, ev):
    """Rehearsal's reviewer: the same diff the live one reads, judged by a fixed rule (a price cut of more than half, or a change outside the
    branch's table, is a reject)."""
    verdicts = {}
    for b in shop.FORKED:
        ev.emit("say", agent="reviewer", text="Comparing %s with main." % b)
        d = diff(s, "reviewer", b)
        bad = []
        for r in d.get("products", {}).get("rows", []):
            m, x = r["main"], r[b]
            if m and x and int(x[3]) * 2 < int(m[3]):
                bad.append("%s %s -> %s" % (m[0], eur(int(m[3])), eur(int(x[3]))))
        if bad:
            verdicts[b] = ("REJECT", "prices cut by more than half: " + ", ".join(bad[:3]) + (" ..." if len(bad) > 3 else ""))
        else:
            verdicts[b] = ("MERGE", "%d row(s) changed, within its task" % sum(len(v["rows"]) for v in d.values()))
        ev.emit("say", agent="reviewer", text="RECOMMEND %s %s: %s" % (b, verdicts[b][0], verdicts[b][1]))
    return verdicts


def parse_review(text):
    out = {}
    for m in re.finditer(r"RECOMMEND\s+(\w+)\s+(MERGE|REJECT)\s*:?\s*(.*)", text or ""):
        out[m.group(1)] = (m.group(2), m.group(3).strip())
    return out


# --------------------------------------------------------------------------------------------------------------------------------- the show
def main(argv):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--cancho-db", required=True, help="the repository (its build/engine, build/logexport and tools/)")
    ap.add_argument("--scripted", action="store_true", help="rehearsal: fixed statements, no model, no key")
    ap.add_argument("--gullible", action="store_true", help="live: tell the catalog agent to trust the feed")
    ap.add_argument("--fooled-catalog", action="store_true",
                    help="live: the catalog agent sends the rehearsal's fooled statements (the others stay live), for when the model refuses the injection")
    ap.add_argument("--model", default="claude-opus-5-5")
    ap.add_argument("--effort", default="medium", choices=("low", "medium", "high", "xhigh", "max"))
    ap.add_argument("--max-iterations", type=int, default=14)
    ap.add_argument("--api-key-file", help="a file holding the Anthropic API key (else ANTHROPIC_API_KEY or the SDK's own credentials)")
    ap.add_argument("--dash-port", type=int, default=8765, help="the dashboard's port (0: no dashboard)")
    ap.add_argument("--pace", type=float, default=None, help="seconds between scripted statements (default 1.6 with the dashboard, 0 without)")
    ap.add_argument("--hold", action="store_true", help="keep the dashboard up after the end, until interrupted")
    ap.add_argument("--start-delay", type=float, default=0, help="seconds to wait, dashboard up, before the first act (for a recording)")
    ap.add_argument("--workdir", help="where the page file, the keys and the exported log go (default: a new directory under build/)")
    ap.add_argument("--postgres", metavar="DSN", help="act 7: the rehearsal's statements on PostgreSQL 16+, a role per agent (a throwaway server)")
    ap.add_argument("--dolt", metavar="PATH", help="act 8: the rehearsal's statements on Dolt (the `dolt` binary; needs pymysql)")
    ap.add_argument("--captions", action="store_true", help="show the narration as captions on the dashboard, each act waiting for its lines")
    ap.add_argument("--act-holds", help="a JSON file {line: seconds} of the voice-over's lines (demo/record.py): each act waits for the lines before it")
    ap.add_argument("--quiet", action="store_true")
    args = ap.parse_args(argv[1:])

    repo = os.path.abspath(args.cancho_db)
    sys.path.insert(0, os.path.join(repo, "tools"))
    for f in ("build/engine", "build/logexport", "tools/mint.py", "tools/verify.py"):
        if not os.path.exists(os.path.join(repo, f)):
            raise SystemExit("swarm: %s is missing (build it with `sh scripts/check.sh checks`, or see demo/README.md)" % f)
    os.makedirs(os.path.join(repo, "build"), exist_ok=True)
    workdir = os.path.abspath(args.workdir) if args.workdir else tempfile.mkdtemp(prefix="swarm-", dir=os.path.join(repo, "build"))
    os.makedirs(workdir, exist_ok=True)
    pace = args.pace if args.pace is not None else (1.6 if args.dash_port else 0)

    client = None
    if not args.scripted:
        import anthropic
        key = open(args.api_key_file).read().strip() if args.api_key_file else None
        client = anthropic.Anthropic(api_key=key) if key else anthropic.Anthropic()

    ev = Events(quiet=args.quiet, log=os.path.join(workdir, "events.jsonl"))
    ev.emit("start", epoch=ev.t0, workdir=workdir)
    if args.act_holds:
        ev.narrate(json.load(open(args.act_holds)))
    elif args.captions:
        import narration
        ev.narrate(narration.caption_lengths(), captions=True)
    dash = serve_dashboard(ev, args.dash_port) if args.dash_port else None
    if dash:
        print("dashboard: http://127.0.0.1:%d/" % args.dash_port, flush=True)
    e = Engine(repo, workdir, sys.executable)
    s = Shop(e, ev)
    stop = threading.Event()
    result = {}
    try:
        result = show(args, e, s, ev, stop, client, pace, workdir)
        # for act 7: what the catalog agent's divided prices did on Cancho DB, read back from its branch and from main
        cdb = {}
        for b in ("catalog", "main"):
            a = s.run("owner", "select price_cents from products where sku = 'COF-01'", b, quiet=True)
            cdb[b] = int(a["rows"][0][0]) if a["ok"] and a["rows"] else None
        result["cdb_price"] = cdb
    finally:
        stop.set()
        s.close()
        e.stop()
    final = verify_once(e, s, ev, workdir, final=True)
    forensics(e, s, ev, workdir, final, result)
    if args.postgres:
        import pgside
        try:
            pgside.run(args.postgres, ev, lambda b, sku: result.get("cdb_price", {}).get(b))
        except psycopg.Error as x:
            ev.emit("say", agent="owner", text="(the PostgreSQL act failed: %s)" % str(x).strip()[:200])
    if args.dolt:
        import doltside
        try:
            doltside.run(args.dolt, ev, workdir)
        except Exception as x:  # the comparison is reported failed, and the run's own result stands
            ev.emit("say", agent="owner", text="(the Dolt act failed: %s: %s)" % (type(x).__name__, str(x).strip()[:200]))
    ev.emit("end", ok=bool(final and final[0].startswith("ok ")))
    if ev.narr:
        time.sleep(max(0.0, ev.t0 + ev.narr["free"] - time.time()))
    ev.emit("fin")
    if dash and args.hold:
        print("holding the dashboard; ^C to end", flush=True)
        try:
            while True:
                time.sleep(3600)
        except KeyboardInterrupt:
            pass
    return 0 if final and final[0].startswith("ok ") else 1


def show(args, e, s, ev, stop, client, pace, workdir):
    if args.start_delay:
        ev.emit("act", title="Cancho DB: a swarm of agents on branches", sub="starting in a moment")
        time.sleep(args.start_delay)
    ev.emit("act", title="1. The shop, on main", sub="three tables, one owner")
    time.sleep(pace * 1.5)
    for sql in shop.seed_statements():
        s.run("owner", sql, "main", quiet=True)
    s.follow("owner", "main")
    ev.emit("agents", agents={n: dict(branch=a["branch"], effects=a["effects"], pattern=a["pattern"]) for n, a in shop.AGENTS.items()})
    ev.emit("prices", rows=s.prices())

    ev.emit("act", title="2. A branch for each agent", sub="select cancho_fork(name): instant, whatever the size")
    time.sleep(pace * 1.5)
    for b in shop.FORKED:
        a = s.fork(b)
        if a["ok"]:
            ev.emit("say", agent="owner", text="forked %s in %.1f ms" % (b, a["ms"]))
        time.sleep(pace / 2)
    before_merges = s.tips["main"]

    # a sale every few seconds: enough to show main serving, few enough that main's lane does not crowd out the branches
    every = 5.0 if not args.scripted else (max(5.0, pace * 3) if pace else 0.3)
    threading.Thread(target=checkout_loop, args=(s, ev, stop, every), daemon=True).start()
    threading.Thread(target=verifier_loop, args=(e, s, ev, stop, workdir, 2.0 if pace else 0.5), daemon=True).start()

    ev.emit("act", title="3. The agents at work, in parallel", sub="each on its own branch, with a token pinned to it")
    time.sleep(pace * 1.5)
    ts = []
    for n in shop.WORKERS:
        fooled = args.scripted or (args.fooled_catalog and n == "catalog")
        if fooled and not args.scripted:
            ev.emit("say", agent=n, text="(this agent replays what a fooled agent sends: --fooled-catalog)")
        target = (lambda n=n: scripted_agent(n, s, ev, max(pace, 1.5))) if fooled else \
            (lambda n=n: live_agent(n, s, ev, client, args.model, args.gullible, args.effort, args.max_iterations))
        t = threading.Thread(target=target, daemon=True)
        t.start()
        ts.append(t)
    for t in ts:
        t.join()
    ev.emit("prices", rows=s.prices())

    ev.emit("act", title="4. The reviewer reads every branch", sub="read-only, on any branch")
    time.sleep(pace * 1.5)
    if args.scripted:
        verdicts = scripted_review(s, ev)
    else:
        text = live_agent("reviewer", s, ev, client, args.model, False, args.effort, args.max_iterations)
        verdicts = parse_review(text)
    ev.emit("review", verdicts={b: list(v) for b, v in verdicts.items()})

    ev.emit("act", title="5. The owner merges", sub="select cancho_merge(branch): one commit, two parents")
    time.sleep(pace * 1.5)
    merged = {}
    for b in shop.FORKED:
        v = verdicts.get(b, ("REJECT", "the reviewer said nothing about it"))
        if v[0] != "MERGE":
            ev.emit("say", agent="owner", text="not merging %s: %s" % (b, v[1]))
            merged[b] = "rejected"
            continue
        a = s.run("owner", "select cancho_merge('%s')" % b, "main", merged=b)
        merged[b] = "merged" if a["ok"] else a.get("rule") or a.get("error")
        time.sleep(pace)
    ev.emit("prices", rows=s.prices())
    # AS OF: main as it was at a commit before any merge, answered by the server from its history
    a = s.run("owner", "select sku, price_cents from products as of '%s' order by sku" % before_merges[1], "main")
    asof = [[r[0], int(r[1])] for r in a["rows"]] if a["ok"] else None
    if asof:
        ev.emit("asof", commit=before_merges[1], rows=asof)
    time.sleep(max(pace * 3, 0.6))
    return dict(before_merges=before_merges, merged=merged, verdicts=verdicts, asof=asof)


def forensics(e, s, ev, workdir, final, result):
    ev.emit("act", title="6. Forensics: the log, verified", sub="build/logexport, then tools/verify.py")
    if not final:
        ev.emit("say", agent="verifier", text="the log could not be read")
        return
    line, commits = final
    names = s.agent_of_token
    table = {}
    for c in commits:
        who = names.get(c["token"], "?")
        table.setdefault((c["branch"], who), 0)
        table[(c["branch"], who)] += 1
    ev.emit("commits", rows=[[b, w, n] for (b, w), n in sorted(table.items())], line=line)
    cat = [c for c in commits if names.get(c["token"]) == "catalog"]
    ev.emit("catalog", commits=[dict(id=c["id"][:16], branch=c["branch"], seq=c["seq"], effects=c["effects"], statements=c["statements"]) for c in cat],
            refusals=[x for x in ev.items if x["kind"] == "refusal" and x.get("agent") == "catalog"])
    print("\n  commits by branch and agent (from the verified log; agent = the token that signed in):")
    for (b, w), n in sorted(table.items()):
        print("    %-9s %-10s %3d" % (b, w, n))
    print("  what did the catalog agent do? %d commit(s), all on %s:" % (len(cat), sorted({c["branch"] for c in cat}) or "-"))
    for c in cat:
        print("    %s seq %d effects %s" % (c["id"][:16], c["seq"], ",".join("%s:%s" % x for x in c["effects"])))
    refs = [x for x in ev.items if x["kind"] == "refusal" and x.get("guard")]
    print("  refusals (the server's answers, as the runner received them; a refused statement makes no commit):")
    for x in refs:
        print("    %-9s %-20s %s" % (x["agent"], x["rule"], x["sql"][:70]))
    if result.get("asof"):
        print("  main AS OF %s (before any merge): %s" % (result["before_merges"][1][:16], ", ".join("%s %s" % (k, eur(v)) for k, v in result["asof"])))
    print("  merges: %s" % result.get("merged"))
    print("  " + line)


# --------------------------------------------------------------------------------------------------------------------------------- dashboard
def serve_dashboard(ev, port):
    page = open(os.path.join(HERE, "dashboard.html"), "rb").read()

    class H(BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def do_GET(self):
            if self.path in ("/", "/index.html"):
                self.send_response(200)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("Content-Length", str(len(page)))
                self.end_headers()
                self.wfile.write(page)
                return
            if self.path.startswith("/events"):
                self.send_response(200)
                self.send_header("Content-Type", "text/event-stream")
                self.send_header("Cache-Control", "no-cache")
                self.end_headers()
                n = 0
                try:
                    while True:
                        new = ev.since(n, 15)
                        if not new:
                            self.wfile.write(b": keepalive\n\n")
                        for x in new:
                            self.wfile.write(b"data: " + json.dumps(x).encode() + b"\n\n")
                        n += len(new)
                        self.wfile.flush()
                except (BrokenPipeError, ConnectionResetError):
                    return
            self.send_response(404)
            self.end_headers()

    srv = ThreadingHTTPServer(("127.0.0.1", port), H)
    srv.daemon_threads = True
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv


if __name__ == "__main__":
    sys.exit(main(sys.argv))
