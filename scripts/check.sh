#!/bin/sh
# Everything CI runs, locally. CANCHO is the compiler (default: `cancho` on PATH); needs python3 with `cryptography`.
set -eu
cd "$(dirname "$0")/.."
CANCHO=${CANCHO:-cancho}
export CANCHO
# The compiler's TLS package (docs/m3-engine.md 6bq), which the server is built with: in the compiler's repository at the release `cancho.toml`
# pins (CI checks it out and sets CANCHO_REPO; by default, the repository the compiler was built in, target/release/cancho).
CANCHO_REPO=${CANCHO_REPO:-$(cd "$(dirname "$(command -v "$CANCHO")")/../.." && pwd)}
TLS_PKG=""
for f in tls record message slot cident client12 client hello identity clientauth ticket server saved; do TLS_PKG="$TLS_PKG $CANCHO_REPO/packages/tls/$f.cho"; done
for f in verify names x509 key; do TLS_PKG="$TLS_PKG $CANCHO_REPO/packages/x509/$f.cho"; done
export TLS_PKG
# The capability token (docs/spec/token.md): src/token.cho of cancho-token at the revision `cancho.toml` names, checked out beside this
# repository (CI checks it out there).
TOKEN_REPO=${TOKEN_REPO:-$(cd .. && pwd)/cancho-token}
TOKEN_PKG="$TOKEN_REPO/src/token.cho"
[ -f "$TOKEN_PKG" ] || { echo "no $TOKEN_PKG: check out alpibrusl/cancho-token at the revision cancho.toml names, or set TOKEN_REPO" >&2; exit 2; }
export TOKEN_REPO TOKEN_PKG
mkdir -p build

# What to run: `all` (the default: everything, as before), `checks` (everything but the mutants), or one shard of the mutants, `mutants-a` to `mutants-p`
# (CI runs the seventeen parts as seventeen jobs at once, .github/workflows/ci.yml). A shard builds what the mutants are held against and runs the short checks, and
# leaves out the long ones, which the `checks` part runs.
PART=${1:-all}
case "$PART" in all|checks|mutants-a|mutants-b|mutants-c|mutants-d|mutants-e|mutants-f|mutants-g|mutants-h|mutants-i|mutants-j|mutants-k|mutants-l|mutants-m|mutants-n|mutants-o|mutants-p) ;; *) echo "usage: check.sh [all|checks|mutants-a|mutants-b|mutants-c|mutants-d|mutants-e|mutants-f|mutants-g|mutants-h|mutants-i|mutants-j|mutants-k]" >&2; exit 2 ;; esac
long() { case "$PART" in mutants-*) return 1 ;; *) return 0 ;; esac; }

# run a command, keep ITS exit status (a pipe into tail would hide it in sh), and show its last N lines; on failure show all.
quiet() {
    n=$1
    shift
    long || return 0
    if out=$("$@" 2>&1); then
        printf '%s\n' "$out" | tail -n "$n"
    else
        printf '%s\n' "$out"
        echo "FAILED: $*" >&2
        exit 1
    fi
}

# a group of mutants, in its shard: `mutants SHARD GROUP [the compiler]`
mutants() {
    shard=$1
    shift
    case "$PART" in all|mutants-$shard) ;; *) return 0 ;; esac
    if out=$(python3 tests/mutants.py "$@" 2>&1); then
        printf '%s\n' "$out" | tail -n 1
    else
        printf '%s\n' "$out"
        echo "FAILED: mutants $*" >&2
        exit 1
    fi
}

echo "== the parts of this script are the jobs CI runs"; for p in checks mutants-a mutants-b mutants-c mutants-d mutants-e mutants-f mutants-g mutants-h mutants-i mutants-j mutants-k mutants-l mutants-m mutants-n mutants-o mutants-p; do grep -q "^ *- $p\$" .github/workflows/ci.yml || { echo "ci.yml has no job for $p" >&2; exit 1; }; done; [ "$(grep -c '^ *- \(checks\|mutants-[a-z]\)$' .github/workflows/ci.yml)" = 17 ] || { echo "ci.yml names a part this script does not have" >&2; exit 1; }
echo "== formatting";                "$CANCHO" fmt --check src
echo "== vectors are reproducible";  rm -rf build/vectors && python3 tools/gen_vectors.py build/vectors >/dev/null && diff -r vectors build/vectors
echo "== the landing page (docs/index.html, served by Pages from branch main, folder /docs): its counts are current"; python3 scripts/site.py --check
echo "== the capture SQL module is reproducible"; python3 tools/gen_capture.py --check
echo "== login cases are reproducible"; python3 tools/gen_login.py --check
echo "== login tests (the proxy's front door, from bytes)"; quiet 2 "$CANCHO" test tests/login_test.cho tests/login_cases.cho src/commit.cho $TOKEN_PKG src/login.cho --std
echo "== lexer cases are reproducible"; python3 tools/gen_lex.py --check
echo "== lexer tests (from bytes)"; quiet 2 "$CANCHO" test tests/lex_test.cho tests/lex_cases.cho src/lex.cho --std
echo "== parser cases are reproducible"; python3 tools/gen_parse.py --check
echo "== parser tests (from bytes)"; quiet 2 "$CANCHO" test tests/parse_test.cho tests/parse_cases.cho src/lex.cho src/parse.cho --std
echo "== statement cases are reproducible"; python3 tools/gen_stmt.py --check
echo "== statement tests (from bytes)"; quiet 2 "$CANCHO" test tests/stmt_test.cho tests/stmt_cases.cho src/lex.cho src/parse.cho src/stmt.cho --std
echo "== build";                     "$CANCHO" build --std $(ls src/*.cho | grep -v -e /serve.cho -e /servein.cho -e /shadowio.cho -e /shadowload.cho -e /tlsio.cho -e /tlsid.cho -e /enginerun.cho) $TOKEN_PKG -o build/verify
echo "== go verifier";               (cd verifiers/go && gofmt -l . | (! grep .) && go vet ./... && go build -o ../../build/verify-go .)
export FUZZ_EXTRA="build/verify-go"
echo "== authority";                 sh tests/authority.sh
echo "== vectors, python verifier";  python3 tests/run_vectors.py vectors -- python3 tools/verify.py
echo "== vectors, cancho verifier";  python3 tests/run_vectors.py vectors -- build/verify
echo "== vectors, go verifier";      python3 tests/run_vectors.py vectors -- build/verify-go
echo "== the proxy builds";          "$CANCHO" build --std proxy/proxy.cho src/commit.cho $TOKEN_PKG src/login.cho src/lex.cho src/parse.cho src/stmt.cho src/lower.cho src/colname.cho src/ir.cho src/guard.cho src/snapshot.cho src/build.cho src/store.cho src/l1.cho src/upstream.cho src/shared.cho src/commitpath.cho src/catalog.cho src/extended.cho src/capture_sql.cho src/state.cho src/fork.cho src/forkpath.cho src/erase.cho src/asof.cho src/tee.cho src/teeonly.cho -o build/proxy
echo "== the proxy end to end (psql, a real PostgreSQL)"
sh scripts/pg_throwaway.sh start 5593
trap 'sh scripts/pg_throwaway.sh stop 5593' EXIT
export PG_E2E_PORT=5593
E2E_VERIFIERS="build/verify build/verify-go" quiet 3 python3 tests/proxy_e2e.py build/proxy
echo "== cancho_erase through the proxy: the token checks, the erase commit, the erased record, a log that verifies"
E2E_VERIFIERS="build/verify build/verify-go" quiet 3 python3 tests/erase_e2e.py build/proxy
echo "== the tee: what the proxy copies to a comparator, and that a comparator that stalls, closes or dies changes nothing a client is sent (docs/m3-engine.md 6dy J5a)"
quiet 3 python3 tests/tee_e2e.py build/proxy
echo "== the capture install at start retries a deadlock (a CI run died on one)"
quiet 3 python3 tests/install_retry_e2e.py build/proxy
echo "== cancho_erase on a branch, and the extended protocol's refusal"
E2E_VERIFIERS="build/verify build/verify-go" quiet 3 python3 tests/erase_branch_e2e.py build/proxy
echo "== the engine's rows against PostgreSQL (docs/m3-engine.md, M3c): the image is to_jsonb's, the plain key jsonb_build_array's, the stored keys in key order"
"$CANCHO" build --std proxy/rowcheck.cho src/time.cho src/jsonb.cho src/json.cho src/row.cho src/state.cho src/commit.cho src/build.cho -o build/rowcheck
quiet 2 python3 tests/row_check.py build/rowcheck
echo "== times and their texts (docs/m3-engine.md 6bp): read and written as PostgreSQL does in UTC, held to Python's datetime"
"$CANCHO" build --std proxy/timecheck.cho src/time.cho -o build/timecheck
quiet 2 python3 tests/time_check.py build/timecheck
echo "== the engine's expression evaluator against PostgreSQL (docs/m3-engine.md, M3d): it may refuse; when it answers, the type, every row's value or the SQLSTATE are PostgreSQL's"
"$CANCHO" build --std proxy/evalcheck.cho src/lex.cho src/parse.cho src/stmt.cho src/lower.cho src/colname.cho src/state.cho src/commit.cho src/build.cho src/time.cho src/row.cho src/regex.cho src/bytefn.cho src/interval.cho src/tochar.cho src/jsonb.cho src/json.cho src/eval.cho src/calls.cho src/numeric.cho -o build/evalcheck
quiet 4 python3 tests/eval_check.py build/evalcheck 4000 1
quiet 4 python3 tests/eval_check.py build/evalcheck 4000 2
echo "== the engine's statements against PostgreSQL (docs/m3-engine.md 6g, 6h): create, insert, update, delete, select; the changes; what must be answered, what must be refused, what must be gone from the file"
"$CANCHO" build --std proxy/enginecheck.cho src/lex.cho src/estr.cho src/parse.cho src/stmt.cho src/lower.cho src/colname.cho src/outnames.cho src/apart.cho src/state.cho src/commit.cho src/build.cho src/time.cho src/row.cho src/regex.cho src/bytefn.cho src/interval.cho src/tochar.cho src/jsonb.cho src/json.cho src/eval.cho src/calls.cho src/numeric.cho src/pager.cho src/btree.cho src/pstore.cho src/tables.cho src/index.cho src/large.cho src/vtab.cho src/exec.cho src/probe.cho src/keyjoin.cho src/largex.cho src/via.cho src/cmsg.cho src/uniq.cho src/execs.cho src/bounds.cho src/aggd.cho src/oagg.cho src/checks.cho src/refs.cho src/gencol.cho src/upsert.cho src/execw.cho src/execc.cho src/execd.cho src/answer.cho src/ptype.cho src/subq.cho src/spell.cho src/codes.cho src/draw.cho src/pass.cho src/derived.cho src/corr.cho src/nofrom.cho src/insel.cho src/cte.cho src/pgnames.cho src/pgpat.cho src/pgsys.cho src/otype.cho src/isch.cho src/pgdesc.cho src/pgexpr.cho src/pgfoot.cho src/pglists.cho src/sessq.cho src/jdbcrows.cho src/pgtypes.cho src/jdbcmore.cho src/dbvlist.cho src/dbvcols.cho src/dbvcons.cho src/dbvidx.cho src/dbvfold.cho src/dbvseq.cho src/dbeaver.cho src/jdbcmeta.cho src/pgcat.cho src/front.cho src/temp.cho src/wipe.cho src/drive.cho src/everdict.cho src/facts.cho src/session.cho src/wire.cho src/cut.cho src/pgroup.cho src/pinfer.cho src/pparts.cho src/pgin.cho $TOKEN_PKG src/ir.cho -o build/enginecheck
# the export tool (docs/m3-engine.md 6av): the log out of a page file, for tests/engine_log.py and tests/engine_wire.py below
"$CANCHO" build --std proxy/logexport.cho src/lex.cho src/parse.cho src/stmt.cho src/lower.cho src/colname.cho src/state.cho src/commit.cho src/build.cho src/time.cho src/row.cho src/regex.cho src/bytefn.cho src/interval.cho src/tochar.cho src/jsonb.cho src/json.cho src/eval.cho src/calls.cho src/numeric.cho src/pager.cho src/btree.cho src/pstore.cho src/tables.cho src/index.cho src/large.cho src/vtab.cho src/exec.cho src/probe.cho src/keyjoin.cho src/largex.cho src/via.cho src/cmsg.cho src/uniq.cho src/execs.cho src/bounds.cho src/codes.cho src/otype.cho src/aggd.cho src/oagg.cho src/checks.cho src/refs.cho src/gencol.cho src/upsert.cho src/execw.cho src/execc.cho src/execd.cho src/answer.cho src/facts.cho $TOKEN_PKG src/ir.cho -o build/logexport
quiet 4 python3 tests/engine_check.py build/enginecheck 3000 1
quiet 4 python3 tests/engine_check.py build/enginecheck 3000 2
quiet 4 python3 tests/engine_check.py build/enginecheck 3000 3
echo "== a joined table searched by its key (docs/m3-engine.md 6dx): inner and left joins of two and three tables, first tables of 0 to 100,000 rows, against PostgreSQL"
ENGINE_CHECK_ONLY=keyjoin quiet 3 python3 tests/engine_check.py build/enginecheck
echo "== a correlated EXISTS whose WHERE is an OR (docs/m3-engine.md 6dz): a room for each branch searched by its own key, outer tables of 0 to 20,000 rows, against PostgreSQL"
ENGINE_CHECK_ONLY=orkey quiet 3 python3 tests/engine_check.py build/enginecheck
echo "== an \`in\` of a UNION in one room beside a LEFT JOIN (docs/m3-engine.md 6eb): nulls, two widths, four in a statement, outer tables of 0 to 100,000 rows, against PostgreSQL"
ENGINE_CHECK_ONLY=left quiet 3 python3 tests/engine_check.py build/enginecheck
echo "== a \`json\` column against PostgreSQL (docs/m3-engine.md 6ec): stored as written, validated on every write, 42883 for its keys and 42704 for its index, the catalogue, AS OF"
ENGINE_CHECK_ONLY=jcol quiet 3 python3 tests/engine_check.py build/enginecheck
echo "== pg_catalog's relations as psql's \\d, \\dt, \\dn and \\l read them (docs/m3-engine.md 6ee): psql's recorded statements and more against PostgreSQL, refusals on purpose, both clients' recordings counted"
ENGINE_CHECK_ONLY=pgcat quiet 3 python3 tests/engine_check.py build/enginecheck
echo "== large values against PostgreSQL (docs/m3-engine.md 6dh): texts of 0 to 60,000 bytes through every statement; what goes out of the page file with the versions that let it go; the past and a fork"
quiet 3 python3 tests/engine_large.py build/enginecheck 400 1
quiet 3 python3 tests/engine_large.py build/enginecheck 400 2
echo "== the pattern operators and the lengths of a text against PostgreSQL (docs/m3-engine.md 6by): the rows ~ and !~ choose, and what is outside the subset refused"
quiet 2 python3 tests/regex_check.py build/enginecheck 400 1
quiet 2 python3 tests/regex_check.py build/enginecheck 400 2
echo "== the functions of a generated column against PostgreSQL (docs/m3-engine.md 6cc): substr, encode, decode, sha256, each row's value or error"
quiet 2 python3 tests/bytefn_check.py build/enginecheck 100 1
quiet 2 python3 tests/bytefn_check.py build/enginecheck 100 2
echo "== the first user's schema and queries on the engine (docs/m3-engine.md 6w): how many of cancho-hooks' statements are answered, and none differently from PostgreSQL"
quiet 20 python3 tests/hooks_check.py build/enginecheck
echo "== the engine's statements across a crash at every durable step (gate 2 at the level of SQL): the tables after a restart are those of a commit, and the file takes writes again"
quiet 3 python3 tests/engine_crash.py build/enginecheck
echo "== an erased row leaves nothing of itself in the page file, wherever the tree had put it (docs/m3-engine.md 6bc): 600 rows, half erased, the whole file searched"
for seed in 1 2 3; do quiet 1 python3 tests/engine_erase.py build/enginecheck $seed; done
echo "== statements larger than the pager's cache: 30,000 rows rewritten five times, read back as a model says"
quiet 2 python3 tests/engine_big.py build/enginecheck
echo "== the statement store of a real session is version 3, and erasing one subject's constants leaves a log that verifies"
E2E_VERIFIERS="build/verify build/verify-go" quiet 3 python3 tests/stmts_v3_e2e.py build/proxy
echo "== the extended protocol through the proxy (raw messages, a real PostgreSQL)"
E2E_VERIFIERS="build/verify" quiet 3 python3 tests/ext_e2e.py build/proxy
echo "== real drivers through the proxy (psycopg 3, psycopg2, pg8000, asyncpg, node-postgres)"
long && sh scripts/drivers_setup.sh
E2E_VERIFIERS="build/verify" quiet 3 python3 tests/drivers_e2e.py build/proxy
echo "== row-delta capture (sql/capture.sql) against a snapshot diff, in a real PostgreSQL"
quiet 3 python3 tests/capture_check.py
echo "== changes and state in the commits (M2b-2b): recomputed from the database's delta rows, the chain, the bound, a restart"
E2E_VERIFIERS="build/verify build/verify-go" quiet 3 python3 tests/changes_e2e.py build/proxy
echo "== cdb.merge (M2e-1): 60 random trials and the pinned scenarios against a reference of the three-way merge"
quiet 3 python3 tests/merge_check.py
echo "== cancho_merge (M2e-2): the two-parent commit, the base, refusals, the race, the crash windows"
E2E_VERIFIERS="build/verify build/verify-go" quiet 3 python3 tests/merge_e2e.py build/proxy
echo "== the fork (M2c-2): the schema per branch, the commit on the new branch, refusals, the race, the crash windows"
E2E_VERIFIERS="build/verify build/verify-go" quiet 3 python3 tests/fork_e2e.py build/proxy
echo "== AS OF (M2d): every commit of a random session read back against a copy made then, on two branches"
E2E_VERIFIERS="build/verify build/verify-go" quiet 3 python3 tests/asof_e2e.py build/proxy
echo "== L3a, delta replay (M2f-1): the golden cases are reproducible, and the verifier agrees with them"
python3 tools/gen_l3a.py --check
quiet 2 python3 tests/l3a_check.py "python3 tools/l3a.py"
echo "== L3a verifier in cancho"; "$CANCHO" build --std proxy/l3averify.cho src/l3a.cho src/commit.cho src/build.cho src/state.cho -o build/l3averify
quiet 2 python3 tests/l3a_check.py build/l3averify
echo "== L3a, the third reading"; quiet 2 python3 tests/l3a_check.py "python3 tests/third/l3a_third.py"
quiet 2 python3 tests/l3a_fuzz.py "python3 tests/third/l3a_third.py" build/l3averify 300 7
quiet 2 python3 tests/l3a_fuzz.py "python3 tools/l3a.py" build/l3averify 500 1
quiet 3 python3 tests/l3a_scale.py "python3 tools/l3a.py" build/l3averify 300
echo "== L3a over a real session: the live tables compared, and the ways to cheat refused"
quiet 3 python3 tests/l3a_e2e.py build/proxy "python3 tools/l3a.py" build/l3averify
echo "== L3a over a session in which a subject is erased through the proxy (docs/m2g-erasure.md E5)"
quiet 3 python3 tests/erase_l3a_e2e.py build/proxy "python3 tools/l3a.py" build/l3averify
echo "== a log the engine made, read by the three L3a verifiers (docs/m3-engine.md 6ah): 3 seeds of 2,000 statements over two processes, and what must not pass"
for seed in 1 2 3; do quiet 2 python3 tests/engine_log.py build/enginecheck 2000 $seed "python3 tools/l3a.py" build/l3averify "python3 tests/third/l3a_third.py"; done
echo "== the engine's server (docs/m3-engine.md 6al): PostgreSQL's protocol over a socket, held against the test program; kill, dropped connections, garbage, psql"
"$CANCHO" build --std proxy/engine.cho src/lex.cho src/estr.cho src/parse.cho src/stmt.cho src/lower.cho src/colname.cho src/outnames.cho src/apart.cho src/state.cho src/commit.cho src/build.cho src/time.cho src/row.cho src/regex.cho src/bytefn.cho src/interval.cho src/tochar.cho src/jsonb.cho src/json.cho src/eval.cho src/calls.cho src/numeric.cho src/pager.cho src/btree.cho src/pstore.cho src/tables.cho src/index.cho src/large.cho src/vtab.cho src/exec.cho src/probe.cho src/keyjoin.cho src/largex.cho src/via.cho src/cmsg.cho src/uniq.cho src/execs.cho src/bounds.cho src/aggd.cho src/oagg.cho src/checks.cho src/refs.cho src/gencol.cho src/upsert.cho src/execw.cho src/execc.cho src/execd.cho src/answer.cho src/ptype.cho src/subq.cho src/spell.cho src/codes.cho src/draw.cho src/pass.cho src/derived.cho src/corr.cho src/nofrom.cho src/insel.cho src/cte.cho src/pgnames.cho src/pgpat.cho src/pgsys.cho src/otype.cho src/isch.cho src/pgdesc.cho src/pgexpr.cho src/pgfoot.cho src/pglists.cho src/sessq.cho src/jdbcrows.cho src/pgtypes.cho src/jdbcmore.cho src/dbvlist.cho src/dbvcols.cho src/dbvcons.cho src/dbvidx.cho src/dbvfold.cho src/dbvseq.cho src/dbeaver.cho src/jdbcmeta.cho src/pgcat.cho src/front.cho src/temp.cho src/wipe.cho src/drive.cho src/everdict.cho src/facts.cho src/session.cho src/wire.cho src/cut.cho src/pgroup.cho src/pinfer.cho src/pparts.cho src/pgin.cho src/messages.cho src/branches.cho src/challenge.cho src/attest.cho src/layout.cho src/serve.cho src/servein.cho src/shadowmode.cho src/login.cho $TOKEN_PKG src/revoke.cho src/ir.cho src/merge.cho src/tlsio.cho src/tlsid.cho src/enginerun.cho $TLS_PKG -o build/engine
"$CANCHO" build --std proxy/enginenarrow.cho src/lex.cho src/estr.cho src/parse.cho src/stmt.cho src/lower.cho src/colname.cho src/outnames.cho src/apart.cho src/state.cho src/commit.cho src/build.cho src/time.cho src/row.cho src/regex.cho src/bytefn.cho src/interval.cho src/tochar.cho src/jsonb.cho src/json.cho src/eval.cho src/calls.cho src/numeric.cho src/pager.cho src/btree.cho src/pstore.cho src/tables.cho src/index.cho src/large.cho src/vtab.cho src/exec.cho src/probe.cho src/keyjoin.cho src/largex.cho src/via.cho src/cmsg.cho src/uniq.cho src/execs.cho src/bounds.cho src/aggd.cho src/oagg.cho src/checks.cho src/refs.cho src/gencol.cho src/upsert.cho src/execw.cho src/execc.cho src/execd.cho src/answer.cho src/ptype.cho src/subq.cho src/spell.cho src/codes.cho src/draw.cho src/pass.cho src/derived.cho src/corr.cho src/nofrom.cho src/insel.cho src/cte.cho src/pgnames.cho src/pgpat.cho src/pgsys.cho src/otype.cho src/isch.cho src/pgdesc.cho src/pgexpr.cho src/pgfoot.cho src/pglists.cho src/sessq.cho src/jdbcrows.cho src/pgtypes.cho src/jdbcmore.cho src/dbvlist.cho src/dbvcols.cho src/dbvcons.cho src/dbvidx.cho src/dbvfold.cho src/dbvseq.cho src/dbeaver.cho src/jdbcmeta.cho src/pgcat.cho src/front.cho src/temp.cho src/wipe.cho src/drive.cho src/everdict.cho src/facts.cho src/session.cho src/wire.cho src/cut.cho src/pgroup.cho src/pinfer.cho src/pparts.cho src/pgin.cho src/messages.cho src/branches.cho src/challenge.cho src/attest.cho src/layout.cho src/serve.cho src/servein.cho src/shadowmode.cho src/login.cho $TOKEN_PKG src/revoke.cho src/ir.cho src/merge.cho src/tlsio.cho src/tlsid.cho src/enginerun.cho $TLS_PKG -o build/enginenarrow
"$CANCHO" build --std proxy/sidecar.cho src/commit.cho src/build.cho $TOKEN_PKG src/login.cho src/cut.cho -o build/sidecar
# the keys tool (docs/m3-engine.md 6dv): roots, tokens and revocations from the system's randomness
"$CANCHO" build --std proxy/keys.cho src/commit.cho src/build.cho $TOKEN_PKG src/login.cho src/revoke.cho -o build/keys
for seed in 1 2 3; do quiet 2 python3 tests/engine_wire.py build/engine build/enginecheck 1500 $seed "python3 tools/l3a.py" build/l3averify "python3 tests/third/l3a_third.py"; done
echo "== the engine's server narrowed (docs/m3-engine.md 6fg): the same server given one directory and one port; another port, a path outside and a missing directory refused with tags; a client served, and its rows there after a restart"
quiet 2 python3 tests/engine_narrow.py build/enginenarrow build/enginecheck
echo "== the shadow run's comparator (docs/m3-engine.md 6dy J5b, J5c, J5d, J5e, J5f): the engine given what the proxy's clients send, its answers and each commit's images compared, its clock set to PostgreSQL's now(); several clients' crossed units counted beside the measure, a phantom ending the run, a commit the proxy failed given to the engine and rolled back; adversarial engines caught; the clients' bytes unchanged; a dead or stopped engine or comparator, before and midway; a database that is not empty loaded (100,000 rows) and new runs after an end, a sequence drawn during the load, what cannot be loaded said; the proxy's own calls, a load that gives way to a lock, a snapshot's place that is this log's, the unnamed statement across a run's start; nothing of a payload said"
"$CANCHO" build --std proxy/shadow.cho src/compare.cho src/held.cho src/lex.cho src/shadowmap.cho src/shadowimg.cho src/shadowrep.cho src/shadowio.cho src/shadowload.cho -o build/shadow
quiet 6 python3 tests/shadow_e2e.py build/proxy build/shadow build/engine build/enginecheck
echo "== gate 5's first run (docs/m3-engine.md 6dy J5f): the eight end-to-end suites again, a comparator on every proxy each starts (tools/pgtee.py's \$SHADOW_SUITE), each suite on a database of its own: each passes as without one, every comparator ends cleanly, no divergence but the engine's open one (a parameter's description, 6da); the measure of each said"
quiet 33 python3 tests/shadow_e2e.py build/proxy build/shadow build/engine build/enginecheck suites
echo "== correlated subqueries through the engine's server (docs/m3-engine.md 6do): joins against the room by the extended protocol, against PostgreSQL; the bound and a token refused; the log verified"
quiet 2 python3 tests/engine_corr.py build/engine build/enginecheck
echo "== a Query message of several statements (docs/m3-engine.md 6cm): the engine's server against PostgreSQL, message by message, and an implicit transaction"
quiet 2 python3 tests/engine_multi.py build/engine
echo "== drivers on the engine's server alone (docs/m3-engine.md 6cz): declared parameter types and binary values against PostgreSQL, psycopg 3 and psycopg2"
quiet 2 python3 tests/engine_drivers.py build/engine build/enginecheck
echo "== the session a driver opens with (docs/m3-engine.md 6eh): pgJDBC's connect statements, SET application_name, SHOW and the session functions, against PostgreSQL 16.15's recorded answers by both protocols; eleven refusals tagged; pgJDBC itself when \$JDBC_JAR names its jar"
quiet 2 python3 tests/engine_session.py build/engine build/enginecheck
echo "== pgJDBC's metadata (docs/m3-engine.md 6ei): getSchemas, getTables, getColumns, getPrimaryKeys, getIndexInfo, imported and exported keys, procedures and functions, recognized by their text and answered from the engine's catalogue in text and in binary, against PostgreSQL 16.15's recorded answers; system rows, a temporary table and patterns ending in their escape refused with tags; pgJDBC itself when \$JDBC_JAR names its jar"
quiet 2 python3 tests/engine_jdbcmeta.py build/engine build/enginecheck
echo "== DBeaver's connect (docs/m3-engine.md 6fa): its thirteen statements as pgJDBC sends them, recognized by their text and answered against PostgreSQL 16.15's recorded answers; pg_type's rows the 8 types a column takes, checked by a CREATE TABLE of each of PostgreSQL's 195; other settings, a temporary table, user relations and binary refused with tags"
quiet 2 python3 tests/engine_dbeaver.py build/engine build/enginecheck
echo "== branches on the engine's server (docs/m3-engine.md 6dc): a fork, a branch served by its name, its chain in the log for the three verifiers, a restart and a kill"
quiet 2 python3 tests/engine_branches.py build/engine build/enginecheck
echo "== a login by challenge on the engine's server (docs/m3-engine.md 6de): the key never crosses the wire, eleven refusals, the log verified"
quiet 2 python3 tests/engine_challenge.py build/engine build/enginecheck
echo "== real root keys and login tokens (docs/m3-engine.md 6dv): build/keys makes a root, mints and revokes; psql, the drivers, TLS and the sidecar log in; the refusals; no private key anywhere else; L2 for the three verifiers"
quiet 13 python3 tests/engine_keys.py build/engine build/enginecheck
echo "== commits the agent attests (docs/m3-engine.md 6de): through the sidecar, the store altered, a commit in the agent's name, records changed in flight"
quiet 2 python3 tests/engine_attest.py build/engine build/enginecheck
echo "== a merge on the engine's server (docs/m3-engine.md 6dd): against a reference of the three-way rule on random histories, the fixed cases, the log of merges for the three verifiers"
for seed in 1 2; do quiet 2 python3 tests/engine_merge.py build/engine build/enginecheck 60 $seed; done
echo "== a merge's cost (docs/m3-engine.md 6dd): a smoke run of the measure"
quiet 2 python3 scripts/measure_merge.py build/engine 2000 50
echo "== a commit's cost, with the log and without (docs/m3-engine.md 6db): a smoke run of the measure (the numbers are in claims C253)"
quiet 2 python3 scripts/measure_commit.py build/engine 40
echo "== a large value's cost (docs/m3-engine.md 6dh): a smoke run of the measure; it fails if an update of another column writes the value again"
quiet 2 python3 scripts/measure_large.py build/engine 20 200
echo "== a server whose DELETEs and UPDATEs erase (docs/m3-engine.md 6du): beside PostgreSQL, the page file and every export searched for each value no row holds, AS OF, rollback, the refusals, a sync failed at each place"
for seed in 1 2; do quiet 2 python3 tests/engine_wipe.py build/engine build/enginecheck 300 $seed; done
echo "== what erasing DELETEs and UPDATEs cost (docs/m3-engine.md 6du): a smoke run of the measure (the numbers are in claims C279)"
quiet 2 python3 scripts/measure_wipe.py build/engine 20 500
echo "== an in of a UNION past 48 values (docs/m3-engine.md 6dw): a smoke run of the measure, the engine beside PostgreSQL (the numbers are in claims C284)"
quiet 2 python3 scripts/measure_insub.py build/enginecheck 50 500
echo "== a join by a key (docs/m3-engine.md 6dx): a smoke run of the measure, the engine beside PostgreSQL (the numbers are in claims C286)"
quiet 2 python3 scripts/measure_keyjoin.py build/enginecheck 50 500
echo "== the engine's server under load for a minute (docs/m3-engine.md 6az): money never made or lost, the journal, a copy of the log kept up beside it, kills;"
echo "   and beside those (6bg) definitions, erases and reads as of a commit, with the log archived and the history trimmed"
quiet 12 python3 tests/engine_soak.py build/engine build/enginecheck 60 1 archive,mixed
echo "== TLS on the engine's server (docs/m3-engine.md 6bq): the differential through TLS, psql with verify-full, records of every shape, handshakes that are garbage, a login, the certificates refused"
for seed in 1 2 3; do quiet 2 python3 tests/engine_tls.py build/engine build/enginecheck 300 $seed; done
echo "== reads beside a transaction (docs/m3-engine.md 6bs): a transaction with another connection reading between its statements answers and commits as alone; what waits, and the clock"
for seed in 1 2 3; do quiet 2 python3 tests/engine_beside.py build/engine build/enginecheck 300 $seed; done
echo "== transactions side by side (docs/m3-engine.md 6bv): four connections' transactions, run again by one client, get the same answers; who is refused; counters; the file is not swept under one"
for seed in 1 2 3; do quiet 2 python3 tests/engine_sidebyside.py build/engine build/enginecheck 300 $seed; done
echo "== cancho-hooks, the program, on the engine's server (docs/m3-engine.md 6an): skipped unless HOOKS_BIN names a hooks binary"
quiet 2 python3 tests/hooks_server.py build/engine
echo "== the commit path's cost: a smoke run of the measurement (it must run; the numbers are in docs/m1-commit-path.md section 5.11)"
PG_PORT=5593 N=40 quiet 2 python3 scripts/measure_p2e.py build/proxy
echo "== the lexer against PostgreSQL (statement counts, operator tokens)"
"$CANCHO" build --std proxy/lexcheck.cho src/lex.cho -o build/lexcheck
quiet 4 python3 tests/lex_diff.py build/lexcheck 4000 1
echo "== the expression parser against PostgreSQL (the plan of the original and of the rendering)"
"$CANCHO" build --std proxy/exprcheck.cho src/lex.cho src/parse.cho -o build/exprcheck
quiet 2 python3 tests/parse_diff.py build/exprcheck 4000 1
quiet 2 python3 tests/parse_diff.py build/exprcheck 4000 2
echo "== the SELECT parser against PostgreSQL (the plan of the original and of the rendering)"
"$CANCHO" build --std proxy/stmtcheck.cho src/lex.cho src/parse.cho src/stmt.cho -o build/stmtcheck
quiet 2 python3 tests/stmt_diff.py build/stmtcheck 4000 1
quiet 2 python3 tests/stmt_diff.py build/stmtcheck 4000 2
echo "== the DDL parser against PostgreSQL (what the original and the rendering leave in the catalog)"
quiet 2 python3 tests/ddl_diff.py build/stmtcheck 3000 1
echo "== the lowering: hand-written IR bytes, effects through the verifier, refusals"
"$CANCHO" build --std proxy/lowercheck.cho src/lex.cho src/parse.cho src/stmt.cho src/lower.cho src/colname.cho -o build/lowercheck
quiet 2 python3 tests/lower_check.py build/lowercheck build/verify
echo "== name resolution in the lowering against PostgreSQL (42P01, 42703, 42702)"
quiet 2 python3 tests/lower_diff.py build/lowercheck 4000 1
quiet 2 python3 tests/lower_diff.py build/lowercheck 4000 2
echo "== the query guard: hand-written verdicts over tokens minted outside src/"
"$CANCHO" build --std proxy/guardcheck.cho src/commit.cho $TOKEN_PKG src/lex.cho src/parse.cho src/stmt.cho src/lower.cho src/colname.cho src/ir.cho src/guard.cho src/build.cho src/asof.cho -o build/guardcheck
quiet 2 python3 tests/guard_check.py build/guardcheck
echo "== the commit builder: bytes, ids and signatures against an independent encoder; the three verifiers accept its log"
"$CANCHO" build --std proxy/buildcheck.cho src/build.cho src/commit.cho -o build/buildcheck
quiet 2 python3 tests/build_check.py build/buildcheck build/verify build/verify-go
echo "== lifting constants out of statements (ir.md section 8): ir.lift against the Python verifier"
"$CANCHO" build --std proxy/liftcheck.cho src/lex.cho src/state.cho src/ir.cho src/build.cho src/commit.cho -o build/liftcheck
quiet 2 python3 tests/lift_check.py build/liftcheck
echo "== facts, changes and state (docs/spec/state.md): the cancho implementation against tools/state.py, the golden cases and values worked by hand"
"$CANCHO" build --std proxy/statecheck.cho src/state.cho src/build.cho src/commit.cho -o build/statecheck
quiet 2 python3 tests/state_check.py build/statecheck
echo "== the log directory: restart, torn tails at every byte, the lock, the order of durable writes (strace)"
"$CANCHO" build --std proxy/storecheck.cho src/store.cho src/build.cho src/commit.cho src/l1.cho src/ir.cho -o build/storecheck
quiet 2 python3 tests/store_check.py build/storecheck build/verify build/verify-go
echo "== the statement store rewrite (docs/m2g-erasure.md 6d): the cancho code against tools/erase_stmts.py, and the crash points"
"$CANCHO" build --std proxy/erasecheck.cho src/store.cho src/build.cho src/commit.cho src/l1.cho src/ir.cho -o build/erasecheck
quiet 2 python3 tests/erase_store_check.py build/erasecheck
echo "== the engine's page file and B+tree (docs/m3-engine.md, M3a): against a model, a bit flipped in every page; a crash at every durable step with torn writes; the order of the calls"
"$CANCHO" build --std proxy/btcheck.cho src/btree.cho src/pager.cho src/pstore.cho src/commit.cho src/build.cho -o build/btcheck
quiet 2 python3 tests/btree_check.py build/btcheck
quiet 2 python3 tests/pstore_check.py build/btcheck
echo "== paths on the command lines (docs/m3-engine.md 6eo): every program given a path the language traps on (two dots in a row, 4,096 bytes) refuses it, path-unusable and status 2, never a signal"
quiet 1 python3 tests/paths_check.py
echo "== command lines";             python3 tests/cli_test.py vectors build/verify
echo "== attenuation property";       python3 tests/properties.py 4000 1
echo "== fuzz (three verifiers, no crash)"; python3 tests/fuzz.py vectors build/verify 3000 1
echo "== mutants, python";  mutants a py
echo "== mutants, cancho";  mutants a cho "$CANCHO"
echo "== mutants, login";  mutants a login "$CANCHO"
echo "== mutants, lexer";  mutants a lex "$CANCHO"
echo "== mutants, parser";  mutants a parse "$CANCHO"
echo "== mutants, statements";  mutants a stmt "$CANCHO"
echo "== mutants, lowering";  mutants a lower "$CANCHO"
echo "== mutants, facts and state";  mutants a state "$CANCHO"
echo "== mutants, guard";  mutants a guard "$CANCHO"
echo "== mutants, commit builder";  mutants a build "$CANCHO"
echo "== mutants, log directory";  mutants a store "$CANCHO"
echo "== mutants, B+tree, pages and superblocks";  mutants e btree "$CANCHO"
echo "== mutants, the engine's rows";  mutants e row "$CANCHO"
echo "== mutants, the engine's expression evaluator";  mutants e eval "$CANCHO"
# (the two longest groups are cut in slices, a shard each, every mutant in one: the engine's statements, each held to tests/engine_check.py on three seeds, in four;
# the server's, each a server held to the whole of tests/engine_wire.py, in three)
echo "== mutants, the engine's statements, the first sixth";  MUTANT_SLICE=0/6 mutants b engine "$CANCHO"
echo "== mutants, the engine's statements, the second sixth";  MUTANT_SLICE=1/6 mutants g engine "$CANCHO"
echo "== mutants, the engine's statements, the third sixth";  MUTANT_SLICE=2/6 mutants h engine "$CANCHO"
echo "== mutants, the engine's statements, the fourth sixth";  MUTANT_SLICE=3/6 mutants i engine "$CANCHO"
echo "== mutants, the engine's statements, the fifth sixth";  MUTANT_SLICE=4/6 mutants l engine "$CANCHO"
echo "== mutants, the engine's statements, the sixth sixth";  MUTANT_SLICE=5/6 mutants m engine "$CANCHO"
echo "== mutants, the engine's server, the first third";  MUTANT_SLICE=0/3 mutants c wire "$CANCHO"
echo "== mutants, the engine's server, the second third"; MUTANT_SLICE=1/3 mutants f wire "$CANCHO"
echo "== mutants, the engine's server, the third third"; MUTANT_SLICE=2/3 mutants j wire "$CANCHO"
# (the export tool's mutants, about 30 minutes, are a shard of their own)
echo "== mutants, the export tool";  mutants k export "$CANCHO"
echo "== mutants, the sidecar";  mutants k sidecar "$CANCHO"
echo "== mutants, the keys tool";  mutants k keys "$CANCHO"
echo "== mutants, the narrowed server (one at a time: its port is fixed)";  mutants k narrow "$CANCHO"
echo "== mutants, the shadow run's comparator, the first quarter";  MUTANT_SLICE=0/4 mutants k shadow "$CANCHO"
echo "== mutants, the shadow run's comparator, the second quarter";  MUTANT_SLICE=1/4 mutants n shadow "$CANCHO"
echo "== mutants, the shadow run's comparator, the third quarter";  MUTANT_SLICE=2/4 mutants o shadow "$CANCHO"
echo "== mutants, the shadow run's comparator, the fourth quarter";  MUTANT_SLICE=3/4 mutants p shadow "$CANCHO"
echo "== mutants, capture SQL and cdb.fork";  mutants e sql "$CANCHO"
echo "== mutants, L3a verifier";  mutants e l3a "$CANCHO"
echo "== mutants, L3a verifier in cancho";  mutants e l3a-cho "$CANCHO"
echo "== mutants, paths on the command lines";  mutants e paths "$CANCHO"
echo "== mutants, proxy (end to end, four at once)";  mutants d proxy "$CANCHO"
echo "all green"
