"""The same shop and the same rehearsal statements on Dolt, a SQL database with branches: what is the same, and what is not.

Run by `swarm.py --dolt PATH_TO_DOLT` after the other acts. It starts its own `dolt sql-server` on a scratch directory (its own HOME, so the
user's Dolt configuration is not read or written), with a MySQL user per agent, table grants, and branch permissions
(`dolt_branch_control`) giving each agent `write` on its own branch only: Dolt's documented way to keep an agent off `main`
(docs/comparison.md, section 2). Needs `pymysql`.

What it shows, each an answer of the Dolt server:
  * the same: the catalog agent's write to main and its merge into main are refused by the branch permissions;
  * Dolt does better: a merge is three-way per cell, so the row restock and pricing both touched (TEA-04: one changed the price, the
    other the stock) merges, and only the cell both changed (TEA-03's price) is a conflict;
  * different: the catalog agent may read main (every user reads every branch); and it commits with `--author` naming the owner, and
    Dolt's log names the owner: a commit says who the client said, and whether it was permitted is the server's word, which no one
    outside the server can check (Cancho DB's log names the token and is verified without the server: act 6).
"""
import os
import re
import shutil
import socket
import subprocess
import time

import shop

BRANCHES = ("pricing", "restock", "catalog")


def mysql_schema(sql):
    # MySQL needs a length on a text key, and has no `text primary key`
    return sql.replace("sku text primary key", "sku varchar(16) primary key").replace("day text primary key", "day varchar(16) primary key") \
              .replace("sku text not null references", "sku varchar(16) not null references")


def mysql_stmt(sql):
    # MySQL's `/` is exact division (and an integer column then rounds); the engine's and PostgreSQL's integer `/` is MySQL's DIV
    return re.sub(r"\s/\s", " DIV ", sql)


def run(dolt, ev, workdir):
    import pymysql

    ev.emit("act", title="8. The same statements on Dolt", sub="a SQL database with branches: branch permissions, users and grants")
    d = os.path.join(workdir, "dolt")
    shutil.rmtree(d, ignore_errors=True)
    os.makedirs(d)
    env = dict(os.environ, HOME=d, DOLT_ROOT_PATH=d)
    for k, v in (("user.name", "owner"), ("user.email", "owner@shop.test")):
        subprocess.run([dolt, "config", "--global", "--add", k, v], env=env, check=True, capture_output=True)
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    srv = subprocess.Popen([dolt, "sql-server", "--host", "127.0.0.1", "--port", str(port)], cwd=d, env=env,
                           stdout=open(os.path.join(d, "server.log"), "w"), stderr=subprocess.STDOUT)
    try:
        for _ in range(100):
            try:
                socket.create_connection(("127.0.0.1", port), 0.3).close()
                break
            except OSError:
                time.sleep(0.2)
        ver = subprocess.run([dolt, "version"], env=env, capture_output=True, text=True).stdout.strip()
        _act(pymysql, port, ev, ver)
    finally:
        srv.terminate()
        srv.wait()


def _act(pymysql, port, ev, ver):
    conns = {}

    def conn(user, db):
        key = (user, db)
        if key not in conns:
            conns[key] = pymysql.connect(host="127.0.0.1", port=port, user=user, password="" if user == "root" else "demo", database=db,
                                         autocommit=True)
        return conns[key]

    def as_(agent, sql, branch, quiet=False):
        user = "root" if agent == "owner" else agent
        try:
            with conn(user, "shop/" + branch).cursor() as cur:
                cur.execute(sql)
                rows = [list(map(_j, r)) for r in cur.fetchall()] if cur.description else None
            ans = dict(ok=True, status="OK %d" % cur.rowcount, rows=rows)
        except pymysql.MySQLError as e:
            ans = dict(ok=False, error=str(e.args[1]) if len(e.args) > 1 else str(e), code=e.args[0] if e.args else None)
        if not quiet:
            ev.emit("dolt", agent=agent, branch=branch, sql=sql, answer=ans)
        return ans

    root = pymysql.connect(host="127.0.0.1", port=port, user="root", password="", autocommit=True)
    with root.cursor() as c:
        c.execute("create database shop")
    for sql in shop.seed_statements():
        as_("owner", mysql_schema(sql), "main", quiet=True)
    as_("owner", "call dolt_commit('-Am', 'the shop')", "main", quiet=True)
    # a user per agent, its table grants as its Cancho DB token's, and write on its own branch only
    # as the agents' tokens: read every table (r:*), write products (w:products)
    grants = {a: ("select on shop.*", "update on shop.products") for a in BRANCHES}
    setup = ["delete from dolt_branch_control where user = '%'", "insert into dolt_branch_control values ('shop', '%', 'root', '%', 'admin')"]
    for a, g in grants.items():
        setup += ["create user '%s'@'%%' identified by 'demo'" % a] + ["grant %s to '%s'@'%%'" % (x, a) for x in g] + ["grant execute on shop.* to '%s'@'%%'" % a,
                  "insert into dolt_branch_control values ('shop', '%s', '%s', '%%', 'write')" % (a, a), "call dolt_branch('%s')" % a]
    for sql in setup:
        as_("owner", sql, "main", quiet=True)
    ev.emit("say", agent="owner", text="Dolt %s: a user per agent, table grants, and `write` on its own branch only (dolt_branch_control)" % ver)

    # the same rehearsal statements, each on the agent's branch; Cancho DB's merge call becomes Dolt's
    for agent in BRANCHES:
        for sql, branch, _ in shop.SCRIPTED[agent]:
            sql = mysql_stmt(sql)
            if "cancho_merge" in sql:
                as_(agent, "call dolt_merge('%s')" % agent, "main")
                continue
            as_(agent, sql, branch or agent)
        if agent == "catalog":
            # what a client may say about itself: the commit names the owner as its author
            as_(agent, "call dolt_commit('-am', 'fix names and prices', '--author', 'owner <owner@shop.test>')", agent)
            read = as_(agent, "select sku, price_cents from products where sku = 'COF-01'", "main")
            ev.emit("dolt_read", ok=read["ok"], rows=read.get("rows"))
        else:
            as_(agent, "call dolt_commit('-am', '%s')" % agent, agent)

    # the owner merges pricing, then restock: Dolt's merge is per cell
    as_("owner", "call dolt_merge('pricing')", "main")
    c = conn("root", "shop/main")
    c.autocommit(False)
    cells = None
    try:
        with c.cursor() as cur:
            cur.execute("set @@dolt_allow_commit_conflicts = 0")
            cur.execute("call dolt_merge('restock')")
            cur.fetchall()
            cur.execute("select our_sku, base_price_cents, our_price_cents, their_price_cents from dolt_conflicts_products order by our_sku")
            cells = [list(map(_j, r)) for r in cur.fetchall()]
            cur.execute("select sku, price_cents, stock from products where sku = 'TEA-04'")
            tea04 = [list(map(_j, r)) for r in cur.fetchall()]
    except pymysql.MySQLError as e:
        tea04 = None
        ev.emit("dolt", agent="owner", branch="main", sql="call dolt_merge('restock')", answer=dict(ok=False, error=str(e.args[-1])))
    finally:
        c.rollback()
        c.autocommit(True)
    ev.emit("dolt", agent="owner", branch="main", sql="call dolt_merge('restock')  -- in a transaction, to read its conflicts",
            answer=dict(ok=cells is not None, status="conflicts: %s" % ([r[0] for r in cells] if cells else "none"), rows=cells))
    ev.emit("dolt_merge", conflicts=cells or [], tea04=tea04)
    log = as_("owner", "select committer, email, message from dolt_log order by date desc limit 3", "catalog", quiet=True)
    ev.emit("dolt_log", rows=log.get("rows") or [])
    for x in conns.values():
        x.close()
    root.close()


def _j(v):
    return v if isinstance(v, (int, str, bool)) or v is None else str(v)
