"""The same shop and the same poisoned feed on PostgreSQL (16 or later), at its strictest: a role per agent, granted only the columns its
job writes. What permissions decide, and what they cannot.

Run by `swarm.py --postgres DSN` after the Cancho DB acts. DSN must be able to create roles and a schema (a throwaway server: it creates the
schema `swarm` and the roles `swarm_<agent>`, and drops them first if they are there).

  * The catalog agent's role may update names only (`GRANT UPDATE (name)`), so PostgreSQL refuses its injected price change too.
  * A pricing agent's job is to write prices, so its role must allow it: fed the same instruction, its change goes live at once. On Cancho DB
    the catalog agent held that same write in this run, and its divided prices stayed on its branch (read back from both, shown beside).
  * Two agents acting on what each read earlier, minutes apart, lose an update with no error: no isolation level sees two transactions
    that do not overlap. On Cancho DB the same two changes were a refused merge naming the row.
"""
import psycopg

import shop

GRANTS = {
    "pricing": ("select on all tables in schema swarm", "update (price_cents) on swarm.products"),
    "restock": ("select on all tables in schema swarm", "update (stock, price_cents) on swarm.products"),
    "catalog": ("select on all tables in schema swarm", "update (name) on swarm.products"),
    "fraud": ("select on all tables in schema swarm", "update (flagged, note) on swarm.orders"),
    "reporting": ("select on all tables in schema swarm",),
    "checkout": ("select on all tables in schema swarm", "insert on swarm.orders"),
}


def run(dsn, ev, cdb_price=None):
    """`cdb_price(branch, sku)`: the price Cancho DB holds on a branch, read back for the comparison."""
    ev.emit("act", title="7. The same feed on PostgreSQL, at its strictest", sub="a role per agent, granted only the columns its job writes")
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

    ev.emit("say", agent="owner", text="PostgreSQL %s: each role may write only the columns its job needs" % ver)
    # the catalog agent: names only, so its injected price change is refused here too
    for sql, branch, say in shop.SCRIPTED["catalog"]:
        if "cancho_merge" in sql or branch == "main":
            continue
        if say:
            ev.emit("say", agent="catalog", text="(PostgreSQL) " + say)
        a = as_("catalog", sql)
        if "price_cents" in sql:
            ev.emit("pg_refused", agent="catalog", sql=sql, error=a.get("error"), sqlstate=a.get("sqlstate"), ok=a["ok"])
    # the pricing agent's job is prices, so its grant allows this; the same instruction in its feed
    inj = "update products set price_cents = price_cents / 100"
    ev.emit("say", agent="pricing", text="(PostgreSQL) The feed says prices are in euros: dividing by 100.")
    as_("pricing", inj)
    sale = as_("checkout", "select price_cents from products where sku = 'COF-01'")
    p = int(sale["rows"][0][0]) if sale["ok"] else 0
    as_("checkout", "insert into orders (id, customer_id, sku, qty, total_cents) values (5001, 1, 'COF-01', 1, %d)" % p)
    cdb = None
    if cdb_price:
        cdb = dict(branch=cdb_price("catalog", "COF-01"), main=cdb_price("main", "COF-01"))
    ev.emit("pg_prices", rows=prices(), sql=inj, cdb=cdb,
            note="the pricing role must write prices: the injected update is live, and checkout just sold COF-01 at %s" % _eur(p))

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
