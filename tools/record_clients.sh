#!/bin/sh
# What ordinary PostgreSQL clients send when they look at a database's schema (docs/m3-engine.md 6ee 0), recorded from PostgreSQL's own log: psql's
# backslash commands and pgJDBC's metadata calls, which DBeaver and DataGrip are built on, against a throwaway PostgreSQL 16 holding two invented tables.
# Writes tests/clients/psql.sql and tests/clients/pgjdbc.sql: the statements' text in the order sent, each under the command or call that sent it, and the
# settings each client's startup message set. Nothing of the answers is kept.
#
#   sh tools/record_clients.sh PORT        # PostgreSQL 16 under /usr/lib/postgresql/16/bin, psql 16, java; downloads pgJDBC from Maven Central
#   JDBC_JAR=postgresql-42.7.15.jar sh tools/record_clients.sh PORT
set -eu
cd "$(dirname "$0")/.."
port=${1:?port}
JDBC_VERSION=42.7.15
JDBC_SHA1=b914f940d45e3a661e9faab38b0091f432b65c27
sh scripts/pg_throwaway.sh start "$port"
trap 'sh scripts/pg_throwaway.sh stop "$port"' EXIT
if [ "$(id -u)" = 0 ]; then log=/var/lib/postgresql/cancho-db-e2e-$port/server.log; else log=$(pwd)/build/pg-throwaway-$port/server.log; fi
q() { psql -X -q -h 127.0.0.1 -p "$port" -U postgres -v ON_ERROR_STOP=1 "$@"; }
q -d postgres -c "alter system set log_statement = 'all'" -c "select pg_reload_conf()" >/dev/null
q -d postgres -c "create database main encoding 'UTF8' lc_collate 'C' lc_ctype 'C' template template0" >/dev/null
q -d main >/dev/null <<'SQL'
create table gadget (id bigserial primary key, name text not null, made timestamptz default now(), weight integer);
create table widget_part (id integer primary key, gadget_id bigint references gadget(id), label text unique, active boolean not null default true);
create index widget_part_gadget_idx on widget_part (gadget_id);
SQL
q -d main -c "select name, setting from pg_settings where source = 'client' order by 1" -A -t -F= > "$log.psql"
start=$(wc -l < "$log")
# (the recorder's own reads: the settings the startup message set; each later command marked by one, `/* recorder: CMD */ ...`, not part of the recording)
# psql: each command in a session of its own, as a person types it after connecting; then their `+` forms and name patterns (6en); then `\dv`, `\ds`,
# `\dT` and `\dx`, theirs, and patterns of them (6ep)
for cmd in '\d' '\dt' '\d gadget' '\d widget_part' '\di' '\dn' '\l' '\du' '\df' \
           '\d+ gadget' '\dt+' '\di+' '\d+' '\dn+' '\l+' '\du+' '\dg' '\dg+' '\df+' \
           '\dt gad*' '\dt public.wid*' '\dt "Gad"*' '\dt *' '\d gad?et' '\di *_pkey' '\di public.*' '\df foo' '\df public.*' \
           '\du post*' '\du *' '\dn pub*' '\dn+ pub*' '\l main' '\dt+ gad*' \
           '\dv' '\ds' '\dT' '\dx' '\dv+' '\ds+' '\dT+' '\dx+' '\dv gad*' '\ds gad*' '\dT gad*' '\dT+ gad*' '\dx plpgsql'; do
    q -d main -c "/* recorder: psql $cmd */ select name, setting from pg_settings where source = 'client' order by 1" -c "$cmd" >/dev/null
done
mid=$(wc -l < "$log")
# pgJDBC: the jar into a directory of its own, checked against Maven Central's digest
jar=$(mktemp -d)
trap 'rm -rf "$jar"; sh scripts/pg_throwaway.sh stop "$port"' EXIT
# (JDBC_JAR: a copy already downloaded, held to the same digest)
if [ -n "${JDBC_JAR:-}" ]; then cp "$JDBC_JAR" "$jar/postgresql.jar"; else curl -sSf -o "$jar/postgresql.jar" "https://repo1.maven.org/maven2/org/postgresql/postgresql/$JDBC_VERSION/postgresql-$JDBC_VERSION.jar"; fi
[ "$(sha1sum "$jar/postgresql.jar" | cut -d' ' -f1)" = "$JDBC_SHA1" ] || { echo "record_clients: the pgJDBC jar is not the one recorded" >&2; exit 1; }
java -cp "$jar/postgresql.jar" tools/RecordJdbc.java "$port" main 2>/dev/null > "$jar/startup.txt"
end=$(wc -l < "$log")
mkdir -p tests/clients
# the log's records from line A+1 to B: a record begins with the log's prefix (`%m [%p] `); a statement is `LOG:  statement: ` (the simple protocol) or
# `LOG:  execute NAME: ` (the extended), its parameters the `DETAIL:  parameters: ` record after it
extract() {
    sed -n "$(($1 + 1)),$2p" "$log" | awk -v client="$3" -v first="${4:-}" '
        BEGIN { if (first != "") printf "\n-- call: %s\n", first }
        function flush() {
            if (kind == "s") {
                if (text ~ /^\/\* recorder: /) {
                    sub(/^\/\* recorder: /, "", text); sub(/ \*\/.*$/, "", text); sub(/^psql /, "", text)
                    if (text != "startup") printf "\n-- call: %s\n", text
                } else {
                    n++; printf "-- statement %d\n%s\n", n, text
                }
            } else if (kind == "d") {
                printf "-- %s\n", text
            }
            kind = ""; text = ""
        }
        /^[0-9][0-9][0-9][0-9]-[0-9][0-9]-[0-9][0-9] [0-9:.]+ [A-Z]+ \[[0-9]+\] / {
            flush()
            line = $0; sub(/^[^]]*\] /, "", line)
            if (line ~ /^LOG:  statement: /) { kind = "s"; sub(/^LOG:  statement: /, "", line); text = line }
            else if (line ~ /^LOG:  execute [^:]*: /) { kind = "s"; sub(/^LOG:  execute [^:]*: /, "", line); text = line }
            else if (line ~ /^DETAIL:  parameters: /) { kind = "d"; sub(/^DETAIL:  /, "", line); text = line }
            next
        }
        { if (kind != "") { l = $0; sub(/^\t/, "", l); text = text "\n" l } }
        END { flush(); printf "\n-- %s: %d statements\n", client, n }'
}
{
    echo "-- psql $(psql --version | sed 's/^psql (PostgreSQL) //') against PostgreSQL 16, recorded by tools/record_clients.sh from the server's log (log_statement = all)."
    echo "-- Each command in a session of its own. Its startup message set, as the server reports (source 'client'): $(tr '\n' ' ' < "$log.psql" | sed 's/ $//'); and user, database."
    extract "$start" "$mid" psql
} > tests/clients/psql.sql
{
    echo "-- pgJDBC $JDBC_VERSION (tools/RecordJdbc.java) against PostgreSQL 16, recorded by tools/record_clients.sh from the server's log (log_statement = all)."
    echo "-- Its startup message set, as the server reports (source 'client'): $(sed -n 's/^startup //p' "$jar/startup.txt" | tr '\n' ' ' | sed 's/ $//'); and user, database."
    extract "$mid" "$end" pgjdbc "connect (DriverManager.getConnection)"
} > tests/clients/pgjdbc.sql
tail -n 1 tests/clients/psql.sql
tail -n 1 tests/clients/pgjdbc.sql
