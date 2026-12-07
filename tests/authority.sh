#!/bin/sh
# What each program can reach, pinned (README claim C7, docs/m1-proxy.md section 3). `cancho authority` lists what a program
# performs and what it never touches; this fails if either list changes, so a wider authority is a decision and not a drift.
set -eu
CANCHO=${CANCHO:-cancho}

performs_of() { printf '%s\n' "$1" | sed -n '/^performs/,/^never touches/p' | sed '1d;$d' | sed 's/^ *//; s/ *<- unbounded$//' | sort | tr '\n' ' '; }
never_in() { printf '%s\n' "$1" | sed -n '/^never touches/,/^provably/p' | grep -q "^ *$2\$"; }

# the verifier: the log and the console, and nothing else
out=$("$CANCHO" authority $(ls src/*.cho | grep -v -e /serve.cho -e /servein.cho -e /shadowio.cho -e /shadowload.cho -e /tlsio.cho -e /tlsid.cho) --std)
got=$(performs_of "$out")
want='args err_write file_read fs_read("") heap io_write '
[ "$got" = "$want" ] || { echo "verifier authority changed: performs [$got], expected [$want]" >&2; exit 1; }
for never in "the network" "signals" "other programs" "foreign code"; do
    never_in "$out" "$never" || { echo "verifier: no longer says it never touches $never" >&2; exit 1; }
done
echo "verifier authority ok: $got"

# the L3a verifier: the files named on its command line and the console, and nothing else
out=$("$CANCHO" authority proxy/l3averify.cho src/l3a.cho src/commit.cho src/build.cho src/state.cho --std)
got=$(performs_of "$out")
want='args err_write file_read fs_read("") heap io_write '
[ "$got" = "$want" ] || { echo "L3a verifier authority changed: performs [$got], expected [$want]" >&2; exit 1; }
for never in "the network" "signals" "other programs" "foreign code"; do
    never_in "$out" "$never" || { echo "L3a verifier: no longer says it never touches $never" >&2; exit 1; }
done
echo "L3a verifier authority ok: $got"

# the export tool (docs/m3-engine.md 6av): the page file it is named, to read, and the console; it can write no file, and has no clock. `dir_read` (6ed X2):
# the mode of a `pagekey=` file, read where it is
out=$("$CANCHO" authority proxy/logexport.cho src/lex.cho src/parse.cho src/stmt.cho src/lower.cho src/state.cho src/commit.cho src/build.cho src/time.cho src/row.cho src/regex.cho src/bytefn.cho src/interval.cho src/tochar.cho src/jsonb.cho src/json.cho src/eval.cho src/pager.cho src/seal.cho src/pagekey.cho src/btree.cho src/pstore.cho src/tables.cho src/index.cho src/large.cho src/vtab.cho src/exec.cho src/probe.cho src/keyjoin.cho src/largex.cho src/via.cho src/cmsg.cho src/uniq.cho src/execs.cho src/codes.cho src/otype.cho src/aggd.cho src/oagg.cho src/checks.cho src/refs.cho src/gencol.cho src/upsert.cho src/execw.cho src/execc.cho src/execd.cho src/answer.cho src/facts.cho src/token.cho src/ir.cho --std)
got=$(performs_of "$out")
want='args dir_read err_write file_read fs_read("") heap io_write '
[ "$got" = "$want" ] || { echo "export tool authority changed: performs [$got], expected [$want]" >&2; exit 1; }
for never in "the network" "signals" "other programs" "foreign code"; do
    never_in "$out" "$never" || { echo "export tool: no longer says it never touches $never" >&2; exit 1; }
done
echo "export tool authority ok: $got"

# the proxy: the network (unbounded: this compiler revision has one Net per program, so a program that listens and dials
# cannot carry a narrowed one, docs/net-bounds.md section 1), the clock, the console, the filesystem (since P2c: the key file and the
# log directory, nothing else is named, and the report does not narrow `fs_read("")`), and no signal, program or foreign code. When the report can bound the network this must change on purpose.
out=$("$CANCHO" authority proxy/proxy.cho src/commit.cho src/token.cho src/login.cho src/lex.cho src/parse.cho src/stmt.cho src/lower.cho src/ir.cho src/guard.cho src/snapshot.cho src/build.cho src/store.cho src/l1.cho src/upstream.cho src/shared.cho src/commitpath.cho src/catalog.cho src/extended.cho src/capture_sql.cho src/state.cho src/fork.cho src/forkpath.cho src/erase.cho src/asof.cho src/tee.cho src/teeonly.cho --std)
got=$(performs_of "$out")
want='args clock conn_accept conn_read conn_write dir_read dir_write err_write file_read file_write fs_read("") heap io_write net_in("") net_out("") poll '
[ "$got" = "$want" ] || { echo "proxy authority changed: performs [$got], expected [$want]" >&2; exit 1; }
for never in "signals" "other programs" "foreign code"; do
    never_in "$out" "$never" || { echo "proxy: no longer says it never touches $never" >&2; exit 1; }
done
printf '%s\n' "$out" | sed -n '/^unbounded by/,/^provably/p' | grep -q 'net_out("")' ||
    { echo "proxy: the network is no longer reported unbounded: update docs/m1-proxy.md and this test" >&2; exit 1; }
echo "proxy authority ok: $got (network unbounded)"

# the sidecar (docs/m3-engine.md 6de): it listens (on 127.0.0.1) and dials the server, reads its one password file, has the clock and the console, and no
# signal, program or foreign code. The network is unbounded for the proxy's reason: one Net per program, and it both listens and dials.
out=$("$CANCHO" authority proxy/sidecar.cho src/commit.cho src/build.cho src/token.cho src/login.cho src/cut.cho --std)
got=$(performs_of "$out")
want='args clock conn_accept conn_read conn_write err_write file_read fs_read("") heap net_in("") net_out("") poll '
[ "$got" = "$want" ] || { echo "sidecar authority changed: performs [$got], expected [$want]" >&2; exit 1; }
for never in "signals" "other programs" "foreign code"; do
    never_in "$out" "$never" || { echo "sidecar: no longer says it never touches $never" >&2; exit 1; }
done
echo "sidecar authority ok: $got (network unbounded)"

# the keys tool (docs/m3-engine.md 6dv): the files it is named, read and made beneath their directories, /dev/urandom, the clock and the console; no network,
# no signal, no program, no foreign code, and no heap.
out=$("$CANCHO" authority proxy/keys.cho src/commit.cho src/build.cho src/token.cho src/login.cho src/revoke.cho --std)
got=$(performs_of "$out")
want='args clock dir_read dir_write err_write file_read file_write fs_read("") io_write '
[ "$got" = "$want" ] || { echo "keys tool authority changed: performs [$got], expected [$want]" >&2; exit 1; }
for never in "the network" "signals" "other programs" "foreign code"; do
    never_in "$out" "$never" || { echo "keys tool: no longer says it never touches $never" >&2; exit 1; }
done
echo "keys tool authority ok: $got"

# the shadow run's comparator (docs/m3-engine.md 6dy J5b): it dials the loopback alone (the proxy's tee and the engine it starts), starts that engine
# beneath the directory it is named and signals it, writes its report beneath its directory and removes the engine's page file, has the clock and two
# signals; it listens on nothing and runs no foreign code.
out=$("$CANCHO" authority proxy/shadow.cho src/compare.cho src/held.cho src/lex.cho src/shadowmap.cho src/shadowimg.cho src/shadowrep.cho src/shadowio.cho src/shadowload.cho --std)
got=$(performs_of "$out")
want='args child_signal clock conn_read conn_write dir_write err_write exec_under file_write fs_read("") heap net_out("127.0.0.1") poll signals("INT,TERM") signals_read '
[ "$got" = "$want" ] || { echo "comparator authority changed: performs [$got], expected [$want]" >&2; exit 1; }
never_in "$out" "foreign code" || { echo "comparator: no longer says it never touches foreign code" >&2; exit 1; }
echo "comparator authority ok: $got"

# the engine's server (docs/m3-engine.md 6al, 6bq): it listens and never dials, reads and writes the files it is named, and has the clock; with the TLS package in it
# (TLS_PKG: its files, from scripts/check.sh) it still runs no foreign code and no other program. Skipped when the package's files are not named.
if [ -n "${TLS_PKG:-}" ]; then
    out=$("$CANCHO" authority --std proxy/engine.cho src/lex.cho src/parse.cho src/stmt.cho src/lower.cho src/outnames.cho src/apart.cho src/state.cho src/commit.cho src/build.cho src/time.cho src/row.cho src/regex.cho src/bytefn.cho src/interval.cho src/tochar.cho src/jsonb.cho src/json.cho src/eval.cho src/pager.cho src/seal.cho src/pagekey.cho src/btree.cho src/pstore.cho src/tables.cho src/index.cho src/large.cho src/vtab.cho src/exec.cho src/probe.cho src/keyjoin.cho src/largex.cho src/via.cho src/cmsg.cho src/uniq.cho src/execs.cho src/aggd.cho src/oagg.cho src/checks.cho src/refs.cho src/gencol.cho src/upsert.cho src/execw.cho src/execc.cho src/execd.cho src/answer.cho src/ptype.cho src/subq.cho src/spell.cho src/codes.cho src/draw.cho src/pass.cho src/derived.cho src/corr.cho src/nofrom.cho src/insel.cho src/cte.cho src/pgnames.cho src/otype.cho src/isch.cho src/front.cho src/temp.cho src/wipe.cho src/drive.cho src/facts.cho src/session.cho src/wire.cho src/cut.cho src/messages.cho src/branches.cho src/challenge.cho src/attest.cho src/layout.cho src/serve.cho src/servein.cho src/shadowmode.cho src/login.cho src/token.cho src/revoke.cho src/ir.cho src/merge.cho src/tlsio.cho src/tlsid.cho $TLS_PKG)
    got=$(performs_of "$out")
    want='args clock conn_accept conn_read conn_write dir_read err_write file_read file_write fs_read("") fs_write("") heap net_in("") poll '
    [ "$got" = "$want" ] || { echo "server authority changed: performs [$got], expected [$want]" >&2; exit 1; }
    for never in "signals" "other programs" "foreign code"; do
        never_in "$out" "$never" || { echo "server: no longer says it never touches $never" >&2; exit 1; }
    done
    echo "server authority ok: $got"
fi

# sealed pages (docs/m3-engine.md 6ed, X1): src/seal.cho is pure, so its test program reaches the console and nothing else (no randomness of its own,
# no file, no clock: every nonce is its caller's)
out=$("$CANCHO" authority proxy/sealcheck.cho src/seal.cho --std)
got=$(performs_of "$out")
want='io_read io_write '
[ "$got" = "$want" ] || { echo "seal authority changed: performs [$got], expected [$want]" >&2; exit 1; }
for never in "the filesystem" "the network" "the heap" "signals" "other programs" "foreign code"; do
    never_in "$out" "$never" || { echo "seal: no longer says it never touches $never" >&2; exit 1; }
done
echo "seal authority ok: $got"
