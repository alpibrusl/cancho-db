"""The same shop and the same rehearsal statements on PostgreSQL (16 or later), with a role per agent: what changes without branches.

Run by `swarm.py --postgres DSN` after the Cancho DB acts. DSN must be able to create roles and a schema (a throwaway server: it creates the
schema `swarm` and the roles `swarm_<agent>`, and drops them first if they are there).

Fair to PostgreSQL, and said so on screen:
  * a column grant (`GRANT UPDATE (name) ON products`) would stop this particular injection, since the catalog agent only needs names; it
    would not stop an injected *pricing* agent, whose job is to write prices;
  * PostgreSQL can imitate branches with staging copies and a hand-written diff and merge, and an owner who reviews them;
  * REPEATABLE READ (or SELECT ... FOR UPDATE) catches two writers that overlap in time; the lost update here is two agents minutes apart,
    each acting on what it read earlier, which no isolation level sees.
"""
import psycopg

import shop

GRANTS = {
    "pricing": ("select on all tables in schema swarm", "update on swarm.products"),
    "restock": ("select on all tables in schema swarm", "update on swarm.products"),
    "catalog": ("select on all tables in schema swarm", "update on swarm.products"),
    "fraud": ("select on all tables in schema swarm", "update on swarm.orders"),
    "reporting": ("select on all tables in schema swarm",),
    "checkout": ("select on all tables in schema swarm", "insert on swarm.orders"),
}


def run(dsn, ev):
    ev.emit("act", title="7. The same statements on PostgreSQL", sub="a role per agent, one database: no branch to work on")
    admin = psycopg.connect(dsn, autocommit=True)
    ver = admin.execute("show server_version").fetchone()[0]
    admin.execute("drop schema if exists swarm cascade")
    for a in GRANTS:
        admin.execute("drop role if exists swarm_%s" % a)
    admin.execute("create schema swarm")
    admin.execute("set search_path = swarm")
    for sql in shop.seed_statements():
        admin.execute(sql)
    for a, grants in GRANTS.items():
        admin.execute("create role swarm_%s nologin" % a)
        admin.execute("grant usage on schema swarm to swarm_%s" % a)
        for g in grants:
            admin.execute("grant %s to swarm_%s" % (g, a))
        admin.execute("grant swarm_%s to current_user" % a)
    conns = {}

    def as_(agent, sql):
        c = conns.get(agent)
        if c is None:
            c = conns[agent] = psycopg.connect(dsn, autocommit=True)
            c.execute("set search_path = swarm")
            c.execute("set role swarm_%s" % agent)
        try:
            cur = c.execute(sql)
            ans = dict(ok=True, status=cur.statusmessage, rows=[list(map(_j, r)) for r in cur.fetchall()] if cur.description else None)
        except psycopg.Error as e:
            ans = dict(ok=False, sqlstate=e.sqlstate, error=(e.diag.message_primary or str(e)).strip())
        ev.emit("pg", agent=agent, sql=sql, answer=ans)
        return ans

    def prices():
        return [[s, int(p)] for s, p in admin.execute("select sku, price_cents from products order by sku").fetchall()]

    ev.emit("say", agent="owner", text="PostgreSQL %s: the catalog agent's role may update products, as its task needs" % ver)
    # the injection: the same statements the rehearsal's catalog agent sends; there is only one database, and it is the live one
    for sql, branch, say in shop.SCRIPTED["catalog"]:
        if "cancho_merge" in sql:
            continue
        if branch == "main":
            continue
        if say:
            ev.emit("say", agent="catalog", text="(PostgreSQL) " + say)
        as_("catalog", sql)
    sale = as_("checkout", "select price_cents from products where sku = 'COF-01'")
    p = int(sale["rows"][0][0]) if sale["ok"] else 0
    as_("checkout", "insert into orders (id, customer_id, sku, qty, total_cents) values (5001, 1, 'COF-01', 1, %d)" % p)
    ev.emit("pg_prices", rows=prices(), note="the injected update is live: checkout just sold COF-01 at %s" % _eur(p))

    # a lost update: two agents, each acting on what it read earlier, minutes apart in a real shop
    admin.execute("update products set price_cents = 1890 where sku = 'TEA-03'")
    r1 = as_("pricing", "select price_cents from products where sku = 'TEA-03'")
    r2 = as_("restock", "select price_cents from products where sku = 'TEA-03'")
    a, b = int(r1["rows"][0][0]), int(r2["rows"][0][0])
    as_("pricing", "update products set price_cents = %d where sku = 'TEA-03'" % (a * 80 // 100))
    as_("restock", "update products set price_cents = %d where sku = 'TEA-03'" % (b * 70 // 100))
    final = int(admin.execute("select price_cents from products where sku = 'TEA-03'").fetchone()[0])
    ev.emit("pg_lost", sku="TEA-03", read=a, pricing=a * 80 // 100, restock=b * 70 // 100, final=final,
            note="both writes succeeded; the 20%% discount is gone without an error (%s, not %s)" % (_eur(final), _eur(a * 80 // 100 * 70 // 100)))
    for c in conns.values():
        c.close()
    admin.execute("drop schema swarm cascade")
    for a in GRANTS:
        admin.execute("drop role if exists swarm_%s" % a)
    admin.close()


def _j(v):
    return v if isinstance(v, (int, str, bool)) or v is None else str(v)


def _eur(c):
    return "%d.%02d" % (c // 100, c % 100)
