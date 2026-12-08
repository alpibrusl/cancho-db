#!/usr/bin/env python3
"""Three short scenes, one feature each, run against the real servers and recorded as clips.

    python demo/scenes.py --cancho-db . --postgres-port 5621 --out build/scenes      # run, then record each scene
    python demo/scenes.py --cancho-db . --postgres-port 5621 --out build/scenes --run-only

* attest:  an agent logs in by challenge through its sidecar, so its key never crosses the wire, and signs its own commits. The verifier
           accepts them. Then the server writes a row in the agent's name without the agent: the verifier rejects it.
* erase:   a server with `deletes=erase`. A customer's name is in the page file; one DELETE, and it is in no byte of the page file or of
           the exported log, and the log still verifies.
* shadow:  an application talks to PostgreSQL through the proxy in tee-only mode, unchanged; the comparator replays every unit into the
           engine and compares each answer and each commit's rows. Its measure, as it writes it.

Each scene writes `<name>.json`, a transcript of what was sent and what each server or tool answered; nothing in it is typed by hand but the
narration. The transcript is then played by demo/scene.html at reading pace and recorded with Playwright, between demo/clips.py's cards.
"""
import argparse
import json
import os
import re
import signal
import subprocess
import sys
import tempfile
import threading
import time

import psycopg

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.join(os.path.dirname(HERE), "tools"))
import shop  # noqa: E402
import swarm  # noqa: E402

REFUSED = re.compile(r"cancho-db: refused ([a-z0-9-]+)")


class Transcript:
    def __init__(self, name, title, sub):
        self.name, self.items = name, []
        self.add("title", title=title, sub=sub)

    def add(self, kind, **kw):
        self.items.append(dict(kw, kind=kind))

    def say(self, text):
        self.add("caption", text=text)

    def fact(self, value, label, tone="ok"):
        self.add("fact", value=value, label=label, tone=tone)

    def write(self, d):
        with open(os.path.join(d, self.name + ".json"), "w") as f:
            json.dump(self.items, f, indent=1)


def send(t, who, conn, sql, where=None, show=True):
    try:
        cur = conn.execute(sql)
        rows = [[swarm.jsonable(v) for v in r] for r in cur.fetchall()] if cur.description else None
        ans = dict(ok=True, status=cur.statusmessage, rows=rows)
    except psycopg.Error as e:
        text = (e.diag.message_primary or str(e)).strip()
        m = REFUSED.search(text)
        ans = dict(ok=False, sqlstate=e.sqlstate, error=text, rule=m.group(1) if m else None)
    if show:
        t.add("sql", who=who, where=where, sql=sql, answer=ans)
    return ans


def drain(stream, into):
    for line in iter(stream.readline, ""):
        into.append(line.rstrip("\n"))


class Sidecar:
    """build/sidecar: the agent's side of a login by challenge; it holds the key and attests each commit (docs/m3-engine.md 6de)."""

    def __init__(self, repo, d, name, server_port, password):
        pwf = os.path.join(d, name + ".pw")
        with open(pwf, "w") as f:
            f.write(password)
        self.port = swarm_free_port()
        self.p = subprocess.Popen([os.path.join(repo, "build/sidecar"), str(self.port), "127.0.0.1", str(server_port), pwf],
                                  stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, text=True)
        first = self.p.stderr.readline().strip()
        if first != "sidecar: listening":
            raise SystemExit("scenes: the sidecar did not start: %r" % first)
        self.lines = []
        threading.Thread(target=drain, args=(self.p.stderr, self.lines), daemon=True).start()

    def connect(self, branch="main"):
        return psycopg.connect(host="127.0.0.1", port=self.port, user="agent", dbname=branch, autocommit=True, sslmode="disable", connect_timeout=10)

    def stop(self):
        self.p.kill()


def swarm_free_port():
    import socket
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    p = s.getsockname()[1]
    s.close()
    return p


def verify(e, d, attest=False):
    for k in ("log", "tokens", "stmts") + (("attest",) if attest else ()):
        e.export(k, os.path.join(d, k))
    args = [e.python, os.path.join(e.repo, "tools/verify.py"), os.path.join(d, "log"), "--root", e.root, "--tokens", os.path.join(d, "tokens"),
            "--stmts", os.path.join(d, "stmts")]
    if attest:
        args += ["--attest", os.path.join(d, "attest"), "--require-attest"]
    r = subprocess.run(args, capture_output=True, text=True)
    out = (r.stdout + r.stderr).strip()
    return out.splitlines()[0] if out else "(no answer)"


# ------------------------------------------------------------------------------------------------------------------------------ attest
def scene_attest(repo, d):
    t = Transcript("attest", "Agents sign their own work", "a login by challenge, and commits the agent attests")
    e = swarm.Engine(repo, d, sys.executable)
    try:
        owner = Sidecar(repo, d, "owner", e.port, e.mint("password", "--effects", "r:*,w:*,d:*,c:*,n:*", "--branch", "*"))
        pricing = Sidecar(repo, d, "pricing", e.port, e.mint("password", "--effects", "r:*,w:products", "--branch", "main"))
        t.say("Each agent holds its own key. It logs in by signing a challenge, so the key never crosses the wire.")
        oc = owner.connect()
        for sql in shop.seed_statements():
            send(t, "owner", oc, sql, show=False)
        t.add("note", who="owner", text="seeded the shop through its own sidecar (%d statements)" % len(shop.seed_statements()))
        pc = pricing.connect()
        send(t, "pricing", pc, "select sku, price_cents from products where category = 'tea' order by sku", "main")
        send(t, "pricing", pc, "update products set price_cents = price_cents * 80 / 100 where category = 'tea'", "main")
        time.sleep(0.5)
        att = [x for x in pricing.lines if x.startswith("sidecar: ")]
        t.add("tool", who="pricing's sidecar", text=att[-1] if att else "(no line)", ok=bool(att) and " attested " in att[-1] and "not attested" not in att[-1])
        t.say("Its sidecar checks the record the server sends back, and signs it with the agent's own key.")
        line = verify(e, d, attest=True)
        t.add("tool", who="tools/verify.py --require-attest", text=line, ok=line.startswith("ok "))
        t.fact(line.split("attested=")[-1] if "attested=" in line else "?", "commits, each signed by the agent that made it")

        t.say("Now the server writes a row in the pricing agent's name, without the agent.")
        rogue = psycopg.connect(host="127.0.0.1", port=e.port, user="pricing", dbname="main", autocommit=True,
                                password=open(os.path.join(d, "pricing.pw")).read(), connect_timeout=10)
        send(t, "the server, as pricing", rogue, "update products set price_cents = 1 where sku = 'COF-01'", "main")
        rogue.close()
        line = verify(e, d, attest=True)
        t.add("tool", who="tools/verify.py --require-attest", text=line, ok=line.startswith("ok "))
        t.say("The database accepted the row: it is the database. But the verifier rejects the log: that commit carries no signature of the agent.")
        t.fact(line.split("rule=")[-1].split()[0] if "rule=" in line else line, "the forged commit, caught without trusting the server", tone="bad")
        owner.stop()
        pricing.stop()
    finally:
        e.stop()
    t.write(os.path.dirname(d))
    return t


# ------------------------------------------------------------------------------------------------------------------------------- erase
def scene_erase(repo, d):
    t = Transcript("erase", "Forget a customer, keep the proof", "a server whose deletes erase (deletes=erase)")
    e = swarm.Engine(repo, d, sys.executable, options=("places=48", "deletes=erase"))
    who = "Marta Quiroga"
    try:
        pw = e.mint("password", "--effects", "r:*,w:*,d:*,c:*,n:*", "--branch", "*")
        c = psycopg.connect(host="127.0.0.1", port=e.port, user="owner", dbname="main", password=pw, autocommit=True, connect_timeout=10)
        for sql in shop.seed_statements():
            send(t, "owner", c, sql, show=False)
        t.add("note", who="owner", text="seeded the shop (%d statements)" % len(shop.seed_statements()))
        send(t, "shop", c, "insert into customers (id, name, country) values (42, '%s', 'ES')" % who, "main")
        send(t, "shop", c, "insert into orders (id, customer_id, sku, qty, total_cents) values (4201, 42, 'TEA-01', 2, 2500)", "main")
        send(t, "shop", c, "update customers set country = 'PT' where id = 42", "main")
        before = c.execute("select cancho_last_commit()").fetchone()[1]

        def count():
            data = open(e.pages, "rb").read()
            n = data.count(who.encode())
            for k in ("log", "facts", "tokens", "stmts", "live", "pages"):
                out = os.path.join(d, "x-" + k)
                e.export(k, out)
                b = open(out, "rb").read()
                n += b.count(who.encode()) + b.count(who.encode().hex().encode())
            return n
        n = count()
        t.add("tool", who="the page file and the exported log, searched", text="'%s' found %d times" % (who, n), ok=False)
        t.say("Her name is in the database file, in its history, and in the log of statements that wrote it.")
        t.say("She asks to be forgotten. One ordinary DELETE, on a server that erases.")
        send(t, "shop", c, "delete from orders where customer_id = 42", "main")
        send(t, "shop", c, "delete from customers where id = 42", "main")
        send(t, "shop", c, "select name from customers as of '%s' where id = 42" % before, "main")
        n = count()
        t.add("tool", who="the page file and the exported log, searched", text="'%s' found %d times" % (who, n), ok=n == 0)
        t.fact(str(n), "copies of her name left: not in the file, not in its past, not in the log", tone="ok" if n == 0 else "bad")
        c.close()
        line = verify(e, d)
        t.add("tool", who="tools/verify.py", text=line, ok=line.startswith("ok "))
        t.say("And the log still verifies: every commit, the erasure included, checked without the server.")
    finally:
        e.stop()
    t.write(os.path.dirname(d))
    return t


# ------------------------------------------------------------------------------------------------------------------------------ shadow
def counts(path):
    try:
        first = open(path).read().splitlines()[0]
    except (OSError, IndexError):
        return {}
    return dict(x.split("=", 1) for x in first.split() if "=" in x)


def scene_shadow(repo, d, pgport):
    t = Transcript("shadow", "Try it beside your PostgreSQL", "the proxy in tee-only mode, and the shadow run's comparator")
    db = "shopdemo"
    admin = psycopg.connect(host="127.0.0.1", port=pgport, user="postgres", dbname="postgres", autocommit=True)
    admin.execute("drop database if exists %s" % db)
    admin.execute("create database %s encoding 'UTF8' template template0 lc_collate 'C' lc_ctype 'C'" % db)
    admin.close()
    sport, eport, lport = swarm_free_port(), swarm_free_port(), swarm_free_port()
    rep = os.path.join(d, "report")
    os.makedirs(rep, exist_ok=True)
    sh_err = []
    shadow = subprocess.Popen([os.path.join(repo, "build/shadow"), str(sport), os.path.join(repo, "build/engine"), str(eport), rep,
                               "pg=%d/postgres/%s" % (pgport, db)], stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, text=True)
    threading.Thread(target=drain, args=(shadow.stderr, sh_err), daemon=True).start()
    time.sleep(1.0)
    proxy = subprocess.Popen([os.path.join(repo, "build/proxy"), str(lport), "127.0.0.1", str(pgport), "postgres", db, "shadow=%d" % sport, "tee-only"],
                             stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    first = proxy.stdout.readline().strip()
    px_err = []
    threading.Thread(target=drain, args=(proxy.stderr, px_err), daemon=True).start()
    try:
        t.add("tool", who="build/proxy ... shadow=%d tee-only" % sport, text=first, ok=first == "listening tee-only")
        t.say("Your application keeps PostgreSQL. It connects to the proxy as it would to PostgreSQL, with PostgreSQL's own login.")
        seed = psycopg.connect(host="127.0.0.1", port=lport, user="postgres", dbname=db, autocommit=True, connect_timeout=10)
        for sql in shop.seed_statements():
            send(t, "app", seed, sql, show=False)
        seed.close()
        t.add("note", who="app", text="created and seeded the shop on PostgreSQL (%d statements)" % len(shop.seed_statements()))
        # the comparator loads what PostgreSQL holds, then starts its run; a client connected from then on is followed
        for _ in range(300):
            if any("run 1 started" in x for x in sh_err) or shadow.poll() is not None:
                break
            time.sleep(0.1)
        started = [x for x in sh_err if "run 1 started" in x]
        t.add("tool", who="build/shadow", text=started[0] if started else "(no run: %s)" % " / ".join(sh_err[-2:]), ok=bool(started))
        app = psycopg.connect(host="127.0.0.1", port=lport, user="postgres", dbname=db, autocommit=True, connect_timeout=10)
        t.say("Behind it, Cancho DB is given every unit the application sends, runs it, and compares each answer and each commit's rows.")
        skus = [r[0] for r in app.execute("select sku from products order by sku").fetchall()]
        oid, sent = 7000, 1
        for i in range(60):
            sku = skus[i % len(skus)]
            p = app.execute("select price_cents from products where sku = %s", (sku,)).fetchone()[0]
            oid += 1
            app.execute("insert into orders (id, customer_id, sku, qty, total_cents) values (%s, %s, %s, %s, %s)", (oid, 1 + i % 3, sku, 1 + i % 4, p * (1 + i % 4)))
            sent += 2
            if i % 10 == 9:
                sent += 2
                app.execute("update products set stock = stock - 1 where sku = %s", (sku,))
                app.execute("select p.category, sum(o.total_cents) from orders o join products p on p.sku = o.sku group by p.category order by p.category")
        send(t, "app", app, "select count(*), sum(total_cents) from orders", "PostgreSQL")
        t.add("note", who="app", text="sold 60 orders, restocked and reported: %d statements, sent as an application sends them" % sent)
        time.sleep(2.5)
        c = counts(os.path.join(rep, "shadow.counts"))
        if c:
            t.add("tool", who="shadow.counts (live)", text="statements=%s compared=%s agreed=%s divergent=%s" % (c.get("statements"), c.get("compared"),
                  c.get("agreed"), c.get("divergent")), ok=c.get("divergent") == "0")
        app.close()
    finally:
        # the comparator first, so that its run ends as a run ends and not as a tee that went away
        shadow.send_signal(signal.SIGTERM)
        try:
            shadow.wait(timeout=30)
        except subprocess.TimeoutExpired:
            shadow.kill()
        proxy.send_signal(signal.SIGTERM)
        proxy.wait(timeout=20)
    c = counts(os.path.join(rep, "shadow.counts"))
    t.add("tool", who="the comparator, at its end", text=open(os.path.join(rep, "shadow.counts")).read().splitlines()[0] if c else "(no report)",
          ok=c.get("divergent") == "0")
    if c:
        t.fact("%s / %s" % (c.get("agreed"), c.get("compared")), "answers and commits identical to PostgreSQL's; %s diverged" % c.get("divergent"),
               tone="ok" if c.get("divergent") == "0" else "bad")
    t.say("Nothing your application sees changes. The measure says when Cancho DB is ready to serve it.")
    t.write(os.path.dirname(d))
    return t


# ------------------------------------------------------------------------------------------------------------------------------ record
def record(transcript_path, out, size=(1440, 900)):
    from playwright.sync_api import sync_playwright
    items = json.load(open(transcript_path))
    w, h = size
    with tempfile.TemporaryDirectory() as vd:
        with sync_playwright() as p:
            b = p.chromium.launch()
            ctx = b.new_context(viewport={"width": w, "height": h}, record_video_dir=vd, record_video_size={"width": w, "height": h}, color_scheme="dark")
            page = ctx.new_page()
            page.goto("file://" + os.path.join(HERE, "scene.html"))
            page.evaluate("(items) => play(items)", items)
            page.wait_for_function("document.body.dataset.done === '1'", timeout=10 * 60 * 1000)
            time.sleep(1.5)
            video = page.video.path()
            ctx.close()
            b.close()
        subprocess.run(["ffmpeg", "-v", "error", "-y", "-i", str(video), "-c:v", "libx264", "-pix_fmt", "yuv420p", "-crf", "20", out], check=True)


SCENES = dict(
    attest=dict(eyebrow="Accountability", title="Agents sign their own work.",
                sub="Each agent holds its own key and signs every commit it makes. A row written in its name without it is caught, even if the server wrote it."),
    erase=dict(eyebrow="Privacy", title="Forget a customer. Keep the proof.",
               sub="One ordinary DELETE removes every byte of a person from the file, its history and its log. The log still verifies."),
    shadow=dict(eyebrow="Adoption", title="Try it beside your PostgreSQL.",
                sub="Your application keeps talking to PostgreSQL, unchanged. Cancho DB follows every statement and measures when it is ready to take over."),
)


def main(argv):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--cancho-db", required=True)
    ap.add_argument("--out", required=True)
    ap.add_argument("--postgres-port", type=int, help="a throwaway PostgreSQL (scripts/pg_throwaway.sh) for the shadow scene")
    ap.add_argument("--only", help="a comma-separated list of scenes")
    ap.add_argument("--run-only", action="store_true")
    ap.add_argument("--first-number", type=int, default=6, help="the number of the first clip")
    args = ap.parse_args(argv[1:])
    repo = os.path.abspath(args.cancho_db)
    out = os.path.abspath(args.out)
    os.makedirs(out, exist_ok=True)
    names = args.only.split(",") if args.only else [n for n in SCENES if n != "shadow" or args.postgres_port]
    for n in names:
        d = tempfile.mkdtemp(prefix=n + "-", dir=out)
        if n == "attest":
            scene_attest(repo, d)
        elif n == "erase":
            scene_erase(repo, d)
        elif n == "shadow":
            scene_shadow(repo, d, args.postgres_port)
        print("ran %s: %s" % (n, os.path.join(out, n + ".json")), flush=True)
    if args.run_only:
        return 0
    import clips
    work = tempfile.mkdtemp(prefix="cards-", dir=out)
    specs = [dict(kind="intro", eyebrow="%d · %s" % (args.first_number + i, SCENES[n]["eyebrow"]), title=SCENES[n]["title"], sub=SCENES[n]["sub"],
                  foot="Recorded run. Every answer, signature and count on screen is the database's or its tools' own.") for i, n in enumerate(names)]
    outros = [dict(clips.OUTRO, next=SCENES[names[i + 1]]["title"] if i + 1 < len(names) else None) for i in range(len(names))]
    pngs = clips.cards(specs + outros, (1440, 900), work)
    for i, n in enumerate(names):
        body = os.path.join(work, n + "-body.mp4")
        record(os.path.join(out, n + ".json"), body)
        parts = [os.path.join(work, n + x) for x in ("-intro.mp4", "-cut.mp4", "-outro.mp4")]
        clips.still(pngs[i], clips.INTRO_S, parts[0], 30)
        length = float(subprocess.run(["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0", body], capture_output=True,
                                      text=True, check=True).stdout)
        clips.cut(body, 0, length, parts[1], 30)
        clips.still(pngs[len(names) + i], clips.OUTRO_S, parts[2], 30)
        dest = os.path.join(out, "%02d-%s.mp4" % (args.first_number + i, n))
        clips.join(parts, dest)
        print("%s  %.0f s" % (dest, clips.INTRO_S + length + clips.OUTRO_S), flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
