"""The last shapes (docs/m3-engine.md 6dp): the statements of `ENGINE_CHECK_ONLY=shapes` of tests/engine_check.py, kept here because that file is past 2,000
lines. A UNION ordered and cut as a whole (1), a correlation two levels down (2), a key of an expression of the outer row (3), ordered aggregates of several keys
(4), a cast of a scalar subquery and the column's name through parentheses and casts (5), and their compositions; what is refused on purpose, beside PostgreSQL 16's
answer; long and deep forms of each, which must be answered or refused with a tag; and a SELECT of them over a random history's tables.
"""


def _rows():
    out = []
    # `shw`: 300 rows, past the text forms (48 values, 6do 3); `shv` 300 rows that name them
    out.append(("insert into shw values " + ", ".join("(%d, %s, %s, %s)" % (k, "null" if k % 31 == 0 else k % 17, "null" if k % 29 == 0 else "'n%d'" % (k % 23), "null" if k % 37 == 0 else (k * 7) % 301) for k in range(1, 301)), "write"))
    out.append(("insert into shv values " + ", ".join("(%d, %s, %s, %d)" % (k, "null" if k % 41 == 0 else (k * 3) % 300 + 1, "null" if k % 43 == 0 else "'n%d.x'" % (k % 23), k % 4) for k in range(1, 301)), "write"))
    return out


def lists(P):
    """(SHAPEFIXED, SHAPEUNSUP): `P` makes a statement with parameters (tests/engine_check.py)."""
    fixed = [
        ("create table sha (id bigint primary key, g integer, nm text, p bigint)", "ddl"),
        ("insert into sha values (1, 1, 'x', 2), (2, 1, 'y', 5), (3, 2, null, 7), (4, null, 'w', null), (5, 3, 'x', 2), (6, 2, 'q', 9), (7, 3, 'z', 8), (8, 1, 'w', 7)", "write"),
        ("create table shb (id bigint primary key, p bigint, nm text, w integer)", "ddl"),
        ("insert into shb values (2, 1, 'x.x', 1), (5, 3, 'y.p', 2), (7, 2, 'x.q', 1), (8, 2, 'w.x', null), (9, null, 'z.r', 3), (10, 6, 'q.x', 2), (11, 8, 'y.x', 1), (12, 1, null, 4)", "write"),
        ("create table shc (id integer primary key, g integer, tag text)", "ddl"),
        ("insert into shc values (1, 1, 'a'), (2, 2, 'b'), (3, 2, null), (4, 3, 'a'), (6, null, 'c')", "write"),
        ("create table she (id bigint primary key, nm text)", "ddl"),
        ("create table shw (id bigint primary key, g integer, nm text, p bigint)", "ddl"),
        ("create table shv (id bigint primary key, r bigint, nm text, z integer)", "ddl"),
    ] + _rows() + [
        # 1. a UNION ordered and cut as a whole
        # (statements that begin with a parenthesis, refused `unsupported-statement` here until 6dq 7 answered them)
        ("(select id from sha order by id limit 2) union select id from shb order by 1", "order"),
        ("(select id, nm from sha) union all (select id, nm from shb) order by 1 limit 3", "order"),
        ("( select count(*) from sha )", "set"),
        ("select id from sha union all select id from shb order by 1", "order"),
        ("select id from sha union select id from shb order by 1", "order"),
        ("select id from sha union select id from shb order by 1 limit 4", "order"),
        ("select id from sha union all select id from shb order by 1 desc limit 5 offset 2", "order"),
        ("select id, nm from sha union all select id, nm from shb order by nm, id", "order"),
        ("select id as k, nm from sha union all select id, nm from shb order by k desc, nm", "order"),
        ("select g from sha union all select id from shc order by 1", "order"),
        ("select id from shc union all select p from shb where p is not null order by 1 limit 6", "order"),
        ("select nm from sha union select nm from shb order by nm limit 3 offset 1", "order"),
        ("select id from sha union all select id from shb union select id from shc order by 1", "order"),
        ("select id from sha union all select id from shb union all select id from shc union all select id from she order by 1 desc", "order"),
        ("select id from sha union all select id from shb limit 3", "count"),
        ("select id from sha union all select id from shb offset 13", "count"),
        ("select id, g from sha where id < 0 union all select id, null::integer from she order by 1", "order"),
        ("select a.id, coalesce(b.nm, 'none') as n, case when a.g > 1 then 'big' else 'small' end as c from sha a left join shb b on b.p = a.id"
         " where a.id in (select p from shb) union all select b.id, (select max(nm) from sha), 'z' from shb b join sha a on a.id = b.p order by 1, 2 limit 60", "order"),
        ("select a.id, (select count(*) from shb b where b.p = a.g) as n from sha a union all select c.id, (select count(*) from sha a where a.g = c.g) from shc c order by 1, 2", "order"),
        ("select a.id from sha a where exists (select 1 from shw w where w.p = a.id) union select w.id from shw w where w.g = 3 order by 1 limit 20", "order"),
        (P("select id from sha where g = $1 union all select id from shb where w = $1 order by 1 limit $2", "1", "3"), "order"),
        (P("select id, nm from sha union all select id, nm from shb order by 1 limit $1 offset $2", "4", "2"), "order"),
        # 2. a correlation two levels down
        ("select x.g, (select count(*) from shb f where f.p in (select id from sha q where q.g = x.g)) as n from (select distinct on (g) g, id from sha order by g, id) x order by 1", "order"),
        ("select a.id, (select count(*) from shb f where f.p in (select id from sha q where q.g = a.g)) as n from sha a order by 1", "order"),
        ("select a.id, (select count(*) from shb f where f.p in (select id from sha q where q.g = a.g)) + (select count(*) from shc c where c.id in (select p from sha q where q.g = a.g)) as n from sha a order by 1", "order"),
        ("select a.id, (select count(*) from shb f where f.p in (select id from sha q where q.g = a.g)) as n1, (select count(*) from shb f where f.w in (select g from shc q where q.tag = a.nm)) as n2,"
         " (select count(*) from shb f where f.p in (select id from sha q where q.g = a.g and q.nm = f.nm)) + (select count(*) from shb f where exists (select 1 from shc c where c.id = f.w and c.g = a.g)) as n3,"
         " (select count(*) from shb f where f.p in (select q.id from sha q join shc c on c.g = q.g where c.tag = a.nm)) as n4 from sha a order by 1", "order"),
        ("select a.id from sha a where exists (select 1 from shb f where f.p in (select id from sha q where q.g = a.g) and f.w = 1) order by 1", "order"),
        ("select a.id from sha a where exists (select 1 from shb f where exists (select 1 from shc c where c.g = a.g and c.id = f.w)) order by 1", "order"),
        ("select a.id from sha a where exists (select 1 from shb f where a.id in (select q.p from sha q where q.id = f.p)) order by 1", "order"),
        ("select a.id, (select count(*) from shb f where f.p in (select id from sha q where q.g = a.g and q.p = 7)) as n from sha a order by 1", "order"),
        ("select a.id, (select count(*) from shb f where f.p in (select id from sha q where q.nm = a.nm)) as n from sha a where a.id < 7 order by 1", "order"),
        ("select w.id, (select count(*) from shv v where v.r in (select id from shw q where q.g = w.g)) as n from shw w where w.id < 60 order by 1", "order"),
        ("select c.id, (select max(f.id) from shb f where f.p in (select id from sha q where q.g = c.g)) as m from shc c order by 1", "order"),
        ("select a.id from sha a where exists (select 1 from shb f where exists (select 1 from shc c where c.id = f.w and exists (select 1 from sha q where q.id = c.id and q.g = a.g))) order by 1", "order"),
        ("select e.id, (select count(*) from shb f where f.p in (select id from sha q where q.g = e.id)) from she e", "set"),
        # (one level, past the text forms, among a call's arguments: 6do's rewrite named it as a whole item, `syntax`; found while building 2)
        ("select w.id, json_build_object('n', (select count(*) from shv v where v.r = w.p), 'm', 1) from shw w where w.id < 30 order by 1", "order"),
        (P("select a.id, (select count(*) from shb f where f.p in (select id from sha q where q.g = a.g and q.id <> $1)) as n from sha a order by 1", "5"), "order"),
        # 3. a key of an expression of the outer row: `||`
        ("select count(*) from sha o where exists (select 1 from shb l where l.nm = o.nm || '.x')", "set"),
        ("select o.id from sha o where exists (select 1 from shb l where l.nm = o.nm || '.x') order by 1", "order"),
        ("select o.id from sha o where not exists (select 1 from shb l where l.nm = o.nm || '.x') order by 1", "order"),
        ("select count(*) from sha o where exists (select 1 from shb l where l.nm in (o.nm || '.p', o.nm || '.q', o.nm || '.r'))", "set"),
        ("select count(distinct case when exists (select 1 from shb l where l.nm = o.nm || '.x') then o.nm end) from sha o where exists (select 1 from shc c where c.g = o.g)", "set"),
        ("select count(distinct o.nm) from sha o where exists (select 1 from shb l where l.nm = o.nm || '.x') and exists (select 1 from shc c where c.g = o.g)", "set"),
        ("select o.id, (select count(*) from shv v where v.nm = o.nm || '.x') from shw o where o.id < 50 order by 1", "order"),
        ("select o.id from sha o where exists (select 1 from shb l where l.nm = o.id || '.x') order by 1", "order"),
        ("select o.id, l.id from sha o join shb l on l.nm = o.nm || '.x' order by 1, 2", "order"),
        ("select o.id, l.id from sha o left join shb l on l.nm = o.nm || '.' || 'x' where l.id is null or o.g || '' = '1' order by 1, 2", "order"),
        ("select count(*) from shw o where exists (select 1 from shv l where l.nm = o.nm || '.x' and l.z = 1)", "set"),
        # 4. ordered aggregates of several keys
        ("select json_agg(nm order by g, nm) from sha", "set"),
        ("select json_agg(nm order by g desc, nm desc) from sha", "set"),
        ("select json_agg(id order by g nulls first, nm desc nulls last, id) from sha", "set"),
        ("select string_agg(nm, ',' order by g desc, nm) from sha", "set"),
        ("select string_agg(nm, ',' order by p, g, id desc) from sha", "set"),
        ("select g, string_agg(nm, '-' order by p desc nulls last, id) from sha group by g order by 1", "order"),
        ("select g, json_agg(json_build_object('id', id, 'nm', nm) order by nm, id) from sha group by g order by 1", "order"),
        ("select json_agg(x.r order by x.a, x.b) from (select nm as r, g as a, id as b from sha order by g, id limit 6) x", "set"),
        ("select json_agg(json_build_object('a', a, 'b', b) order by a, b) from (select g as a, nm as b from sha where nm is not null order by a, b limit 20000) x", "set"),
        ("select json_agg(t order by k, t) from (select g as k, nm as t from sha) z", "set"),
        ("select (select json_agg(nm order by g, id) from sha where g is not null) as j", "set"),
        ("select coalesce((select json_agg(nm order by g, id) from sha where id < 0), '[]'::json)", "set"),
        ("select json_agg(nm order by id, nm) from she", "set"),
        ("select string_agg(nm, ',' order by split_part(nm, '.', 1), w desc, id) from shb", "set"),
        ("select json_agg(split_part(nm, '.', 2) order by p, id) from shb where nm ~ '\\.x$'", "set"),
        ("select g % 3, json_agg(nm order by p, id) from shw group by 1 order by 1", "order"),
        ("select g % 3, json_agg(nm order by p desc, nm, id) from shw group by 1 order by 1", "order"),
        (P("select json_agg(nm order by g, id) from sha where id > $1", "2"), "set"),
        # 5. a cast of a scalar subquery, and the name through parentheses and casts
        ("select (select coalesce(json_agg(nm order by nm, id), '[]'::json) from sha)::json", "set"),
        ("select (select count(*) from sha)::text", "set"),
        ("select ((select count(*) from sha))", "set"),
        ("select ((select count(*) from sha))::text", "set"),
        ("select ((select count(*) from sha)::text)", "set"),
        ("select (select count(*) as c from sha)::text::integer, 1 as one", "set"),
        ("select (select count(*) from sha)::text as z", "set"),
        ("select (select count(*) from sha)::text || 'x'", "set"),
        ("select (select count(*) from sha)::integer + 1", "set"),
        ("select json_build_object('n', (select count(*) from sha)::text, 'j', (select json_agg(id order by g, id) from sha)::jsonb)", "set"),
        ("select jsonb_pretty((select coalesce(json_agg(json_build_object('id', id, 'g', g) order by g, id), '[]'::json) from sha)::jsonb)", "set"),
        ("select a.id, (select max(b.nm) from shb b where b.p = a.id)::text from sha a order by 1", "order"),
        ("select a.id, (select count(*) from shb b where b.p = a.id)::integer as n from sha a order by 1", "order"),
        ("select a.id, ((select count(*) from shb b where b.p = a.id)) from sha a order by 1", "order"),
        ("select a.id, (select coalesce(json_agg(b.nm order by b.w, b.id), '[]'::json) from shb b where b.p = a.id)::jsonb from sha a order by 1", "order"),
        ("select a.id from sha a where (select count(*) from shb b where b.p = a.id)::integer > 0 order by 1", "order"),
        ("select (select id from sha where id = 3)::text, (select nm from sha where id = 4)::text", "set"),
        (P("select (select count(*) from sha where g = $1)::text", "1"), "set"),
        # (a json_agg two levels down: refused until 6dr 2 let a room hold a json_agg's text; 6dp As built)
        ("select a.id, (select json_agg(f.nm order by f.w, f.id) from shb f where f.p in (select id from sha q where q.g = a.g))::text as j from sha a order by 1", "order"),
        # the compositions
        ("select a.id, json_build_object('n', (select count(*) from shb f where f.p in (select id from sha q where q.g = a.g)), 'j', (select json_agg(f.nm order by f.w, f.id) from shb f where f.p = a.id))::text as j"
         " from sha a union all select c.id, json_build_object('n', (select count(*) from shb l where l.nm = c.tag || '.x'), 'j', null)::text from shc c order by 1, 2 limit 60", "order"),
        ("select jsonb_pretty(json_build_object('a', (select string_agg(nm, ',' order by g, id) from sha), 'b', (select count(*) from shb f where f.p in (select id from sha))::text)::jsonb)", "set"),
        ("select a.id, (select max(f.nm) from shb f where f.p in (select id from sha q where q.g = a.g))::text as j from sha a union all select c.id, c.tag from shc c order by 1, 2", "order"),
        ("select a.id, ((select count(*) from shb f where f.p in (select id from sha q where q.g = a.g)))::text from sha a where a.id < 6 order by 1", "order"),
        # found by 6dp's mutants (6dp As built): two levels down with the key not the first pair (a wrong answer before: the lifted table was sorted by the first);
        # the lifted rows distinct; ordered aggregates of different numbers of keys in one SELECT; 21000 through parentheses and a cast
        ("select a.id, (select count(*) from shb f where exists (select 1 from sha q where q.g = a.g and q.p = f.p)) from sha a order by 1", "order"),
        ("select a.id, (select count(*) from shb f where exists (select 1 from sha q where a.g = q.g and f.p = q.p and q.id > 1)) from sha a order by 1", "order"),
        ("select a.id, (select count(*) from shb f where exists (select 1 from sha q where q.g = a.g and q.id = f.w and q.p = f.p)) from sha a order by 1", "order"),
        ("select count(*) from sha a where exists (select 1 from shb f where f.w = a.g and exists (select 1 from shc c where c.g = a.g and c.id = f.w))", "set"),
        ("select a.id, (select count(*) from shb f where exists (select 1 from sha q where q.g = a.g and q.id > 1)) from sha a order by 1", "order"),
        ("select g, json_agg(id order by nm, id desc), string_agg(nm, ';' order by id) from sha group by g order by 1", "order"),
        ("select json_agg(nm order by id), json_agg(id order by g desc nulls last, nm, id) from sha", "set"),
        ("select string_agg(nm, ',' order by g, p, id), json_agg(p order by id) from sha", "set"),
        ("select ((select id from sha))::text", "set"),
        ("select ((select count(*) from sha))::text, (select id from sha)", "set"),
        ("select ((select count(*) from sha))::text, ((select max(id) from shb))", "set"),
        # 7 (found after the build): a UNION ordered as a whole whose first SELECT gives two items one name, by a position or a name the others have
        ("select id, 'x', '-' from sha union all select id, 'y', 'z' from shb order by 1, 2", "order"),
        ("select id, nm, nm from sha union all select id, nm, nm from shb order by 1, 2", "order"),
        ("select id, nm, nm from sha union select p, nm, nm from shb order by 2 desc, 1 limit 3", "order"),
        ("select id, nm as k, g as k from sha union all select id, nm, w from shb order by 1, 2 limit 5", "order"),
        ("select distinct nm, nm from sha union select nm, nm from shb order by 1", "order"),
        ("select id, upper(nm), upper(nm) from sha union all select id, nm, nm from shb order by 1 desc, 2 limit 4", "order"),
        ("select sha.id, nm, nm from sha union all select id, nm, nm from shb order by id desc, 2 limit 2 offset 2", "order"),
        ("select id, g, g::text, nm from sha union all select id, w, nm, nm from shb order by 1, 4", "order"),
        ("select 1 as a, 2 as a union select 3, 4 order by 1", "order"),
        ("select nm, id, nm from sha union all select nm, id, 'z' from shb order by 2, 1", "order"),
        ("select id, coalesce(nm, '-'), coalesce(nm, '-') from sha union all select id, nm, nm from shb order by 1, 2", "order"),
        (P("select id, nm, nm from sha where g = $1 union all select id, nm, nm from shb order by 1, 2 limit $2", "1", "5"), "order"),
        # 8 (found after the build): strpos, in characters; a parameter beside a string literal, or an argument of lower, upper or strpos, is a text
        ("select strpos('abc', 'c'), strpos('abc', ''), strpos('', ''), strpos('', 'a'), strpos(null, 'a'), strpos('a', null)", "set"),
        ("select strpos('h\u00e9llo w\u00f6rld', 'w\u00f6'), strpos('\u00e9\u00e9\u00e9', '\u00e9'), strpos('a\u00e9', '\u00e9'), strpos('\u20acx\u20acy', 'y'), strpos('abcabc', 'ca'), strpos('abc', 'ABC')", "set"),
        ("select id, strpos(nm, '.'), strpos(lower(nm), lower('X')) from sha order by id", "order"),
        ("select id from shb where strpos(lower(nm), lower('Y')) > 0 or '' = 'y' order by id", "order"),
        (P("select id from sha where $1 = '' or strpos(lower(nm), lower($1)) > 0 order by id", ""), "order"),
        (P("select id from shb where $1 = '' or strpos(lower(nm), lower($1)) > 0 order by id", "X"), "order"),
        (P("select id from sha where $1 = '' or strpos(lower(nm), lower($1)) > 0 order by id", None), "order"),
        (P("select id from shb where (strpos(lower(nm), lower($1)) > 0 or $1 = '') and w = $2 order by id", "Y", "1"), "order"),
        (P("select id, strpos(nm, $1) from shb order by id", "."), "order"),
        (P("select id from sha where $1 = 'x' order by id", "x"), "order"),
        (P("select id from sha where nm = $1 or upper($1) = 'Q' order by id", "q"), "order"),
        # 9 (found after the build): calls that raise nothing of their own in the WHERE of a join, a left join and a derived table
        ("select a.id from sha a left join shb b on b.id = a.p where lower(a.nm) = 'x' order by 1", "order"),
        ("select a.id from sha a join shb b on b.id = a.p where upper(a.nm) = 'X' order by 1", "order"),
        ("select a.id from sha a left join shb b on b.id = a.p where length(a.nm) = 1 and strpos(coalesce(b.nm, ''), '.') > 0 order by 1", "order"),
        ("select a.id, b.id from sha a left join shb b on b.id = a.p where char_length(b.nm) = 3 or octet_length(a.nm) is null order by 1", "order"),
        # (a count of -1: a minus over a constant is quiet since 6dq 9, refused here before)
        ("select a.id from sha a left join shb b on b.id = a.p where left(b.nm, -1) = 'x' order by 1", "order"),
        ("select a.id from sha a left join shb b on b.id = a.p where left(b.nm, 1) = 'x' or right(b.nm, 2) = '.x' order by 1", "order"),
        ("select a.id from sha a left join shb b on b.id = a.p where split_part(b.nm, '.', 2) = 'x' order by 1", "order"),
        ("select a.id from sha a left join shb b on b.id = a.p where split_part(upper(b.nm), '.', 1) = 'Y' or left(lower(a.nm), 1) = 'q' order by 1", "order"),
        ("select a.id, md5(a.nm) from sha a left join shb b on b.id = a.p where md5(a.nm) <> md5(coalesce(b.nm, '')) order by 1", "order"),
        ("select count(*) from (select a.id from sha a left join shb b on b.id = a.p where lower(a.nm) = 'x' or strpos(b.nm, 'q') > 0) d", "set"),
        ("select a.id from sha a left join shb b on b.id = a.p where lower(a.id) = 'x'", "set"),
        (P("select x.id as k, x.nm as n, (select count(*) from shb f where f.p = x.id) as c1, (select count(*) from shc c where c.g = x.g) as c2 from (select distinct on (a.id) a.id, a.nm, a.g, b.nm as bn from sha a left join shb b on b.id = a.p where ($1 = '' or strpos(lower(a.nm), lower($1)) > 0 or b.nm = upper($1)) and a.id between $2 and $3 order by a.id, b.nm) x order by n, k", "", "2", "7"), "order"),
        (P("select x.id as k, x.nm as n, (select count(*) from shb f where f.p = x.id) as c1, (select count(*) from shc c where c.g = x.g) as c2 from (select distinct on (a.id) a.id, a.nm, a.g, b.nm as bn from sha a left join shb b on b.id = a.p where ($1 = '' or strpos(lower(a.nm), lower($1)) > 0 or b.nm = upper($1)) and a.id between $2 and $3 order by a.id, b.nm) x order by n, k", "X", "1", "8"), "order"),
        (P("select x.id as k, x.nm as n, (select count(*) from shb f where f.p = x.id) as c1, (select count(*) from shc c where c.g = x.g) as c2 from (select distinct on (a.id) a.id, a.nm, a.g, b.nm as bn from sha a left join shb b on b.id = a.p where ($1 = '' or strpos(lower(a.nm), lower($1)) > 0 or b.nm = upper($1)) and a.id between $2 and $3 order by a.id, b.nm) x order by n, k", "y", "1", "8"), "order"),
        (P("select x.id as k, x.nm as n, (select count(*) from shb f where f.p = x.id) as c1, (select count(*) from shc c where c.g = x.g) as c2 from (select distinct on (a.id) a.id, a.nm, a.g, b.nm as bn from sha a left join shb b on b.id = a.p where ($1 = '' or strpos(lower(a.nm), lower($1)) > 0 or b.nm = upper($1)) and a.id between $2 and $3 order by a.id, b.nm) x order by n, k", None, "1", "8"), "order"),
        # (refused here as "an expression that may raise is no key" until docs/m3-engine.md 6ds 1: its correlation computed for every pair first, none raising)
        ("select count(*) from sha o where exists (select 1 from shb l where l.p = o.p + 0)", "set"),
        # (refused here until 6ey, which types the parameter text by its first use: chr(text) is PostgreSQL's 42883 and the evaluator's)
        (P("select id from sha where $1 = '' or chr($1) = 'a'", "1"), "set"),
        # (refused until 6ez, which follows the subquery)
        (P("select id from sha where ($1 = '' or chr($1) = 'a') and id in (select id from shb)", "1"), "set"),
    ]
    unsup = [
        # 1: the ORDER BY forms PostgreSQL refuses or the engine does not take, a UNION ordered inside a derived table or a subquery
        ("select id from sha union all select id from shb order by id + 1", "0A000"),
        ("select id from sha union all select id from shb order by sha.id", "42P01"),
        ("select id from sha union all select id from shb order by id nulls first", None),
        ("select id from sha union all select id from shb order by lower(nm)", "42703"),
        ("select * from (select id from sha union all select id from shb order by 1 limit 3) u", None),
        ("select count(*) from sha where id in (select id from sha union select id from shb order by 1 limit 3)", None),
        ("select id from sha order by 1 union all select id from shb", "42601"),
        ("select id from sha union all select id from shb order by 1 fetch first 2 rows only", None),
        # 2: what is not lifted
        ("select a.id, (select count(*) from shb f where f.p not in (select id from sha q where q.g = a.g)) from sha a", None),
        ("select a.id, (select count(*) from shb f where not exists (select 1 from sha q where q.g = a.g and q.id = f.p)) from sha a", None),
        ("select a.id, (select count(*) from shb f where f.p in (select id from sha q where q.g < a.g)) from sha a", None),
        ("select a.id, (select count(*) from shb f where f.w = 1 or f.p in (select id from sha q where q.g = a.g)) from sha a", None),
        ("select a.id, (select count(*) from shb f where f.p in (select id from sha q where q.g = a.g limit 2)) from sha a", None),
        # 4: several keys in another aggregate: cannot-lower, as one key
        ("select array_agg(nm order by g, id) from sha", None),
        ("select max(nm order by g, id) from sha", None),
        # 5: the forms whose name PostgreSQL takes from the subquery and which are not taken
        ("select cast((select count(*) from sha) as text)", None),
        ("select case when true then 1 else (select count(*) from sha) end", None),
        # (a cast to `varchar(n)`: its name is taken through it, but the evaluator has no varchar cast of any value, `engine-unsupported` as before; 6dp As built)
        ("select (select max(nm) from sha)::varchar(3)", None),
        # (a statement that begins with a parenthesis and is no form 6dq 7 writes out of it: before 6dp, one read the token before the first and ended the
        # program and the server; since 6dq these, not the three answered above, are what reach it: 6dp As built, 6dq's CI)
        ("(select id from sha) intersect (select id from shb)", None, "unsupported-statement"),
        ("(select id from sha union select id from shb) union select 1", None, "unsupported-statement"),
        ("(select id from sha where id in (select 1)) intersect select 1", None, "unsupported-statement"),
        ("(select id from sha", "42601", "unsupported-statement"),
        # (found by 6dp's mutants; the third field the tag the engine refuses with, where another refusal would hide a fault)
        ("select id from sha except select id from shb union select id from shc order by 1 limit 3", None, "set-operation"),
        ("select count(*) from sha a join shb b on b.p = a.id / (a.g - a.g)", "22012", "engine-unsupported"),
        ("select count(*) from sha o where exists (select 1 from shb l where l.p = o.id / (o.g - o.g))", "22012", "engine-unsupported"),
        ("select json_agg(id, id, id, id) from sha", "42883", "engine-unsupported"),
        ("select string_agg(nm, ',', nm, nm, nm) from sha", "42883", "engine-unsupported"),
        ("select string_agg(nm order by id, g) from sha", "42883", "cannot-lower"),
        ("select (select count(*) from sha)::numeric(5)", None, "engine-unsupported"),
        ("select ((select max(nm) from sha))::text collate \"C\"", None, "subquery"),
        ("select a.id, (select count(*) from shb f where not exists (select 1 from sha q where q.id = f.p and q.g = a.g)) from sha a order by 1", None, "subquery"),
        ("select a.id, (select count(*) from shb f where f.p in (select id from sha q where q.g = a.g) or f.w = 1) from sha a order by 1", None, "subquery"),
        # 7 (found after the build): a name two output columns have, PostgreSQL's 42702; a `*` among the items
        ("select id, nm, nm from sha union all select id, nm, nm from shb order by nm", "42702", "ambiguous-column"),
        ("select id, 'x', '-' from sha union all select id, 'y', 'z' from shb order by \"?column?\"", "42702", "ambiguous-column"),
        ("select id, nm, nm from sha union all select id, nm, nm from shb order by k", "42703", "unknown-column"),
        ("select *, nm from sha union all select id, w, nm, p, nm from shb order by 1", None, "engine-unsupported"),
        ("select *, nm, nm from sha union all select id, w, nm, p, nm, nm from shb order by 1", None, "engine-unsupported"),
        ("select id, *, id from sha union all select id, id, w, nm, p, id from shb order by 1", None, "engine-unsupported"),
        # 8 (found after the build): strpos of another type or count; a parameter whose uses give two types
        ("select strpos(5, 'a')", "42883", "engine-unsupported"),
        ("select strpos('a', 'b', 'c')", "42883", "engine-unsupported"),
        ("select strpos(id, 'a') from sha", "42883", "engine-unsupported"),
        (P("select id from sha where id = $1 or lower($1) = 'x'", "1"), "42883", "engine-unsupported"),
        (P("select id from sha where $1 = true or lower($1) = 'a'", "t"), "42883", "engine-unsupported"),
        # (a string read as the column's type in the subquery puts the statement in doubt: no cast is written, so chr's argument is the parameter of no type)
        (P("select id from sha where ($1 = '' or chr($1) = 'a') and id in (select id from shb where g = '1')", "1"), "42883", "engine-unsupported"),
        # 9 (found after the build): calls that may raise at a row, in the WHERE of a join (6do: refused)
        ("select a.id from sha a left join shb b on b.id = a.p where left(b.nm, a.g) = 'x'", None, "engine-unsupported"),
        ("select a.id from sha a left join shb b on b.id = a.p where split_part(b.nm, '.', a.g - 1) = 'x'", "22023", "engine-unsupported"),
        ("select a.id from sha a left join shb b on b.id = a.p where split_part(b.nm, '.', 0) = 'x'", "22023", "engine-unsupported"),
        ("select a.id from sha a left join shb b on b.id = a.p where chr(a.g) = 'x'", None, "engine-unsupported"),
        ("select a.id from sha a left join shb b on b.id = a.p where lower(b.nm::integer::text) = 'x'", "22P02", "engine-unsupported"),
        ("select a.id from sha a join shb b on b.id = a.p where substr(b.nm, 1, a.g - 3) = 'x'", "22011", "engine-unsupported"),
    ]
    return fixed, unsup


def shapes_long():
    """Long and deep forms of 6dp's constructs (gate 2): each must be answered or refused with a tag, and the program or the server go on."""
    out = []
    for n in (2, 3, 16, 40, 100, 200):
        # many UNION branches, ordered and cut
        out.append(" union all ".join("select id, nm from sha where g = %d" % (i % 4) for i in range(n)) + " order by 1, 2 limit 60")
        out.append(" union ".join("select id from shb where w <> %d" % i for i in range(n)) + " order by 1 desc offset 1")
    for n in (1, 3, 30):
        # statements that begin with parentheses (6dp As built: `(select` at the first token ended the program and the server)
        out.append("(" * n + "select id from sha" + ")" * n + " union select id from shb order by 1")
        out.append("(" * n + " select (select count(*) from shb)" + ")" * n)
    for n in (2, 4, 9, 14):
        # a correlation two levels down, nested deep: each level an `in` naming the frame around the outermost
        q = "select id from sha q%d where q%d.g = x.g" % (n, n)
        for i in range(n - 1, 0, -1):
            q = "select p from shb f%d where f%d.p in (%s)" % (i, i, q)
        out.append("select x.id, (select count(*) from shb f0 where f0.p in (%s)) from sha x order by 1" % q)
        e = "select 1 from shc c%d where c%d.g = x.g" % (n, n)
        for i in range(n - 1, 0, -1):
            e = "select 1 from shb f%d where exists (%s) and f%d.id > %d" % (i, e, i, i)
        out.append("select count(*) from sha x where exists (%s)" % e)
    for n in (1, 2, 8, 20, 31, 32, 33, 40, 70):
        # many sort keys
        keys = ", ".join(["g", "p desc", "id"][i % 3] if i < 3 else "id + %d" % i for i in range(n))
        out.append("select json_agg(nm order by %s) from sha" % keys)
        out.append("select string_agg(nm, ',' order by %s) from sha" % keys)
    for n in (2, 64, 128, 129, 300):
        # a UNION ordered as a whole whose items share one name, many of them (6dp 7: past 128 the head is not written, and the name refused as before)
        items = ", ".join(["nm"] * n)
        out.append("select %s from sha union all select %s from shb order by 1" % (items, items))
        out.append("select %s from sha union all select %s from shb order by nm" % (", ".join("'%d'" % i for i in range(n)), ", ".join(["nm"] * n)))
    for n in (1, 100, 2000):
        # strpos of long texts, nested (6dp 8)
        out.append("select strpos('%s', 'x'), strpos('%s', '%s')" % ("\u00e9" * n + "x", "ab" * n, "ab" * (n // 2) + "b"))
        out.append("select " + "strpos(" * min(n, 60) + "'a'" + ", 'a')" * min(n, 60))
    for n in (1, 30, 200):
        # quiet calls nested deep and many in a left join's WHERE (6dp 9)
        out.append("select a.id from sha a left join shb b on b.id = a.p where " + "lower(upper(" * n + "a.nm" + "))" * n + " = 'x' order by 1")
        out.append("select a.id from sha a left join shb b on b.id = a.p where " + " or ".join("strpos(lower(b.nm), '%d') > 0" % i for i in range(n)) + " order by 1")
    for n in (1, 2, 10, 60, 200):
        # nested casts, and parentheses deep
        out.append("select (select count(*) from sha)" + "::text::integer" * n)
        out.append("select " + "(" * n + "(select count(*) from sha)" + ")" * n + "::text")
        out.append("select json_build_object('a', " + "(" * n + "(select json_agg(id order by g, id) from sha)::jsonb" + ")" * n + ")")
    return out


def shapesel(rs, t, tables):
    """A SELECT of 6dp's constructs over a history's table `t` and another (gate 3), drawn from a stream of its own: a UNION ordered and cut, an ordered aggregate
    of two keys, a cast of a scalar subquery, a correlation two levels down, an EXISTS keyed by `||`."""
    u = tables[rs.choice(sorted(tables))]
    keys = t.key_cols()
    ints = [c[0] for c in t.cols if c[1] in ("smallint", "integer", "bigint")]
    uints = [c[0] for c in u.cols if c[1] in ("smallint", "integer", "bigint")]
    texts = [c[0] for c in t.cols if c[1] == "text"]
    utexts = [c[0] for c in u.cols if c[1] == "text"]
    r = rs.random()
    k = keys[0]
    if r < 0.25 and ints and uints:
        a, b = rs.choice(ints), rs.choice(uints)
        lim = rs.choice(["", " limit 3", " limit 5 offset 1", " offset 2"])
        return ("select %s from %s union%s select %s from %s order by 1%s%s" % (a, t.name, rs.choice(["", " all"]), b, u.name, rs.choice(["", " desc"]), lim), "count" if lim else "set", t.name)
    if r < 0.45 and texts:
        x = rs.choice(texts)
        order = ", ".join("%s%s" % (c, rs.choice(["", " desc"])) for c in keys)
        if rs.random() < 0.5:
            return ("select json_agg(%s order by %s, %s) from %s" % (x, x, order, t.name), "set", t.name)
        return ("select string_agg(%s, ',' order by %s, %s) from %s" % (x, x, order, t.name), "set", t.name)
    if r < 0.6:
        return ("select (select count(*) from %s)::text, ((select count(*) from %s))" % (t.name, u.name), "set", t.name)
    if r < 0.8 and ints and uints:
        a, b = rs.choice(ints), rs.choice(uints)
        return ("select %s, (select count(*) from %s f where f.%s in (select q.%s from %s q where q.%s = x.%s)) from %s x order by %s"
                % (", ".join("x." + c for c in keys), u.name, b, a, t.name, a, a, t.name, ", ".join("x." + c for c in keys)), "order", t.name)
    if texts and utexts:
        x, y = rs.choice(texts), rs.choice(utexts)
        return ("select count(*) from %s o where exists (select 1 from %s l where l.%s = o.%s || '')" % (t.name, u.name, y, x), "set", t.name)
    return ("select (select count(*) from %s)::integer + 1" % u.name, "set", t.name)


def _setup(fixed):
    return [x[0] for x in fixed if str(x[0]).startswith(("create table", "insert into"))]


def shapes_long_check(ec, fixed):
    """shapes_long() through the test program (gate 2): each answered or refused with a tag, none ending the run (the program answers a last SELECT)."""
    import os
    import re
    import tempfile
    setup = _setup(fixed)
    stmts = shapes_long()
    with tempfile.TemporaryDirectory() as d:
        eng = ec.run_engine(os.path.join(d, "slong.db"), ec.lines(setup) + stmts + ["select 1"])
    got = [str(a[0]) if a else "" for a in eng[len(setup):]]
    bad = [(s[:80], g) for s, g in zip(stmts, got) if not (g.startswith(("ok ", "error ")) or re.match(r"refused [a-z0-9-]+$", g))]
    if len(got) != len(stmts) + 1 or got[-1] != "ok SELECT 1" or bad:
        raise SystemExit("engine_check: long and deep forms of 6dp: %d answers for %d, %s" % (len(got), len(stmts) + 1, bad[:3]))
    tags = {}
    for g in got[:-1]:
        k = g.split(" ")[0] if not g.startswith("refused") else g
        tags[k] = tags.get(k, 0) + 1
    print("engine_check: %d long and deep forms of 6dp's constructs, each answered or refused with a tag, the program going on: %s" % (len(stmts), sorted(tags.items())))


def shape_refusals(pg, ec, fixed, unsup):
    """SHAPEUNSUP: each refused with a tag (never `syntax`; the one written third where there is one), and PostgreSQL 16's answer the one written beside it; a note where another
    version differs."""
    import os
    import tempfile
    notes = []
    setup = _setup(fixed)
    with tempfile.TemporaryDirectory() as d:
        eng = ec.run_engine(os.path.join(d, "sunsup.db"), ec.lines(setup) + ec.lines(x[0] for x in unsup))
    for row, ans in zip(unsup, eng[len(setup):]):
        sql, want = row[0], row[1]
        pg.query("begin")
        err, _, _, _ = pg.query(sql)
        pg.query("rollback")
        if not ans[:1] or not ans[0].startswith("refused ") or ans[0] in ("refused effect-denied", "refused syntax"):
            raise SystemExit("engine_check: %s: the engine says %s, and this is one it does not answer" % (sql, ans))
        if len(row) > 2 and ans[0] != "refused " + row[2]:
            raise SystemExit("engine_check: %s: the engine says %s, expected refused %s" % (sql, ans[0], row[2]))
        if err != want:
            if ec.PGMAJOR[0] == 16:
                raise SystemExit("engine_check: %s: PostgreSQL says %s, expected %s" % (sql, err, want))
            notes.append("%s: %s, where PostgreSQL 16 says %s" % (sql, err, want))
    return notes


def shapes(pg, ec):
    """SHAPEFIXED, none refused and each answer PostgreSQL's; then SHAPEUNSUP, and the long and deep forms (docs/m3-engine.md 6dp, gate 1 and 2)."""
    import os
    import re
    import tempfile
    fixed, unsup = lists(ec.P)
    with tempfile.TemporaryDirectory() as d:
        seng = ec.run_engine(os.path.join(d, "shapes.db"), ec.lines(t[0] for t in fixed))

    def table(sql):
        m = re.match(r"(?:insert into|update|delete from) (sh\w)", sql)
        return m.group(1) if m else "sha"
    counts, fails, _, _ = ec.compare(pg, [(sql, how, table(sql)) for sql, how in fixed], seng, True)
    print("engine_check: %d statements of 6dp's shapes (a UNION ordered and cut, two levels down, a key of `||`, aggregates of several keys, a cast of a scalar subquery), none refused: %s"
          % (len(fixed), ", ".join("%s=%d" % kv for kv in sorted(counts.items()))))
    notes = shape_refusals(pg, ec, fixed, unsup)
    print("engine_check: %d of them refused on purpose, each beside PostgreSQL's answer" % len(unsup))
    shapes_long_check(ec, fixed)
    for t in ("sha", "shb", "shc", "she", "shw", "shv"):
        pg.query("drop table " + t)
    return fails, notes
