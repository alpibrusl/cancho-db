#!/usr/bin/env python3
"""Do the vectors have teeth? Breaks each verifier one rule at a time and requires the vectors to notice.

    mutants.py py                       # mutate tools/verify.py
    mutants.py cho [PATH_TO_CANCHO]     # mutate src/*.cho, rebuild with the compiler, run

A mutant is a one-line change that makes the verifier accept something the spec refuses (or refuse something it
accepts). It is *killed* when at least one vector fails against it. A mutant that survives means a rule no vector
exercises: either add the vector or, if the change is behaviourally identical, say why in `EQUIVALENT` below. The
mutated source must contain the original text exactly once, so a mutant cannot rot silently when the source moves.
Exit status 0 only if every mutant is killed.
"""
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent

# (label, file, original, replacement)
PY = [
    ("accept version 2", "tools/verify.py", "if r.u16() != 1:", "if r.u16() > 2:"),
    ("allow 3 parents", "tools/verify.py", "if len(parents) > 2:", "if len(parents) > 3:"),
    ("branch up to 256", "tools/verify.py", "if len(branch) > 255:", "if len(branch) > 256:"),
    ("accept empty branch", "tools/verify.py", "if len(branch) == 0:", "if False:"),
    ("effect kind 5 allowed", "tools/verify.py", "\n        if kind > 4:", "\n        if kind > 5:"),
    ("effects: allow duplicates", "tools/verify.py", "not key > last:\n            raise Reject(\"effects-unordered\")", "key < last:\n            raise Reject(\"effects-unordered\")"),
    ("effects: unordered allowed", "tools/verify.py", "not key > last:\n            raise Reject(\"effects-unordered\")", "False:\n            raise Reject(\"effects-unordered\")"),
    ("effects: kind ignored", "tools/verify.py", "\n        key = (kind, r.b16())", "\n        key = (0, r.b16())"),
    ("check ok up to 2", "tools/verify.py", "r.b16()\n        if r.u8() > 1:", "r.b16()\n        if r.u8() > 2:"),
    ("nondet tag 3 allowed", "tools/verify.py", "        else:\n            raise Reject(\"bad-encoding\")\n    r.take(32); r.take(32)",
     "        else:\n            r.take(0)\n    r.take(32); r.take(32)"),
    ("trailing bytes allowed", "tools/verify.py", "\n    if r.at != len(enc):", "\n    if False:"),
    ("record limit off by one", "tools/verify.py", "if length > MAX_RECORD:", "if length >= MAX_RECORD:"),
    ("signature length off", "tools/verify.py", "< length + 64:", "< length + 63:"),
    ("duplicates allowed", "tools/verify.py", "if ident in seen:", "if False:"),
    ("signature unchecked", "tools/verify.py", "if not sig_ok(server_key, sig, ident):", "if False:"),
    ("sig over wrong domain", "tools/verify.py", "if not sig_ok(server_key, sig, ident):", "if not sig_ok(server_key, sig, hashlib.sha256(enc).digest()):"),
    ("seq may skip ahead", "tools/verify.py", "if seq != count.get(branch, 0):", "if seq < count.get(branch, 0):"),
    ("seq may repeat", "tools/verify.py", "if seq != count.get(branch, 0):", "if seq > count.get(branch, 0):"),
    ("seq global not per branch", "tools/verify.py", "if seq != count.get(branch, 0):", "if seq != index:"),
    ("root may have 2 parents", "tools/verify.py", "if len(parents) == 2:\n                    raise Reject(\"parent-count\")\n                if parents and",
     "if parents and"),
    ("fork parent unchecked", "tools/verify.py", "if parents and parents[0] not in seen:", "if False:"),
    ("seq>0 needs no parent", "tools/verify.py", "if len(parents) == 0:\n                    raise Reject(\"parent-count\")\n                if parents[0] != tip[branch]",
     "if len(parents) == 0:\n                    pass\n                elif parents[0] != tip[branch]"),
    ("first parent unchecked", "tools/verify.py", "if parents[0] != tip[branch]:", "if False:"),
    ("merge parents may be equal", "tools/verify.py", "if parents[1] == parents[0]:", "if False:"),
    ("merge parent may be unknown", "tools/verify.py", "if parents[1] not in seen:", "if False:"),
    ("expected id unchecked", "tools/verify.py", "if expect is not None and expect not in seen:", "if False:"),
    ("expected id checked before records", "tools/verify.py", "infos = set(), {}, {}, []\n    while at < len(data):",
     "infos = set(), {}, {}, []\n    if expect is not None and expect not in seen:\n        raise Reject(\"expected-missing\")\n    while at < len(data):"),
    ("magic unchecked", "tools/verify.py", "if data[:8] != MAGIC:", "if False:"),
    ("short header accepted", "tools/verify.py", "if len(data) < 40:", "if len(data) < 8:"),
    ("record index off by one", "tools/verify.py", "raise Reject(e.rule, index)\n        seen.add(ident)", "raise Reject(e.rule, index + 1)\n        seen.add(ident)"),
    ("signature after chain rules", "tools/verify.py", "            if not sig_ok(server_key, sig, ident):\n                raise Reject(\"bad-signature\")\n            if seq != count.get(branch, 0):\n                raise Reject(\"seq-gap\")",
     "            if seq != count.get(branch, 0):\n                raise Reject(\"seq-gap\")\n            if not sig_ok(server_key, sig, ident):\n                raise Reject(\"bad-signature\")"),
    ("decode after signature", "tools/verify.py", "            branch, seq, parents, info = decode(enc)\n            ident = hashlib.sha256(DOMAIN + enc).digest()\n            if ident in seen:",
     "            ident = hashlib.sha256(DOMAIN + enc).digest()\n            if not sig_ok(server_key, sig, ident):\n                raise Reject(\"bad-signature\")\n            branch, seq, parents, info = decode(enc)\n            if ident in seen:"),
    # ---- L2
    ("L2: chain unchecked", "tools/verify.py", "if not chain_valid(blocks, root):", "if False:"),
    ("L2: only the first block's signature is checked", "tools/verify.py", "    for b in blocks:\n        if not sig_ok(key, b[5]", "    for b in blocks[:1]:\n        if not sig_ok(key, b[5]"),
    ("L2: block signature ignores next_key", "tools/verify.py", "BLOCK_DOMAIN + b[6] + b[4])", "BLOCK_DOMAIN + b[6])"),
    ("L2: revocation of a prefix ignored", "tools/verify.py", "for k in range(1, len(blocks) + 1):", "for k in range(len(blocks), len(blocks) + 1):"),
    ("L2: revoked only after since", "tools/verify.py", "since <= time:", "since < time:"),
    ("L2: revoked before since", "tools/verify.py", "since <= time:", "since >= time:"),
    ("L2: only the first block's expiry", "tools/verify.py", "b[3] != NO_EXPIRY and time > b[3] for b in blocks)", "b[3] != NO_EXPIRY and time > b[3] for b in blocks[:1])"),
    ("L2: expiry inclusive", "tools/verify.py", "time > b[3] for b in blocks)", "time >= b[3] for b in blocks)"),
    ("L2: zero principal is not a wildcard", "tools/verify.py", "b[0] != ZERO32 and b[0] != principal", "b[0] != principal"),
    ("L2: only the first block's principal", "tools/verify.py", "b[0] != ZERO32 and b[0] != principal for b in blocks)", "b[0] != ZERO32 and b[0] != principal for b in blocks[:1])"),
    ("L2: principal never denied", "tools/verify.py", "b[0] != ZERO32 and b[0] != principal for b in blocks)", "False)"),
    ("L2: only the first block's branch", "tools/verify.py", "not pattern_matches(b[1], branch) for b in blocks)", "not pattern_matches(b[1], branch) for b in blocks[:1])"),
    ("L2: branch never denied", "tools/verify.py", "not pattern_matches(b[1], branch) for b in blocks)", "False)"),
    ("L2: only the first block's effects", "tools/verify.py", "not block_permits_effect(b, e) for b in blocks for e in effects)", "not block_permits_effect(b, e) for b in blocks[:1] for e in effects)"),
    ("L2: only the first effect", "tools/verify.py", "not block_permits_effect(b, e) for b in blocks for e in effects)", "not block_permits_effect(b, e) for b in blocks for e in effects[:1])"),
    ("L2: effect kind ignored", "tools/verify.py", "k == effect[0] and pattern_matches", "pattern_matches"),
    ("L2: effect never denied", "tools/verify.py", "not block_permits_effect(b, e) for b in blocks for e in effects)", "False)"),
    ("L2: wildcard is not a prefix", "tools/verify.py", "return value.startswith(pattern[:-1])", "return value.startswith(pattern)"),
    ("L2: wildcard needs a longer value", "tools/verify.py", "return value.startswith(pattern[:-1])", "return value.startswith(pattern[:-1]) and len(value) > len(pattern)"),
    ("L2: no wildcard", "tools/verify.py", 'if pattern[-1:] == b"*":', 'if False:'),
    ("L2: empty pattern matches all", "tools/verify.py", "return pattern == value", "return pattern == value or pattern == b''"),
    ("L2: token id ignores block count", "tools/verify.py", 'struct.pack(">I", k) + b"".join', 'struct.pack(">I", 1) + b"".join'),
    ("L2: token id ignores domain", "tools/verify.py", "hashlib.sha256(TOKEN_DOMAIN + struct", "hashlib.sha256(struct"),
    ("L2: token trailing bytes allowed", "tools/verify.py", "        if r.at != len(enc):\n            raise Reject(\"bad-encoding\")\n    except Reject:", "        pass\n    except Reject:"),
    ("L2: token with no blocks allowed", "tools/verify.py", "        if n == 0:\n            raise Reject(\"bad-encoding\")\n        for _ in range(n):", "        for _ in range(n):"),
    ("L2: token effects unordered allowed", "tools/verify.py", "                if last is not None and not key > last:\n                    raise Reject(\"bad-encoding\")\n                last = key\n                effects.append(key)\n            expiry", "                last = key\n                effects.append(key)\n            expiry"),
    ("L2: token effect kind 5 allowed", "tools/verify.py", "                if kind > 4:\n                    raise Reject(\"bad-encoding\")\n                key = (kind, r.b16())\n                if last is not None and not key > last:\n                    raise Reject(\"bad-encoding\")", "                key = (kind, r.b16())\n                if last is not None and not key > last:\n                    raise Reject(\"bad-encoding\")"),
    ("L2: tokens magic unchecked", "tools/verify.py", 'if data[:8] != b"CHODBTK1":', "if False:"),
    ("L2: tokens short header accepted", "tools/verify.py", '    if len(data) < 8:\n        raise Reject("tokens-truncated")', '    if len(data) < 0:\n        raise Reject("tokens-truncated")'),
    ("L2: tokens truncated entry accepted", "tools/verify.py", "if len(data) - at - 4 < length:\n            raise Reject(\"tokens-truncated\", index)", "if False:\n            raise Reject(\"tokens-truncated\", index)"),
    ("L2: revoked magic unchecked", "tools/verify.py", 'if data[:8] != b"CHODBRV1":', "if False:"),
    ("L2: revoked truncated entry accepted", "tools/verify.py", "if len(data) - at < 104:", "if False:"),
    ("L2: revocation signature unchecked", "tools/verify.py", "if not sig_ok(root, sig, REVOKE_DOMAIN + ident + since_b):", "if False:"),
    ("L2: revocation signature without domain", "tools/verify.py", "REVOKE_DOMAIN + ident + since_b)", "ident + since_b)"),
    ("L2: revocation latest wins", "tools/verify.py", "revoked[ident] = min(since, revoked.get(ident, since))", "revoked[ident] = since"),
    ("L2: token not found is allowed", "tools/verify.py", 'why = "token-missing" if blocks is None else l2_denial', 'why = None if blocks is None else l2_denial'),
    ("L2: commits stop at the first", "tools/verify.py", "    for index, info in enumerate(infos):", "    for index, info in list(enumerate(infos))[:1]:"),
    ("L2: record is off by one", "tools/verify.py", "raise Reject(why, index)", "raise Reject(why, index + 1)"),
    ("L2: expired checked before revoked", "tools/verify.py", '    for k in range(1, len(blocks) + 1):\n        since = revoked.get(prefix_id(blocks, k))\n        if since is not None and since <= time:\n            return "token-revoked"\n    if any(b[3] != NO_EXPIRY and time > b[3] for b in blocks):\n        return "token-expired"',
     '    if any(b[3] != NO_EXPIRY and time > b[3] for b in blocks):\n        return "token-expired"\n    for k in range(1, len(blocks) + 1):\n        since = revoked.get(prefix_id(blocks, k))\n        if since is not None and since <= time:\n            return "token-revoked"'),
    ("L2: effects checked before branch", "tools/verify.py", '    if any(not pattern_matches(b[1], branch) for b in blocks):\n        return "branch-denied"\n    if ir is not None:',
     '    if any(not block_permits_effect(b, e) for b in blocks for e in effects):\n        return "effect-denied"\n    if any(not pattern_matches(b[1], branch) for b in blocks):\n        return "branch-denied"\n    if ir is not None:'),
    ("L2: branch checked before principal", "tools/verify.py", '    if any(b[0] != ZERO32 and b[0] != principal for b in blocks):\n        return "principal-denied"\n    if any(not pattern_matches(b[1], branch) for b in blocks):\n        return "branch-denied"',
     '    if any(not pattern_matches(b[1], branch) for b in blocks):\n        return "branch-denied"\n    if any(b[0] != ZERO32 and b[0] != principal for b in blocks):\n        return "principal-denied"'),
    ("L2: principal checked before expiry", "tools/verify.py", '    if any(b[3] != NO_EXPIRY and time > b[3] for b in blocks):\n        return "token-expired"\n    if any(b[0] != ZERO32',
     '    if any(b[0] != ZERO32 and b[0] != principal for b in blocks):\n        return "principal-denied"\n    if any(b[3] != NO_EXPIRY and time > b[3] for b in blocks):\n        return "token-expired"\n    if any(b[0] != ZERO32'),
    ("L2: signature checked after revocation", "tools/verify.py", '    if not chain_valid(blocks, root):\n        return "token-bad-signature"\n    for k in range(1, len(blocks) + 1):\n        since = revoked.get(prefix_id(blocks, k))\n        if since is not None and since <= time:\n            return "token-revoked"',
     '    for k in range(1, len(blocks) + 1):\n        since = revoked.get(prefix_id(blocks, k))\n        if since is not None and since <= time:\n            return "token-revoked"\n    if not chain_valid(blocks, root):\n        return "token-bad-signature"'),
    # ---- IR v2 (ir.md section 6)
    ("v2: Select2 accepted in a v1 store", "tools/verify.py", "        elif tag == 6 and v2:\n            if r.u8() > 1:                             # distinct", "        elif tag == 6:\n            if r.u8() > 1:                             # distinct"),
    ("v2: Star accepted in a v1 store", "tools/verify.py", "            elif tag == 6 and v2:\n                pass", "            elif tag == 6:\n                pass"),
    ("v2: Unary accepted in a v1 store", "tools/verify.py", "elif tag == 7 and v2:                      # Unary", "elif tag == 7:                      # Unary"),
    ("v2: In accepted in a v1 store", "tools/verify.py", "elif tag == 8 and v2:                      # In", "elif tag == 8:                      # In"),
    ("v2: Case accepted in a v1 store", "tools/verify.py", "elif tag == 9 and v2:                      # Case", "elif tag == 9:                      # Case"),
    ("v2: Cast accepted in a v1 store", "tools/verify.py", "elif tag == 10 and v2:                     # Cast", "elif tag == 10:                     # Cast"),
    ("v2: v2 operators accepted in a v1 store", "tools/verify.py", "if r.u8() > (17 if v2 else 11):", "if r.u8() > 17:"),
    ("v2: operator 18 accepted", "tools/verify.py", "if r.u8() > (17 if v2 else 11):", "if r.u8() > (18 if v2 else 11):"),
    ("v2: unary operator 4 accepted", "tools/verify.py", "                if r.u8() > 3:\n                    bad()\n                pending += 1", "                if r.u8() > 4:\n                    bad()\n                pending += 1"),
    ("v2: In with no members accepted", "tools/verify.py", "                if n < 1:\n                    bad()\n                pending += 1 + n", "                pending += 1 + n"),
    ("v2: In negated 2 accepted", "tools/verify.py", "                if r.u8() > 1:\n                    bad()\n                n = r.u32()", "                if r.u8() > 2:\n                    bad()\n                n = r.u32()"),
    ("v2: Case with no pairs accepted", "tools/verify.py", "if n < 1 or has_else > 1:", "if has_else > 1:"),
    ("v2: Case else flag 2 accepted", "tools/verify.py", "if n < 1 or has_else > 1:", "if n < 1 or has_else > 2:"),
    ("v2: a Case else is not owed", "tools/verify.py", "pending += 2 * n + has_else", "pending += 2 * n"),
    ("v2: a Case pair owes one", "tools/verify.py", "pending += 2 * n + has_else", "pending += n + has_else"),
    ("v2: an In owes no members", "tools/verify.py", "pending += 1 + n", "pending += 1"),
    ("v2: a Cast type name may be empty and dotted-free", "tools/verify.py", "                name(False)\n                pending += 1\n            else:", "                r.b16()\n                pending += 1\n            else:"),
    ("v2: a Cast is a call", "tools/verify.py", "                name(False)\n                pending += 1\n            else:", "                out.add((3, name(False)))\n                pending += 1\n            else:"),
    ("v2: distinct 2 accepted", "tools/verify.py", "if r.u8() > 1:                             # distinct", "if r.u8() > 2:                             # distinct"),
    ("v2: a Select2 without from accepted", "tools/verify.py", "            if nf == 0:\n                bad()\n            for i in range(nf):", "            for i in range(nf):"),
    ("v2: the first from may be a join", "tools/verify.py", "if kind > 2 or (i == 0 and kind != 0):", "if kind > 2:"),
    ("v2: join kind 3 accepted", "tools/verify.py", "if kind > 2 or (i == 0 and kind != 0):", "if kind > 3 or (i == 0 and kind != 0):"),
    ("v2: a join needs no on", "tools/verify.py", "if flag > 1 or (flag == 1) != (kind in (1, 2)):", "if flag > 1:"),
    ("v2: a comma may have an on", "tools/verify.py", "if flag > 1 or (flag == 1) != (kind in (1, 2)):", "if flag > 1 or (kind in (1, 2) and flag != 1):"),
    ("v2: order direction 2 accepted", "tools/verify.py", "if r.u8() > 1 or r.u8() > 2:", "if r.u8() > 2 or r.u8() > 2:"),
    ("v2: order nulls 3 accepted", "tools/verify.py", "if r.u8() > 1 or r.u8() > 2:", "if r.u8() > 1 or r.u8() > 3:"),
    ("v2: the from table is not a read", "tools/verify.py", "            for i in range(nf):\n                out.add((0, name(True)))", "            for i in range(nf):\n                name(True)"),
    ("v2: a join condition reads nothing", "tools/verify.py", "                if flag == 1:\n                    expr(True)", "                if flag == 1:\n                    keep = set(out)\n                    expr(True)\n                    out.intersection_update(keep)"),
    ("v2: where reads nothing", "tools/verify.py", "            opt()                                      # where", "            keep = set(out)\n            opt()\n            out.intersection_update(keep)"),
    ("v2: group by reads nothing", "tools/verify.py", "            for _ in range(cnt()):                     # group by\n                expr(True)", "            keep = set(out)\n            for _ in range(cnt()):\n                expr(True)\n            out.intersection_update(keep)"),
    ("v2: having reads nothing", "tools/verify.py", "            opt()                                      # having", "            keep = set(out)\n            opt()\n            out.intersection_update(keep)"),
    ("v2: order by reads nothing", "tools/verify.py", "            for _ in range(cnt()):                     # order by\n                expr(True)", "            keep = set(out)\n            for _ in range(cnt()):\n                expr(True)\n            out.intersection_update(keep)"),
    ("v2: limit reads nothing", "tools/verify.py", "            opt()                                      # limit", "            keep = set(out)\n            opt()\n            out.intersection_update(keep)"),
    ("v2: offset reads nothing", "tools/verify.py", "            opt()                                      # offset", "            keep = set(out)\n            opt()\n            out.intersection_update(keep)"),
    ("v2: a Select2 with trailing bytes accepted", "tools/verify.py", "        if r.at != len(enc):\n            bad()\n    except Reject as e:", "        pass\n    except Reject as e:"),
    # ---- statement IR (ir.md)
    ("IR: select forgets the table read", "tools/verify.py", "            for _ in range(tables):\n                out.add((0, name(True)))", "            for _ in range(tables):\n                name(True)"),
    ("IR: column read forgets the column", "tools/verify.py", 'out.add((0, t + b"." + c))', "out.add((0, t))"),
    ("IR: column read forgets the table", "tools/verify.py", 'out.add((0, t + b"." + c))', "out.add((0, c))"),
    ("IR: columns are not reads", "tools/verify.py", 'out.add((0, t + b"." + c))', "pass"),
    ("IR: insert forgets the write", "tools/verify.py", "            t = name(True)\n            out.add((1, t))", "            t = name(True)"),
    ("IR: update forgets the write", "tools/verify.py", "            out.add((1, name(True)))\n            nsets = cnt()", "            name(True)\n            nsets = cnt()"),
    ("IR: delete forgets the write", "tools/verify.py", "        elif tag == 3:\n            out.add((1, name(True)))", "        elif tag == 3:\n            name(True)"),
    ("IR: ddl is a write", "tools/verify.py", "out.add((2, name(True)))", "out.add((1, name(True)))"),
    ("IR: call statement forgets the call", "tools/verify.py", "            out.add((3, name(False)))", "            name(False)"),
    ("IR: call expression forgets the call", "tools/verify.py", "                out.add((3, f))", "                pass"),
    ("IR: nondet forgets the source", "tools/verify.py", "out.add((4, name(False)))", "name(False)"),
    ("IR: select where ignored", "tools/verify.py", "                out.add((0, name(True)))\n            opt()\n        elif tag == 1:", "                out.add((0, name(True)))\n        elif tag == 1:"),
    ("IR: update where ignored", "tools/verify.py", "                expr(True)\n            opt()\n        elif tag == 3:", "                expr(True)\n        elif tag == 3:"),
    ("IR: delete where ignored", "tools/verify.py", "            out.add((1, name(True)))\n            opt()\n        elif tag == 4:", "            out.add((1, name(True)))\n        elif tag == 4:"),
    ("IR: dots allowed in table and column names", "tools/verify.py", 'if len(n) == 0 or (ident and b"." in n):', "if len(n) == 0:"),
    ("IR: empty names allowed", "tools/verify.py", 'if len(n) == 0 or (ident and b"." in n):', 'if ident and b"." in n:'),
    ("IR: column reference allowed in VALUES", "tools/verify.py", "                if not allow_col:\n                    bad()\n", ""),
    ("IR: insert row length unchecked", "tools/verify.py", "                if cnt() != ncols:\n                    bad()", "                cnt()"),
    ("IR: select without from allowed", "tools/verify.py", "            if tables == 0:\n                bad()", "            if False:\n                bad()"),
    ("IR: update without sets allowed", "tools/verify.py", "            if nsets == 0:\n                bad()", "            if False:\n                bad()"),
    ("IR: ddl kind 5 allowed", "tools/verify.py", "            if r.u8() > 4:\n                bad()", "            if r.u8() > 5:\n                bad()"),
    ("IR: operator 12 allowed in a v1 store", "tools/verify.py", "if r.u8() > (17 if v2 else 11):", "if r.u8() > (17 if v2 else 12):"),
    ("IR: value tag 3 allowed", "tools/verify.py", "                elif vt != 0:\n                    bad()", "                elif vt != 0:\n                    pass"),
    ("IR: optional flag 2 allowed", "tools/verify.py", "        elif flag != 0:\n            bad()", "        elif flag != 0:\n            pass"),
    ("IR: unknown expression tag allowed", "tools/verify.py", "            else:\n                bad()\n            if pending >", "            else:\n                pass\n            if pending >"),
    ("IR: an operator owes one operand", "tools/verify.py", "if r.u8() > (17 if v2 else 11):\n                    bad()\n                pending += 2", "if r.u8() > (17 if v2 else 11):\n                    bad()\n                pending += 1"),
    ("IR: a call owes no operands", "tools/verify.py", "                pending += argc", "                pass"),
    ("IR: trailing bytes allowed", "tools/verify.py", "        if r.at != len(enc):\n            bad()\n    except Reject as e:", "        pass\n    except Reject as e:"),
    ("IR: statement id without domain", "tools/verify.py", "hashlib.sha256(STMT_DOMAIN + enc).digest()", "hashlib.sha256(enc).digest()"),
    ("IR: recorded may be larger", "tools/verify.py", "if inferred != set(effects):", "if not inferred <= set(effects):"),
    ("IR: recorded may be smaller", "tools/verify.py", "if inferred != set(effects):", "if not inferred >= set(effects):"),
    ("IR: missing statement ignored", "tools/verify.py", '            if sid not in ir:\n                return "stmt-missing"\n            inferred |= ir[sid]', "            if sid not in ir:\n                continue\n            inferred |= ir[sid]"),
    ("IR: only the first statement counts", "tools/verify.py", "        for sid in statements:\n            if sid not in ir:", "        for sid in statements[:1]:\n            if sid not in ir:"),
    ("IR: effects judged before the statements", "tools/verify.py", '    if ir is not None:\n        inferred = set()', '    if any(not block_permits_effect(b, e) for b in blocks for e in effects):\n        return "effect-denied"\n    if ir is not None:\n        inferred = set()'),
    ("IR: mismatch before missing", "tools/verify.py", '            if sid not in ir:\n                return "stmt-missing"\n            inferred |= ir[sid]\n        if inferred != set(effects):\n            return "effects-mismatch"', '            if sid in ir:\n                inferred |= ir[sid]\n        if inferred != set(effects):\n            return "effects-mismatch"\n        if any(sid not in ir for sid in statements):\n            return "stmt-missing"'),
    ("IR: stmts magic unchecked", "tools/verify.py", 'if data[:8] not in (b"CHODBST1", b"CHODBST2", b"CHODBST3"):', "if False:"),
    ("IR: stmts short header accepted", "tools/verify.py", '    if len(data) < 8:\n        raise Reject("stmts-truncated")', '    if len(data) < 0:\n        raise Reject("stmts-truncated")'),
    ("IR: stmts truncated entry accepted", "tools/verify.py", 'if len(data) - at - 4 < length:\n            raise Reject("stmts-truncated", index)', 'if False:\n            raise Reject("stmts-truncated", index)'),
    ("IR: stmts record index off by one", "tools/verify.py", 'raise Reject(e.rule, index)\n        store[ident] = effects', 'raise Reject(e.rule, index + 1)\n        store[ident] = effects'),
    ("IR: statements are read before the revocations", "tools/verify.py", "    revoked = load_revoked(revoked_data, root) if revoked_data is not None else {}\n    ir = load_stmts(stmts_data) if stmts_data is not None else None", "    ir = load_stmts(stmts_data) if stmts_data is not None else None\n    revoked = load_revoked(revoked_data, root) if revoked_data is not None else {}"),
    ("v3: a Const is allowed in a v3 shape", "tools/verify.py", "                if v3:\n                    bad()                              # a v3 shape holds no constant", "                if False:\n                    bad()                              # a v3 shape holds no constant"),
    ("v3: a hole may have type 3", "tools/verify.py", "                if vt > 2:\n                    bad()\n                holes.append(vt)", "                if vt > 3:\n                    bad()\n                holes.append(vt)"),
    ("v3: a hole is allowed in a v2 shape", "tools/verify.py", "            elif tag == 11 and v3:", "            elif tag == 11 and v2:"),
    ("v3: a payload tag of 2 is accepted", "tools/verify.py", "    else:\n        raise Reject(\"stmt-bad-encoding\")\n    return hashlib.sha256(STMT3_DOMAIN", "    else:\n        pass\n    return hashlib.sha256(STMT3_DOMAIN"),
    ("v3: an erased payload may be followed by bytes", "tools/verify.py", "    if tag == 0:\n        if payload:\n            raise Reject(\"stmt-bad-encoding\")", "    if tag == 0:\n        if False:\n            raise Reject(\"stmt-bad-encoding\")"),
    ("v3: bytes may follow the constants", "tools/verify.py", "            if r.at != len(payload) - 20:\n                raise Reject(\"stmt-bad-encoding\")", "            if False:\n                raise Reject(\"stmt-bad-encoding\")"),
    ("v3: the constants need not have the holes' types", "tools/verify.py", "if types != holes or hashlib.sha256(", "if hashlib.sha256("),
    ("v3: the hash of the constants is not checked", "tools/verify.py", " + payload[20:]).digest() != chash:", " + payload[20:]).digest() != chash and False:"),
    ("v3: the salt is not in the hash of the constants", "tools/verify.py", "CONSTS_DOMAIN + salt + struct.pack", "CONSTS_DOMAIN + struct.pack"),
    ("v3: the id leaves out the hash of the constants", "tools/verify.py", "STMT3_DOMAIN + shape + chash", "STMT3_DOMAIN + shape"),
    ("v3: a mismatch is a bad encoding", "tools/verify.py", "            raise Reject(\"stmt-consts-mismatch\")", "            raise Reject(\"stmt-bad-encoding\")"),
    ("v3: a version 3 store has a bad magic", "tools/verify.py", "(b\"CHODBST1\", b\"CHODBST2\", b\"CHODBST3\")", "(b\"CHODBST1\", b\"CHODBST2\")"),
]

CHO = [
    ("accept version 2", "src/commit.cho", "if be(data, 0, 2) != 1 {", "if be(data, 0, 2) > 2 {"),
    ("allow 3 parents", "src/commit.cho", "if np > 2 {", "if np > 3 {"),
    ("branch up to 256", "src/commit.cho", "if bl > 255 ||", "if bl > 256 ||"),
    ("accept empty branch", "src/commit.cho", "if bl == 0 {", "if bl == 7 {"),
    ("effect kind 5 allowed", "src/commit.cho", "if kind > 4 {", "if kind > 5 {"),
    ("effects: allow duplicates", "src/commit.cho", "if c <= 0 {", "if c < 0 {"),
    ("effects: kind ignored", "src/commit.cho", "var c = kind - last_kind;", "var c = 0;"),
    ("effects: target ignored", "src/commit.cho", "c = compare_at(data, cur[0], tl, last_at, last_len);", "c = 1;"),
    ("check ok up to 2", "src/commit.cho", "if int_of(data[cur[0]]) > 1 {", "if int_of(data[cur[0]]) > 2 {"),
    ("nondet tag 3 allowed", "src/commit.cho", "} else if tag != 0 {", "} else if tag > 3 {"),
    ("trailing bytes allowed", "src/commit.cho", "|| cur[0] != len(data) {", "|| false {"),
    ("record limit off by one", "src/l1.cho", "if length > 16777216 {", "if length >= 16777216 {"),
    ("signature length off", "src/l1.cho", "< length + 64 {", "< length + 63 {"),
    ("duplicates allowed", "src/l1.cho", "if is_dup {", "if false {"),
    ("signature unchecked", "src/l1.cho", "} else if crypto_ok(data[8..40], ident, sig) == 0 {", "} else if false {"),
    ("sig over wrong domain", "src/l1.cho", "crypto.sha256_update(sha, nul);\n", ""),
    ("seq may skip ahead", "src/l1.cho", "out[commit.f_seq_lo()] != count_here {", "out[commit.f_seq_lo()] < count_here {"),
    ("seq may repeat", "src/l1.cho", "out[commit.f_seq_lo()] != count_here {", "out[commit.f_seq_lo()] > count_here {"),
    ("seq high half ignored", "src/l1.cho", "if out[commit.f_seq_hi()] != 0 ||", "if false ||"),
    ("root may have 2 parents", "src/l1.cho", "if np == 2 {\n                                rule = commit.parent_count();\n                            } else if np == 1 {", "if np == 1 {"),
    ("fork parent unchecked", "src/l1.cho", "if !known {\n                                    rule = commit.parent_unknown();\n                                }\n                            }\n                        } else if np == 0 {", "if false {\n                                    rule = commit.parent_unknown();\n                                }\n                            }\n                        } else if np == 0 {"),
    ("seq>0 needs no parent", "src/l1.cho", "} else if np == 0 {\n                            rule = commit.parent_count();\n                        } else {", "} else if np == 0 {\n                            rule = 0;\n                        } else {"),
    ("first parent unchecked", "src/l1.cho", "rule = commit.parent_mismatch();", "rule = 0;"),
    ("merge parents may be equal", "src/l1.cho", "if same(enc[pat..pat + 32], enc[pat + 32..pat + 64]) {", "if false {"),
    ("merge parent may be unknown", "src/l1.cho", "                                    if !known {\n                                        rule = commit.parent_unknown();\n                                    }\n                                }\n                            }\n                        }\n\n",
     "                                }\n                            }\n                        }\n\n"),
    ("expected id unchecked", "src/l1.cho", "if rule == 0 && len(expect) == 32 {", "if false {"),
    ("magic unchecked", "src/l1.cho", "} else if !same(data[0..8], \"CHODBLG1\") {", "} else if false {"),
    ("short header accepted", "src/l1.cho", "} else if len(data) < 40 {", "} else if len(data) < 8 {"),
    ("record index off by one", "src/l1.cho", "bad_at = index;", "bad_at = index + 1;"),
    ("commit not counted per branch", "src/l1.cho", "counts = map.put(heap, counts, branch, count_here + 1);", "counts = map.put(heap, counts, branch, commits + 1);"),
    ("tip not updated", "src/l1.cho", "tips = map.put(heap, tips, branch, commits);", "tips = tips;"),
    ("v3: a Const is allowed in a v3 shape", "src/ir.cho", "} else if tag == 1 && mv != 3 {", "} else if tag == 1 {"),
    ("v3: a hole may have type 3", "src/ir.cho", "|| int_of(data[cur[0]]) > 2 {", "|| int_of(data[cur[0]]) > 3 {"),
    ("v3: a hole is allowed in a v2 shape", "src/ir.cho", "} else if tag == 11 && mv == 3 {", "} else if tag == 11 {"),
    ("v3: a payload tag of 2 is accepted", "src/ir.cho", "    if tag != 1 || rest < 33 + 20 {", "    if rest < 33 + 20 {"),
    ("v3: an erased payload may be followed by bytes", "src/ir.cho", "        return rest == 33;", "        return true;"),
    ("v3: bytes may follow the constants", "src/ir.cho", "    if !good || p != len(data) {", "    if !good {"),
    ("v3: the constants need not have the holes' types", "src/ir.cho", "if good && i < nm[2] && nm[3 + i] != vt {", "if false {"),
    ("v3: the constants need not be as many as the holes", "src/ir.cho", "    var same = n == nm[2];", "    var same = true;"),
    ("v3: the hash of the constants is not checked", "src/ir.cho", "    if !same || !matches {", "    if !same {"),
    ("v3: the salt is not in the hash of the constants", "src/ir.cho", "        crypto.sha256_update(sha, data[pat..pat + 16]);", "        crypto.sha256_update(sha, data[pat..pat]);"),
    ("v3: the count is not in the hash of the constants", "src/ir.cho", "        crypto.sha256_update(sha, cnt);", "        crypto.sha256_update(sha, nul);"),
    ("v3: the id leaves out the hash of the constants", "src/ir.cho", "        crypto.sha256_update(sha, data[0..end + 32]);", "        crypto.sha256_update(sha, data[0..end]);"),
    ("v3: a mismatch is a bad encoding", "src/l2.cho", "                            rule = commit.stmt_consts_mismatch();", "                            rule = commit.stmt_bad_encoding();"),
    ("v3: a version 3 store has a bad magic", "src/l2.cho", " && !bytes.equal(stmts[0..8], \"CHODBST3\") {", " {"),
]

CHO += [
    # ---- L2
    ("L2: chain unchecked", "src/l2.cho", "if !token.chain_ok(tk, root) {", "if false {"),
    ("L2: revocation of a prefix ignored", "src/l2.cho", "var k = 1;", "var k = token.blocks(tk);"),
    ("L2: revoked only after since", "src/l2.cho", "th, tl) <= 0 {", "th, tl) < 0 {"),
    ("L2: revoked before since", "src/l2.cho", "th, tl) <= 0 {", "th, tl) >= 0 {"),
    ("L2: tokens magic unchecked", "src/l2.cho", '} else if !bytes.equal(tokens[0..8], "CHODBTK1") {', "} else if false {"),
    ("L2: tokens truncated entry accepted", "src/l2.cho", "if len(tokens) - at - 4 < length {", "if false {"),
    ("L2: revoked magic unchecked", "src/l2.cho", '} else if !bytes.equal(revoked[0..8], "CHODBRV1") {', "} else if false {"),
    ("L2: revoked truncated entry accepted", "src/l2.cho", "if len(revoked) - ra < 104 {", "if false {"),
    ("L2: revocation signature unchecked", "src/l2.cho", "if ed25519.verify(root, msg, revoked[ra + 40..ra + 104]) != 1 {", "if false {"),
    ("L2: revocation domain differs", "src/l2.cho", 'let tag = "cancho-db/revoke/v1";', 'let tag = "cancho-db/revoke/v2";'),
    ("L2: revocation latest wins", "src/l2.cho", "if earlier {", "if true {"),
    ("L2: revocation earliest compare reversed", "src/l2.cho", "commit.be(revoked, oa + 36, 4)) < 0;", "commit.be(revoked, oa + 36, 4)) > 0;"),
    ("L2: token not found is allowed", "src/l2.cho", "if !found {\n                rule = commit.token_missing();", "if false {\n                rule = commit.token_missing();"),
    ("L2: record is off by one", "src/l2.cho", "bad_at = index;\n            }\n            index = index + 1;", "bad_at = index + 1;\n            }\n            index = index + 1;"),
    ("L2: expired checked before revoked", "src/l2.cho", "if is_revoked {\n                        rule = commit.token_revoked();\n                    } else if token.expired(tk, th, tl) {\n                        rule = commit.token_expired();",
     "if token.expired(tk, th, tl) {\n                        rule = commit.token_expired();\n                    } else if is_revoked {\n                        rule = commit.token_revoked();"),
    ("L2: principal checked before expiry", "src/l2.cho", "} else if token.expired(tk, th, tl) {\n                        rule = commit.token_expired();\n                    } else if token.principal_denied(tk, enc[pat..pat + 32]) {\n                        rule = commit.principal_denied();",
     "} else if token.principal_denied(tk, enc[pat..pat + 32]) {\n                        rule = commit.principal_denied();\n                    } else if token.expired(tk, th, tl) {\n                        rule = commit.token_expired();"),
    ("L2: branch checked before principal", "src/l2.cho", "} else if token.principal_denied(tk, enc[pat..pat + 32]) {\n                        rule = commit.principal_denied();\n                    } else if token.scope_denied(tk, enc[bat..bat + out[commit.f_branch_len()]]) {\n                        rule = commit.branch_denied();",
     "} else if token.scope_denied(tk, enc[bat..bat + out[commit.f_branch_len()]]) {\n                        rule = commit.branch_denied();\n                    } else if token.principal_denied(tk, enc[pat..pat + 32]) {\n                        rule = commit.principal_denied();"),
    ("L2: effects checked before branch", "src/l2.cho", "} else if token.scope_denied(tk, enc[bat..bat + out[commit.f_branch_len()]]) {",
     "} else if token.effect_denied(tk, enc, out[commit.f_effects_at()], out[commit.f_effects_n()]) {\n                        rule = commit.effect_denied();\n                    } else if token.scope_denied(tk, enc[bat..bat + out[commit.f_branch_len()]]) {"),
]


CHO += [
    # ---- IR v2 (ir.md section 6)
    ("v2: Select2 accepted in a v1 store", "src/ir.cho", "} else if tag == 6 && mv >= 2 {\n                // Select2", "} else if tag == 6 {\n                // Select2"),
    ("v2: Star accepted in a v1 store", "src/ir.cho", "} else if tag == 6 && mv >= 2 {\n                // Star", "} else if tag == 6 {\n                // Star"),
    ("v2: Unary accepted in a v1 store", "src/ir.cho", "} else if tag == 7 && mv >= 2 {", "} else if tag == 7 {"),
    ("v2: In accepted in a v1 store", "src/ir.cho", "} else if tag == 8 && mv >= 2 {", "} else if tag == 8 {"),
    ("v2: Case accepted in a v1 store", "src/ir.cho", "} else if tag == 9 && mv >= 2 {", "} else if tag == 9 {"),
    ("v2: Cast accepted in a v1 store", "src/ir.cho", "} else if tag == 10 && mv >= 2 {", "} else if tag == 10 {"),
    ("v2: v2 operators accepted in a v1 store", "src/ir.cho", "    if mv >= 2 {\n        return 17;\n    }\n    return 11;", "    return 17;"),
    ("v2: operator 18 accepted", "src/ir.cho", "        return 17;", "        return 18;"),
    ("v2: unary operator 4 accepted", "src/ir.cho", "if int_of(data[cur[0]]) > 3 {", "if int_of(data[cur[0]]) > 4 {"),
    ("v2: In with no members accepted", "src/ir.cho", "if int_of(data[cur[0]]) > 1 || n < 1 {", "if int_of(data[cur[0]]) > 1 {"),
    ("v2: In negated 2 accepted", "src/ir.cho", "if int_of(data[cur[0]]) > 1 || n < 1 {", "if int_of(data[cur[0]]) > 2 || n < 1 {"),
    ("v2: Case with no pairs accepted", "src/ir.cho", "if n < 1 || has_else > 1 {", "if has_else > 1 {"),
    ("v2: Case else flag 2 accepted", "src/ir.cho", "if n < 1 || has_else > 1 {", "if n < 1 || has_else > 2 {"),
    ("v2: a Case else is not owed", "src/ir.cho", "pending = pending + 2 * n + has_else;", "pending = pending + 2 * n;"),
    ("v2: a Case pair owes one", "src/ir.cho", "pending = pending + 2 * n + has_else;", "pending = pending + n + has_else;"),
    ("v2: an In owes no members", "src/ir.cho", "pending = pending + 1 + n;", "pending = pending + 1;"),
    ("v2: a Cast operand is not owed", "src/ir.cho", "} else {\n                    pending = pending + 1;\n                }\n            } else {", "} else {\n                    pending = pending + 0;\n                }\n            } else {"),
    ("v2: distinct 2 accepted", "src/ir.cho", "if int_of(data[cur[0]]) > 1 {\n                        good = false;\n                    }\n                    cur[0] = cur[0] + 1;\n                }\n                if good {\n                    let ni", "if int_of(data[cur[0]]) > 2 {\n                        good = false;\n                    }\n                    cur[0] = cur[0] + 1;\n                }\n                if good {\n                    let ni"),
    ("v2: a Select2 without from accepted", "src/ir.cho", "                    if nf < 1 {\n                        good = false;\n                    }", "                    if nf < 0 {\n                        good = false;\n                    }"),
    ("v2: the first from may be a join", "src/ir.cho", "if kind > 2 || fi == 0 && kind != 0 || flag > 1 || flag != joined {", "if kind > 2 || flag > 1 || flag != joined {"),
    ("v2: join kind 3 accepted", "src/ir.cho", "if kind > 2 || fi == 0 && kind != 0 || flag > 1 || flag != joined {", "if kind > 3 || fi == 0 && kind != 0 || flag > 1 || flag != joined {"),
    ("v2: a join needs no on", "src/ir.cho", "if kind > 2 || fi == 0 && kind != 0 || flag > 1 || flag != joined {", "if kind > 2 || fi == 0 && kind != 0 || flag > 1 {"),
    ("v2: a comma may have an on", "src/ir.cho", "|| flag > 1 || flag != joined {", "|| flag > 1 || (joined == 1 && flag != 1) {"),
    ("v2: order direction 2 accepted", "src/ir.cho", "if int_of(data[cur[0]]) > 1 || int_of(data[cur[0] + 1]) > 2 {", "if int_of(data[cur[0]]) > 2 || int_of(data[cur[0] + 1]) > 2 {"),
    ("v2: order nulls 3 accepted", "src/ir.cho", "if int_of(data[cur[0]]) > 1 || int_of(data[cur[0] + 1]) > 2 {", "if int_of(data[cur[0]]) > 1 || int_of(data[cur[0] + 1]) > 3 {"),
    ("v2: the from table is not a read", "src/ir.cho", "                        } else {\n                            m = add(heap, m, 0, data, nm[0], nm[1], false, 0, 0);\n                            if !commit.have(data, cur, 2) {", "                        } else {\n                            if !commit.have(data, cur, 2) {"),
    ("v2: a join condition is not parsed", "src/ir.cho", "                                } else if flag == 1 {\n                                    let (grown, ok) = expr(heap, m, data, cur, nm, true, mv);\n                                    m = grown;\n                                    good = ok;\n                                }", "                                } else if flag == 1 {\n                                    good = false;\n                                }"),
    # ---- statement IR (ir.md)
    ("IR: select forgets the table read", "src/ir.cho", "                        } else {\n                            m = add(heap, m, 0, data, nm[0], nm[1], false, 0, 0);\n                        }\n                        i = i + 1;", "                        } else {\n                            m = m;\n                        }\n                        i = i + 1;"),
    ("IR: column read forgets the column", "src/ir.cho", "m = add(heap, m, 0, data, t_at, t_len, true, nm[0], nm[1]);", "m = add(heap, m, 0, data, t_at, t_len, false, 0, 0);"),
    ("IR: column read forgets the table", "src/ir.cho", "data, t_at, t_len, true, nm[0], nm[1]);", "data, nm[0], nm[1], false, 0, 0);"),
    ("IR: columns are not reads", "src/ir.cho", "m = add(heap, m, 0, data, t_at, t_len, true, nm[0], nm[1]);", "m = m;"),
    ("IR: insert forgets the write", "src/ir.cho", "m = add(heap, m, 1, data, nm[0], nm[1], false, 0, 0);\n                    let ncols", "let ncols"),
    ("IR: update forgets the write", "src/ir.cho", "m = add(heap, m, 1, data, nm[0], nm[1], false, 0, 0);\n                    let nsets", "let nsets"),
    ("IR: delete forgets the write", "src/ir.cho", "m = add(heap, m, 1, data, nm[0], nm[1], false, 0, 0);\n                    let (grown, ok) = opt", "let (grown, ok) = opt"),
    ("IR: ddl is a write", "src/ir.cho", "m = add(heap, m, 2, data, nm[0], nm[1], false, 0, 0);", "m = add(heap, m, 1, data, nm[0], nm[1], false, 0, 0);"),
    ("IR: call statement forgets the call", "src/ir.cho", "m = add(heap, m, 3, data, nm[0], nm[1], false, 0, 0);\n                    let na", "let na"),
    ("IR: call expression forgets the call", "src/ir.cho", "m = add(heap, m, 3, data, nm[0], nm[1], false, 0, 0);\n                    if !commit.have(data, cur, 4)", "if !commit.have(data, cur, 4)"),
    ("IR: nondet forgets the source", "src/ir.cho", "m = add(heap, m, 4, data, nm[0], nm[1], false, 0, 0);", "m = m;"),
    ("IR: dots allowed in names", "src/ir.cho", "if int_of(data[cur[0] + i]) == '.' {", "if false {"),
    ("IR: empty names allowed", "src/ir.cho", "if l == 0 || !commit.have(data, cur, l) {", "if !commit.have(data, cur, l) {"),
    ("IR: column reference allowed in VALUES", "src/ir.cho", "if !allow_col || !name(data, cur, nm, true) {", "if !name(data, cur, nm, true) {"),
    ("IR: insert row length unchecked", "src/ir.cho", "if rc != ncols {", "if false {"),
    ("IR: select without from allowed", "src/ir.cho", "if nt < 1 {", "if nt < 0 {"),
    ("IR: update without sets allowed", "src/ir.cho", "if nsets < 1 {", "if nsets < 0 {"),
    ("IR: ddl kind 5 allowed", "src/ir.cho", "if int_of(data[cur[0]]) > 4 {", "if int_of(data[cur[0]]) > 5 {"),
    ("IR: operator 12 allowed in a v1 store", "src/ir.cho", "        return 17;\n    }\n    return 11;", "        return 17;\n    }\n    return 12;"),
    ("IR: value tag 3 allowed", "src/ir.cho", "} else if vt != 0 {\n                        good = false;", "} else if vt != 0 {\n                        good = good;"),
    ("IR: optional flag 2 allowed", "src/ir.cho", "return (set, flag == 0);", "return (set, true);"),
    ("IR: unknown expression tag allowed", "src/ir.cho", "            } else {\n                good = false;\n            }\n            // every node", "            } else {\n                good = good;\n            }\n            // every node"),
    ("IR: an operator owes one operand", "src/ir.cho", "pending = pending + 2;", "pending = pending + 1;"),
    ("IR: a call owes no operands", "src/ir.cho", "pending = pending + commit.be(data, cur[0], 4);", "pending = pending + 0;"),
    ("IR: trailing bytes allowed", "src/ir.cho", "if good && cur[0] != len(data) {", "if false {"),
    ("IR: statement id without domain", "src/ir.cho", '        crypto.sha256_update(sha, "cancho-db/stmt/v1");\n', ""),
    ("IR: recorded may be smaller", "src/ir.cho", "var same = size == ne;", "var same = size >= ne;"),
    ("IR: inferred elements not compared", "src/ir.cho", "if !found {\n                    same = false;\n                }", "if false {\n                    same = false;\n                }"),
    ("IR: missing statement ignored", "src/ir.cho", "if off < 0 {\n            verdict = 1;", "if off < 0 {\n            verdict = 0;"),
    ("IR: only the first statement counts", "src/ir.cho", "while i < n && verdict == 0 {", "while i < 1 && verdict == 0 {"),
    ("IR: effects judged before the statements", "src/l2.cho", "if ircode == 1 {\n                            rule = commit.stmt_missing();\n                        } else if ircode == 2 {\n                            rule = commit.effects_mismatch();\n                        } else if token.effect_denied(tk, enc, out[commit.f_effects_at()], out[commit.f_effects_n()]) {\n                            rule = commit.effect_denied();\n                        }",
     "if token.effect_denied(tk, enc, out[commit.f_effects_at()], out[commit.f_effects_n()]) {\n                            rule = commit.effect_denied();\n                        } else if ircode == 1 {\n                            rule = commit.stmt_missing();\n                        } else if ircode == 2 {\n                            rule = commit.effects_mismatch();\n                        }"),
    ("IR: mismatch reported as missing", "src/l2.cho", "rule = commit.effects_mismatch();", "rule = commit.stmt_missing();"),
    ("IR: stmts magic unchecked", "src/l2.cho", '} else if !bytes.equal(stmts[0..8], "CHODBST1") && !bytes.equal(stmts[0..8], "CHODBST2") && !bytes.equal(stmts[0..8], "CHODBST3") {', "} else if false {"),
    ("IR: stmts truncated entry accepted", "src/l2.cho", "if len(stmts) - sat - 4 < length {", "if false {"),
    ("IR: stmts malformed entry accepted", "src/l2.cho", "if !well_formed {", "if false {"),
    ("IR: stmts record index off by one", "src/l2.cho", "bad_at = sidx;", "bad_at = sidx + 1;"),
    ("IR: statements not checked without a token match", "src/l2.cho", "if has_stmts {\n                            borrow sstore", "if false {\n                            borrow sstore"),
]

LOGIN = [
    # ---- the proxy's front door (src/login.cho, tests/login_test.cho)
    ("login: startup length below 8 accepted", "src/login.cho", "if n < 8 || n > 10000 {", "if n < 7 || n > 10000 {"),
    ("login: startup length above 10000 accepted", "src/login.cho", "if n < 8 || n > 10000 {", "if n < 8 {"),
    ("login: startup length limit off by one", "src/login.cho", "if n < 8 || n > 10000 {", "if n < 8 || n > 10001 {"),
    ("login: cancel request of any length", "src/login.cho", "if len(msg) == 12 {", "if len(msg) >= 8 {"),
    ("login: ssl request with a tail", "src/login.cho", "if len(msg) == 4 {\n            return kind_ssl();", "if len(msg) >= 4 {\n            return kind_ssl();"),
    ("login: any protocol 3.x accepted", "src/login.cho", "if code != 196608 {", "if code / 65536 != 3 {"),
    ("login: bytes after the terminator accepted", "src/login.cho", "if p != len(msg) - 1 {", "if false {"),
    ("login: duplicate parameters accepted", "src/login.cho", "if out[slot] >= 0 {", "if false {"),
    ("login: empty user accepted", "src/login.cho", "if out[0] < 0 || out[1] == 0 {", "if out[0] < 0 {"),
    ("login: empty database is not the user", "src/login.cho", "if out[2] < 0 || out[3] == 0 {", "if out[2] < 0 {"),
    ("login: base64 of 1 mod 4 accepted", "src/login.cho", "if n % 4 == 1 {", "if false {"),
    ("login: base64 leftover bits ignored", "src/login.cho", "if acc != 0 {\n        return 0 - 1;", "if false {\n        return 0 - 1;"),
    ("login: base64 padding accepted", "src/login.cho", "if c == '_' {\n        return 63;\n    }\n    return 0 - 1;", "if c == '_' {\n        return 63;\n    }\n    if c == '=' {\n        return 0;\n    }\n    return 0 - 1;"),
    ("login: base64 plus and slash accepted", "src/login.cho", "if c == '-' {\n        return 62;", "if c == '+' {\n        return 62;\n    }\n    if c == '-' {\n        return 62;"),
    ("login: signature unchecked", "src/login.cho", "    if !token.decode(tk, 0, 4) {\n        return login_bad_token();\n    }\n    if !token.chain_ok(tk, root) {", "    if !token.decode(tk, 0, 4) {\n        return login_bad_token();\n    }\n    if false {"),
    ("login: possession unchecked", "src/login.cho", "if !proved {", "if false {"),
    ("login: expiry unchecked", "src/login.cho", "if token.expired(tk, now_hi, now_lo) {", "if false {"),
    ("login: branch equality unchecked", "src/login.cho", "if !bytes.equal(database, branch) || token.scope_denied(tk, database) {", "if token.scope_denied(tk, database) {"),
    ("login: token pattern unchecked", "src/login.cho", "if !bytes.equal(database, branch) || token.scope_denied(tk, database) {", "if !bytes.equal(database, branch) {"),
    ("login: principal conflict unchecked", "src/login.cho", "if conflict != 0 {", "if false {"),
    ("login: expiry before possession", "src/login.cho", "    var proved = false;", "    if token.expired(tk, now_hi, now_lo) {\n        return login_expired();\n    }\n    var proved = false;"),
    ("login: branch before expiry", "src/login.cho", "    if token.expired(tk, now_hi, now_lo) {\n        return login_expired();\n    }\n    if !bytes.equal(database, branch)", "    if !bytes.equal(database, branch) || token.scope_denied(tk, database) {\n        return login_branch_denied();\n    }\n    if token.expired(tk, now_hi, now_lo) {\n        return login_expired();\n    }\n    if !bytes.equal(database, branch)"),
    ("login: authentication request code", "src/login.cho", "put32(buf, 5, 3);", "put32(buf, 5, 5);"),
    ("login: ready for query length", "src/login.cho", "put32(buf, 1, 5);", "put32(buf, 1, 6);"),
    ("login: error length counts the type byte", "src/login.cho", "put32(buf, 1, total - 1);", "put32(buf, 1, total);"),
    ("login: error has no V field", "src/login.cho", "buf[at] = byte_of('V');", "buf[at] = byte_of('v');"),
    ("login: error message not cut", "src/login.cho", "if mlen > room {", "if false {"),
    ("login: error written into a buffer too small", "src/login.cho", "if len(buf) < fixed {", "if len(buf) < 0 {"),
    ("login: 127.x is not all loopback", "src/login.cho", "return addr.word(who, 3) / 16777216 == 127;", "return addr.word(who, 3) == 2130706433;"),
    ("login: 126.x is loopback", "src/login.cho", "return addr.word(who, 3) / 16777216 == 127;", "return addr.word(who, 3) / 16777216 >= 126 && addr.word(who, 3) / 16777216 <= 127;"),
    ("login: 128.x is loopback", "src/login.cho", "return addr.word(who, 3) / 16777216 == 127;", "return addr.word(who, 3) / 16777216 >= 127 && addr.word(who, 3) / 16777216 <= 128;"),
    ("login: every IPv4 is loopback", "src/login.cho", "return addr.word(who, 3) / 16777216 == 127;", "return true;"),
    ("login: ::1 is not loopback", "src/login.cho", "&& addr.word(who, 3) == 1;", "&& addr.word(who, 3) == 2;"),
    ("login: any ::x is loopback", "src/login.cho", "&& addr.word(who, 3) == 1;", "&& addr.word(who, 3) >= 1;"),
    ("login: the first IPv6 word ignored", "src/login.cho", "return addr.word(who, 0) == 0 && addr.word(who, 1) == 0", "return addr.word(who, 1) == 0"),
    ("login: the third IPv6 word ignored", "src/login.cho", "&& addr.word(who, 2) == 0 && addr.word(who, 3) == 1;", "&& addr.word(who, 3) == 1;"),
    ("login: refusal tag changed", "src/login.cho", 'return "login-bad-proof";', 'return "login-bad-proofs";'),
    ("login: branch denied is not 3D000", "src/login.cho", 'return "3D000";', 'return "28P01";'),
]

PROXY = [
    # a token that expires while its client is connected (docs/m1-proxy.md D13)
    ("expiry: a message is run for a token that expired", "proxy/proxy.cho", "                if commitpath.lapsed(core, k) {", "                if false {"),
    ("expiry: a statement running when its token expires is committed", "src/commitpath.cho", "    if lapsed(core, k) {", "    if false {"),
    ("expiry: the transaction it had open stays open in PostgreSQL", "src/shared.cho", "    if st[stride() * k] == 3 && st[stride() * peer] == 3 {\n        shut(tab, core, peer);", "    if false {\n        shut(tab, core, peer);"),
    # ---- the event loop (proxy/proxy.cho), judged by tests/proxy_e2e.py against a real PostgreSQL
    ("proxy: the signing key is not required", "proxy/proxy.cho", "    if !keyed {\n", "    if false {\n"),
    ("proxy: a write is not prepared first", "src/commitpath.cho", "            if step == 0 && wrote {\n                step = upstream_exec(", "            if false {\n                step = upstream_exec("),
    ("proxy: a read is prepared too", "src/commitpath.cho", "if kind >= 1 && kind <= 3 {", "if kind >= 0 && kind <= 3 {"),
    ("proxy: every connection commits on the first branch", "src/commitpath.cho", "        let bx = st[p + 23];", "        let bx = 0;"),
    ("proxy: login does not remember the connection's branch", "proxy/proxy.cho", "                                    st[p + 23] = which;", "                                    st[p + 23] = 0;"),
    ("proxy: a database that is no branch of the log is let in", "proxy/proxy.cho", "                                    rule = login.login_branch_denied();\n                                }", "                                    rule = login.login_ok();\n                                }"),
    # ---- the fork (M2c-2), judged by tests/fork_e2e.py
    ("fork: the new branch's first commit has the source's seq", "src/commitpath.cho", "            seqno = 0;", "            seqno = seqno;"),
    ("fork: the commit is on the source branch", "src/commitpath.cho", "            branch = fk[34..34 + int_of(fk[33])];", "            branch = branch;"),
    ("fork: a source that moved is not noticed", "src/commitpath.cho", "            if moved {\n                fcode = 4;", "            if false {\n                fcode = 4;"),
    ("fork: the new branch is not entered in the table", "src/commitpath.cho", "                        chain[0] = chain[0] + 1;", "                        chain[0] = chain[0] + 0;"),
    ("fork: the new branch's tip is the source's", "src/commitpath.cho", "let ntip = contents(core.store.tip)[64 * nb..64 * nb + 64];", "let ntip = contents(core.store.tip)[64 * bx..64 * bx + 64];"),
    ("fork: the token's branch pattern is not checked", "src/forkpath.cho", "    if token.scope_denied(", "    if false && token.scope_denied("),
    ("fork: a fork inside a transaction is let through", "src/forkpath.cho", "    if ts != 0 {\n        return refuse(tab, core, k, ts, \"25001\", \"fork-in-transaction\"", "    if false {\n        return refuse(tab, core, k, ts, \"25001\", \"fork-in-transaction\""),
    ("fork: a taken name is let through", "src/forkpath.cho", "    if tk == 1 {", "    if tk == 9 {"),
    ("fork: the name is not validated", "src/fork.cho", "    if !upstream.branch_name_ok(sql[start..start + nl]) {", "    if false {"),
    ("fork: a branch is always forked from the first", "src/fork.cho", "    if src_is_first {", "    if true {"),
    ("fork: a fork is not recognised", "src/forkpath.cho", "    if nstmts != 1 ||", "    if nstmts != 7 ||"),
    ("fork: the extended protocol runs a fork", "src/extended.cho", "} else if vd[6] == 0 && forkpath.is_fork(vd[7], effs[0..vd[9]]) {", "} else if false {"),
    ("fork: a new client's token is taken for stored", "proxy/proxy.cho", "                                contents(core.acci)[8 * k + 4] = 0;", "                                contents(core.acci)[8 * k + 4] = contents(core.acci)[8 * k + 4];"),
    ("fork: the branch's snapshot is the first's", "src/catalog.cho", "                if bx == 0 {\n                    var qi = 0;", "                if true {\n                    var qi = 0;"),
    ("fork: the upstream connection has no search_path", "proxy/proxy.cho", "                    if st[p + 23] > 0 {\n                        // a branch other than the first lives", "                    if false {\n                        // a branch other than the first lives"),
    # ---- AS OF (M2d-3), judged by tests/asof_e2e.py
    ("asof: the delta rows are stamped without their place in the log", "src/commitpath.cho", "\"'::bytea, ord = \");", "\"'::bytea, ord = 0 * \");"),
    ("asof: the mark has the wrong place in the log", "src/commitpath.cho", "at = build.put_bytes(q, at, \"', \");\n                at = dec_sql(q, at, chain[2]);", "at = build.put_bytes(q, at, \"', \");\n                at = dec_sql(q, at, chain[2] + 1);"),
    ("asof: a fork's mark is in the first branch's schema", "src/commitpath.cho", "                if forking || bx > 0 {\n                    at = build.put_bytes(q, at, \"cdb_b_\");", "                if false {\n                    at = build.put_bytes(q, at, \"cdb_b_\");"),
    ("merge: the second parent is the target's own tip", 'src/commitpath.cho', 'mp[32 + q4] = contents(core.store.tip)[64 * src + q4];', 'mp[32 + q4] = contents(core.store.tip)[64 * bx + q4];'),
    ('merge: the state ignores the second parent', 'src/commitpath.cho', '            state.state(2, ms[0..64], chg, stt);', '            state.state(1, ms[0..32], chg, stt);'),
    ('merge: a source that moved is not noticed', 'src/commitpath.cho', 'if mp[q5] != fk[q5] || mp[32 + q5] != fk[80 + q5] {', 'if mp[q5] != fk[q5] {'),
    ('merge: a target that moved is not noticed', 'src/commitpath.cho', 'if mp[q5] != fk[q5] || mp[32 + q5] != fk[80 + q5] {', 'if mp[32 + q5] != fk[80 + q5] {'),
    ("merge: the base is the target's tip", 'src/forkpath.cho', '    let base = merge_base(core, tx[bx], tx[src]);', '    let base = tx[bx];'),
    ('merge: the walk stops at the first commit', 'src/forkpath.cho', '        if v == 3 {\n            return i;', '        if v == 3 {\n            return 0;'),
    ('merge: any token may merge', 'src/forkpath.cho', '    if !may_write_all(snap,', '    if false && !may_write_all(snap,'),
    ('merge: a branch may be merged into itself', 'src/forkpath.cho', '    if src == bx {', '    if false {'),
    ('merge: the extended protocol runs a merge', 'src/extended.cho', '} else if vd[6] == 0 && forkpath.is_merge(vd[7], effs[0..vd[9]]) {', '} else if false {'),
    ('merge: a merge is not recognised', 'src/forkpath.cho', '    return is_call(nstmts, effs, "cancho_merge");', '    return is_call(nstmts, effs, "cancho_merg");'),
    ("merge: a merge commit's second parent is not in the graph", 'src/commitpath.cho', 'contents(core.store.cg)[2 * gi + 1] = gp1;', 'contents(core.store.cg)[2 * gi + 1] = 0 - 1;'),
    ("merge: a commit's branch is not in the graph", 'src/commitpath.cho', 'contents(core.store.cbr)[gi] = byte_of(nb);', 'contents(core.store.cbr)[gi] = byte_of(0);'),
    ("merge: a branch's last commit is not in the graph", 'src/commitpath.cho', '                    txs[nb] = gi;', '                    txs[nb] = txs[nb];'),
    ("merge: the source's schema is the first branch's", 'src/forkpath.cho', 'contents(core.rend), tn, bx == 0, sn, src == 0, bn, bb == 0, base);', 'contents(core.rend), tn, bx == 0, sn, true, bn, bb == 0, base);'),
    ("proxy: the chain does not advance", "src/commitpath.cho", "chain[4 + 3 * nb + 1] = chain[4 + 3 * nb + 1] + 1;", "chain[4 + 3 * nb + 1] = chain[4 + 3 * nb + 1];"),
    ("proxy: the tip is not remembered", "src/commitpath.cho", "                        ntip[j] = ident[j];", "                        ntip[j] = ntip[j];"),
    ("proxy: the token is never stored", "src/commitpath.cho", "            if ai[8 * k + 4] == 0 {\n                tl = build.store_record(tr, 0, tk);", "            if false {\n                tl = build.store_record(tr, 0, tk);"),
    ("proxy: the statements are not recorded", "src/commitpath.cho", "irat = np;\n                                build.put_bytes(acc[base..base + 2048]", "irat = irat + 0;\n                                build.put_bytes(acc[base..base + 2048]"),
    ("proxy: the effects are not recorded", "src/commitpath.cho", "build.put_bytes(acc[base + shared.acc_effs_at()..base + shared.acc_snap_at()], ai[8 * k + 2], effs);", "ai[8 * k + 2] = ai[8 * k + 2] + 0;"),
    ("proxy: the schema is not the transaction's own", "src/commitpath.cho", "crypto.sha256(snapshot, acc[k * shared.acc_stride() + shared.acc_snap_at()..k * shared.acc_stride() + shared.acc_snap_at() + 32]);", "crypto.sha256(\"\", acc[k * shared.acc_stride() + shared.acc_snap_at()..k * shared.acc_stride() + shared.acc_snap_at() + 32]);"),
    ("proxy: recovery rolls back what the log has", "src/catalog.cho", "                    if held == 1 {\n                        at = build.put_bytes(sql, 0, \"COMMIT PREPARED '\");", "                    if held == 0 {\n                        at = build.put_bytes(sql, 0, \"COMMIT PREPARED '\");"),
    ("proxy: recovery tries other databases' transactions", "src/catalog.cho", " and database = current_database() order by prepared", " order by prepared"),
    ("proxy: recovery commits what the log lacks", "src/catalog.cho", "    if want < 0 {\n        return 0 - 1;\n    }\n    return found;", "    if want < 0 {\n        return 0 - 1;\n    }\n    return 1;"),
    ("proxy: recovery settles nothing", "src/catalog.cho", "    if status == 0 {\n        region g {", "    if false {\n        region g {"),
    ("proxy: a log failure leaves the transaction prepared", "src/commitpath.cho", "                        upstream_exec(tab, core, b, q[0..gid_sql(q, \"ROLLBACK PREPARED '\", ident)]);", "                        step = 0;"),
    ("proxy: a commit's id is not in the recovery table", "src/commitpath.cho", "                    chain[2] = chain[2] + 1;", "                    chain[2] = chain[2] + 0;"),
    ("proxy: now() is not recorded", "src/commitpath.cho", "            nd[0] = byte_of(1);\n            build.put_be(nd, 1, nowv, 8);\n            nds = 1;", "            nds = 0;"),
    ("proxy: now() is the proxy's clock, not the transaction's", "src/commitpath.cho", "            build.put_be(nd, 1, nowv, 8);", "            build.put_be(nd, 1, contents(core.aux)[1] * 1000, 8);"),
    ("proxy: a transaction without now() records one", "src/commitpath.cho", "    if ai[8 * k + 6] == 1 {\n        let nr", "    if true {\n        let nr"),
    ("proxy: now() is not noted when added", "src/commitpath.cho", "        ai[8 * k + 6] = 1;\n    }\n    return 0;", "        ai[8 * k + 6] = 0;\n    }\n    return 0;"),
    ("proxy: the statements of a transaction are not limited", "src/commitpath.cho", "    if ai[8 * k] + n > shared.acc_stmts() ||", "    if false ||"),
    ("proxy: rows stream past a held tag", "proxy/proxy.cho", "                    if st[q + 21] == 1 && st[cp + 18] > 0 {\n                        // anything that follows", "                    if false {\n                        // anything that follows"),
    ("proxy: an older held tag is kept, not released", "proxy/proxy.cho", "                            if st[cp + 18] > 0 {\n                                if !shared.send(", "                            if false {\n                                if !shared.send("),
    ("proxy: non-loopback clients are served", "proxy/proxy.cho", "if !is_loopback(ct, a) {", "if false {"),
    ("proxy: the token is not checked", "proxy/proxy.cho", "if rule != login.login_ok() {", "if false {"),
    ("proxy: a silent client is never closed", "proxy/proxy.cho", "now - st[p + 11] > shared.hello_ms()", "false"),
    ("proxy: a silent upstream is waited for a minute", "src/shared.cho", "fn login_ms() -> [] int {\n    return 5000;", "fn login_ms() -> [] int {\n    return 60000;"),
    ("proxy: the upstream's bytes lose the last one", "proxy/proxy.cho", "            if !shared.send(tab, core, client, rb[pos..pos + n]) {", "            if !shared.send(tab, core, client, rb[pos..pos + n - 1]) {"),
    ("proxy: the signing key's public half is not derived", "src/shared.cho", "ed25519.public_key_from_seed(seed, contents(sw)[32..64]);", "contents(sw)[32] = byte_of(0);"),
    # ---- the row-delta capture (M2b-2a), judged by tests/proxy_e2e.py
    ("proxy: the capture is not installed", "src/catalog.cho", "    while i < capture_sql.count() {", "    while i < 0 {"),
    ("proxy: a keyless table does not stop the start", "src/catalog.cho", "    if commitpath.first_text_at(contents(core.snapin)) >= 0 {\n        return 1;", "    if false {\n        return 1;"),
    ("proxy: the tables already there are not tracked", "src/catalog.cho", '"select cdb.track_all()"', '"select 1"'),
    # ---- changes and state in the commit (M2b-2b), judged by tests/changes_e2e.py
    ("chg: the facts are not asked for", "src/commitpath.cho", 'let fr = upstream_exec(tab, core, b, q[0..fqn]);', 'let fr = upstream_exec(tab, core, b, "select \'\'");'),
    ("chg: state ignores the parent's state", "src/commitpath.cho", "state.state(np, tip[32..32 + 32 * np], chg, stt);", "state.state(0, tip[32..32], chg, stt);"),
    ("chg: the tip does not keep the state", "src/commitpath.cho", "tip[32 + j] = stt[j];", "tip[32 + j] = byte_of(0);"),
    ("chg: the delta rows are not stamped with the commit", "src/commitpath.cho", "step = upstream_exec(tab, core, b, q[0..dn]);", "step = 0;"),
    ("chg: the bound on facts is not asked", "src/commitpath.cho", "length(f) > 200000 then", "length(f) > 20000000 then"),
    ("chg: a restart does not read the tip's state", "src/store.cho", "tip[64 * found + 32 + j] = enc[out[commit.f_state_at()] + j];", "tip[64 * found + 32 + j] = byte_of(0);"),
    ("proxy: SSLRequest is not answered N", "proxy/proxy.cho", "let no = alloc_slice[r](1, byte_of('N'));", "let no = alloc_slice[r](1, byte_of('S'));"),
    ("proxy: the client's application_name is dropped", "proxy/proxy.cho", "if st[p + 8] >= 0 && at + st[p + 9] + 4 < 1000 {", "if false {"),
    ("proxy: the upstream role is the client's", "src/upstream.cho", "\n    at = put_cstr(msg, at, cfg[32 + ci[2]..32 + ci[2] + ci[3]]);", "\n    at = put_cstr(msg, at, cfg[32 + ci[4]..32 + ci[4] + ci[5]]);"),
    ("proxy: a refused login still opens the upstream", "proxy/proxy.cho", "shared.refuse(tab, core, k, \"FATAL\", login.sqlstate(rule), login.rule_name(rule), \"the capability token was refused\");", "st[p] = 5;"),
    ("proxy: protocol versions are not checked", "proxy/proxy.cho", "} else if kind == login.err_version() {", "} else if false {"),
    # ---- the query path (P1d-2)
    ("proxy: the rendering is not what is sent", "proxy/proxy.cho", "run_query(tw, core, k, rl);", "run_query(tw, core, k, 0);"),
    ("proxy: a refused query is sent upstream anyway", "proxy/proxy.cho", "                if verdict != 0 {\n                    refused_query(tw, core, k, vd);", "                if false {\n                    refused_query(tw, core, k, vd);"),
    ("proxy: a Parse message is a protocol violation", "proxy/proxy.cho", "} else if ty == 'P' || ty == 'B' ||", "} else if ty == 'B' ||"),
    ("ext: messages after an unsupported message are answered too", "proxy/proxy.cho", "                        st[p + 15] = 1;\n                    }\n                    shared.consume(core, k, ln + 1);", "                        st[p + 15] = 0;\n                    }\n                    shared.consume(core, k, ln + 1);"),
    ("proxy: Sync after a refusal is not answered", "src/extended.cho", "            let n = login.ready_for_query(z, status);\n            shared.send(tab, core, k, z[0..n]);", "            let n = login.ready_for_query(z, status);"),
    # ---- transactions (P2a)
    ("proxy: an autocommit statement is not wrapped in a transaction", "proxy/proxy.cho", "    if ts == 0 {\n        let r = commitpath.upstream_exec(tab, core, b, \"BEGIN\");\n        if r != 0 {\n            shared.answer_error(tab, core, k, 73, \"08006\", \"upstream-unavailable\", \"the database could not begin a transaction\");\n            return 0;\n        }\n        st[shared.stride() * b + 21] = 1;", "    if false {\n        let r = commitpath.upstream_exec(tab, core, b, \"BEGIN\");\n        if r != 0 {\n            shared.answer_error(tab, core, k, 73, \"08006\", \"upstream-unavailable\", \"the database could not begin a transaction\");\n            return 0;\n        }\n        st[shared.stride() * b + 21] = 1;"),
    ("proxy: CommandComplete is not held in autocommit", "proxy/proxy.cho", "                        if ty == 'C' && st[q + 21] == 1 {", "                        if false {"),
    ("proxy: a failed autocommit statement is committed", "proxy/proxy.cho", "    if failed {\n        r = commitpath.upstream_exec(tab, core, k, \"ROLLBACK\");", "    if false {\n        r = commitpath.upstream_exec(tab, core, k, \"ROLLBACK\");"),
    ("proxy: the server's E status does not fail the client's transaction", "proxy/proxy.cho", "                                } else {\n                                    st[cp + 16] = 2;\n                                }", "                                } else {\n                                    st[cp + 16] = 1;\n                                }"),
    ("proxy: a refused statement leaves the transaction open", "proxy/proxy.cho", "        commitpath.upstream_exec(tab, core, st[p + 1], \"ROLLBACK\");\n        commitpath.reset(core, k);\n        st[p + 16] = 2;", "        commitpath.upstream_exec(tab, core, st[p + 1], \"ROLLBACK\");\n        commitpath.reset(core, k);\n        st[p + 16] = 1;"),
    ("proxy: COMMIT does not commit", "proxy/proxy.cho", "    let committing = kind == 2 && ts == 1;", "    let committing = false;"),
    ("proxy: a statement runs in a failed transaction", "proxy/proxy.cho", "    if ts == 2 {\n        shared.answer_error(tab, core, k, 'E', \"25P02\"", "    if false {\n        shared.answer_error(tab, core, k, 'E', \"25P02\""),
    ("proxy: queries are served while a statement is in flight", "proxy/proxy.cho", " && st[shared.stride() * k + 17] == 0 {", " {"),
    ("proxy: BEGIN inside a transaction is forgiven", "proxy/proxy.cho", "        } else if ts == 1 {\n            shared.answer_error(tab, core, k, 'T', \"25001\"", "        } else if ts == 3 {\n            shared.answer_error(tab, core, k, 'T', \"25001\""),
    ("proxy: a refusal does not say ReadyForQuery", "src/shared.cho", "        n = n + login.ready_for_query(buf[n..640], status);", "        n = n + 0;"),
    # ---- cancho_erase (E4a), judged by tests/erase_e2e.py
    ("erase: the table the token may write is not checked", "src/forkpath.cho", "            if token.effect_denied(contents(core.tokb)[k * shared.token_max()..k * shared.token_max() + st[p + 12]], enc, 0, 1) {", "            if false {"),
    ("erase: the statement record keeps the key", "proxy/proxy.cho", "effs[0..vd[9]], forkpath.is_erase(vd[7], effs[0..vd[9]]));", "effs[0..vd[9]], false);"),
    ("erase: allowed inside a transaction block", "src/forkpath.cho", "    if ts != 0 {\n        return refuse(tab, core, k, ts, \"25001\", \"erase-in-transaction\"", "    if false {\n        return refuse(tab, core, k, ts, \"25001\", \"erase-in-transaction\""),
    ("erase: a backslash is allowed in the key", "src/erase.cho", "if c == '\\'' || c == '\\\\' || c < 32 {", "if c == '\\'' || c < 32 {"),
    ("erase: a table may start with a digit", "src/erase.cho", "digit && i > 0", "digit"),
    ("erase: the key need not start with a bracket", "src/erase.cho", " || int_of(key[0]) != '[' || ", " || "),
    ("erase: the key need not end with a bracket", "src/erase.cho", " || int_of(key[len(key) - 1]) != ']' {", " {"),
    ("erase: the call is run outside the erase path (the guard's rendering is sent)", "proxy/proxy.cho", "                    } else if forkpath.is_erase(vd[7], effs[0..vd[9]]) {\n                        rl = forkpath.start_erase(tw, core, k, ts, sql);\n", "                    } else if false {\n                        rl = forkpath.start_erase(tw, core, k, ts, sql);\n"),
    ("erase: the statement store is not rewritten", "proxy/proxy.cho", "    let r = shared.store_erase(heap, core.store, contents(core.ern)[0..ei[0]]);", "    let r = shared.store_erase(heap, core.store, contents(core.ern)[0..0]);"),
    ("erase: an erase that did not commit still rewrites the store", "proxy/proxy.cho", "erase_ok = !failed && r == 0 && contents(core.store.chain)[2] > contents(core.erni)[1];", "erase_ok = r == 0;"),
    ("erase: the needles keep the opening quote", "src/erase.cho", "out[w + 2 + j] = key[i + 1 + j];", "out[w + 2 + j] = key[i + j];"),
    ("erase: the needles leave out the text values", "src/erase.cho", "if e < len(key) && e > i + 1 && w + 2 + (e - i - 1) <= len(out) {", "if false {"),
    ("erase-branch: an erase on a branch runs in the first branch's schema", "src/erase.cho", "    var at = put(out, 0, \"select cdb.erase('\");\n    if first {", "    var at = put(out, 0, \"select cdb.erase('\");\n    if true {"),
    ("erase-branch: the extended protocol runs the erase", "src/extended.cho", "} else if vd[6] == 0 && forkpath.is_erase(vd[7], effs[0..vd[9]]) {", "} else if false {"),
    ("install: a deadlock is not retried", "src/catalog.cho", "attempt < 5 && retriable(core)", "attempt < 0 && retriable(core)"),
    ("install: the retries are not bounded by five", "src/catalog.cho", "attempt < 5 && retriable(core)", "attempt < 50 && retriable(core)"),
    ("install: every error is retried", "src/catalog.cho", "attempt < 5 && retriable(core)", "attempt < 5"),
    ("install: a serialization failure is not retried", "src/catalog.cho", "(int_of(eb[2]) == 'P' || int_of(eb[2]) == '0')", "int_of(eb[2]) == 'P'"),
    # ---- the extended protocol (P3b/P3c), judged by tests/ext_e2e.py
    ("ext: names starting cdb are not reserved", "src/extended.cho", "int_of(name[0]) == 'c' && int_of(name[1]) == 'd' && int_of(name[2]) == 'b';", "int_of(name[0]) == 'c' && int_of(name[1]) == 'd' && int_of(name[2]) == 'z';"),
    ("ext: a statement is not counted at Execute", "src/extended.cho", "            if added != 0 {\n                fail(tw, core, k, \"54000\"", "            if added != 0 || true {\n                fail(tw, core, k, \"54000\""),
    ("ext: a refusal does not roll back the implicit transaction", "src/extended.cho", "    if st[q + 21] == 1 {\n        commitpath.upstream_exec(tab, core, up, \"ROLLBACK\");\n        st[q + 21] = 0;", "    if st[q + 21] == 9 {\n        commitpath.upstream_exec(tab, core, up, \"ROLLBACK\");\n        st[q + 21] = 0;"),
    ("ext: messages after an error are not discarded", "src/extended.cho", "    if contents(core.state)[shared.stride() * k + 15] != 0 && ty != 'S' {", "    if false && ty != 'S' {"),
    # ---- the tee (docs/m3-engine.md 6dy J5a), judged by tests/tee_e2e.py
    ('tee: the proxy waits for room in the tee', 'src/tee.cho', '            Sent::Again => {\n                going = false;\n            }', '            Sent::Again => {\n                going = true;\n            }'),
    ('tee: a record that does not fit is queued over the oldest', 'src/tee.cho', '    if ti[3] + need > cap {\n        empty_ring(ti);', '    if false {\n        empty_ring(ti);'),
    ('tee: the queue is 64 KiB', 'src/tee.cho', 'pub fn queue_size() -> [] int {\n    return 4194304;', 'pub fn queue_size() -> [] int {\n    return 65536;'),
    ('tee: the queue is 8 MiB', 'src/tee.cho', 'pub fn queue_size() -> [] int {\n    return 4194304;', 'pub fn queue_size() -> [] int {\n    return 8388608;'),
    ('tee: the ring wraps one byte late', 'src/tee.cho', '        tq[i - first] = data[i];', '        tq[i - first + 1] = data[i];'),
    ("tee: a record's length is one short", 'src/tee.cho', '    put_be_at(tq, at + 11, len(data), 4);', '    put_be_at(tq, at + 11, len(data) - 1, 4);'),
    ('tee: records are never stamped', 'src/tee.cho', '    if ti[3] > 0 {\n        stamp(tq, ti, now);\n    }', '    if false {\n        stamp(tq, ti, now);\n    }'),
    ('tee: the stamp lands on the slot', 'src/tee.cho', '        put_be_at(tq, at + 3, now, 8);', '        put_be_at(tq, at + 1, now, 8);'),
    ('tee: a second comparator replaces the first', 'src/tee.cho', '                                    } else if ti[1] > 0 {\n                                        conns.close(tw, a);\n                                        note(ti, 4);', '                                    } else if false {\n                                        conns.close(tw, a);\n                                        note(ti, 4);'),
    ('tee: a comparator on any address is taken', 'src/tee.cho', '                                    if !peer_is_loopback(tw, a) {', '                                    if false {'),
    ('tee: a byte from the comparator is let be', 'src/tee.cho', '            Received::Data(got) => {\n                note(ti, 3);\n                drop_conn(tab, ti);', '            Received::Data(got) => {\n                note(ti, 3);'),
    ("tee: the comparator's end is not read", 'src/tee.cho', '            Received::End => {\n                note(ti, 2);\n                drop_conn(tab, ti);', '            Received::End => {'),
    # retired as equivalent: a write to a TCP socket fails (EPIPE, ECONNRESET) only once the connection is reset or closed for writing, which makes the
    # socket readable with End or Failed: `tee.event` then closes it with the same tag, `tee-gone`, in the same pass of the loop or the next, and the
    # records queued meanwhile are dropped either way (they could not be written). Nothing a client or a comparator sees differs.
    # ('tee: a failed write is not noticed', 'src/tee.cho', '            Sent::Failed(e) => {\n                note(ti, 2);\n                drop_conn(tab, ti);\n                return 0;', '            Sent::Failed(e) => {\n                going = false;'),
    ('tee: an overflow leaves the comparator connected', 'src/tee.cho', '    if ti[6] == 1 {\n        drop_conn(tab, ti);', '    if false {\n        drop_conn(tab, ti);'),
    ("tee: C's now() is never given", 'src/tee.cho', '        if nowf > 0 && now >= 0 {\n            b[41] = byte_of(nowf);', '        if false {\n            b[41] = byte_of(nowf);'),
    ("tee: C's id is cut by a byte", 'src/tee.cho', '    while j < 32 {\n            b[8 + j] = ident[j];', '    while j < 31 {\n            b[8 + j] = ident[j];'),
    ('tee: no tag is said', 'proxy/proxy.cho', '            io.error_all(io, tee.tag(i));', '            io.error_all(io, "tee-");'),
    ("tee: a paired client's bytes are not copied", 'src/shared.cho', "        tee.put(contents(core.tq), contents(core.ti), 'A', k, data);", "        tee.put(contents(core.tq), contents(core.ti), 'A', k, data[0..len(data) - 1]);"),
    ('tee: what PostgreSQL is sent is copied too', 'src/shared.cho', '    if st[q] == 3 && st[q + 12] > 0 {\n        // what a paired client is sent', '    if st[q] == 3 {\n        // what a paired client is sent'),
    ('tee: a client gone is not said', 'src/shared.cho', "        tee.mark(contents(core.tq), contents(core.ti), 'X', k);", '        k + 0;'),
    ('tee: a message is copied without its last byte', 'proxy/proxy.cho', "tee.put(contents(core.tq), contents(core.ti), 'M', k, mb[base..base + ln + 1]);", "tee.put(contents(core.tq), contents(core.ti), 'M', k, mb[base..base + ln]);"),
    ('tee: a client paired now is said paired before', 'proxy/proxy.cho', 'tee.opened(contents(core.tq), contents(core.ti), k, 0, 0, st[p + 23]);', 'tee.opened(contents(core.tq), contents(core.ti), k, 1, 0, st[p + 23]);'),
    ('tee: H says the log is empty', 'proxy/proxy.cho', 'tee.hello(contents(core.tq), ti, contents(core.store.chain)[2]);', 'tee.hello(contents(core.tq), ti, 0);'),
    ('tee: no client is inside a unit', 'proxy/proxy.cho', '                flags = 1;\n            }', '                flags = 0;\n            }'),
    ('tee: a client paired before is not said', 'proxy/proxy.cho', '            tee.opened(contents(core.tq), ti, k, 1, flags, st[p + 23]);', '            tee.opened(contents(core.tq), ti, k, 0, flags, st[p + 23]);'),
    ('tee: the clients paired before get no O', 'proxy/proxy.cho', '        if st[p] == 3 && st[p + 12] > 0 {\n            var flags = 0;', '        if false {\n            var flags = 0;'),
    ("tee: C has the log's count after it", 'src/commitpath.cho', 'tee.committed(contents(core.tq), contents(core.ti), k, gi, ident, wrote, nowf, nowv);', 'tee.committed(contents(core.tq), contents(core.ti), k, gi + 1, ident, wrote, nowf, nowv);'),
    ('tee: C says every commit wrote', 'src/commitpath.cho', 'tee.committed(contents(core.tq), contents(core.ti), k, gi, ident, wrote, nowf, nowv);', 'tee.committed(contents(core.tq), contents(core.ti), k, gi, ident, true, nowf, nowv);'),
    ('tee: shadow= may be the listen port', 'proxy/proxy.cho', ' || shadow_port == number_of(arg(g, 1));', ';'),
    ('tee: shadow=0 is no shadow', 'proxy/proxy.cho', 'bad_shadow = shadow_port < 1 ||', 'bad_shadow = shadow_port < 0 ||'),
    ('tee: a taken shadow port is let be', 'proxy/proxy.cho', '                missing = shadow_port > 0 && option.is_none(tr);', '                missing = false;'),
    ('tee: the ring is not written at the end of a pass', 'proxy/proxy.cho', '                    borrow mut teet as &!tt in {\n                        tee_after(io, tt, cw, clk);\n                    }', '                    borrow mut teet as &!tt in {\n                    }'),
    # retired as equivalent at every load a test can make: the flush in the middle of a pass (`tee.pressing`) only bounds what one pass queues. A pass's
    # reads are at most 64 reads of 32 KiB (2 MiB), less than the 4 MiB ring, and what the pass that serves waiting queries adds is bounded by 64 KiB a
    # client; so with it or without it the same records reach the comparator, stamped with the same clock but for the milliseconds of one pass, and no
    # test can make a pass queue the ring's 4 MiB (6dy J5a, as built, open).
    # ('tee: the ring is written only at the end of a pass', 'proxy/proxy.cho', '                            if tee.pressing(contents(cw.tq), contents(cw.ti)) {', '                            if false {'),
    # ---- a column whose default reads the clock (docs/m3-engine.md 6ea): the C's time of a write, judged by tests/tee_e2e.py
    ("shadow-default: a write's now() is never asked", 'src/commitpath.cho', '        let ask_now = nowv < 0 && tee.attached(contents(core.ti));', '        let ask_now = false;'),
    ("shadow-default: a commit with a now() of its own is asked again", 'src/commitpath.cho', '        let ask_now = nowv < 0 && tee.attached(contents(core.ti));', '        let ask_now = tee.attached(contents(core.ti));'),
    ("shadow-default: a write's now() is said the commit's own", 'src/commitpath.cho', '                        nowv = tn;\n                        nowf = 2;', '                        nowv = tn;\n                        nowf = 1;'),
    ("shadow-default: a write's now() is a microsecond late", 'src/commitpath.cho', '                        nowv = tn;', '                        nowv = tn + 1;'),
    ("shadow-default: the time is read from the facts' column", 'src/commitpath.cho', '            if c1 > 0 && c1 < 2147483647 {\n                at = at + c1;', '            if c1 > 0 && c1 < 2147483647 {\n                at = at + 0;'),
    ("shadow-default: a time of 16 digits is not read", 'src/commitpath.cho', '            if cl <= 0 || cl > 18 || at + 4 + cl > len(si) {', '            if cl <= 0 || cl > 15 || at + 4 + cl > len(si) {'),
    ("shadow-default: the tee is never attached for the commit path", 'src/tee.cho', 'pub fn attached[&i](ti: &i [int]) -> [] bool {\n    return ti[0] == 1;', 'pub fn attached[&i](ti: &i [int]) -> [] bool {\n    return ti[0] == 2;'),
    ("shadow-default: C's flag is always 1", 'src/tee.cho', '            b[41] = byte_of(nowf);', '            b[41] = byte_of(1);'),
    # ---- the tee-only proxy (docs/m3-engine.md 6dy J5g), judged by tests/shadow_e2e.py's part `teeonly` (the runner sends `tee-only:` labels there)
    ("tee-only: no C is made", "src/teeonly.cho", "    if x <= 0 || many < 1 {\n        return 0;\n    }", "    if true {\n        return 0;\n    }"),
    ("tee-only: C says one transaction when the unit made several", "src/teeonly.cho", "        if many > 1 {\n            id[0] = byte_of(2);", "        if many > 9 {\n            id[0] = byte_of(2);"),
    ("tee-only: L is not moved past the xids found", "src/teeonly.cho", "    st[p + 11] = x;\n", ""),
    ("tee-only: a client is not held after a Query or Sync", "src/teeonly.cho", "                    st[p + 5] = 1;\n", "                    st[p + 5] = 0;\n"),
    ("tee-only: the hold is never released", "src/teeonly.cho", "                if int_of(hb[hbase]) == 'Z' && st[p + 5] == 1 {", "                if false {"),
    ("tee-only: AuthenticationOk does not make the client followed", "src/teeonly.cho", "        st[p + 6] = 1;\n        tee.opened(", "        st[p + 6] = 0;\n        tee.opened("),
    ("tee-only: COPY does not unfollow the client", "src/teeonly.cho", "                if ty == 'd' || ty == 'c' || ty == 'f' || ty == 'F' {", "                if ty == 'F' {"),
    ("tee-only: a message longer than the buffer leaves its client followed", "src/teeonly.cho", "                // longer than the buffer: unfollowed, and passed on as it comes (J5g 7)\n                unfollow(core, k);\n", ""),
    ("tee-only: the database is not checked", "src/teeonly.cho", "    if !database_ok(cb, at, ln, contents(core.db)) {", "    if false {"),
    ("tee-only: SSLRequest is not answered N", "src/teeonly.cho", "let nb = alloc_slice[r](1, byte_of('N'));", "let nb = alloc_slice[r](1, byte_of('S'));"),
    ("tee-only: the C's time is not given", "src/teeonly.cho", "        tee.committed(contents(core.tq), contents(core.ti), k, x, id, true, 2, at);", "        tee.committed(contents(core.tq), contents(core.ti), k, x, id, true, 0, at);"),
    ("tee-only: a client paired before is given L = 0", "src/teeonly.cho", "            st[p + 11] = hi;\n            if flags % 2 == 1 {", "            st[p + 11] = 0;\n            if flags % 2 == 1 {"),
    ("tee-only: a client inside a unit at the greeting is said between units", "src/teeonly.cho", "            if st[p + 5] != 0 || st[p + 17] != 'I' {\n                flags = 1;", "            if st[p + 5] != 0 || st[p + 17] != 'I' {\n                flags = 0;"),
    ("tee-only: the first line does not say the mode", "src/teeonly.cho", 'io.write_all(io, "listening tee-only\\n");', 'io.write_all(io, "listening\\n");'),
    ("tee-only: the capture is not run as its owner", "src/teeonly.cho", '        return "alter function cdb.capture() security definer set search_path = pg_catalog, pg_temp";', '        return "alter function cdb.capture() security invoker";'),
    ("tee-only: definitions make no C", "src/teeonly.cho", '        return "create event trigger cdb_tx on ddl_command_end execute function cdb.on_tx()";', '        return "create event trigger cdb_tx on sql_drop execute function cdb.on_tx()";'),
    ("tee-only: a delta row does not say its backend", "src/teeonly.cho", "add column if not exists pid integer default pg_backend_pid()", "add column if not exists pid integer"),
    ("tee-only: the observer's loss is not said", "src/tee.cho", "        note(ti, 6);\n", ""),
    ("tee-only: H says CHODBTE1", "src/tee.cho", '        let magic = "CHODBTO1";', '        let magic = "CHODBTE1";'),
    ("tee-only: tee-only without shadow= is a usage error", "proxy/proxy.cho", "                if n == 7 && i == 6 || n == 8", "                if n == 6 && i == 6 || n == 8"),
]

def run_proxy(cancho):
    """Each mutant is built and judged by the whole end-to-end test. They are slow (about three minutes each), so several run at
    once, each in a database of its own on the same server (E2E_DB) and with its own wire tee and ports."""
    import concurrent.futures
    import queue
    skip = int(os.environ.get("MUTANT_FROM", "0"))
    only = os.environ.get("MUTANT_ONLY")
    table = [m for m in PROXY[skip:] if not only or only in m[0]]
    workers = int(os.environ.get("MUTANT_JOBS", "4"))
    port = os.environ.get("PG_E2E_PORT", "5532")
    dbs = queue.Queue()
    for w in range(workers):
        name = "mutant_db_%d" % w
        for sql in ("drop database if exists %s" % name, "create database %s" % name):
            subprocess.run(["psql", "-h", "127.0.0.1", "-p", port, "-U", "postgres", "-d", "postgres", "-c", sql],
                           capture_output=True)
        dbs.put(name)

    def one(item):
        label, rel, old, new = item
        db = dbs.get()
        try:
            with tempfile.TemporaryDirectory() as tmp:
                work = Path(tmp)
                for d in ("src", "proxy", "tools", "tests"):
                    shutil.copytree(ROOT / d, work / d, ignore=shutil.ignore_patterns("__pycache__"))
                f = work / rel
                text = f.read_text()
                if text.count(old) != 1:
                    return label, "STALE  %-52s original text occurs %d times" % (label, text.count(old)), False
                f.write_text(text.replace(old, new))
                exe = work / "proxy_mutant"
                b = subprocess.run([cancho, "build", "--std", str(work / "proxy/proxy.cho"), str(work / "src/commit.cho"),
                                    token_package()[0], str(work / "src/login.cho")]
                                   + [str(work / "src" / n) for n in ("lex.cho", "parse.cho", "stmt.cho", "lower.cho", "colname.cho", "ir.cho", "guard.cho", "snapshot.cho", "build.cho", "store.cho", "l1.cho", "upstream.cho", "shared.cho", "commitpath.cho", "catalog.cho", "extended.cho", "capture_sql.cho", "state.cho", "fork.cho", "forkpath.cho", "erase.cho", "asof.cho", "tee.cho", "teeonly.cho")]
                                   + ["-o", str(exe)], capture_output=True, text=True)
                if b.returncode != 0:
                    return label, "BROKEN %-52s does not build: %s" % (label, b.stderr.strip()[:160]), False
                try:
                    judge = "ext_e2e.py" if label.startswith("ext:") else "changes_e2e.py" if label.startswith("chg:") else "fork_e2e.py" if label.startswith("fork:") else "asof_e2e.py" if label.startswith("asof:") else "merge_e2e.py" if label.startswith("merge:") else "erase_e2e.py" if label.startswith("erase:") else "erase_branch_e2e.py" if label.startswith("erase-branch:") else "install_retry_e2e.py" if label.startswith("install:") else "tee_e2e.py" if label.startswith("tee:") or label.startswith("shadow-default:") else "proxy_e2e.py"
                    argv, env, secs = [sys.executable, str(work / "tests" / judge), str(exe)], dict(os.environ, E2E_DB=db), 600
                    if label.startswith("tee-only:"):
                        # (docs/m3-engine.md 6dy J5g) the tee-only proxy is judged by tests/shadow_e2e.py's part `teeonly`, with the comparator and engine built
                        argv = [sys.executable, str(work / "tests/shadow_e2e.py"), str(exe), str(ROOT / "build/shadow"), str(ROOT / "build/engine"), str(ROOT / "build/enginecheck")]
                        env, secs = dict(env, SHADOW_PARTS="teeonly"), 1800
                    r = subprocess.run(argv, capture_output=True, text=True, timeout=secs, env=env)
                    out, code = r.stdout + r.stderr, r.returncode
                except subprocess.TimeoutExpired:
                    out, code = "timed out", 1
                if code == 0:
                    return label, "SURVIVED %-50s every end-to-end check passes" % label, False
                failed = [l[5:].strip() for l in out.splitlines() if l.startswith("FAIL")]
                return label, "killed   %-50s by: %s" % (label, (failed[0] if failed else out.strip().splitlines()[-1])[:90]), True
        finally:
            dbs.put(db)

    with concurrent.futures.ThreadPoolExecutor(workers) as ex:
        results = list(ex.map(one, table))
    survivors = []
    for label, line, killed in results:
        print(line)
        if not killed:
            survivors.append(label)
    print("%d mutants, %d not killed" % (len(table), len(survivors)))
    return 1 if survivors else 0


LEX = [
    ("lex: $0 is a parameter", "src/lex.cho", "if int_of(sql[i + 1]) == '0' || v > 65535 ||", "if v > 65535 ||"),
    ("lex: a parameter may be over 65535", "src/lex.cho", "if int_of(sql[i + 1]) == '0' || v > 65535 ||", "if int_of(sql[i + 1]) == '0' ||"),
    ("lex: a parameter may be followed by identifier characters", "src/lex.cho", "j < n_in && (is_digit(int_of(sql[j])) || is_ident_char(int_of(sql[j])))", "false"),
    ("lex: a parameter's text is cut short", "src/lex.cho", "n = put(toks, n, t_param(), i, j - i, 0);", "n = put(toks, n, t_param(), i, j - i - 1, 0);"),
    # ---- the SQL lexer (src/lex.cho, tests/lex_test.cho)
    ("lex: block comments do not nest", "src/lex.cho", "                    depth = depth + 1;\n                    i = i + 2;", "                    i = i + 2;"),
    ("lex: a line comment runs past the newline", "src/lex.cho", "while i < n_in && int_of(sql[i]) != '\\n' {", "while i < n_in && int_of(sql[i]) != '\\r' {"),
    ("lex: a doubled quote ends a string", "src/lex.cho", "                        doubled = 1;\n                        j = j + 2;\n                    } else {\n                        closed = true;\n                    }\n                } else {\n                    j = j + 1;\n                }\n            }\n            n = put(toks, n, t_string()", "                        closed = true;\n                    } else {\n                        closed = true;\n                    }\n                } else {\n                    j = j + 1;\n                }\n            }\n            n = put(toks, n, t_string()"),
    ("lex: an empty quoted identifier is allowed", "src/lex.cho", "if width == 0 {", "if false {"),
    ("lex: a 64-byte identifier is allowed", "src/lex.cho", "fn max_ident() -> [] int {\n    return 63;", "fn max_ident() -> [] int {\n    return 64;"),
    ("lex: an identifier of 62 is refused", "src/lex.cho", "fn max_ident() -> [] int {\n    return 63;", "fn max_ident() -> [] int {\n    return 62;"),
    ("lex: non-ASCII bytes are allowed", "src/lex.cho", "        if c >= 128 {\n            return 0 - e_non_ascii();", "        if false {\n            return 0 - e_non_ascii();"),
    ("lex: a NUL byte is allowed", "src/lex.cho", "        if c == 0 {\n            return 0 - e_nul_byte();", "        if false {\n            return 0 - e_nul_byte();"),
    ("lex: dollar quoting is allowed to fall through", "src/lex.cho", "} else if c == '$' {", "} else if c == '#' {"),
    ("lex: a parameter is read as a dollar quote", "src/lex.cho", "// `$1` is a parameter; anything else is a dollar quote, which is not in the grammar\n            if i + 1 < n_in && is_digit(int_of(sql[i + 1])) {", "// `$1` is a parameter; anything else is a dollar quote, which is not in the grammar\n            if false {"),
    ("lex: lower-case e is not an escape string", "src/lex.cho", "if p == 'e' || p == 'E' {", "if p == 'E' {"),
    ("lex: n is not a prefix", "src/lex.cho", "|| p == 'n' || p == 'N' {", "{"),
    ("lex: x is not a prefix", "src/lex.cho", "|| p == 'x' || p == 'X' || p == 'n'", "|| p == 'n'"),
    ("lex: a two-letter prefix is one too", "src/lex.cho", "if j - i == 1 && j < n_in && int_of(sql[j]) == '\\'' {", "if j - i <= 2 && j < n_in && int_of(sql[j]) == '\\'' {"),
    ("lex: U&' is an ordinary string", "src/lex.cho", "if j - i == 1 && (c == 'u' || c == 'U') &&", "if false && (c == 'u' || c == 'U') &&"),
    ("lex: U&\" is an ordinary identifier", "src/lex.cho", "&& (int_of(sql[j + 1]) == '\\'' || int_of(sql[j + 1]) == '\"')", "&& (int_of(sql[j + 1]) == '\\'')"),
    ("lex: a number may be followed by letters", "src/lex.cho", "if j < n_in && is_ident_char(int_of(sql[j])) {\n                return 0 - e_number_junk();", "if false {\n                return 0 - e_number_junk();"),
    ("lex: an exponent is not read", "src/lex.cho", "if j < n_in && (int_of(sql[j]) == 'e' || int_of(sql[j]) == 'E') {", "if false {"),
    ("lex: a fraction is not read", "src/lex.cho", "if j < n_in && int_of(sql[j]) == '.' {\n                j = j + 1;", "if false {\n                j = j + 1;"),
    ("lex: .5 is not a number", "src/lex.cho", "} else if is_digit(c) || c == '.' && i + 1 < n_in && is_digit(int_of(sql[i + 1])) {", "} else if is_digit(c) {"),
    ("lex: $ may not be inside an identifier", "src/lex.cho", "return is_ident_start(c) || is_digit(c) || c == '$';", "return is_ident_start(c) || is_digit(c);"),
    ("lex: an operator runs into a line comment", "src/lex.cho", "if d == '-' && j + 1 < n_in && int_of(sql[j + 1]) == '-' {\n                    stop = true;", "if false {\n                    stop = true;"),
    ("lex: an operator runs into a block comment", "src/lex.cho", "} else if d == '/' && j + 1 < n_in && int_of(sql[j + 1]) == '*' {\n                    stop = true;", "} else if false {\n                    stop = true;"),
    ("lex: an operator may always end in + or -", "src/lex.cho", "            if !special {", "            if false {"),
    ("lex: an operator may never end in + or -", "src/lex.cho", "            if !special {", "            if true {"),
    ("lex: ~ is not special", "src/lex.cho", "return c == '~' || c == '!' || c == '@'", "return c == '!' || c == '@'"),
    ("lex: @ is not special", "src/lex.cho", "|| c == '@' || c == '#' || c == '%' || c == '^' || c == '&' || c == '|' || c == '`' || c == '?';\n}\n\nfn put", "|| c == '#' || c == '%' || c == '^' || c == '&' || c == '|' || c == '`' || c == '?';\n}\n\nfn put"),
    ("lex: a form feed is whitespace", "src/lex.cho", "if c == ' ' || c == '\\t' || c == '\\n' || c == '\\r' {", "if c == ' ' || c == '\\t' || c == '\\n' || c == '\\r' || c == 12 {"),
    ("lex: a carriage return is not whitespace", "src/lex.cho", "if c == ' ' || c == '\\t' || c == '\\n' || c == '\\r' {", "if c == ' ' || c == '\\t' || c == '\\n' {"),
    ("lex: :: is two colons", "src/lex.cho", "} else if c == ':' && i + 1 < n_in && int_of(sql[i + 1]) == ':' {", "} else if false {"),
    ("lex: ; is ordinary punctuation", "src/lex.cho", "n = put(toks, n, t_semicolon(), i, 1, 0);", "n = put(toks, n, t_punct(), i, 1, 0);"),
    ("lex: empty statements are kept", "src/lex.cho", "            if i > from {", "            if i >= from {"),
    ("lex: the last statement is dropped", "src/lex.cho", "var cut = i == n;", "var cut = false;"),
    ("lex: the token cap is off by one", "src/lex.cho", "if n >= cap - 1 {", "if n >= cap {"),
    ("lex: a string with a prefix letter after a digit", "src/lex.cho", "fn is_ident_start(c: int) -> [] bool {\n    return c >= 'a' && c <= 'z' || c >= 'A' && c <= 'Z' || c == '_';", "fn is_ident_start(c: int) -> [] bool {\n    return c >= 'a' && c <= 'z' || c >= 'A' && c <= 'Z';"),
]

# ---- the commit builder (src/build.cho, tests/build_check.py against an independent encoder and the verifiers)
BUILD = [
    ("build: the signature is made with a key that is not the seed's", "src/build.cho", "return ed25519.sign_with_public(seed, pk, ident, out);", "return ed25519.sign_with_public(seed, seed, ident, out);"),
    ("build: bytes are written mod 255", "src/build.cho", "out[at + i] = byte_of(rest % 256);", "out[at + i] = byte_of(rest % 255);"),
    ("build: effect kinds up to 5", "src/build.cho", "int_of(effs[p]) > 4", "int_of(effs[p]) > 5"),
    ("build: effects are ordered by target only", "src/build.cho", "    if ka != kb {\n        return ka - kb;", "    if false {\n        return ka - kb;"),
    ("build: repeated effects are written twice", "src/build.cho", "effect_cmp(effs, q, last) > 0", "effect_cmp(effs, q, last) >= 0"),
    ("build: effects come out largest first", "src/build.cho", "effect_cmp(effs, q, best) < 0", "effect_cmp(effs, q, best) > 0"),
    ("build: the effect count is the input's", "src/build.cho", "put_be(out, at, written, 4);", "put_be(out, at, n, 4);"),
    ("build: the effects ignore an earlier failure", "src/build.cho", "    if at < 0 {\n        return 0 - 1;\n    }\n    // first pass", "    if false {\n        return 0 - 1;\n    }\n    // first pass"),
    ("build: a hash list may be ragged", "src/build.cho", "if len(hashes) % 32 != 0 {", "if false {"),
    ("build: the sequence's low half is mod 2^32 - 1", "src/build.cho", "at = put_be(out, at, seq % 4294967296, 4);", "at = put_be(out, at, seq % 4294967295, 4);"),
    ("build: the time's high half is lost", "src/build.cho", "at = put_be(out, at, time / 4294967296, 4);", "at = put_be(out, at, 0, 4);"),
    ("build: an empty branch is allowed", "src/build.cho", "len(branch) == 0 ||", "false ||"),
    ("build: a branch of 256 bytes is allowed", "src/build.cho", "len(branch) > 255", "len(branch) > 256"),
    ("build: a short schema hash is allowed", "src/build.cho", "len(schema) != 32 ||", "false ||"),
    ("build: the version is 2", "src/build.cho", "var at = put_be(out, 0, 1, 2);", "var at = put_be(out, 0, 2, 2);"),
    ("build: the id's domain is v2", "src/build.cho", "\"cancho-db/commit/v1\"", "\"cancho-db/commit/v2\""),
    ("build: the id leaves out the separator", "src/build.cho", "crypto.sha256_update(sha, \"cancho-db/commit/v1\");\n        crypto.sha256_update(sha, nul);", "crypto.sha256_update(sha, \"cancho-db/commit/v1\");\n        crypto.sha256_update(sha, enc[0..0]);"),
    ("build: the log's magic is wrong", "src/build.cho", "\"CHODBLG1\"", "\"CHODBLG2\""),
    ("build: the token store's magic is wrong", "src/build.cho", "\"CHODBTK1\"", "\"CHODBTK2\""),
    ("build: the statement store is v1", "src/build.cho", "\"CHODBST3\"", "\"CHODBST1\""),
    ("build: a log record's length is one over", "src/build.cho", "put_be(out, at, len(enc), 4)", "put_be(out, at, len(enc) + 1, 4)"),
    ("build: a store entry's length is one over", "src/build.cho", "put_be(out, at, len(body), 4)", "put_be(out, at, len(body) + 1, 4)"),
]



# ---- the log directory (src/store.cho, tests/store_check.py: the scan, the repair, the lock and the order of durable writes)
STORE = [
    ("store: the branches share one tip", "src/store.cho", "                                        tip[64 * found + j] = ident[j];", "                                        tip[j] = ident[j];"),
    ("store: a branch's next seq is the log's last", "src/store.cho", "bi[3 * found + 1] = out[commit.f_seq_lo()] + 1;", "bi[1] = out[commit.f_seq_lo()] + 1;"),
    ("store: the configured branch is not first", "src/store.cho", "    bi[0] = len(branch);\n    info[6] = 1;", "    bi[0] = len(branch);\n    info[6] = 0;"),
    ("store: a 65th branch is taken", "src/store.cho", "if info[6] >= branches_max() || len(bname) > branch_name_max() {", "if len(bname) > branch_name_max() {"),
    ("store: a commit's branch is not recorded", "src/store.cho", "cbr[index - 1] = byte_of(found);", "cbr[index - 1] = byte_of(0);"),
    ("store: a branch's last commit is not remembered", "src/store.cho", "                                        tx[found] = index - 1;", "                                        tx[found] = tx[found];"),
    ("store: a parent that is no tip is not looked for", "src/store.cho", "while q2 >= 0 && cg[2 * (index - 1) + pj] < 0 {", "while false && q2 >= 0 && cg[2 * (index - 1) + pj] < 0 {"),
    ("store: the log's lock is not taken", "src/store.cho", "if !locked {", "if false {"),
    ("store: a torn tail is not cut", "src/store.cho", "if code == 0 && (rewrite || good < len(all)) {", "if code == 0 && rewrite {"),
    ("store: the log is not verified", "src/store.cho", "if code == 0 && !rewrite {", "if false {"),
    ("store: another key's log is accepted", "src/store.cho", "} else if !is_prefix(head, all) {", "} else if false {"),
    ("store: the log's magic is not checked", "src/store.cho", "} else if !is_prefix(all[0..8], \"CHODBLG1\") {", "} else if false {"),
    ("store: a record's length is not limited", "src/store.cho", "whole_end(all, 40, 64, 16777216)", "whole_end(all, 40, 64, 4294967296)"),
    ("store: a record's signature is not counted in its frame", "src/store.cho", "whole_end(all, 40, 64, 16777216)", "whole_end(all, 40, 63, 16777216)"),
    ("store: the next seq is the tip's own", "src/store.cho", "bi[3 * found + 1] = out[commit.f_seq_lo()] + 1;", "bi[3 * found + 1] = out[commit.f_seq_lo()];"),
    ("store: every branch's commit is the tip", "src/store.cho", "if l1.same(names[bx * branch_name_max()..bx * branch_name_max() + bi[3 * bx]], bname) {", "if true {"),
    ("store: a torn header is cut and not rewritten", "src/store.cho", "ok = write_all(w, head);", "ok = true;"),
    ("store: a torn store tail is not cut", "src/store.cho", "ptruncate = end < len(all);", "ptruncate = false;"),
    ("store: a store's magic is not checked", "src/store.cho", "} else if !is_prefix(magic, all) {", "} else if false {"),
    ("store: the new file is not synced", "src/store.cho", "ok = write_all(w, head) && synced(w);", "ok = write_all(w, head);"),
    ("store: the log's repair is not synced", "src/store.cho", "ok = ok && synced(w);\n                        }\n                        if !ok {\n                            code = r_io();", "ok = ok;\n                        }\n                        if !ok {\n                            code = r_io();"),
    ("store: a store's repair is not synced", "src/store.cho", "ok = ok && synced(w);\n                }\n            }\n            if !ok {\n                file_close(a);", "ok = ok;\n                }\n            }\n            if !ok {\n                file_close(a);"),
    ("store: the token store is not synced", "src/store.cho", "if !write_all(tokens, token_rec) || !synced(tokens) {", "if !write_all(tokens, token_rec) {"),
    ("store: the statement store is not synced", "src/store.cho", "if !write_all(stmts, stmt_recs) || !synced(stmts) {", "if !write_all(stmts, stmt_recs) {"),
    ("store: the log is not synced", "src/store.cho", "if !write_all(log, log_rec) || !synced(log) {", "if !write_all(log, log_rec) {"),
    ("store: the commit ids are not handed over", "src/store.cho", "build.put_bytes(ids, 32 * index, ident);", "index = index + 0;"),
    ("store: the id table's size is not checked", "src/store.cho", "if 32 * (index + 1) > len(ids) {", "if false {"),
    ("store: the log is written before the stores", "src/store.cho", "    if len(token_rec) > 0 {\n        if !write_all(tokens", "    if !write_all(log, log_rec) || !synced(log) {\n        return r_io();\n    }\n    if len(token_rec) > 0 {\n        if !write_all(tokens"),
    ("erase-store: every record is erased, whatever the needle", "src/store.cho", "if contains(hay, list[at + 2..at + 2 + n]) {", "if true {"),
    ("erase-store: the erased record keeps the payload tag of a whole one", "src/store.cho", "out = buffer.append(heap, out, body[0..end + 32]);\n                            out = buffer.push(heap, out, byte_of(0));", "out = buffer.append(heap, out, body[0..end + 32]);\n                            out = buffer.push(heap, out, byte_of(1));"),
    ("erase-store: the erased record's length is one over", "src/store.cho", "out = push_be4(heap, out, end + 33);", "out = push_be4(heap, out, end + 34);"),
    ("erase-store: a whole copy is not applied at start", "src/store.cho", "        if valid {\n            match dir_open_append(dir, \"stmts\") {", "        if false {\n            match dir_open_append(dir, \"stmts\") {"),
    ("erase-store: the copy's hash is not checked", "src/store.cho", "if sum[i] != all[content_len + i] {", "if false {"),
    ("erase-store: the copy's magic is not checked", "src/store.cho", "if is_prefix(all[0..8], \"CHODBST3\") {", "if true {"),
    ("erase-store: the store is not emptied before it is rewritten", "src/store.cho", "match file_truncate(stmts, 0) {", "match file_truncate(stmts, 8) {"),
    ("erase-store: a stale copy is not removed at open", "src/store.cho", "if is_prefix(name, \"stmts\") && len(name) == 5 {", "if false {"),
    ("erase-store: a record running past the end is read", "src/store.cho", "if pos + 4 + n > len(all) {\n                        verdict = 0 - 2;", "if false {\n                        verdict = 0 - 2;"),
    ("erase-store: the store's magic is not copied", "src/store.cho", "out = buffer.append(heap, out, all[0..8]);", "out = buffer.append(heap, out, \"CHODBST1\");"),
    ("erase-store: a record is kept whole when the needle is the last bytes of its payload", "src/store.cho", "holds_any(body[end + 33..n], needles)", "holds_any(body[end + 33..n - 1], needles)"),
]


def run_unit(table, test_files, src_names, cancho):
    only = os.environ.get("MUTANT_ONLY")
    if only:
        table = [m for m in table if only in m[0]]
    survivors = []
    for label, rel, old, new in table:
        with tempfile.TemporaryDirectory() as tmp:
            work = Path(tmp)
            shutil.copytree(ROOT / "src", work / "src")
            shutil.copytree(ROOT / "tests", work / "tests", ignore=shutil.ignore_patterns("__pycache__"))
            f = work / rel
            text = f.read_text()
            if text.count(old) != 1:
                print("STALE  %-48s original text occurs %d times" % (label, text.count(old)))
                survivors.append(label)
                continue
            f.write_text(text.replace(old, new))
            files = [str(work / t) for t in test_files] + [str(work / "src" / n) for n in src_names]
            r = subprocess.run([cancho, "test"] + files + ["--std"], capture_output=True, text=True)
            if r.returncode == 0:
                print("SURVIVED %-46s every unit test passes" % label)
                survivors.append(label)
            elif "running" not in r.stdout:
                print("BROKEN %-48s does not build: %s" % (label, (r.stdout + r.stderr).strip()[:160]))
                survivors.append(label)
            else:
                failed = [l.split()[1] for l in r.stdout.splitlines() if l.startswith("test ") and "FAILED" in l]
                print("killed   %-46s by %s" % (label, ", ".join(failed) or "a trap"))
    print("%d mutants, %d not killed" % (len(table), len(survivors)))
    return 1 if survivors else 0

# ---- the SQL expression parser (src/parse.cho, tests/parse_test.cho)
PARSE = [
    ("parse: a parameter is not an atom", "src/parse.cho", "} else if kind == lex.t_param() {", "} else if false {"),
    ("parse: a parameter is written back without its $", "src/parse.cho", "if kind == n_num() || kind == n_param() {\n        return put_text(out, p, sql, tstart(toks, data), tlen(toks, data), false);", "if kind == n_num() || kind == n_param() {\n        return put_text(out, p, sql, tstart(toks, data) + 1, tlen(toks, data) - 1, false);"),
    ('parse: ~ binds tighter than everything', 'src/parse.cho', '    if code == o_concat() || code >= o_rematch() && code <= o_nrematch() || code == o_irematch() || code == o_nirematch() {', '    if code == o_concat() || code == o_nrematch() || code == o_irematch() || code == o_nirematch() {'),
    ('parse: !~ is written back as ~', 'src/lex.cho', '    if code == 26 {\n        return "!~";', '    if code == 26 {\n        return "~";'),
    ('parse: ~* is written back as not in', 'src/lex.cho', '    if code == 28 {\n        return "~*";', '    if code == 28 {\n        return "not in";'),
    ('parse: !~* is written back as ~*', 'src/lex.cho', '    if code == 29 {\n        return "!~*";', '    if code == 29 {\n        return "~*";'),
    ('parse: !~ is read as ~', 'src/parse.cho', '    if word_is(sql, a, n, "!~") {\n        return o_nrematch();', '    if word_is(sql, a, n, "!~") {\n        return o_rematch();'),
    ("parse: AND binds like OR", "src/parse.cho", "if code == o_and() {\n        return 2;", "if code == o_and() {\n        return 1;"),
    ("parse: NOT binds tighter than comparison", "src/parse.cho", "if code == o_not() {\n        return 3;", "if code == o_not() {\n        return 6;"),
    ('parse: || binds like +', 'src/parse.cho', '|| code == o_nirematch() {\n        return 7;', '|| code == o_nirematch() {\n        return 8;'),
    ('parse: || binds tighter than *', 'src/parse.cho', '|| code == o_nirematch() {\n        return 7;', '|| code == o_nirematch() {\n        return 10;'),
    ("parse: + binds like *", "src/parse.cho", "if code == o_add() || code == o_sub() {\n        return 8;", "if code == o_add() || code == o_sub() {\n        return 9;"),
    ("parse: - is looser than +", "src/parse.cho", "if code == o_add() || code == o_sub() {", "if code == o_add() {"),
    ("parse: unary minus is loose", "src/parse.cho", "    return 11;\n}\n\nfn nonassoc", "    return 7;\n}\n\nfn nonassoc"),
    ("parse: comparisons associate", "src/parse.cho", "return prec == 5 || prec == 6;", "return prec == 6;"),
    ("parse: LIKE associates", "src/parse.cho", "return prec == 5 || prec == 6;", "return prec == 5;"),
    ("parse: comparisons bind like LIKE", "src/parse.cho", "if code >= o_eq() && code <= o_ge() {\n        return 5;", "if code >= o_eq() && code <= o_ge() {\n        return 6;"),
    ("parse: IN is looser than comparison", "src/parse.cho", "if code >= o_like() && code <= o_nin() || code == o_between() || code == o_nbetween() {\n        return 6;", "if code >= o_like() && code <= o_nin() || code == o_between() || code == o_nbetween() {\n        return 4;"),
    ("parse: IN waits for its operand", "src/parse.cho", "            r = reduce_one(nodes, kids, vs, os, st);\n        }\n    } else if code == f_paren() {", "        }\n    } else if code == f_paren() {"),
    ("parse: the first operator is reduced too late", "src/parse.cho", "let r = reduce_while(nodes, kids, vs, os, st, prec, na);", "let r = reduce_while(nodes, kids, vs, os, st, prec + 1, na);"),
    ("parse: IS does not reduce first", "src/parse.cho", "r = reduce_while(nodes, kids, vs, os, st, 4, 0 - 2);", "r = reduce_while(nodes, kids, vs, os, st, 99, 0 - 2);"),
    ("parse: IS reduces too much", "src/parse.cho", "r = reduce_while(nodes, kids, vs, os, st, 4, 0 - 2);", "r = reduce_while(nodes, kids, vs, os, st, 1, 0 - 2);"),
    ("parse: BETWEEN's AND is a logical AND", "src/parse.cho", "&& (os[top] == o_between() || os[top] == o_nbetween()) && os[top + 3] == 0 {", "&& false {"),
    ("parse: BETWEEN may be left open", "src/parse.cho", "        if b != 1 {\n            return 0 - e_syntax();\n        }\n        var neg = 0;", "        var neg = 0;"),
    ("parse: NOT BETWEEN is BETWEEN", "src/parse.cho", "var code = o_between();\n                        if neg {\n                            code = o_nbetween();", "var code = o_between();\n                        if false {\n                            code = o_nbetween();"),
    ("parse: NOT IN is IN", "src/parse.cho", "var code = o_in();\n                        if neg {\n                            code = o_nin();", "var code = o_in();\n                        if false {\n                            code = o_nin();"),
    ("parse: NOT LIKE is LIKE", "src/parse.cho", "var code = o_like();\n                        if neg {\n                            code = o_nlike();", "var code = o_like();\n                        if false {\n                            code = o_nlike();"),
    ("parse: NOT ILIKE is ILIKE", "src/parse.cho", "var code = o_ilike();\n                        if neg {\n                            code = o_nilike();", "var code = o_ilike();\n                        if false {\n                            code = o_nilike();"),
    ("parse: IS TRUE is IS NULL", "src/parse.cho", "if !kw(sql, toks, q, end, \"null\") {\n                            return fail(st, q, e_unknown_construct());\n                        }", "if false {\n                            return fail(st, q, e_unknown_construct());\n                        }"),
    ("parse: IS NOT NULL is IS NULL", "src/parse.cho", "build(nodes, kids, vs, st, n_isnull(), isneg, 1, 0 - 1, 0 - 1)", "build(nodes, kids, vs, st, n_isnull(), 0, 1, 0 - 1, 0 - 1)"),
    ("parse: != is not <>", "src/parse.cho", 'if word_is(sql, a, n, "<>") || word_is(sql, a, n, "!=") {', 'if word_is(sql, a, n, "<>") {'),
    ("parse: a reserved word is a name", "src/parse.cho", "} else if is_reserved(sql, a, l) && !(punct(sql, toks, pos + 1, end, '(') &&", "} else if false && !(punct(sql, toks, pos + 1, end, '(') &&"),
    ("parse: distinct in a call is not rendered", "src/parse.cho", "        } else if nodes[6 * node + 4] == 2 {\n            p = put_lit(out, p, \"distinct \");", "        } else if false {\n            p = put_lit(out, p, \"distinct \");"),
    ("parse: any reserved word before a parenthesis is a call", "src/parse.cho", "(word_is(sql, a, l, \"coalesce\") || word_is(sql, a, l, \"greatest\") || word_is(sql, a, l, \"least\") || word_is(sql, a, l, \"nullif\") || word_is(sql, a, l, \"left\") || word_is(sql, a, l, \"right\"))) {", "true) {"),
    ("parse: a reserved word after a dot is a name", "src/parse.cho", "if is_reserved(sql, tstart(toks, pos + 2), tlen(toks, pos + 2)) {", "if false {"),
    ("parse: the keyword match is case sensitive", "src/parse.cho", "if lower(int_of(sql[start + i])) != int_of(lit[i]) {", "if int_of(sql[start + i]) != int_of(lit[i]) {"),
    ("parse: the reserved list is case sensitive", "src/lex.cho", "if lower(int_of(sql[start + i])) != int_of(words[at + i]) {", "if int_of(sql[start + i]) != int_of(words[at + i]) {"),
    ("parse: the reserved list's last word is lost", "src/lex.cho", "while i <= len(words) {", "while i < len(words) {"),
    ("parse: a name is not folded", "src/parse.cho", "p = put_text(out, p, sql, tstart(toks, tok), tlen(toks, tok), tkind(toks, tok) == lex.t_ident());", "p = put_text(out, p, sql, tstart(toks, tok), tlen(toks, tok), false);"),
    ("parse: a quoted name is folded", "src/parse.cho", "p = put_text(out, p, sql, tstart(toks, tok), tlen(toks, tok), tkind(toks, tok) == lex.t_ident());", "p = put_text(out, p, sql, tstart(toks, tok), tlen(toks, tok), true);"),
    ("parse: a sub-select is not refused in parentheses", "src/parse.cho", "if starts_query(sql, toks, pos + 1, end) {", "if false {"),
    ("parse: a sub-select is not refused in IN", "src/parse.cho", "if starts_query(sql, toks, at + 2, end) {", "if false {"),
    ("parse: a sub-select is not refused in a call", "src/parse.cho", "if starts_query(sql, toks, pos + 2, end) {", "if false {"),
    ("parse: an unknown type is accepted", "src/parse.cho", "    if !known {\n        return fail(st, pos, e_unknown_type());\n    }", "    if false {\n        return fail(st, pos, e_unknown_type());\n    }"),
    ("parse: a quoted type name is accepted", "src/parse.cho", "    if tkind(toks, pos) == lex.t_quoted() {\n        return fail(st, pos, e_unknown_type());\n    }", "    if false {\n        return fail(st, pos, e_unknown_type());\n    }"),
    ("parse: AT TIME ZONE binds like +", "src/parse.cho", "        // AT: tighter than `*`, looser than unary minus and `::`\n        return 10;", "        // AT: tighter than `*`, looser than unary minus and `::`\n        return 8;"),
    ("parse: AT TIME ZONE is not read", "src/parse.cho", 'if word_is(sql, a, l, "at") && kw(sql, toks, pos + 1, end, "time")', 'if false && kw(sql, toks, pos + 1, end, "time")'),
    ("parse: interval '...' is a text", "src/parse.cho", "                        r = build(nodes, kids, vs, st, n_cast(), 12, 1, 0 - 1, 0 - 1);", "                        r = build(nodes, kids, vs, st, n_cast(), 4, 1, 0 - 1, 0 - 1);"),
    ("parse: an interval's field is read as a name", "src/parse.cho", "    if code == 12 && p < end && tkind(toks, p) == lex.t_ident()", "    if false && tkind(toks, p) == lex.t_ident()"),
    ("parse: an interval literal's field is read as a name", "src/parse.cho", "                    if pos + 2 < end && tkind(toks, pos + 2) == lex.t_ident() && lex.interval_field(", "                    if false && lex.interval_field("),
    ("parse: interval is no type", "src/lex.cho", '    if word_is(sql, start, length, "interval") {\n        return 12;', '    if word_is(sql, start, length, "interval") {\n        return 11;'),
    ("parse: decimal is not numeric", "src/lex.cho", 'if word_is(sql, start, length, "numeric") || word_is(sql, start, length, "decimal") {', 'if word_is(sql, start, length, "numeric") {'),
    ("parse: a modifier on text is accepted", "src/parse.cho", "        } else {\n            return fail(st, p, e_unknown_construct());\n        }\n        if p + 1 >= end", "        } else {\n            mods = 1;\n        }\n        if p + 1 >= end"),
    ("parse: a numeric has one modifier", "src/parse.cho", "            mods = 2;\n        } else if code == 7 {", "            mods = 1;\n        } else if code == 7 {"),
    ("parse: CASE needs no ELSE flag", "src/parse.cho", "build(nodes, kids, vs, st, n_case(), 0, st[4] - base, operand, has_else)", "build(nodes, kids, vs, st, n_case(), 0, st[4] - base, operand, 0)"),
    ("parse: CASE forgets its operand", "src/parse.cho", "build(nodes, kids, vs, st, n_case(), 0, st[4] - base, operand, has_else)", "build(nodes, kids, vs, st, n_case(), 0, st[4] - base, 0, has_else)"),
    ("parse: CASE may END after WHEN", "src/parse.cho", "if state != 3 && state != 4 {", "if state != 3 && state != 4 && state != 2 {"),
    ("parse: CASE may have two ELSEs", "src/parse.cho", "        if state != 3 {\n            return fail(st, pos, e_syntax());\n        }\n        os[at + 3] = 4 + 8 * operand;", "        os[at + 3] = 4 + 8 * operand;"),
    ("parse: THEN may follow anything", "src/parse.cho", "        if state != 2 {\n            return fail(st, pos, e_syntax());\n        }\n        os[at + 3] = 3 + 8 * operand;", "        os[at + 3] = 3 + 8 * operand;"),
    ("parse: count(*) is any function", "src/parse.cho", '&& punct(sql, toks, pos + 3, end, \')\') && word_is(sql, a, l, "count") {', "&& punct(sql, toks, pos + 3, end, ')') {"),
    ("parse: a call renders without its name folded", "src/parse.cho", "p = put_text(out, p, sql, tstart(toks, data), tlen(toks, data), true);\n        p = put_byte(out, p, '(');", "p = put_text(out, p, sql, tstart(toks, data), tlen(toks, data), false);\n        p = put_byte(out, p, '(');"),
    ("parse: unary plus is accepted", "src/parse.cho", '} else if word_is(sql, a, l, "+") {\n                    return fail(st, pos, e_unknown_construct());', '} else if word_is(sql, a, l, "+") {\n                    pos = pos + 1;'),
    ("parse: a third name part is accepted", "src/parse.cho", "        if punct(sql, toks, next, end, '.') {\n            return fail(st, next, e_unknown_construct());\n        }", "        if false {\n            return fail(st, next, e_unknown_construct());\n        }"),
    ("parse: a leftover token is not an error at the top", "src/parse.cho", "if r >= 0 && (st[5] != 0 || st[4] != 1) {", "if r >= 0 && st[4] != 1 {"),
    ("parse: the operand stack has no limit", "src/parse.cho", "    if st[4] >= len(vs) {\n        return 0 - e_nested_too_deep();\n    }\n", "    if false {\n        return 0 - e_nested_too_deep();\n    }\n"),
    ("parse: the operator stack limit is off by one", "src/parse.cho", "if 4 * st[5] + 4 > len(os) {", "if 4 * st[5] + 4 > len(os) + 4 {"),
    ("parse: the node arena limit is off by one", "src/parse.cho", "if 6 * id + 6 > len(nodes) {", "if 6 * id + 6 > len(nodes) + 6 {"),
    ("parse: the kids limit is off by one", "src/parse.cho", "    if st[1] + count > len(kids) {\n        return 0 - e_too_big();\n    }\n    let first = st[1];\n    var i = 0;\n    while i < count {\n        kids[first + i] = vs[", "    if st[1] + count > len(kids) + 1 {\n        return 0 - e_too_big();\n    }\n    let first = st[1];\n    var i = 0;\n    while i < count {\n        kids[first + i] = vs["),
    ("parse: the traversal stack limit is off by one", "src/parse.cho", "if 2 * sp + 2 > len(rs) {", "if 2 * sp + 2 > len(rs) + 2 {"),
    ("parse: the output limit is off by one", "src/parse.cho", "if at < 0 || at >= len(out) {", "if at < 0 || at > len(out) {"),
    ("parse: an overrun of the output goes unnoticed", "src/parse.cho", "    if p < 0 {\n        return 0 - e_too_big();\n    }\n    return p;", "    return p;"),
    # an aggregate's ORDER BY of several keys (docs/m3-engine.md 6dp 4)
    ('shape: ASC lets another direction follow', 'src/parse.cho', '                            os[at + 1] = 0 - 10 - v;', '                            os[at + 1] = 0 - 2 - v;'),
    # (equivalent, not written: 'an empty key is accepted' (`okey` refusing no key before it), since an ORDER BY with nothing before it is read as a
    # reserved word, and `order by )` and `order by b, )` are refused by the operand they lack before `okey` is reached: a guard, kept)
    ('shape: a second key is a syntax error', 'src/parse.cho', "        if code == f_call() && os[at + 1] <= 0 - 2 {\n            // a key of an aggregate's ORDER BY, and another follows (6dp 4)", "        if false {\n            // a key of an aggregate's ORDER BY, and another follows (6dp 4)"),
    ("shape: the next key keeps the last's direction", 'src/parse.cho', '            os[at + 1] = 0 - 2 - (v - v % 16);', '            os[at + 1] = 0 - 2 - v;'),
    ('shape: ORDER BY is written before the last key', 'src/parse.cho', '    if kind == n_call() && nodes[6 * node + 5] >= 0 && k == nodes[6 * node + 5] {', '    if kind == n_call() && nodes[6 * node + 5] >= 0 && k == nodes[6 * node + 3] - 1 {'),
    ("shape: a key's DESC is not written", 'src/parse.cho', '    if kind == n_okey() {\n        if data % 2 == 1 {', '    if kind == n_okey() {\n        if false {'),
]

# ---- the SELECT parser (src/stmt.cho, and the statement half of the renderer in src/parse.cho; tests/stmt_test.cho)
STMT = [
    ('stmt: the OFFSET written before the LIMIT (6dq 6)', 'src/stmt.cho', '    if lim >= 0 {\n        clauses[nclauses] = lim;\n        nclauses = nclauses + 1;\n    }\n    if off >= 0 {\n        clauses[nclauses] = off;\n        nclauses = nclauses + 1;\n    }', '    if off >= 0 {\n        clauses[nclauses] = off;\n        nclauses = nclauses + 1;\n    }\n    if lim >= 0 {\n        clauses[nclauses] = lim;\n        nclauses = nclauses + 1;\n    }'),
    ('stmt: bigserial is no type', 'src/stmt.cho',
     '    if parse.kw(sql, toks, p, end, "bigserial") {\n        serial = 3;',
     '    if false {\n        serial = 3;'),
    ('stmt: a serial column may be an identity column as well', 'src/stmt.cho',
     '    if serial > 0 {\n        // (256: declared `serial`, kept beside the identity\'s mark, docs/m3-engine.md 6ej 1)\n        flags = 32 + 256;\n    }\n',
     ''),
    ('stmt: serial is a form of the proxy grammar', 'src/stmt.cho',
     '        st[8] = 0 - 1;\n        engine_form(st, parse.e_unsupported_statement());\n        p = p + 1;',
     '        st[8] = 0 - 1;\n        p = p + 1;'),
    ("ddl: CREATE SEQUENCE is a statement of the proxy", "src/stmt.cho", "    st[10] = 0;\n    engine_form(st, parse.e_unsupported_statement());\n    let ine = if_not_exists(sql, toks, from + 2, end, st);", "    st[10] = 0;\n    let ine = 0;"),
    ("dml: INSERT ... SELECT with no table is a statement of the proxy", "src/stmt.cho", "        engine_form(st, parse.e_insert_select());\n        let at = pos;", "        let at = pos;"),
    ("dml: INSERT ... SELECT ... FROM is read as far as the FROM", "src/stmt.cho", '        if pos < end && !parse.kw(sql, toks, pos, end, "on") && !parse.kw(sql, toks, pos, end, "returning") {\n            return parse.fail(st, at, parse.e_insert_select());\n        }', ''),
    ("stmt: AS OF takes any string", "src/stmt.cho", "        if !is_commit_id(sql, toks, pos + 3) {", "        if false {"),
    ("stmt: a commit id may be of another length", "src/stmt.cho", "    if parse.tlen(toks, i) != 64 {", "    if parse.tlen(toks, i) != 65 {"),
    ("stmt: a commit id may use any lower-case letter", "src/stmt.cho", "c >= 'a' && c <= 'f')", "c >= 'a' && c <= 'z')"),
    ("stmt: a commit id may be in capitals", "src/stmt.cho", "c >= 'a' && c <= 'f')", "c >= 'a' && c <= 'f' || c >= 'A' && c <= 'F')"),
    ("stmt: AS OF needs no word `of`", "src/stmt.cho", 'parse.kw(sql, toks, pos + 2, end, "of") && pos + 3 < end', "pos + 3 < end"),
    ("stmt: the table node forgets its commit", "src/stmt.cho", "parse.n_table(), pos, tmp, 0, st[9], asof);", "parse.n_table(), pos, tmp, 0, st[9], 0 - 1);"),
    ("stmt: a rendering drops the AS OF", "src/parse.cho", "        if nodes[6 * node + 5] >= 0 {\n            // `AS OF", "        if false {\n            // `AS OF"),
    ("stmt: DISTINCT is ignored", "src/stmt.cho", "        distinct = 1;\n", "        distinct = 0;\n"),
    ("stmt: a left join is an inner join", "src/stmt.cho", "                    kind = 1;\n                } else if", "                    kind = 0;\n                } else if"),
    ("stmt: a right join is accepted", "src/stmt.cho", '} else if parse.kw(sql, toks, pos, end, "right") ||', "} else if false ||"),
    ("stmt: USING is a syntax error", "src/stmt.cho", '                        if parse.kw(sql, toks, pos, end, "using") {', "        if false {"),
    ("stmt: a schema-qualified table is accepted", "src/stmt.cho", "if parse.punct(sql, toks, pos + 1, end, '.') || !allow_paren && parse.punct(sql, toks, pos + 1, end, '(') {", "if !allow_paren && parse.punct(sql, toks, pos + 1, end, '(') {"),
    ("stmt: a set operation is a syntax error", "src/stmt.cho", '        if parse.kw(sql, toks, pos, end, "union") ||', "        if false ||"),
    ("stmt: ASC is DESC", "src/stmt.cho", "                dir = 1;\n                q = q + 1;", "                dir = 2;\n                q = q + 1;"),
    ("stmt: NULLS FIRST is accepted", "src/stmt.cho", '            if parse.kw(sql, toks, q, end, "nulls") ||', "            if false ||"),
    ("stmt: a reserved word may follow AS", "src/stmt.cho", "if parse.tkind(toks, p) == lex.t_ident() && parse.is_reserved(sql, parse.tstart(toks, p), parse.tlen(toks, p)) {", "if false {"),
    ("stmt: any word is a bare label", "src/stmt.cho", "(mode != 1 || bare_label_ok(sql, toks, p))", "true"),
    ("stmt: filter is a bare label", "src/stmt.cho", 'parse.word_is(sql, a, n, "filter") || ', ""),
    ("stmt: year is a bare label", "src/stmt.cho", ' || parse.word_is(sql, a, n, "year")', ""),
    ("stmt: ROLLUP is a call", "src/stmt.cho", '            if (parse.kw(sql, toks, pos, end, "rollup") || parse.kw(sql, toks, pos, end, "cube")) &&', "            if false &&"),
    ("stmt: CUBE is a call", "src/stmt.cho", ' || parse.kw(sql, toks, pos, end, "cube")) &&', ") &&"),
    ("stmt: t.* loses its table", "src/stmt.cho", "parse.n_star(), pos, tmp, 0", "parse.n_star(), 0 - 1, tmp, 0"),
    ("stmt: the staging limit is off by one", "src/stmt.cho", "if st[10] >= len(tmp) {", "if st[10] > len(tmp) {"),
    ("stmt: HAVING is a WHERE", "src/stmt.cho", "parse.n_having(), 0, 0);", "parse.n_where(), 0, 0);"),
    ("stmt: LIMIT is an OFFSET", "src/stmt.cho", "                kind = parse.n_limit();", "                kind = parse.n_offset();"),
    ("stmt: a join's condition is not required", "src/stmt.cho", '                    if !parse.kw(sql, toks, pos, end, "on") {', '                    if false {'),
    ("stmt: a table alias is dropped", "src/stmt.cho", "parse.n_table(), pos, tmp, 0, st[9], asof);", "parse.n_table(), pos, tmp, 0, 0 - 1, asof);"),
    ("stmt: a select alias is dropped", "src/stmt.cho", "parse.n_item(), st[9], tmp[mark..mark + 1]", "parse.n_item(), 0 - 1, tmp[mark..mark + 1]"),
    ("stmt: FROM may be empty", "src/stmt.cho", '        pos = pos + 1;\n        more = true;\n        while more {\n            var q = table_ref(', '        pos = pos + 1;\n        more = false;\n        while more {\n            var q = table_ref('),
    ("stmt: a trailing token is ignored", "src/stmt.cho", "    if pos < end {\n        if parse.kw(sql, toks, pos, end, \"union\")", "    if false {\n        if parse.kw(sql, toks, pos, end, \"union\")"),
    ("stmt: a left join renders as inner", "src/parse.cho", 'return put_lit(out, p, " left join ");', 'return put_lit(out, p, " inner join ");'),
    ("stmt: DESC renders as ASC", "src/parse.cho", 'if data == 2 {\n            return put_lit(out, p, " desc");', 'if data == 2 {\n            return put_lit(out, p, " asc");'),
    ("stmt: DISTINCT is not rendered", "src/parse.cho", '        if data == 1 {\n            p = put_lit(out, p, "distinct ");', '        if false {\n            p = put_lit(out, p, "distinct ");'),
    ("stmt: WHERE renders as HAVING", "src/parse.cho", 'return put_lit(out, p, "where ");', 'return put_lit(out, p, "having ");'),
    ("stmt: ORDER BY renders as GROUP BY", "src/parse.cho", 'return put_lit(out, p, "order by ");', 'return put_lit(out, p, "group by ");'),
    ("stmt: OFFSET renders as LIMIT", "src/parse.cho", 'return put_lit(out, p, "offset ");', 'return put_lit(out, p, "limit ");'),
    ("stmt: a table alias is not rendered", "src/parse.cho", "        if nodes[6 * node + 4] >= 0 {\n            p = put_lit(out, p, \" as \");\n            p = put_name(out, p, sql, toks, nodes[6 * node + 4]);\n        }\n        return p;\n    }\n    if kind == n_from()", "        return p;\n    }\n    if kind == n_from()"),
    ("stmt: a check with a name on a column is the proxy's too", 'src/stmt.cho', '                engine_form(st, parse.e_unsupported_statement());\n                p = q;\n                bit = 128;', '                p = q;\n                bit = 128;'),
    ("stmt: a check on the table is the proxy's too", 'src/stmt.cho', '            engine_form(st, parse.e_unsupported_statement());\n            let at = pos;', '            let at = pos;'),
    ("stmt: a check's name may be a reserved word", 'src/stmt.cho', '        let r = plain_name(sql, toks, pos + 1, end, st);\n        if r < 0 {\n            return r;\n        }\n        return 3;', '        st[9] = pos + 1;\n        return 3;'),
    ("stmt: a reference is the proxy's too", 'src/stmt.cho', '    st[13] = id;\n    engine_form(st, parse.e_unsupported_statement());\n    return p;', '    st[13] = id;\n    return p;'),
    ('stmt: a reference written on the table is a column named foreign', 'src/stmt.cho', '        } else if parse.kw(sql, toks, pos, end, "foreign") && parse.kw(sql, toks, pos + 1, end, "key") {', '        } else if false {'),
    ("stmt: a check added to a table is the proxy's too", 'src/stmt.cho', "            // ADD [CONSTRAINT name] CHECK (expression) (6cb): a check of the table's, in the statement's chain; `how` 3, and no column\n            engine_form(st, parse.e_unsupported_statement());", "            // ADD [CONSTRAINT name] CHECK (expression) (6cb): a check of the table's, in the statement's chain; `how` 3, and no column"),
    ("stmt: a constraint dropped is the proxy's too", 'src/stmt.cho', "            // DROP CONSTRAINT [IF EXISTS] name (docs/m3-engine.md 6cb): `how` 4, or 5 with IF EXISTS; the name's token is the root's `ey`\n            engine_form(st, parse.e_unsupported_statement());", "            // DROP CONSTRAINT [IF EXISTS] name (docs/m3-engine.md 6cb): `how` 4, or 5 with IF EXISTS; the name's token is the root's `ey`"),
    ('stmt: a key added is read as a column named primary', 'src/stmt.cho', '        if parse.kw(sql, toks, pos, end, "primary") || parse.kw(sql, toks, pos, end, "unique")', '        if parse.kw(sql, toks, pos, end, "unique")'),
    ("stmt: a generated column is the proxy's too", 'src/stmt.cho', '            st[13] = id;\n            engine_form(st, parse.e_unsupported_statement());\n            p = q + 1;\n            bit = 128;', '            st[13] = id;\n            p = q + 1;\n            bit = 128;'),
    ('stmt: a generated column needs no STORED', 'src/stmt.cho', '            if !parse.kw(sql, toks, q, end, "stored") {\n                return parse.fail(st, q, parse.e_unsupported_statement());\n            }', '            if false {\n                return parse.fail(st, q, parse.e_unsupported_statement());\n            }'),
    ("stmt: a select alias is not rendered", "src/parse.cho", "        if data >= 0 {\n            p = put_lit(out, p, \" as \");\n            return put_name(out, p, sql, toks, data);\n        }\n        return p;\n    }\n    if kind == n_order()", "        return p;\n    }\n    if kind == n_order()"),
    ("stmt: t.* renders without its table", "src/parse.cho", "        p = put_name(out, p, sql, toks, data);\n        return put_lit(out, p, \".*\");", "        return put_lit(out, p, \"*\");"),
    ("stmt: clauses are not separated", "src/parse.cho", "    if kind == n_select() || kind == n_insert() || kind == n_update() || kind == n_delete() {\n        return put_byte(out, p, ' ');\n    }", "    if kind == n_insert() || kind == n_update() || kind == n_delete() {\n        return put_byte(out, p, ' ');\n    }"),
    # ---- INSERT, UPDATE, DELETE
    ("dml: INSERT without INTO", "src/stmt.cho", '    if !parse.kw(sql, toks, pos, end, "into") {', "    if false {"),
    ("dml: an INSERT alias without AS", "src/stmt.cho", "    if allow_paren {\n        amode = 2;\n    }", "    if false {\n        amode = 2;\n    }"),
    ("dml: INSERT ... SELECT is a syntax error", "src/stmt.cho", '        if parse.kw(sql, toks, pos, end, "with") {\n            return parse.fail(st, pos, parse.e_insert_select());', '        if false {\n            return parse.fail(st, pos, parse.e_insert_select());'),
    ("dml: INSERT without VALUES", "src/stmt.cho", '        if !parse.kw(sql, toks, pos, end, "values") {\n            return parse.fail(st, pos, parse.e_syntax());', '        if false {\n            return parse.fail(st, pos, parse.e_syntax());'),
    ("dml: an INSERT row without parentheses", "src/stmt.cho", "        if !parse.punct(sql, toks, pos, end, '(') {\n            return parse.fail(st, pos, parse.e_syntax());\n        }\n        if parse.kw(sql, toks, pos + 1, end, \"select\")", "        if false {\n            return parse.fail(st, pos, parse.e_syntax());\n        }\n        if parse.kw(sql, toks, pos + 1, end, \"select\")"),
    ("dml: only the first INSERT row", "src/stmt.cho", "        if parse.punct(sql, toks, pos, end, ',') {\n            pos = pos + 1;\n        } else {\n            rows = false;\n        }", "        rows = false;"),
    ("dml: RETURNING is a syntax error", "src/stmt.cho", '    if parse.kw(sql, toks, pos, end, "returning") {\n        return parse.fail(st, pos, parse.e_returning());', '    if false {\n        return parse.fail(st, pos, parse.e_returning());'),
    ("dml: ON CONFLICT is a syntax error", "src/stmt.cho", '    if parse.kw(sql, toks, pos, end, "on") {\n        return parse.fail(st, pos, parse.e_on_conflict());', '    if false {\n        return parse.fail(st, pos, parse.e_on_conflict());'),
    ("dml: UPDATE without SET", "src/stmt.cho", '    if !parse.kw(sql, toks, pos, end, "set") {\n        return parse.fail(st, pos, parse.e_syntax());', '    if false {\n        return parse.fail(st, pos, parse.e_syntax());'),
    ("dml: SET may be an alias", "src/stmt.cho", '    if mode != 1 && parse.kw(sql, toks, p, end, "set") {', "    if false {"),
    ("dml: an assignment needs no =", "src/stmt.cho", '        if !parse.opr(sql, toks, q, end, "=") {', "        if false {"),
    ("dml: an assignment loses its column", "src/stmt.cho", "parse.n_assign(), col_tok, tmp[mark..mark + 1]", "parse.n_assign(), 0 - 1, tmp[mark..mark + 1]"),
    ("dml: only the first assignment", "src/stmt.cho", "        pos = q;\n        if parse.punct(sql, toks, pos, end, ',') {\n            pos = pos + 1;\n        } else {\n            more = false;\n        }\n    }\n    let assigns", "        pos = q;\n        more = false;\n    }\n    let assigns"),
    ("dml: DELETE without FROM", "src/stmt.cho", '    if !parse.kw(sql, toks, pos, end, "from") {\n        return parse.fail(st, pos, parse.e_syntax());', '    if false {\n        return parse.fail(st, pos, parse.e_syntax());'),
    ("dml: DELETE ... USING is a syntax error", "src/stmt.cho", '        if parse.kw(sql, toks, pos, end, "using") {\n            return parse.fail(st, pos, parse.e_unknown_construct());', '        if false {\n            return parse.fail(st, pos, parse.e_unknown_construct());'),
    ("dml: UPDATE or DELETE without a trailing check", "src/stmt.cho", "    if pos < end {\n        return leftover(sql, toks, pos, end, st);\n    }\n    let root = parse.mk(nodes, kids, st, parse.n_update()", "    if false {\n        return leftover(sql, toks, pos, end, st);\n    }\n    let root = parse.mk(nodes, kids, st, parse.n_update()"),
    ("dml: a WHERE is dropped from UPDATE", "src/stmt.cho", "clauses[count] = id;\n    st[11] = count + 1;", "st[11] = count;"),
    ("dml: a statement that is not DML is accepted as SELECT", "src/stmt.cho", '    if parse.kw(sql, toks, from, end, "update") {', '    if parse.kw(sql, toks, from, end, "update") || parse.kw(sql, toks, from, end, "drop") {'),
    ("dml: INSERT renders as UPDATE", "src/parse.cho", 'return put_lit(out, p, "insert into ");', 'return put_lit(out, p, "update ");'),
    ("dml: VALUES is not rendered", "src/parse.cho", 'return put_lit(out, p, "values ");', "return p;"),
    ("dml: the column list is not closed", "src/parse.cho", "    if kind == n_cols() || kind == n_row() || kind == n_create_table() || kind == n_create_index() {\n        return put_byte(out, p, ')');\n    }", "    if kind == n_row() || kind == n_create_table() || kind == n_create_index() {\n        return put_byte(out, p, ')');\n    }"),
    ("dml: a row is not closed", "src/parse.cho", "    if kind == n_cols() || kind == n_row() || kind == n_create_table() || kind == n_create_index() {\n        return put_byte(out, p, ')');\n    }", "    if kind == n_cols() || kind == n_create_table() || kind == n_create_index() {\n        return put_byte(out, p, ')');\n    }"),
    ("dml: SET is not rendered", "src/parse.cho", 'return put_lit(out, p, "set ");', "return p;"),
    ("dml: an assignment renders without its column", "src/parse.cho", "    if kind == n_assign() {\n        p = put_name(out, p, sql, toks, data);\n        return put_lit(out, p, \" = \");\n    }", "    if kind == n_assign() {\n        return put_lit(out, p, \" = \");\n    }"),
    ("dml: DELETE renders as SELECT FROM", "src/parse.cho", 'return put_lit(out, p, "delete from ");', 'return put_lit(out, p, "select from ");'),
    ("dml: statement parts are not separated", "src/parse.cho", "    if kind == n_select() || kind == n_insert() || kind == n_update() || kind == n_delete() {", "    if kind == n_select() {"),

    # ---- the closed DDL
    ("ddl: NOT NULL sets the wrong bit", "src/stmt.cho", "            bit = 1;\n            p = p + 2;", "            bit = 4;\n            p = p + 2;"),
    ("ddl: PRIMARY KEY is UNIQUE", "src/stmt.cho", "            bit = 2;\n            p = p + 2;", "            bit = 4;\n            p = p + 2;"),
    ("ddl: UNIQUE is NOT NULL", "src/stmt.cho", "            bit = 4;\n            p = p + 1;", "            bit = 1;\n            p = p + 1;"),
    ("ddl: a constraint may repeat", "src/stmt.cho", "        } else if flags / bit % 2 == 1 {\n            return parse.fail(st, p, parse.e_syntax());", "        } else if false {\n            return parse.fail(st, p, parse.e_syntax());"),
    ("ddl: any expression is a default", "src/stmt.cho", "            } else if kind != parse.n_num() && kind != parse.n_str() && kind != parse.n_null() && kind != parse.n_true() && kind != parse.n_false() {", "            } else if false {"),
    ("ddl: a negated string is a default", "src/stmt.cho", "                if kind != parse.n_num() {\n                    return parse.fail(st, p + 1, parse.e_unknown_construct());", "                if false {\n                    return parse.fail(st, p + 1, parse.e_unknown_construct());"),
    ("ddl: a default is lost", "src/stmt.cho", "            flags = flags + 8;\n            p = q;", "            flags = flags + 8;\n            st[10] = st[10] - 1;\n            p = q;"),
    ("ddl: the default sets no flag", "src/stmt.cho", "parse.n_coldef(), col, tmp[mark..st[10]], st[10] - mark, flags % 8 + flags / 16 * 16,", "parse.n_coldef(), col, tmp[mark..st[10]], st[10] - mark, flags / 16 * 16,"),
    ("ddl: a column loses its name", "src/stmt.cho", "parse.n_coldef(), col, tmp[mark..st[10]]", "parse.n_coldef(), 0 - 1, tmp[mark..st[10]]"),
    ("ddl: a table name may have a schema", "src/stmt.cho", "    if parse.punct(sql, toks, pos + 1, end, '.') {\n        return parse.fail(st, pos + 1, parse.e_unknown_construct());\n    }\n    st[9] = pos;", "    st[9] = pos;"),
    ("ddl: CREATE TABLE may end early", "src/stmt.cho", "    pos = pos + 1;\n    if pos < end {\n        return parse.fail(st, pos, parse.e_syntax());\n    }\n    let root = close_list(nodes, kids, tmp, st, parse.n_create_table(), 0, table);", "    pos = pos + 1;\n    let root = close_list(nodes, kids, tmp, st, parse.n_create_table(), 0, table);"),
    ("ddl: ALTER TABLE does more than ADD", "src/stmt.cho", '        if !parse.kw(sql, toks, pos, end, "add") {\n            return parse.fail(st, pos, parse.e_unsupported_statement());\n        }', '        if false {\n            return parse.fail(st, pos, parse.e_unsupported_statement());\n        }'),
    ("ddl: ADD COLUMN requires COLUMN", "src/stmt.cho", '        if parse.kw(sql, toks, pos, end, "column") {\n            pos = pos + 1;\n        }\n        how = if_not_exists', '        if false {\n            pos = pos + 1;\n        }\n        how = if_not_exists'),
    ("ddl: UNIQUE INDEX is a plain index", "src/stmt.cho", "        unique = 1;\n        pos = pos + 1;", "        unique = 0;\n        pos = pos + 1;"),
    ("ddl: an index may have no ON", "src/stmt.cho", '    if !parse.kw(sql, toks, pos, end, "on") {\n        return parse.fail(st, pos, parse.e_syntax());\n    }', '    if false {\n        return parse.fail(st, pos, parse.e_syntax());\n    }'),
    ("ddl: an index loses its table", "src/stmt.cho", "parse.n_create_index(), name, tmp[0..st[10]], st[10], unique + 2 * ine + 4 * cond, table);", "parse.n_create_index(), name, tmp[0..st[10]], st[10], unique + 2 * ine + 4 * cond, name);"),
    ("ddl: DROP INDEX drops a table", "src/stmt.cho", '    if parse.kw(sql, toks, from + 1, end, "index") {\n        kind = parse.n_drop_index();', '    if false {\n        kind = parse.n_drop_index();'),
    ("ddl: DROP TABLE takes a list", "src/stmt.cho", "    if pos < end {\n        return parse.fail(st, pos, parse.e_syntax());\n    }\n    let root = parse.mk(nodes, kids, st, kind,", "    let root = parse.mk(nodes, kids, st, kind,"),
    ("ddl: a type's modifiers are not rendered", "src/parse.cho", "    var p = put_lit(out, at, type_name(code));\n    if m1 >= 0 {", "    var p = put_lit(out, at, type_name(code));\n    if false {"),
    ("ddl: NOT NULL is not rendered", "src/parse.cho", '        p = put_lit(out, p, " not null");', "        p = put_lit(out, p, \"\");"),
    ("ddl: UNIQUE is not rendered", "src/parse.cho", '        p = put_lit(out, p, " unique");', "        p = put_lit(out, p, \"\");"),
    ("ddl: a unique index renders plain", "src/parse.cho", '        if nodes[6 * node + 4] == 1 {\n            p = put_lit(out, p, "unique ");', '        if false {\n            p = put_lit(out, p, "unique ");'),
    ("ddl: ALTER renders without COLUMN", "src/parse.cho", 'return put_lit(out, p, " add column ");', 'return put_lit(out, p, " add ");'),
    ("ddl: a default renders without its flags", "src/parse.cho", "        p = put_flags(out, p, nodes[6 * node + 4]);\n        return put_lit(out, p, \" default \");", "        return put_lit(out, p, \" default \");"),
    ("ddl: a column without a default renders without its flags", "src/parse.cho", "        if nodes[6 * node + 3] == 1 {\n            return put_flags(out, p, nodes[6 * node + 4]);\n        }\n        return p;", "        return p;"),]

# ---- the lowering (src/lower.cho, tests/lower_check.py: IR bytes, effects through the verifier, refusals)
LOWER = [
    ("lower: an ON sees a table joined after it", "src/lower.cho", "                    sc[5] = first;\n                    sc[2] = f + 1;", "                    sc[5] = first;"),
    ("lower: an ON sees a table before the comma", "src/lower.cho", "                    sc[5] = first;\n                    sc[2] = f + 1;", "                    sc[2] = f + 1;"),
    ("lower: an unqualified column in an ON is looked for in every table", "src/lower.cho", "        var found = 0;\n        var i = sc[5];", "        var found = 0;\n        var i = 0;"),
    ("lower: an output column is named by a CASE's first condition", "src/colname.cho", "                x = kids[nodes[6 * x + 2] + nodes[6 * x + 3] - 1];", "                x = kids[nodes[6 * x + 2]];"),
    ("lower: the innermost cast or CASE names the column", "src/colname.cho", "            if weak == 0 {\n                weak = 2;\n            }", "            weak = 2;"),
    ("lower: a cast has no name of its own", "src/colname.cho", "        return put_text(out, at, cast_name(code));", "        return put_text(out, at, \"?column?\");"),
    ("lower: a CASE has no name of its own", "src/colname.cho", "        return put_text(out, at, \"case\");", "        return put_text(out, at, \"?column?\");"),
    ("lower: ORDER BY does not see the name of a column without an alias", "src/lower.cho", "                        named = names_output(sql, toks, nodes, kids, kids[nodes[6 * it + 2]], ord_name);", "                        named = false;"),
    ("lower: integer is named integer", "src/colname.cho", "    if code == 2 {\n        return \"int4\";", "    if code == 2 {\n        return \"integer\";"),
    ("lower: a table read as of a commit is named without it", "src/lower.cho", "    if tok < 0 || sc[7] == 1 {\n        // (`sc[7]`: `lower_plain`", "    if true {\n        // (`sc[7]`: `lower_plain`"),
    ("lower: the scope forgets the commit", "src/lower.cho", "    sc[120 + sc[2]] = nodes[6 * node + 5];", "    sc[120 + sc[2]] = 0 - 1;"),
    ("lower: the commit's digits are one short", "src/lower.cho", "    while i < 64 && r >= 0 {\n        r = w8(out, sc, int_of(sql[parse.tstart(toks, tok) + i]));", "    while i < 63 && r >= 0 {\n        r = w8(out, sc, int_of(sql[parse.tstart(toks, tok) + i]));"),
    ("lower: an UPDATE of a table as of a commit is let through", "src/lower.cho", "    let update = nodes[6 * root] == parse.n_update();\n    if nodes[6 * target + 5] >= 0 {", "    let update = nodes[6 * root] == parse.n_update();\n    if false {"),
    ("lower: an INSERT into a table as of a commit is let through", "src/lower.cho", "    let table = nodes[6 * target + 1];\n    if nodes[6 * target + 5] >= 0 {", "    let table = nodes[6 * target + 1];\n    if false {"),
    ("lower: a parameter's index is zero-based", "src/lower.cho", "r = wn(out, sc, idx, 4);", "r = wn(out, sc, idx - 1, 4);"),
    ("lower: a parameter is written as a constant", "src/lower.cho", "        r = w8(out, sc, 2);\n        if r >= 0 {\n            r = wn(out, sc, idx, 4);", "        r = w8(out, sc, 1);\n        if r >= 0 {\n            r = wn(out, sc, idx, 4);"),
    ("lower: only the last digit of a parameter counts", "src/lower.cho", "idx = idx * 10 + int_of(sql[q]) - '0';", "idx = int_of(sql[q]) - '0';"),
    ("lower: = maps to <>", "src/lower.cho", "    if code == 3 {\n        return 0;", "    if code == 3 {\n        return 1;"),
    ("lower: or maps to and", "src/lower.cho", "    if code == 1 {\n        return 7;", "    if code == 1 {\n        return 6;"),
    ("lower: NOT IN is IN", "src/lower.cho", "                    if data == 20 {\n                        neg = 1;", "                    if false {\n                        neg = 1;"),
    ("lower: NOT BETWEEN is BETWEEN", "src/lower.cho", "            sc[4] = 0;\n            if data == 1 {\n                r = w8(out, sc, 7);", "            sc[4] = 0;\n            if false {\n                r = w8(out, sc, 7);"),
    ("lower: BETWEEN's low bound is > not >=", "src/lower.cho", "            if r >= 0 {\n                r = w8(out, sc, 5);\n            }\n            if r >= 0 {\n                r = w8(out, sc, 5);\n            }\n            if r < 0 {\n                return r;\n            }\n            return kids[first];", "            if r >= 0 {\n                r = w8(out, sc, 5);\n            }\n            if r >= 0 {\n                r = w8(out, sc, 4);\n            }\n            if r < 0 {\n                return r;\n            }\n            return kids[first];"),
    ("lower: count(*) loses its star", "src/lower.cho", "            if r >= 0 && nodes[6 * node + 4] == 1 {\n                r = w8(out, sc, 6);\n            }", "            if false {\n                r = w8(out, sc, 6);\n            }"),
    ("lower: now() is a call", "src/lower.cho", '            if parse.word_is(sql, a, l, "now") && count == 0 {', "            if false {"),
    ("lower: random() is allowed", "src/lower.cho", 'parse.word_is(sql, a, n, "random") || ', ""),
    ("lower: nextval() is allowed", "src/lower.cho", ' || parse.word_is(sql, a, n, "nextval")', ""),
    ("lower: an unknown qualified column is accepted", "src/lower.cho", "        if !has_column(sql, toks, col, schema, sc[16 + 3 * entry + 2], sc) {", "        if false {"),
    ("lower: an ambiguous column is accepted", "src/lower.cho", "        if found > 1 {", "        if false {"),
    ("lower: an alias does not hide the table", "src/lower.cho", "        if sc[at] >= 0 {\n            by = sc[at];\n        }", "        if false {\n            by = sc[at];\n        }"),
    ("lower: a left join is inner", "src/lower.cho", "            if nodes[6 * j + 1] == 1 {\n                kind = 2;", "            if nodes[6 * j + 1] == 1 {\n                kind = 1;"),
    ("lower: a join's condition is the wrong child", "src/lower.cho", "            sc[48 + 3 * sc[3] + 2] = kids[nodes[6 * j + 2] + 2];", "            sc[48 + 3 * sc[3] + 2] = kids[nodes[6 * j + 2] + 1];"),
    ("lower: DESC is ASC", "src/lower.cho", "            if nodes[6 * ord + 1] == 2 {\n                dir = 1;", "            if nodes[6 * ord + 1] == 2 {\n                dir = 0;"),
    ("lower: ORDER BY ignores an alias", "src/lower.cho", "                        named = same_name(sql, toks, ord_name, nodes[6 * it + 1]);", "                        named = false;"),
    ("lower: an ambiguous ORDER BY name is accepted", "src/lower.cho", "nodes[6 * expr + 1], schema, sc) > 1 {", "nodes[6 * expr + 1], schema, sc) > 5 {"),
    ("lower: an INSERT row of the wrong width is accepted", "src/lower.cho", "        if nodes[6 * rn + 3] != width {", "        if false {"),
    ("lower: an UPDATE of an unknown column is accepted", "src/lower.cho", "            if !has_column(sql, toks, col, schema, line, sc) {\n                return fail(sc, col, e_unknown_column());\n            }\n            r0 = wname_tok(sql, toks, col, out, sc);", "            if false {\n                return fail(sc, col, e_unknown_column());\n            }\n            r0 = wname_tok(sql, toks, col, out, sc);"),
    ("lower: an ALTER is a CREATE", "src/lower.cho", "        code = 1;\n        must_exist = true;", "        code = 0;\n        must_exist = true;"),
    ("lower: a DROP TABLE is an ALTER", "src/lower.cho", "        code = 2;\n        must_exist = true;", "        code = 1;\n        must_exist = true;"),
    ("lower: a DROP INDEX is a DROP TABLE", "src/lower.cho", "        code = 4;\n    }", "        code = 2;\n    }"),
    ("lower: an index's DDL names the index", "src/lower.cho", "        table = nodes[6 * root + 5];", "        table = data;"),
    ("lower: a name is not folded", "src/lower.cho", "        if !quoted {\n            ch = low(ch);\n        }\n        r = w8(out, sc, ch);\n        if r < 0 {\n            return r;\n        }\n        written = written + 1;", "        r = w8(out, sc, ch);\n        if r < 0 {\n            return r;\n        }\n        written = written + 1;"),
    ("lower: every number is bytes", "src/lower.cho", "        if v >= 0 {\n            r = w8(out, sc, 1);", "        if false {\n            r = w8(out, sc, 1);"),
    ("lower: a doubled quote stays doubled", "src/lower.cho", "        if string && ch == '\\'' && i + 1 < n {", "        if false {"),
    ("lower: CASE x WHEN compares with <>", "src/lower.cho", "            if at == 0 {\n                r = w8(out, sc, 5);\n                if r >= 0 {\n                    r = w8(out, sc, 0);", "            if at == 0 {\n                r = w8(out, sc, 5);\n                if r >= 0 {\n                    r = w8(out, sc, 1);"),
]

# ---- the query guard (src/guard.cho, tests/guard_check.py)
GUARD = [
    ("engine-forms: RETURNING goes to PostgreSQL", "src/stmt.cho",
     '    engine_form(st, parse.e_returning());\n    st[10] = 0;', '    st[10] = 0;'),
    ("engine-forms: the second form's refusal is the one given", "src/stmt.cho",
     '    if st[12] == 0 {\n        st[12] = code;\n    }', '    st[12] = code;'),
    ("engine-forms: ON CONFLICT DO NOTHING goes to PostgreSQL", "src/stmt.cho",
     '        oc = 1;\n        engine_form(st, parse.e_on_conflict());', '        oc = 1;'),
    ("engine-forms: IF NOT EXISTS goes to PostgreSQL", "src/stmt.cho",
     'parse.kw(sql, toks, pos + 2, end, "exists") {\n        engine_form(st, parse.e_unsupported_statement());', 'parse.kw(sql, toks, pos + 2, end, "exists") {'),
    ("engine-forms: a CHECK goes to PostgreSQL", "src/stmt.cho",
     '            flags = flags + 16;\n            engine_form(st, parse.e_unsupported_statement());', '            flags = flags + 16;'),
    ("engine-forms: an identity column goes to PostgreSQL", "src/stmt.cho",
     '            if bit == 32 {\n                engine_form(st, parse.e_unsupported_statement());\n                flags = flags + bydef;',
     '            if bit == 32 {\n                flags = flags + bydef;'),
    # (6es) DEFAULT in VALUES and OVERRIDING SYSTEM VALUE, the engine's forms
    ("engine-forms: DEFAULT goes to PostgreSQL", "src/stmt.cho",
     "                // DEFAULT (6es): a null marked 1, which the lowering leaves out with its column. One of the engine's forms\n                engine_form(st, parse.e_unsupported_statement());",
     "                // DEFAULT (6es): a null marked 1, which the lowering leaves out with its column. One of the engine's forms"),
    ("engine-forms: OVERRIDING SYSTEM VALUE goes to PostgreSQL", "src/stmt.cho",
     '        engine_form(st, parse.e_unsupported_statement());\n        pos = pos + 3;', '        pos = pos + 3;'),
    ("engine-forms: a table key goes to PostgreSQL", "src/stmt.cho",
     '            keyed = true;\n            engine_form(st, parse.e_unsupported_statement());', '            keyed = true;'),
    ("engine-forms: a change of type goes to PostgreSQL", "src/stmt.cho",
     '        how = 2;\n        engine_form(st, parse.e_unsupported_statement());', '        how = 2;'),
    ("engine-forms: an index with a condition goes to PostgreSQL", "src/stmt.cho",
     '        cond = 1;\n        engine_form(st, parse.e_unsupported_statement());', '        cond = 1;'),
    ("engine-forms: the guard does not look at the mark", "src/guard.cho",
     'if pq >= 0 && contents(sw)[12] != 0 {', 'if pq >= 0 && contents(sw)[12] < 0 {'),
    ("guard: AS OF is not rewritten", "src/guard.cho", "        sent = asof.rewrite(heap, out, written);", "        sent = written;"),
    ("guard: a string constant is scanned for the clause", "src/asof.cho", "            } else if c == '\\'' {\n                mode = 1;", "            } else if false {\n                mode = 1;"),
    ("guard: the table's name is not the alias when none is given", "src/asof.cho", "                    if !is_at(out[0..n], i, \" as \\\"\") {", "                    if false {"),
    ("guard: a given alias is followed by another", "src/asof.cho", "                    if !is_at(out[0..n], i, \" as \\\"\") {", "                    if true {"),
    ("guard: the commit id is cut short", "src/asof.cho", "out[i + 8..i + 8 + 64]);", "out[i + 8..i + 8 + 63]);"),
    ("guard: a statement's id is not recorded", "src/guard.cho", "ir.id(contents(iw)[0..w], ids[32 * nst..32 * nst + 32]);", "nst = nst + 0;"),
    ("guard: a statement's IR is not recorded", "src/guard.cho", "irat = build.store_record(irs, irat, contents(iw)[0..w]);", "irat = irat + 0;"),
    ("guard: a statement's effects are not recorded", "src/guard.cho", "effat = emit_effects(sr, effs, effat);", "effat = effat + 0;"),
    ("guard: a message of too many statements is cut", "src/guard.cho", "} else if 32 * (nst + 1) > len(ids) {", "} else if false {"),
    ("guard: an effect's target is dropped", "src/guard.cho", "w = build.put_bytes(effs, w, key[1..len(key)]);", "w = build.put_bytes(effs, w, key[1..1]);"),
    ("guard: denied effects are not checked", "src/guard.cho", "                                                                        if dk >= 0 {", "                                                                        if false {"),
    ("guard: only the first effect is checked", "src/guard.cho", "    while e < map.entries(set) {\n        if map.is_live(set, e) {", "    while e < 1 {\n        if map.is_live(set, e) {"),
    ("guard: a denied effect is allowed to pass", "src/guard.cho", "                denied = token.effect_denied(tk, enc, 0, 1);", "                denied = false;"),
    ("guard: the effect's length is off", "src/guard.cho", "                enc[2] = byte_of((len(key) - 1) % 256);", "                enc[2] = byte_of((len(key) - 2) % 256);"),
    ("guard: statements are not separated", "src/guard.cho", "                                                                if i > 0 {", "                                                                if i > 1 {"),
    ("guard: the effects are inferred as v1", "src/guard.cho", "ir.infer(heap, set, contents(iw)[0..w], 2, vd[14..16])", "ir.infer(heap, set, contents(iw)[0..w], 1, vd[14..16])"),
    ("guard: a lexer refusal is a parser refusal", "src/guard.cho", "mark(vd, 1, 0 - n, 0 - 1, 0);", "mark(vd, 2, 0 - n, 0 - 1, 0);"),
    ("guard: the refused statement is not counted", "src/guard.cho", "mark(vd, 2, 0 - pq, contents(sw)[3], i);", "mark(vd, 2, 0 - pq, contents(sw)[3], 0);"),
    ("guard: a denied effect is 0A000", "src/guard.cho", "    if vd[0] == 3 {\n        return \"42501\";", "    if vd[0] == 3 {\n        return \"0A000\";"),
    ("guard: an unknown column is 0A000", "src/guard.cho", "        if c == 21 {\n            return \"42703\";", "        if c == 21 {\n            return \"0A000\";"),
    ("guard: an unknown table is 42703", "src/guard.cho", "        if c == 20 {\n            return \"42P01\";", "        if c == 20 {\n            return \"42703\";"),
    ("guard: a lowering refusal is lost", "src/guard.cho", "                                                                if w < 0 {\n                                                                    mark(vd, 2, 0 - w, contents(scw)[1], i);", "                                                                if false {\n                                                                    mark(vd, 2, 0 - w, contents(scw)[1], i);"),
    ("guard: the rendering is not appended", "src/guard.cho", "                                                                        written = written + rl;", "                                                                        written = written + 0;"),
]


# Mutants that cannot be killed because they change nothing observable, with the reason. Empty: every mutant above
# changes behaviour, and the ones that looked equivalent (the count guard against the bytes left) are not listed
# because they are not mutants here: removing the guard leaves every field read bounds-checked, so the verdict is the
# same and only the allocation is not bounded (spec §1), which a verdict cannot show.
EQUIVALENT = []


def run_login(cancho):
    survivors = []
    for label, rel, old, new in LOGIN:
        with tempfile.TemporaryDirectory() as tmp:
            work = Path(tmp)
            shutil.copytree(ROOT / "src", work / "src")
            shutil.copytree(ROOT / "tests", work / "tests", ignore=shutil.ignore_patterns("__pycache__"))
            f = work / rel
            text = f.read_text()
            if text.count(old) != 1:
                print("STALE  %-48s original text occurs %d times" % (label, text.count(old)))
                survivors.append(label)
                continue
            f.write_text(text.replace(old, new))
            files = [str(work / "tests/login_test.cho"), str(work / "tests/login_cases.cho")] + sorted(
                str(p) for p in (work / "src").glob("*.cho") if p.name in ("commit.cho", "login.cho")) + token_package()
            r = subprocess.run([cancho, "test"] + files + ["--std"], capture_output=True, text=True)
            if r.returncode == 0:
                print("SURVIVED %-46s every login test passes" % label)
                survivors.append(label)
            elif "error" in (r.stdout + r.stderr).lower() and "running" not in r.stdout:
                print("BROKEN %-48s does not build: %s" % (label, (r.stdout + r.stderr).strip()[:160]))
                survivors.append(label)
            else:
                failed = [l.split()[1] for l in r.stdout.splitlines() if l.startswith("test ") and "FAILED" in l]
                print("killed   %-46s by %s" % (label, ", ".join(failed) or "a trap"))
    print("%d mutants, %d not killed" % (len(LOGIN), len(survivors)))
    return 1 if survivors else 0


def run_lower(cancho):
    only = os.environ.get("MUTANT_ONLY")
    table = [m for m in LOWER if not only or only in m[0]]
    survivors = []
    for label, rel, old, new in table:
        with tempfile.TemporaryDirectory() as tmp:
            work = Path(tmp)
            shutil.copytree(ROOT / "src", work / "src")
            f = work / rel
            text = f.read_text()
            if text.count(old) != 1:
                print("STALE  %-48s original text occurs %d times" % (label, text.count(old)))
                survivors.append(label)
                continue
            f.write_text(text.replace(old, new))
            exe = work / "lowercheck"
            srcs = [str(work / "src" / n) for n in ("lex.cho", "parse.cho", "stmt.cho", "lower.cho", "colname.cho")]
            b = subprocess.run([cancho, "build", "--std", str(ROOT / "proxy/lowercheck.cho")] + srcs + ["-o", str(exe)],
                               capture_output=True, text=True)
            if b.returncode != 0:
                print("BROKEN %-48s does not build: %s" % (label, (b.stdout + b.stderr).strip()[:160]))
                survivors.append(label)
                continue
            r = subprocess.run([sys.executable, str(ROOT / "tests/lower_check.py"), str(exe), str(ROOT / "build/verify")],
                               capture_output=True, text=True)
            if r.returncode == 0:
                print("SURVIVED %-46s every lowering case passes" % label)
                survivors.append(label)
            else:
                first = [l for l in r.stdout.splitlines() if l.startswith("FAIL")]
                print("killed   %-46s by %d case(s), e.g. %s" % (label, len(first), first[0][5:60] if first else "a crash"))
    print("%d mutants, %d not killed" % (len(table), len(survivors)))
    return 1 if survivors else 0


def run_guard(cancho):
    only = os.environ.get("MUTANT_ONLY")
    table = [m for m in GUARD if not only or only in m[0]]
    survivors = []
    names = ("commit.cho", "lex.cho", "parse.cho", "stmt.cho", "lower.cho", "colname.cho", "ir.cho", "guard.cho", "build.cho", "asof.cho")
    for label, rel, old, new in table:
        with tempfile.TemporaryDirectory() as tmp:
            work = Path(tmp)
            shutil.copytree(ROOT / "src", work / "src")
            f = work / rel
            text = f.read_text()
            if text.count(old) != 1:
                print("STALE  %-48s original text occurs %d times" % (label, text.count(old)))
                survivors.append(label)
                continue
            f.write_text(text.replace(old, new))
            exe = work / "guardcheck"
            b = subprocess.run([cancho, "build", "--std", str(ROOT / "proxy/guardcheck.cho")] + [str(work / "src" / n) for n in names] + token_package() + ["-o", str(exe)],
                               capture_output=True, text=True)
            if b.returncode != 0:
                print("BROKEN %-48s does not build: %s" % (label, (b.stdout + b.stderr).strip()[:160]))
                survivors.append(label)
                continue
            r = subprocess.run([sys.executable, str(ROOT / "tests/guard_check.py"), str(exe)], capture_output=True, text=True)
            if r.returncode == 0:
                print("SURVIVED %-46s every guard case passes" % label)
                survivors.append(label)
            else:
                first = [l for l in r.stdout.splitlines() if l.startswith("FAIL")]
                print("killed   %-46s by %d case(s), e.g. %s" % (label, len(first), first[0][5:60] if first else "a crash"))
    print("%d mutants, %d not killed" % (len(table), len(survivors)))
    return 1 if survivors else 0


def run_build(cancho):
    only = os.environ.get("MUTANT_ONLY")
    table = [m for m in BUILD if not only or only in m[0]]
    survivors = []
    for label, rel, old, new in table:
        with tempfile.TemporaryDirectory() as tmp:
            work = Path(tmp)
            shutil.copytree(ROOT / "src", work / "src")
            f = work / rel
            text = f.read_text()
            if text.count(old) != 1:
                print("STALE  %-48s original text occurs %d times" % (label, text.count(old)))
                survivors.append(label)
                continue
            f.write_text(text.replace(old, new))
            exe = work / "buildcheck"
            b = subprocess.run([cancho, "build", "--std", str(ROOT / "proxy/buildcheck.cho"), str(work / "src/build.cho"), str(work / "src/commit.cho"), "-o", str(exe)],
                               capture_output=True, text=True)
            if b.returncode != 0:
                print("BROKEN %-48s does not build: %s" % (label, (b.stdout + b.stderr).strip()[:160]))
                survivors.append(label)
                continue
            r = subprocess.run([sys.executable, str(ROOT / "tests/build_check.py"), str(exe)], capture_output=True, text=True, timeout=600)
            if r.returncode == 0:
                print("SURVIVED %-46s every build check passes" % label)
                survivors.append(label)
            else:
                first = [l for l in r.stdout.splitlines() if l.startswith("FAIL")]
                print("killed   %-46s by %d check(s), e.g. %s" % (label, len(first), first[0][5:60] if first else "a crash"))
    print("%d mutants, %d not killed" % (len(table), len(survivors)))
    return 1 if survivors else 0


STATE = [
    # ---- src/state.cho (docs/spec/state.md), judged by tests/state_check.py
    ("state: a leaf has another domain prefix", "src/state.cho", '"cancho-db/fact/v1"', '"cancho-db/fact/v2"'),
    ("state: a node has another domain prefix", "src/state.cho", '"cancho-db/node/v1"', '"cancho-db/node/v2"'),
    ("state: an unpaired last hash is dropped", "src/state.cho", "if m % 2 == 1 {", "if m % 2 == 2 {"),
    ("state: a node pairs a hash with itself", "src/state.cho", "both[32 + j] = lv[64 * k + 32 + j];", "both[32 + j] = lv[64 * k + j];"),
    ("state: changes counts one fact too many", "src/state.cho", "build.put_be(cnt, 0, n, 4);", "build.put_be(cnt, 0, n + 1, 4);"),
    ("state: the parent count is not in state", "src/state.cho", "build.put_bytes(head, build.put_be(head, 0, np, 1), parents);", "build.put_bytes(head, build.put_be(head, 0, 0, 1), parents);"),
    ("state: a zero image is accepted", "src/state.cho", "if len(old) == 32 && is_zero(old) || len(new) == 32 && is_zero(new) {", "if false {"),
    ("state: kind 3 is accepted", "src/state.cho", "if kind < 0 || kind > 2 {", "if kind < 0 || kind > 3 {"),
    ("state: a table of 256 bytes is accepted", "src/state.cho", "len(table) > 255", "len(table) > 256"),
    ("state: a delete has a new image", "src/state.cho", "    if kind == 2 {\n        want_new = 0;", "    if kind == 1 {\n        want_new = 0;"),
    ("state: the table sorts after the key", "src/state.cho", "    if c != 0 {\n        return c < 0;", "    if c != 0 {\n        return c > 0;"),
    ("state: a repeated key is in order", "src/state.cho", "return cmp(p1, p2) < 0;", "return cmp(p1, p2) <= 0;"),
    ("state: a prefix sorts after its extension", "src/state.cho", "    return len(x) - len(y);", "    return len(y) - len(x);"),
    ("state: the kind is not in the encoding", "src/state.cho", "n = build.put_be(out, n, kind, 1);", "n = build.put_be(out, n, 0, 1);"),
    # ---- tools/state.py
    ("state.py: the empty root is not zero", "tools/state.py", "root = level[0] if level else ZERO", "root = level[0] if level else sha(b'')"),
    ("state.py: an unpaired hash is dropped", "tools/state.py", "        if len(level) % 2:\n            nxt.append(level[-1])", "        if False:\n            nxt.append(level[-1])"),
    ("state.py: a repeated key is in order", "tools/state.py", "not (last < (table, pk))", "not (last <= (table, pk))"),
    ("state.py: a short image is accepted", "tools/state.py", "len(old) != 32) or (new is not None and len(new) != 32)", "len(old) > 32) or (new is not None and len(new) > 32)"),
    ("state.py: state leaves out the parent count", "tools/state.py", "bytes([len(parent_states)]), *parent_states", "b'', *parent_states"),
    ("state.py: parents' states are reversed", "tools/state.py", "bytes([len(parent_states)]), *parent_states", "bytes([len(parent_states)]), *reversed(parent_states)"),
]


def run_state(cancho):
    only = os.environ.get("MUTANT_ONLY")
    table = [m for m in STATE if not only or only in m[0]]
    survivors = []
    for label, rel, old, new in table:
        with tempfile.TemporaryDirectory() as tmp:
            work = Path(tmp)
            for d in ("src", "tools", "proxy"):
                shutil.copytree(ROOT / d, work / d, ignore=shutil.ignore_patterns("__pycache__"))
            (work / "tests").mkdir()
            shutil.copy(ROOT / "tests/state_check.py", work / "tests/state_check.py")
            shutil.copy(ROOT / "tests/state_cases.txt", work / "tests/state_cases.txt")
            f = work / rel
            text = f.read_text()
            if text.count(old) != 1:
                print("STALE  %-48s original text occurs %d times" % (label, text.count(old)))
                survivors.append(label)
                continue
            f.write_text(text.replace(old, new))
            exe = work / "statecheck"
            b = subprocess.run([cancho, "build", "--std", str(work / "proxy/statecheck.cho"), str(work / "src/state.cho"), str(work / "src/build.cho"), str(work / "src/commit.cho"), "-o", str(exe)],
                               capture_output=True, text=True)
            if b.returncode != 0:
                print("BROKEN %-48s does not build: %s" % (label, (b.stdout + b.stderr).strip()[:160]))
                survivors.append(label)
                continue
            r = subprocess.run([sys.executable, str(work / "tests/state_check.py"), str(exe)], capture_output=True, text=True, timeout=600)
            if r.returncode == 0:
                print("SURVIVED %-46s every state check passes" % label)
                survivors.append(label)
            else:
                first = [l for l in r.stdout.splitlines() if l.startswith("FAIL")]
                print("killed   %-46s by %d check(s), e.g. %s" % (label, len(first), first[0][5:70] if first else "a crash"))
    print("%d mutants, %d not killed" % (len(table), len(survivors)))
    return 1 if survivors else 0


def run_store(cancho):
    only = os.environ.get("MUTANT_ONLY")
    table = [m for m in STORE if not only or only in m[0]]
    survivors = []
    for label, rel, old, new in table:
        with tempfile.TemporaryDirectory() as tmp:
            work = Path(tmp)
            shutil.copytree(ROOT / "src", work / "src")
            f = work / rel
            text = f.read_text()
            if text.count(old) != 1:
                print("STALE  %-48s original text occurs %d times" % (label, text.count(old)))
                survivors.append(label)
                continue
            f.write_text(text.replace(old, new))
            exe = work / "storecheck"
            b = subprocess.run([cancho, "build", "--std", str(ROOT / "proxy/storecheck.cho")] + [str(work / "src" / n) for n in ("store.cho", "build.cho", "commit.cho", "l1.cho", "ir.cho")] + ["-o", str(exe)],
                               capture_output=True, text=True)
            if b.returncode == 0 and label.startswith("erase-store:"):
                exe = work / "erasecheck"
                b = subprocess.run([cancho, "build", "--std", str(ROOT / "proxy/erasecheck.cho")] + [str(work / "src" / n) for n in ("store.cho", "build.cho", "commit.cho", "l1.cho", "ir.cho")] + ["-o", str(exe)],
                                   capture_output=True, text=True)
            if b.returncode != 0:
                print("BROKEN %-48s does not build: %s" % (label, (b.stdout + b.stderr).strip()[:160]))
                survivors.append(label)
                continue
            try:
                judge = "erase_store_check.py" if label.startswith("erase-store:") else "store_check.py"
                r = subprocess.run([sys.executable, str(ROOT / "tests" / judge), str(exe)], capture_output=True, text=True, timeout=300)
                rc, out = r.returncode, r.stdout
            except subprocess.TimeoutExpired:
                rc, out = 1, "FAIL timed out"
            if rc == 0:
                print("SURVIVED %-46s every store check passes" % label)
                survivors.append(label)
            else:
                first = [l for l in out.splitlines() if l.startswith("FAIL")]
                print("killed   %-46s by %d check(s), e.g. %s" % (label, len(first), first[0][5:60] if first else "a crash"))
    print("%d mutants, %d not killed" % (len(table), len(survivors)))
    return 1 if survivors else 0


# ---- sql/capture.sql, judged by tests/capture_check.py (the capture, the event trigger and cdb.fork)
SQL = [
    ("sql: the delta rows do not say their schema", "sql/capture.sql", "sc text := TG_TABLE_SCHEMA;", "sc text := 'public';"),
    ("sql: a table made in a branch schema is not tracked", "sql/capture.sql", "ns not like 'cdb\\_b\\_%')", "ns not like 'zzz')"),
    ("sql: track_all skips the branches", "sql/capture.sql", "where (s.nspname = 'public' or s.nspname like 'cdb\\_b\\_%') and c.relkind = 'r' order by c.oid loop", "where s.nspname = 'public' and c.relkind = 'r' order by c.oid loop"),
    ("sql: two installs at once are not one after the other", "sql/capture.sql", "    perform pg_advisory_xact_lock(hashtext('cdb.track_all'));\n", ""),
    ("sql: untrackable skips the branches", "sql/capture.sql", "     where (n.nspname = 'public' or n.nspname like 'cdb\\_b\\_%') and c.relkind in ('r', 'p')\n       and (c.relkind", "     where n.nspname = 'public' and c.relkind in ('r', 'p')\n       and (c.relkind"),
    ("sql fork: the copy is tracked while it is filled (it records facts)", "sql/capture.sql", "        continue when current_setting('cdb.forking', true) = 'on';", "        continue when false;"),
    ("sql fork: the copy is not tracked afterwards", "sql/capture.sql", "        perform cdb.track(r.t);\n    end loop;\n    perform set_config('cdb.forking', 'off', true);", "        null;\n    end loop;\n    perform set_config('cdb.forking', 'off', true);"),
    ("sql fork: the foreign keys are not copied", "sql/capture.sql", "        execute stmt;", "        null;"),
    ("sql fork: an identity counter skips a number", "sql/capture.sql", "0) + 1, false)', pg_get_serial_sequence", "0) + 1, true)', pg_get_serial_sequence"),
    ("sql fork: a generated column is inserted", "sql/capture.sql", "where a.attrelid = format('%I.%I', src, r.relname)::regclass and a.attnum > 0 and not a.attisdropped and a.attgenerated = '';", "where a.attrelid = format('%I.%I', src, r.relname)::regclass and a.attnum > 0 and not a.attisdropped;"),
    ("sql fork: the rows are not copied", "sql/capture.sql", "select %s from %I.%I', dst, r.relname, cols, cols, src, r.relname);", "select %s from %I.%I where false', dst, r.relname, cols, cols, src, r.relname);"),
    ("sql asof: the later deltas do not exclude the current rows", "sql/capture.sql", "where d.sch = %2$L and d.tbl = %3$L and (d.ord > %4$s or d.ord is null and d.xid = txid_current()) and d.pk", "where d.sch = %2$L and d.tbl = %3$L and (d.ord > %4$s + 1000000000 or d.ord is null and d.xid = txid_current()) and d.pk"),
    ("sql asof: the latest later delta is used, not the earliest", "sql/capture.sql", "order by d.pk, coalesce(d.ord, 9223372036854775807), d.seq) e", "order by d.pk, coalesce(d.ord, 9223372036854775807) desc, d.seq desc) e"),
    ("sql asof: a later insert has an old image", "sql/capture.sql", "         where e.old_row is not null", "         where true"),
    ("sql asof: the writes of the transaction asking are in the past", "sql/capture.sql", "(d.ord > %4$s or d.ord is null and d.xid = txid_current()) order by d.pk", "d.ord > %4$s order by d.pk"),
    ("sql ord: a commit of any branch is found", "sql/capture.sql", "where m.commit_id = decode(h, 'hex') and m.sch = sc;", "where m.commit_id = decode(h, 'hex');"),
    ("sql ord: history before ord is let through", "sql/capture.sql", "    if exists (select 1 from cdb.delta d where d.sch = sc and d.commit_id is not null and d.ord is null) then", "    if false and exists (select 1 from cdb.delta d where d.sch = sc and d.commit_id is not null and d.ord is null) then"),
    ("sql ord: an unknown commit is not refused", "sql/capture.sql", "    if o is null then\n        raise exception 'as-of-unknown-commit", "    if false then\n        raise exception 'as-of-unknown-commit"),
    ('sql merge: a conflict is not counted', "sql/capture.sql", '(select count(*) from m where tj is distinct from bj and sj is distinct from bj and tj is distinct from sj),', '(select count(*) from m where tj is distinct from bj and sj is distinct from bj and tj is distinct from sj and false),'),
    ('sql merge: two equal changes are a conflict', "sql/capture.sql", '(select count(*) from m where tj is distinct from bj and sj is distinct from bj and tj is distinct from sj),', '(select count(*) from m where tj is distinct from bj and sj is distinct from bj),'),
    ("sql merge: the source's inserts are not applied", "sql/capture.sql", "(select coalesce(jsonb_agg(sj), '[]') from m where tj is not distinct from bj and sj is distinct from bj and sj is not null and tj is null)", "(select '[]'::jsonb)"),
    ("sql merge: the source's updates are not applied", "sql/capture.sql", "(select coalesce(jsonb_agg(sj), '[]') from m where tj is not distinct from bj and sj is distinct from bj and sj is not null and tj is not null),", "(select '[]'::jsonb),"),
    ("sql merge: the source's deletes are not applied", "sql/capture.sql", "(select coalesce(jsonb_agg(k), '[]') from m where tj is not distinct from bj and sj is distinct from bj and sj is null),", "(select '[]'::jsonb),"),
    ('sql merge: deletes are applied parents first', "sql/capture.sql", '        for i in reverse n .. 1 loop', '        for i in 1 .. n loop'),
    ('sql merge: updates and inserts are applied children first', "sql/capture.sql", '        -- updates and inserts, parents first\n        for i in 1 .. n loop', '        -- updates and inserts, parents first\n        for i in reverse n .. 1 loop'),
    ('sql merge: a constraint violation is not reported as one', "sql/capture.sql", '    exception when integrity_constraint_violation then', '    exception when no_data_found then'),
    ('sql merge: tables with other columns are merged', "sql/capture.sql", '    foreach t in array tabs loop\n        if (select array_agg(a.attname', '    foreach t in array tabs loop\n        if false and (select array_agg(a.attname'),
    ('sql merge: a table only one side has is merged', "sql/capture.sql", '    if tabs is distinct from (select', '    if false and tabs is distinct from (select'),
    ("sql merge: the base is the target's state", "sql/capture.sql", 'from (select jsonb_build_array(%1$s) as k, to_jsonb(%7$I) as j from cdb.asof(null::%2$I.%3$I, %4$s) %7$I) b', 'from (select jsonb_build_array(%1$s) as k, to_jsonb(%7$I) as j from %5$I.%3$I %7$I) b'),
    ("sql alias: a row alias may be a column's name", "sql/capture.sql", '    while exists (select 1 from pg_attribute where attrelid = rel and attname = a', '    while false and exists (select 1 from pg_attribute where attrelid = rel and attname = a'),
    ("sql alias: the capture's aliases are fixed", "sql/capture.sql", "    ao := cdb.free_alias(tbl, 'cdb_o');", "    ao := 'cdb_o';"),
    ("sql fork: the source's own schema is copied from, whatever was asked", "sql/capture.sql", "where s.nspname = src and c.relkind = 'r' order by c.relname loop", "where s.nspname = 'public' and c.relkind = 'r' order by c.relname loop"),
]


def run_sql(cancho):
    only = os.environ.get("MUTANT_ONLY")
    table = [m for m in SQL if not only or only in m[0]]
    survivors = []
    for label, rel, old, new in table:
        with tempfile.TemporaryDirectory() as tmp:
            work = Path(tmp)
            for d in ("sql", "tools"):
                shutil.copytree(ROOT / d, work / d, ignore=shutil.ignore_patterns("__pycache__"))
            (work / "tests").mkdir()
            shutil.copy(ROOT / "tests" / "capture_check.py", work / "tests" / "capture_check.py")
            shutil.copy(ROOT / "tests" / "merge_check.py", work / "tests" / "merge_check.py")
            f = work / rel
            text = f.read_text()
            if text.count(old) != 1:
                print("STALE  %-48s original text occurs %d times" % (label, text.count(old)))
                survivors.append(label)
                continue
            f.write_text(text.replace(old, new))
            try:
                judge = "merge_check.py" if label.startswith("sql merge:") else "capture_check.py"
                r = subprocess.run([sys.executable, str(work / "tests" / judge)], capture_output=True, text=True, timeout=900, env=dict(os.environ, MERGE_TRIALS="40"))
                rc, out = r.returncode, r.stdout + r.stderr
            except subprocess.TimeoutExpired:
                rc, out = 1, "FAIL timed out"
            if rc == 0:
                print("SURVIVED %-46s every capture check passes" % label)
                survivors.append(label)
            else:
                first = [l for l in out.splitlines() if l.startswith("FAIL")]
                print("killed   %-46s by %d check(s), e.g. %s" % (label, len(first), first[0][5:70] if first else "a crash: " + out.strip().splitlines()[-1][:60]))
    print("%d mutants, %d not killed" % (len(table), len(survivors)))
    return 1 if survivors else 0


# ---- the L3a verifier (tools/l3a.py), judged by the golden cases of tests/l3a and, for the live comparison, tests/l3a_e2e.py
L3A = [
    ("l3a: the store's magic is not checked", 'if not lines or lines[0] not in ("CHODBDL1", "CHODBDL2"):', 'if False:'),
    ('l3a: a line may have any number of fields', '        if len(f) != (9 if version == 1 else 13):', '        if False:'),
    ('l3a: a seq may repeat', ' or int(f[0]) in seen:', ':'),
    ('l3a: a seq may have a leading zero', '(len(f[0]) > 1 and f[0][0] == "0") or ', ''),
    ('l3a: hex may be in capitals', 'any(c not in "0123456789abcdef" for c in text)', 'any(c not in "0123456789abcdefABCDEF" for c in text)'),
    ('l3a: a hash may be any length', 'if nbytes is not None and len(b) != nbytes:', 'if False:'),
    ('l3a: a row may have no hash at all', 'if row["old_hash"] is None and row["new_hash"] is None:', 'if False:'),
    ("l3a: the base's magic is not checked", 'if not lines or lines[0] != "CHODBBS%d" % version:', 'if False:'),
    ('l3a: a row of no commit of the log is let through', 'if r["commit"] not in ids:', 'if False:'),
    ("l3a: a row in another branch's schema is let through", 'if any(r["schema"] != schema_of(branch, first) for r in mine):', 'if False:'),
    ('l3a: rows on a commit that only read are let through', 'if mine and not any(k in (1, 2, 3) for k in kinds):', 'if False:'),
    ('l3a: an image need not be its hash', 'or (h is not None and hash_image(im) != h):', ':'),
    ('l3a: an image may lack its hash or a hash its image', 'if (h is None) != (im is None) or (h is not None', 'if (h is not None'),
    ('l3a: changes are not compared', 'if verdict != "ok " + changes.hex():', 'if False:'),
    ('l3a: netting takes the first new image', '            per[k][1] = r["new_hash"]', '            pass'),
    ('l3a: netting does not order by seq', 'for r in sorted(rows, key=lambda r: r["seq"]):', 'for r in list(rows):'),
    ('l3a: every fact is an update', '0 if o is None else 2 if n is None else 1', '1'),
    ('l3a: facts that net to nothing are facts', '        if o == n:\n            continue\n', ''),
    ('l3a: state is not compared', 'or ref.state([state_of[p] for p in parents], changes) != state:', 'or False:'),
    ("l3a: a merge's parents are taken in the other order", 'ref.state([state_of[p] for p in parents], changes)', 'ref.state([state_of[p] for p in reversed(parents)], changes)'),
    ('l3a: an insert of a key that is there is let through', '                if cur is not None:\n                    raise Reject("replay-precondition", i)', '                if False:\n                    raise Reject("replay-precondition", i)'),
    ('l3a: an update from another image is let through', 'elif cur is None or cur != o:', 'elif cur is None:'),
    ('l3a: a fork starts empty', 'maps[branch] = dict(maps[src])', 'maps[branch] = {}'),
    ("l3a: a fork shares the source's rows", 'maps[branch] = dict(maps[src])', 'maps[branch] = maps[src]'),
    ('l3a: a fork from an older commit is accepted', 'if last.get(src) != parents[0]:', 'if False:'),
    ("l3a: the base is not the first branch's", 'maps[branch] = dict(base) if branch == first else {}', 'maps[branch] = {}'),
    ('l3a: every branch is in the first schema', 'return "public" if branch == first else "cdb_b_" + branch', 'return "public"'),
    ('l3a: the last line may lack its newline', '    if data and not data.endswith("\\n"):', '    if False:'),
    ('l3a: a key may be twice in the base', '        if k in base:', '        if False:'),
    ('l3a v2: a salt need not make the hash', '                elif (im is None) != (sa is None) or (im is not None and hash_image(im, sa) != h):', '                elif (im is None) != (sa is None):'),
    ('l3a v2: a salt may lack its hash', '                    if im is not None or sa is not None:', '                    if im is not None:'),
    ('l3a v2: an image may lack its salt', '                elif (im is None) != (sa is None) or (im is not None and hash_image(im, sa) != h):', '                elif (im is not None and hash_image(im, sa) != h):'),
    ('l3a v2: the commitment need not be the key', '(r["key_plain"] is not None and key_commit(r["key_plain"], r["key_salt"]) != r["key"])', 'False'),
    ('l3a v2: a plain key may lack its salt', 'if (r["key_plain"] is None) != (r["key_salt"] is None) or (r["key_plain"] is not None and', 'if (r["key_plain"] is not None and r["key_salt"] is not None and'),
    ('l3a v2: erased keys are not counted', ' or r["key_plain"] is None)', ')'),
    ('l3a v2: erased images are not counted', '(r["old_hash"] is not None and r["old_image"] is None) or (r["new_hash"] is not None and r["new_image"] is None) or ', ''),
    ('l3a v2: the commitment may be any length', 'key=hexb(f[4], "key", 32 if version == 2 else None),', 'key=hexb(f[4], "key"),'),
    ('l3a v2: an old salt may be any length', 'old_salt=hexb(f[9], "salt", 16, True)', 'old_salt=hexb(f[9], "salt", None, True)'),
    ('l3a v2: a new salt may be any length', 'new_salt=hexb(f[10], "salt", 16, True)', 'new_salt=hexb(f[10], "salt", None, True)'),
    ('l3a v2: a key salt may be any length', 'key_salt=hexb(f[12], "salt", 16, True)', 'key_salt=hexb(f[12], "salt", None, True)'),
    ('l3a v2: the live row hash ignores the salt', 'hash_image(hexb(f[4], "image"), hexb(f[5], "salt", 16))', 'hash_image(hexb(f[4], "image"))'),
    ('l3a v2: the live key ignores its salt', 'key_commit(hexb(f[2], "key"), hexb(f[3], "salt", 16))', 'key_commit(hexb(f[2], "key"), bytes(16))'),
    ('l3a v2: the base row hash ignores the salt', 'h = hash_image(hexb(f[3], "image"), hexb(f[4], "salt", 16))', 'h = hash_image(hexb(f[3], "image"), bytes(16))'),
    ('l3a v2: the base key ignores its salt', 'k = (hexb(f[0], "table"), key_commit(hexb(f[1], "key"), hexb(f[2], "salt", 16)))', 'k = (hexb(f[0], "table"), key_commit(hexb(f[1], "key"), bytes(16)))'),
    ('l3a v2: the keys are not checked', '        if version == 2:\n            for r in mine:\n                if (r["key_plain"]', '        if version == 2 and False:\n            for r in mine:\n                if (r["key_plain"]'),
    ('l3a: the live tables are not compared', '        if seen[b] != m:', '        if False:'),
]


def run_l3a(cancho):
    only = os.environ.get("MUTANT_ONLY")
    survivors, count = [], 0
    for label, old, new in L3A:
        if only and only not in label:
            continue
        count += 1
        with tempfile.TemporaryDirectory() as tmp:
            work = Path(tmp)
            shutil.copytree(ROOT / "tools", work / "tools", ignore=shutil.ignore_patterns("__pycache__"))
            (work / "tests").mkdir()
            shutil.copytree(ROOT / "tests" / "l3a", work / "tests" / "l3a")
            shutil.copy(ROOT / "tests" / "l3a_check.py", work / "tests" / "l3a_check.py")
            f = work / "tools" / "l3a.py"
            text = f.read_text()
            if text.count(old) != 1:
                print("STALE  %-48s original text occurs %d times" % (label, text.count(old)))
                survivors.append(label)
                continue
            f.write_text(text.replace(old, new))
            verifier = "%s %s" % (sys.executable, f)
            if label.startswith("l3a live:"):
                cmd = [sys.executable, str(ROOT / "tests" / "l3a_e2e.py"), str(ROOT / "build" / "proxy"), verifier]
            else:
                cmd = [sys.executable, str(work / "tests" / "l3a_check.py"), verifier]
            try:
                r = subprocess.run(cmd, capture_output=True, text=True, timeout=600)
                rc, out = r.returncode, r.stdout
            except subprocess.TimeoutExpired:
                rc, out = 1, "FAIL timed out"
            if rc == 0:
                print("SURVIVED %-46s every L3a check passes" % label)
                survivors.append(label)
            else:
                first = [l for l in out.splitlines() if l.startswith("FAIL")]
                print("killed   %-46s by %d case(s), e.g. %s" % (label, len(first), first[0][5:70] if first else "a crash"))
    print("%d mutants, %d not killed" % (count, len(survivors)))
    return 1 if survivors else 0

# ---- the L3a verifier in cancho (src/l3a.cho), judged by the golden cases of tests/l3a
L3A_CHO = [
    ("l3a-cho: the store's magic is not checked", "    if !bytes.starts_with(text, magic) {", "    if false {"),
    ("l3a-cho: the first line may go on", "    if first != len(magic) || int_of(text[len(text) - 1]) != 10 {", "    if int_of(text[len(text) - 1]) != 10 {"),
    ("l3a-cho: a line may have more fields than it should", "    return count == n;", "    return count <= n;"),
    ("l3a-cho: a seq may not be digits", "                if int_of(text[k]) < '0' || int_of(text[k]) > '9' {", "                if false {"),
    ("l3a-cho: a seq may have a leading zero", "            if se - sa > 1 && int_of(text[sa]) == '0' {", "            if false {"),
    ("l3a-cho: a seq may repeat", "            if seen {\n                good = false;", "            if false {\n                good = false;"),
    ("l3a-cho: the last line may lack its newline", "    if first != len(magic) || int_of(text[len(text) - 1]) != 10 {", "    if first != len(magic) {"),
    ("l3a-cho: a key may be twice in the base", "            if twice {\n                rule = store_malformed();", "            if false {\n                rule = store_malformed();"),
    ("l3a-cho v2: a version 2 store is read as version 1", '    if bytes.starts_with(text, "CHODBDL2") {', '    if false {'),
    ("l3a-cho v2: the commitment may be any length", "            if meta[b + 9] - meta[b + 8] != 64 {", "            if false {"),
    ("l3a-cho v2: an old or new salt may be any length", "                if se != sa && (se - sa != 32 || !hex_text(text, sa, se)) {", "                if se != sa && !hex_text(text, sa, se) {"),
    ("l3a-cho v2: a plain key need not be hex", "            if good && meta[b + 23] != meta[b + 22] && !hex_text(text, meta[b + 22], meta[b + 23]) {", "            if false {"),
    ("l3a-cho v2: a key salt may be any length", "            if good && meta[b + 25] != meta[b + 24] && (meta[b + 25] - meta[b + 24] != 32 || !hex_text(text, meta[b + 24], meta[b + 25])) {", "            if good && meta[b + 25] != meta[b + 24] && !hex_text(text, meta[b + 24], meta[b + 25]) {"),
    ("l3a-cho v2: a base or dump salt may be any length", "(f == salt_a || f == salt_b) && fe - fa != 32", "false"),
    ("l3a-cho v2: a salt may lack its hash", "                            if ie > ia || se > sa {", "                            if ie > ia {"),
    ("l3a-cho v2: an image may lack its salt", "                        } else if ie > ia != se > sa {", "                        } else if false {"),
    ("l3a-cho v2: a salt need not make the hash", "                            state.row_hash2(salt16, big[0..n], tmp32);\n                            if !same32(tmp32, 0, hs, 32 * (2 * row + side)) {", "                            state.row_hash2(salt16, big[0..n], tmp32);\n                            if false {"),
    ("l3a-cho v2: a plain key may lack its salt", "                if pe > pa != ke > ka {", "                if false {"),
    ("l3a-cho v2: the commitment need not be the key", "                    state.hexdec(dtext, dmeta[m + 8], dmeta[m + 9], kb32, 0);\n                    if !same32(tmp32, 0, kb32, 0) {", "                    state.hexdec(dtext, dmeta[m + 8], dmeta[m + 9], kb32, 0);\n                    if false {"),
    ("l3a-cho v2: the base row hash ignores the salt", "                state.row_hash2(salt16, big[0..n2], tmp32);", "                state.row_hash(big[0..n2], tmp32);"),
    ("l3a-cho v2: the base key ignores its salt", "                state.key_commit(salt16, big[0..n], tmp32);\n                hex_put(lh, 64 * k, tmp32);", "                state.key_commit(kb32, big[0..n], tmp32);\n                hex_put(lh, 64 * k, tmp32);"),
    ("l3a-cho v2: the live row hash ignores the salt", "                        state.row_hash2(salt16, big[0..n], tmp32);\n                    } else {", "                        state.row_hash(big[0..n], tmp32);\n                    } else {"),
    ("l3a-cho v2: the live key ignores its salt", "                        state.key_commit(salt16, big[0..pn], tmp32);", "                        state.key_commit(kb32, big[0..pn], tmp32);"),
    ("l3a-cho v2: erased keys are not counted", "                if old_erased || new_erased || dmeta[m + 23] <= dmeta[m + 22] {", "                if old_erased || new_erased {"),
    ("l3a-cho v2: erased images are not counted", "                if old_erased || new_erased || dmeta[m + 23] <= dmeta[m + 22] {", "                if dmeta[m + 23] <= dmeta[m + 22] {"),
    ("l3a-cho v2: an erased row is counted twice", "                if old_erased || new_erased || dmeta[m + 23] <= dmeta[m + 22] {\n                    erased = erased + 1;", "                if old_erased || new_erased || dmeta[m + 23] <= dmeta[m + 22] {\n                    erased = erased + 1;\n                    if old_erased && new_erased {\n                        erased = erased + 1;\n                    }"),
    ("l3a-cho: hex may be in capitals", "c >= 'a' && c <= 'f';", "c >= 'a' && c <= 'f' || c >= 'A' && c <= 'F';"),
    ("l3a-cho: hex may be of an odd length", "    if b <= a || (b - a) % 2 != 0 {", "    if b <= a {"),
    ("l3a-cho: a commit id may be of any length", "meta[b + 3] - meta[b + 2] != 64 || ", ""),
    ("l3a-cho: a hash may be of any length", "if he != ha && (he - ha != 64 || !hex_text(text, ha, he)) {", "if he != ha && !hex_text(text, ha, he) {"),
    ("l3a-cho: a row may have no hash", "        if good && meta[b + 11] == meta[b + 10] && meta[b + 13] == meta[b + 12] {", "        if false {"),
    ("l3a-cho: a schema may be empty", "        if good && meta[b + 5] <= meta[b + 4] {", "        if false {"),
    ("l3a-cho: a table need not be hex", "        if good && !hex_text(text, meta[b + 6], meta[b + 7]) {", "        if false {"),
    ("l3a-cho: a key need not be hex", "        if good && !hex_text(text, meta[b + 8], meta[b + 9]) {", "        if false {"),
    ("l3a-cho: an image need not be hex", "            if ie != ia && !hex_text(text, ia, ie) {", "            if false {"),
    ("l3a-cho: a row of no commit is let through", "            if ci < 0 {\n                rule = store_foreign_row();", "            if false {\n                rule = store_foreign_row();"),
    ("l3a-cho: a row in another schema is let through", "                if !schema_is(dtext[dmeta[m + 4]..dmeta[m + 5]], name, bi == first_bi) {", "                if false {"),
    ("l3a-cho: rows on a commit that only read are let through", "            if rule == 0 && hi > lo && ci[8 * i + 3] == 0 {", "            if false {"),
    ("l3a-cho: a call is not a write", "                    if kind == 1 || kind == 2 || kind == 3 {", "                    if kind == 1 || kind == 2 {"),
    ("l3a-cho: a hash may lack its image", "                    } else if he > ha != ie > ia {", "                    } else if false {"),
    ("l3a-cho: an image need not be its hash", "                        state.row_hash(big[0..n], tmp32);\n                        if !same32(tmp32, 0, hs, 32 * (2 * row + side)) {", "                        state.row_hash(big[0..n], tmp32);\n                        if false {"),
    ("l3a-cho: changes are not compared", "                if code != 0 || !same32(digest, 0, enc, cat) {", "                if false {"),
    ("l3a-cho: changes are the log's own without the facts", "                if code != 0 || !same32(digest, 0, enc, cat) {", "                if code != 0 {"),
    ("l3a-cho: a fact that nets to nothing is a fact", "                    } else if oldp && newp && same32(hs, 32 * (2 * gi[g]), hs, 32 * (2 * gi[1 * g1 + g] + 1)) {", "                    } else if false {"),
    ("l3a-cho: a row of the same key is a new fact", "                        same = bytes.equal(dtext[dmeta[pm + 6]..dmeta[pm + 7]], dtext[dmeta[m + 6]..dmeta[m + 7]]) && bytes.equal(dtext[dmeta[pm + 8]..dmeta[pm + 9]], dtext[dmeta[m + 8]..dmeta[m + 9]]);", "                        same = false;"),
    ("l3a-cho: the netting ignores the table", "                        same = bytes.equal(dtext[dmeta[pm + 6]..dmeta[pm + 7]], dtext[dmeta[m + 6]..dmeta[m + 7]]) && ", "                        same = "),
    ("l3a-cho: the netting takes the first new image", "                    gi[1 * g1 + ng - 1] = ord[k];", "                    if !same {\n                        gi[1 * g1 + ng - 1] = ord[k];\n                    }"),
    ("l3a-cho: seq does not order the changes of a key", "    return bytes.compare(text[meta[a]..meta[a + 1]], text[meta[b]..meta[b + 1]]) < 0;", "    return false;"),
    ("l3a-cho: seq is compared as text only", "    if la != lb {\n        return la < lb;\n    }\n", ""),
    ("l3a-cho: an unknown parent is let through", "                    if pi < 0 {\n                        rule = state_mismatch();", "                    if pi < 0 {\n                        rule = 0;"),
    ("l3a-cho: state is not compared", "                    if !same32(want, 0, enc, ci[8 * i + 4]) {", "                    if false {"),
    ("l3a-cho: a fork is not checked against its parent's tip", "                        if ci[o_bl + src] != p0 {", "                        if false {"),
    ("l3a-cho: a fork starts empty", "== src {\n                                        gi[3 * g1 + j] = pos;", "== src && false {\n                                        gi[3 * g1 + j] = pos;"),
    ("l3a-cho: a fork copies into the wrong branch", "                            ck[gi[3 * g1 + j] + 1] = byte_of(bi % 256);", "                            ck[gi[3 * g1 + j] + 1] = byte_of(src % 256);"),
    ("l3a-cho: the base is not the first branch's", "        if rule == 0 && first_bi >= 0 && has_base {", "        if false {"),
    ("l3a-cho: an insert of a key that is there is let through", "                            if cur >= 0 {\n                                rule = replay_precondition();", "                            if false {\n                                rule = replay_precondition();"),
    ("l3a-cho: an update of an absent key is let through", "                        } else if cur < 0 || !same32(hs, 32 * cur, hs, 32 * (2 * gi[g])) {", "                        } else if !same32(hs, 32 * cur, hs, 32 * (2 * gi[g])) {"),
    ("l3a-cho: an update from another image is let through", "                        } else if cur < 0 || !same32(hs, 32 * cur, hs, 32 * (2 * gi[g])) {", "                        } else if cur < 0 {"),
    ("l3a-cho: a delete does not remove", "                            if gi[2 * g1 + g] == 2 {", "                            if false {"),
    ("l3a-cho: an update keeps the old image", "                                maps = map.put(heap, maps, keybuf[0..kn], 2 * gi[1 * g1 + g] + 1);", "                                maps = map.put(heap, maps, keybuf[0..kn], 2 * gi[g]);"),
    ("l3a-cho: facts are not counted", "                            nfacts = nfacts + 1;", "                            nfacts = nfacts;"),
    ("l3a-cho: a live row of no branch's schema is let through", "                if bi < 0 {\n                    rule = replay_final();", "                if bi < 0 {\n                    rule = 0;"),
    ("l3a-cho: a live key may be twice", "                    if twice || cur < 0 || !same32(tmp32, 0, hs, 32 * cur) {", "                    if cur < 0 || !same32(tmp32, 0, hs, 32 * cur) {"),
    ("l3a-cho: a live row may be unknown", "                    if twice || cur < 0 || !same32(tmp32, 0, hs, 32 * cur) {", "                    if twice || !same32(tmp32, 0, hs, 32 * cur) {"),
    ("l3a-cho: a live row may differ", "                    if twice || cur < 0 || !same32(tmp32, 0, hs, 32 * cur) {", "                    if twice || cur < 0 {"),
    ("l3a-cho: a row the dump lacks is let through", "                if held != dumped {", "                if false {"),
    ("l3a-cho: the first branch's schema is cdb_b_", "        return bytes.equal(schema, \"public\");", "        return bytes.starts_with(schema, \"cdb_b_\");"),
]


def run_l3a_cho(cancho):
    only = os.environ.get("MUTANT_ONLY")
    table = [m for m in L3A_CHO if not only or only in m[0]]
    survivors = []
    for label, old, new in table:
        old, new = old.replace("\\n", "\n"), new.replace("\\n", "\n")
        with tempfile.TemporaryDirectory() as tmp:
            work = Path(tmp)
            shutil.copytree(ROOT / "src", work / "src")
            f = work / "src" / "l3a.cho"
            text = f.read_text()
            if text.count(old) != 1:
                print("STALE  %-48s original text occurs %d times" % (label, text.count(old)))
                survivors.append(label)
                continue
            f.write_text(text.replace(old, new))
            exe = work / "l3averify"
            b = subprocess.run([cancho, "build", "--std", str(ROOT / "proxy/l3averify.cho")] + [str(work / "src" / n) for n in ("l3a.cho", "commit.cho", "build.cho", "state.cho")] + ["-o", str(exe)],
                               capture_output=True, text=True)
            if b.returncode != 0:
                print("BROKEN %-48s does not build: %s" % (label, (b.stdout + b.stderr).strip()[:160]))
                survivors.append(label)
                continue
            try:
                r = subprocess.run([sys.executable, str(ROOT / "tests/l3a_check.py"), str(exe)], capture_output=True, text=True, timeout=300)
                rc, out = r.returncode, r.stdout
            except subprocess.TimeoutExpired:
                rc, out = 1, "FAIL timed out"
            if rc == 0:
                print("SURVIVED %-46s every L3a case passes" % label)
                survivors.append(label)
            else:
                first = [l for l in out.splitlines() if l.startswith("FAIL")]
                print("killed   %-46s by %d case(s), e.g. %s" % (label, len(first), first[0][5:70] if first else "a crash"))
    print("%d mutants, %d not killed" % (len(table), len(survivors)))
    return 1 if survivors else 0



# ---- the copy-on-write B+tree and its pages (src/btree.cho, src/pager.cho), judged by tests/btree_check.py; the superblocks and the commit (src/pstore.cho), judged by tests/pstore_check.py
BTREE = [
    ("btree: backwards: the first entry of the leaf before the key is answered, not the last", "src/btree.cho", "                if cmp(sc[at + 3..at + 3 + kl], key) < 0 {\n                    best = at;", "                if cmp(sc[at + 3..at + 3 + kl], key) < 0 {\n                    if best < 0 {\n                        best = at;\n                    }"),
    ("btree: backwards: an entry at the key is before it", "src/btree.cho", "                if cmp(sc[at + 3..at + 3 + kl], key) < 0 {\n                    best = at;", "                if cmp(sc[at + 3..at + 3 + kl], key) <= 0 {\n                    best = at;"),
    ("btree: backwards: the walk stops at the page to the left, and does not go down it", "src/btree.cho", "            id = alt;\n            alt = 0;\n        } else {\n            if t != 2 {", "            id = alt;\n            alt = 0;\n            depth = 40;\n        } else {\n            if t != 2 {"),
    ("btree: backwards: nothing is looked for to the left of the leaf", "src/btree.cho", "            if ix > 0 {\n                alt = child_at(sc[0..4096], ix - 1);", "            if ix > 9999 {\n                alt = child_at(sc[0..4096], ix - 1);"),
    ("btree: backwards: the page to the left is the first of its parent", "src/btree.cho", "                alt = child_at(sc[0..4096], ix - 1);", "                alt = child0(sc[0..4096]);"),
    ("pager: a page changed under the cache is still served", "src/pager.cho", "    var rc = 0;\n    forget(p, id);", "    var rc = 0;"),
    ("btree: a page above one written anew is left as it was", "src/btree.cho", "        if !split && cid == was(sc, level + 1) {", "        if !split {"),
    ("btree: after a removal a page above a new page is left as it was", "src/btree.cho", "        if !removed && cid == was(sc, level + 1) {", "        if !removed {"),
    ("btree: keys compare backwards", "src/btree.cho", "        if c < d {\n            return 0 - 1;\n        }\n        if c > d {\n            return 1;\n        }", "        if c > d {\n            return 0 - 1;\n        }\n        if c < d {\n            return 1;\n        }"),
    ("btree: a key equal to a separator goes to the child on its left", "src/btree.cho", "if cmp(key, pg[at + 1..at + 1 + kl]) >= 0 {", "if cmp(key, pg[at + 1..at + 1 + kl]) > 0 {"),
    ("btree: a put of an existing key adds an entry", "src/btree.cho", "            if c == 0 {\n                added = 0;\n            } else {\n                wpos = mv(sc, wpos, at, elen);\n            }", "            wpos = mv(sc, wpos, at, elen);"),
    ("btree: the first child is not replaced in the parent", "src/btree.cho", "        if ix == 0 {\n            c0 = cid;\n        }\n        build.put_be(sc, wpos, c0, 4);", "        build.put_be(sc, wpos, c0, 4);"),
    ("btree: the wrong child is replaced in the parent", "src/btree.cho", "            if e == ix {\n                chn = cid;\n            }\n            build.put_be(sc, wpos, chn, 4);\n            wpos = wpos + 4;\n            if split && e == ix {", "            if e == ix + 1 {\n                chn = cid;\n            }\n            build.put_be(sc, wpos, chn, 4);\n            wpos = wpos + 4;\n            if split && e == ix {"),
    ("btree: the right half of a split goes in the wrong place", "src/btree.cho", "            if split && e == ix {\n                wpos = put_int_entry(sc, wpos, w3(), seplen, rid);", "            if split && e == ix + 1 {\n                wpos = put_int_entry(sc, wpos, w3(), seplen, rid);"),
    ("btree: a leaf split promotes the wrong key", "src/btree.cho", "mv(sc, w3(), w1() + b + 3, sl);", "mv(sc, w3(), w1() + b + 2, sl);"),
    ("btree: an internal split promotes the wrong key", "src/btree.cho", "mv(sc, w3(), w1() + b + 1, kl);", "mv(sc, w3(), w1() + b, kl);"),
    ("btree: a leaf may be made fuller than a page", "src/btree.cho", "    if 7 + total <= 4096 {\n        emit_at(sc, w2(), 1, ncount, w1(), total);", "    if 7 + total <= 4200 {\n        emit_at(sc, w2(), 1, ncount, w1(), total);"),
    ("btree: the last entry of a leaf is not dropped from its parent", "src/btree.cho", "var removed = count == 1;", "var removed = count == 0;"),
    ("btree: a page with one child that is deleted stays", "src/btree.cho", "if removed && pcount == 0 {", "if false {"),
    # (`e = 1` there is an equivalent mutant: it copies one more entry, of zeros, past the count the page states, and the count is what is read)
    ("btree: deleting the first child also drops the next entry", "src/btree.cho", "                    pat = pat + 5 + kl0;\n                    e = 2;", "                    pat = pat + 5 + kl0;\n                    e = 3;"),
    ("btree: a value's length is one byte", "src/btree.cho", "    build.put_be(sc, at + 1, len(vbytes), 2);", "    build.put_be(sc, at + 1, len(vbytes), 1);"),
    ("btree: a value of 801 bytes is taken", "src/btree.cho", "len(vbytes) > max_value()", "len(vbytes) > 900"),
    ("btree: a key of 201 bytes is taken", "src/btree.cho", "len(key) > max_key()", "len(key) > 300"),
    ("btree: the first entry after a key may be the key", "src/btree.cho", "take = c > 0 || inclusive && c == 0;", "take = c >= 0;"),
    ("btree: an inclusive scan skips the key", "src/btree.cho", "take = c > 0 || inclusive && c == 0;", "take = c > 0;"),
    ("btree: a scan takes the nearest right sibling it saw first", "src/btree.cho", "                if al != 0 {\n                    alt = al;\n                }", "                if al != 0 && alt == 0 {\n                    alt = al;\n                }"),
    ("pstore: a commit writes its superblock to the wrong page", "src/pstore.cho", "pager.write_page(p, 1 + seq % 2, sc[off..off + 4096]);", "pager.write_page(p, 2 - seq % 2, sc[off..off + 4096]);"),
    ("pstore: the catalog is not synced before the superblock is written", "src/pstore.cho", "    var rc = pager.sync(p);\n    if rc < 0 {\n        return code(rc);\n    }\n    rc = write_super(p, sc, seq + 1, cat);", "    var rc = 0;\n    rc = write_super(p, sc, seq + 1, cat);"),
    ("pstore: the superblock is not synced", "src/pstore.cho", "    rc = pager.sync(p);\n    if rc < 0 {\n        return code(rc);\n    }\n    return seq + 1;", "    return seq + 1;"),
    ("pstore: a new database's catalog is not synced before its superblock", "src/pstore.cho", "            zero = pager.sync(p);\n            if zero == 0 {\n                zero = write_super(p, sc, 0, cat);", "            zero = 0;\n            if zero == 0 {\n                zero = write_super(p, sc, 0, cat);"),
    ("pstore: the first valid superblock wins, not the newest", "src/pstore.cho", "            if seq > best && seq % 2 == slot - 1 {", "            if best < 0 && seq % 2 == slot - 1 {"),
    ("pstore: a file with no valid superblock is an empty database", "src/pstore.cho", "    if best < 0 {\n        return btree.err_bad();\n    }", "    if best < 0 {\n        return no_database();\n    }"),
    ("pstore: the roots are read from the wrong place", "src/pstore.cho", "        roots[i] = commit.be(sc, 7 + 4 * i, 4);", "        roots[i] = commit.be(sc, 8 + 4 * i, 4);"),
    ("pager: a superblock page is handed out as a page of a tree", "src/pager.cho", "    if next < 3 {\n        next = 3;\n    }", "    if next < 1 {\n        next = 1;\n    }"),
    ('pstore: a sweep does not keep what is not committed yet', 'src/pstore.cho', '        if roots[i] != 0 {\n            st[top] = roots[i];', '        if false {\n            st[top] = roots[i];'),
    ('pstore: a sweep keeps only the pages of the first superblock', 'src/pstore.cho', '    while k < 2 {\n        var i = 0;\n        while i < 17 {', '    while k < 1 {\n        var i = 0;\n        while i < 17 {'),
    ('pstore: a sweep does not keep the catalog pages', 'src/pstore.cho', '            mk[sup[17 * k]] = byte_of(1);', '            mk[sup[17 * k]] = byte_of(0);'),
    ("pstore: a sweep does not zero the pages it frees", "src/pstore.cho", "                        let rc = pager.zero_page(p, id);", "                        let rc = 0;"),
    ('pstore: a sweep is not synced', 'src/pstore.cho', '    unbox_slice(heap, marks);\n    unbox_slice(heap, stack);\n    if err != 0 {\n        return err;\n    }\n    let rc = pager.sync(p);\n    if rc < 0 {\n        return code(rc);\n    }\n    return count;', '    unbox_slice(heap, marks);\n    unbox_slice(heap, stack);\n    if err != 0 {\n        return err;\n    }\n    return count;'),
    ('pstore: a sweep keeps only the first child of a page', 'src/pstore.cho', '                    let kl = int_of(sc[at]);\n                    st[top] = commit.be(sc, at + 1 + kl, 4);\n                    top = top + 1;', '                    let kl = int_of(sc[at]);\n                    st[top] = commit.be(sc, at + 1 + kl, 4);'),
    ('pstore: a sweep does not keep the first child of a page', 'src/pstore.cho', '                    return btree.err_deep();\n                }\n                st[top] = commit.be(sc, 7, 4);\n                top = top + 1;', '                    return btree.err_deep();\n                }\n                st[top] = commit.be(sc, 7, 4);'),
    ("pstore: a free page is handed out twice", "src/pager.cho", "        p.nfree = p.nfree - 1;\n        id = contents(p.free)[p.nfree];", "        id = contents(p.free)[p.nfree - 1];"),
    ("pstore: zeroing a page stops at its first half", "src/pager.cho", "                var upto = 4096;\n                if p.crash > 0 && p.steps == p.crash {\n                    p.dead = true;\n                    upto = p.torn;\n                }", "                var upto = 2048;\n                if p.crash > 0 && p.steps == p.crash {\n                    p.dead = true;\n                    upto = p.torn;\n                }"),
    ("pager: the CRC of a page is not checked", "src/pager.cho", "    if crc.crc32_of(out[7..4096]) != commit.be(out, 3, 4) {\n        return 0 - 2;\n    }", ""),
    ("pager: the CRC is checked over less than the page", "src/pager.cho", "    if crc.crc32_of(out[7..4096]) != commit.be(out, 3, 4) {", "    if crc.crc32_of(out[7..4000]) != commit.be(out, 3, 4) {"),
]


def run_btree(cancho):
    only = os.environ.get("MUTANT_ONLY")
    table = [m for m in BTREE if not only or only in m[0]]
    survivors = []
    for label, rel, old, new in table:
        with tempfile.TemporaryDirectory() as tmp:
            work = Path(tmp)
            shutil.copytree(ROOT / "src", work / "src")
            f = work / rel
            text = f.read_text()
            if text.count(old) != 1:
                print("STALE  %-48s original text occurs %d times" % (label, text.count(old)))
                survivors.append(label)
                continue
            f.write_text(text.replace(old, new))
            exe = work / "btcheck"
            b = subprocess.run([cancho, "build", "--std", str(ROOT / "proxy/btcheck.cho")] + [str(work / "src" / n) for n in ("btree.cho", "pager.cho", "pstore.cho", "commit.cho", "build.cho")] + ["-o", str(exe)],
                               capture_output=True, text=True)
            if b.returncode != 0:
                print("BROKEN %-48s does not build: %s" % (label, (b.stdout + b.stderr).strip()[:160]))
                survivors.append(label)
                continue
            try:
                judge = [str(ROOT / "tests/pstore_check.py"), str(exe)] if label.startswith("pstore:") or label.startswith("pager: a superblock") else [str(ROOT / "tests/btree_check.py"), str(exe), "3"]
                r = subprocess.run([sys.executable] + judge, capture_output=True, text=True, timeout=900)
                rc, out = r.returncode, r.stdout
            except subprocess.TimeoutExpired:
                rc, out = 1, "FAIL timed out"
            if rc == 0:
                print("SURVIVED %-46s every tree check passes" % label)
                survivors.append(label)
            else:
                first = [l for l in out.splitlines() if l.startswith("FAIL")]
                print("killed   %-46s by %d check(s), e.g. %s" % (label, len(first), first[0][5:70] if first else "a crash"))
    print("%d mutants, %d not killed" % (len(table), len(survivors)))
    return 1 if survivors else 0


# ---- the engine's rows (src/row.cho), judged by tests/row_check.py against PostgreSQL
ROW = [
    ("row: the image's keys are in byte order, not jsonb's", "src/row.cho", "    if len(x) != len(y) {\n        return len(x) < len(y);\n    }\n", ""),
    ("row: the image separates columns with a comma alone", "src/row.cho", "            w = puts(out, w, \", \");\n        }\n        w = json_string(out, w, col_name(def, best));", "            w = puts(out, w, \",\");\n        }\n        w = json_string(out, w, col_name(def, best));"),
    ("row: hex digits are upper case", "src/row.cho", "    return 'a' + v - 10;", "    return 'A' + v - 10;"),
    ("row: the byte 0x1f is not escaped", "src/row.cho", "        } else if c < 32 {", "        } else if c < 31 {"),
    ("row: a quote is not escaped", "src/row.cho", "        if c == '\"' || c == '\\\\' {", "        if c == '\\\\' {"),
    ("row: a negative integer is one too large", "src/row.cho", "    if neg {\n        v = v - 1;\n    }\n", ""),
    ("row: bytea's backslash is not doubled", "src/row.cho", 'var w = puts(out, at, "\\"\\\\\\\\x");', 'var w = puts(out, at, "\\"\\\\x");'),
    ("row: a stored integer key keeps its sign bit", "src/row.cho", "                    b = (b + 128) % 256;", "                    b = b;"),
    ("row: a stored text key has no terminator", "src/row.cho", "            w = put1(out, w, 0);\n            w = put1(out, w, 0);", "            w = w;"),
    ("row: a null key column is taken", "src/row.cho", "            if col_pk(def, i) > 0 {\n                return false;\n            }", "            if false {\n                return false;\n            }"),
    ("row: a boolean of 2 is taken", "src/row.cho", "} else if tag == 2 && int_of(row[at + 1]) > 1 {", "} else if tag == 2 && int_of(row[at + 1]) > 2 {"),
    ("row: bytes after a row are taken", "src/row.cho", "    return at == len(row);", "    return at <= len(row);"),
    ("row: the plain key separates with a comma alone", "src/row.cho", "        if k > 1 {\n            w = puts(out, w, \", \");", "        if k > 1 {\n            w = puts(out, w, \",\");"),
    ("row: true and false are swapped", "src/row.cho", "        if int_of(row[vat + 1]) == 1 {\n            return puts(out, at, \"true\");", "        if int_of(row[vat + 1]) == 0 {\n            return puts(out, at, \"true\");"),
    ("row: bytes after a definition are taken", "src/row.cho", "    if at != len(def) || seen != keys * (keys + 1) / 2 {", "    if seen != keys * (keys + 1) / 2 {"),
    ("row: key places need not be 1 to k", "src/row.cho", "    if at != len(def) || seen != keys * (keys + 1) / 2 {", "    if at != len(def) {"),
    ("row: a value of another type than its column is taken", "src/row.cho", "        } else if tag != storage_tag(col_type(def, i)) {\n            return false;", "        } else if false {\n            return false;"),
    ("row: a smallint column takes any integer", "src/row.cho", "        return v >= 0 - 32768 && v <= 32767;", "        return true;"),
    ("row: an integer column takes any integer", "src/row.cho", "        return v >= 0 - 2147483648 && v <= 2147483647;", "        return true;"),
    # a `json` column (docs/m3-engine.md 6ec): its definition, its validity and its image, to_jsonb's
    # (equivalent, not written: the image's text not checked for JSON again, since `image` is made only of a row `row_ok` took, which checks each json
    # value; the check is kept so that a row read wrong reaches no panic)
    ('row: a json column is no definition', 'src/row.cho', '        if (ty < 1 || ty > 8) && ty != 16 && ty != 18', '        if (ty < 1 || ty > 8) && ty != 18'),
    ('row: a json key column is a definition', 'src/row.cho', ' || pk > n || ty == 16 && pk > 0 {', ' || pk > n {'),
    ('row: a json is stored with its own tag', 'src/row.cho', '    if ty == 16 {\n        return 3;\n    }', ''),
    ('row: a json column holds any text', 'src/row.cho', '        } else if tag == 3 && col_type(def, i) == 16 && json.valid(row, at + 3, l - 3) != 0 {', '        } else if false {'),
    ('row: a json is imaged as a text', 'src/row.cho', '    if tag == 3 && ty == 16 {\n        return json_image(out, at, row[vat + 3..vat + 3 + n]);\n    }', ''),
    ('row: a json image is not canonical', 'src/row.cho', '    let end = jsonb.canonical(out, at, n, at + n, len(out));\n    if end < 0 {\n        return 0 - 1;\n    }\n    i = at + n;\n    while i < end {\n        out[i - n] = out[i];\n        i = i + 1;\n    }\n    return end - n;', '    return at + n;'),
    ('row: a json image ends past its text', 'src/row.cho', '    return end - n;\n}', '    return end;\n}'),
    ("row: a json image keeps the text's first byte", 'src/row.cho', '    i = at + n;\n    while i < end {\n        out[i - n] = out[i];', '    i = at + n + 1;\n    while i < end {\n        out[i - n] = out[i];'),
]


def run_row(cancho):
    only = os.environ.get("MUTANT_ONLY")
    table = [m for m in ROW if not only or only in m[0]]
    survivors = []
    for n, (label, rel, old, new) in enumerate(table):
        with tempfile.TemporaryDirectory() as tmp:
            work = Path(tmp)
            shutil.copytree(ROOT / "src", work / "src")
            f = work / rel
            text = f.read_text()
            if text.count(old) != 1:
                print("STALE  %-48s original text occurs %d times" % (label, text.count(old)))
                survivors.append(label)
                continue
            f.write_text(text.replace(old, new))
            exe = work / "rowcheck"
            b = subprocess.run([cancho, "build", "--std", str(ROOT / "proxy/rowcheck.cho")] + [str(work / "src" / x) for x in ("time.cho", "jsonb.cho", "json.cho", "row.cho", "state.cho", "commit.cho", "build.cho")] + ["-o", str(exe)],
                               capture_output=True, text=True)
            if b.returncode != 0:
                print("BROKEN %-48s does not build: %s" % (label, (b.stdout + b.stderr).strip()[:160]))
                survivors.append(label)
                continue
            r = subprocess.run([sys.executable, str(ROOT / "tests/row_check.py"), str(exe)], capture_output=True, text=True, timeout=900, env=dict(os.environ, E2E_DB="cdb_rowmut"))
            if r.returncode == 0:
                print("SURVIVED %-46s every row check passes" % label)
                survivors.append(label)
            else:
                first = [l for l in r.stdout.splitlines() if l.startswith("FAIL")]
                print("killed   %-46s by %d check(s), e.g. %s" % (label, len(first), first[0][5:70] if first else (r.stderr.strip()[:60] or "a crash")))
    print("%d mutants, %d not killed" % (len(table), len(survivors)))
    return 1 if survivors else 0


# ---- the engine's expression evaluator (src/eval.cho), judged by tests/eval_check.py against PostgreSQL
EVAL = [
    ("eval: less than is less or equal", "src/eval.cho", "op == 2 && c < 0", "op == 2 && c <= 0"),
    ("eval: OR stops on false", "src/eval.cho", "            if op == 7 {\n                stop = 1;", "            if op == 7 {\n                stop = 0;"),
    ("eval: division is the remainder", "src/eval.cho", "            r = x / y;", "            r = x % y;"),
    ("eval: division by zero is out of range", "src/eval.cho", "        if y == 0 {\n            return (2, 0);", "        if y == 0 {\n            return (3, 0);"),
    ("eval: a result need not fit its type", "src/eval.cho", "    if !row.int_fits(ty, r) {\n        return (3, 0);\n    }\n    return (0, r);", "    return (0, r);"),
    ("eval: the narrower integer type wins", "src/eval.cho", "    if width(a) >= width(b) {", "    if width(a) <= width(b) {"),
    ("eval: an underscore matches one byte", "src/bytefn.cho", "                s = s + char_len(int_of(ar[sa + s]));\n                p = p + 1;", "                s = s + 1;\n                p = p + 1;"),
    ("eval: NOT ILIKE is case sensitive", "src/eval.cho", "op == 13 || op == 15", "op == 13"),
    ("eval: NOT LIKE is LIKE", "src/eval.cho", "                } else if op >= 14 {\n                    bool3(ws, out, 0, 1 - m, all_const);", "                } else if op >= 14 {\n                    bool3(ws, out, 0, m, all_const);"),
    ("eval: 'yes' is not a boolean", "src/eval.cho", 'name_is(ar, at, n, "yes")', 'name_is(ar, at, n, "yess")'),
    ("eval: an integer literal is always an integer", "src/eval.cho", "            var ty = 5;\n            if !row.int_fits(5, v) {\n                ty = 1;", "            var ty = 5;\n            if !row.int_fits(5, v) {\n                ty = 5;"),
    ("eval: a constant null is not folded", "src/eval.cho", "    return ws[x + 1] == 1 && ws[x + 4] == 1 || ws[y + 1] == 1 && ws[y + 4] == 1;", "    return false;"),
    ("eval: the rightmost type error is the one reported", "src/eval.cho", "                if r < 0 {\n                    wrong = r;", "                if r < 0 && wrong == 0 {\n                    wrong = r;"),
    ("eval: IN ignores NOT", "src/eval.cho", "            bool3(ws, out, 0, 1 - negated, all_const);", "            bool3(ws, out, 0, 1, all_const);"),
    ("eval: IN with a null and no match is false", "src/eval.cho", "        } else if seen_null {\n            bool3(ws, out, 1, 0, all_const);", "        } else if seen_null {\n            bool3(ws, out, 0, negated, all_const);"),
    ("eval: CASE takes the first condition that is false", "src/eval.cho", "            } else if ws[cv + 1] == 0 && ws[cv + 2] == 1 {\n                chosen = top - 6 * (2 * b + 1);", "            } else if ws[cv + 1] == 0 && ws[cv + 2] == 0 {\n                chosen = top - 6 * (2 * b + 1);"),
    ("eval: IS NULL is IS NOT NULL", "src/eval.cho", "                if ws[x + 1] == 1 == (op == 2) {", "                if ws[x + 1] == 1 == (op == 3) {"),
    ("eval: || writes the second text over the first", "src/eval.cho", "                    ar[start + xn + k] = ar[ya + k];", "                    ar[start + k] = ar[ya + k];"),
    ("eval: only a positive integer is true", "src/eval.cho", "        if a != 0 {\n            t = 1;", "        if a > 0 {\n            t = 1;"),
    ("eval: text after a number is ignored", "src/bytefn.cho", "    if i != end || digits == 0 {", "    if digits == 0 {"),
    ("eval: a minus before a literal makes a bigint", "src/eval.cho", "            var t = 5;\n            if !row.int_fits(5, v) {\n                t = 1;\n            }\n            set(ws, out, t, 0, v, 0, 1);", "            var t = 1;\n            set(ws, out, t, 0, v, 0, 1);"),
    ("eval: a condition's type is checked after the operand that follows it", "src/eval.cho", "                    } else if m % stride == 0 && m / stride < conds && ws[v] != 2 && ws[v] != 0 {\n                        wrong = mismatch();", "                    } else if false {\n                        wrong = mismatch();"),
    ("eval: AND with a constant false still looks at the other side", "src/eval.cho", "            if ws[y + 4] == 1 && ys == 0 && yv == stop {", "            if false {"),
    ("eval: subtraction adds", "src/eval.cho", "            yy = 0 - y;", "            yy = y;"),
]


def run_eval(cancho):
    only = os.environ.get("MUTANT_ONLY")
    table = [m for m in EVAL if not only or only in m[0]]
    survivors = []
    for label, rel, old, new in table:
        with tempfile.TemporaryDirectory() as tmp:
            work = Path(tmp)
            shutil.copytree(ROOT / "src", work / "src")
            f = work / rel
            text = f.read_text()
            if text.count(old) != 1:
                print("STALE  %-48s original text occurs %d times" % (label, text.count(old)))
                survivors.append(label)
                continue
            f.write_text(text.replace(old, new))
            exe = work / "evalcheck"
            b = subprocess.run([cancho, "build", "--std", str(ROOT / "proxy/evalcheck.cho")] + [str(work / "src" / x) for x in ("lex.cho", "parse.cho", "stmt.cho", "lower.cho", "colname.cho", "state.cho", "commit.cho", "build.cho", "time.cho", "row.cho", "regex.cho", "bytefn.cho", "interval.cho", "tochar.cho", "jsonb.cho", "json.cho", "eval.cho", "calls.cho", "numeric.cho")] + ["-o", str(exe)],
                               capture_output=True, text=True)
            if b.returncode != 0:
                print("BROKEN %-48s does not build: %s" % (label, (b.stdout + b.stderr).strip()[:160]))
                survivors.append(label)
                continue
            # the two runs of scripts/check.sh: a mutant is killed by either
            rc, out = 0, ""
            for seed in ("1", "2"):
                try:
                    r = subprocess.run([sys.executable, str(ROOT / "tests/eval_check.py"), str(exe), "4000", seed], capture_output=True, text=True, timeout=900, env=dict(os.environ, E2E_DB="cdb_evalmut"))
                    rc, out = r.returncode, r.stdout
                except subprocess.TimeoutExpired:
                    rc, out = 1, "FAIL timed out"
                if rc != 0:
                    break
            if rc == 0:
                print("SURVIVED %-46s every expression agrees" % label)
                survivors.append(label)
            else:
                first = [l for l in out.splitlines() if l.startswith("FAIL")]
                print("killed   %-46s by %d expression(s), e.g. %s" % (label, len(first), first[0][5:70] if first else "a crash"))
    print("%d mutants, %d not killed" % (len(table), len(survivors)))
    return 1 if survivors else 0


# The engine's statements (src/exec.cho, src/execw.cho, src/tables.cho, and the assignment of src/eval.cho), judged by tests/engine_check.py: the random history against PostgreSQL, the fixed statements that
# must be answered, and the page file after a delete and a drop.
ENGINE = [
    # a key of several columns read by its first (docs/m3-engine.md 6cu)
    ('key: a key of several columns is read whole', 'src/via.cho', '    if row.key_columns(contents(w.ctx)[64..64 + dl]) < 1 {', '    if row.key_columns(contents(w.ctx)[64..64 + dl]) != 1 {'),
    ('key: a key that begins with the bound is after it', 'src/exec.cho', '    // a key that begins with all of `h` is not after it: what follows is the key\'s later columns (6cu); a key of one column that does is `h`\n    return false;', '    return kn > hn;'),
    # SELECTs joined by UNION (docs/m3-engine.md 6ct)
    ('union: not looked for', 'src/drive.cho', '    if union_at(sql, contents(m.tb), 0, n) < n {', '    if false {'),
    ('union: UNION ALL is one of each', 'src/drive.cho', 'distinct = !all;', 'distinct = true;'),
    ('union: UNION keeps every row', 'src/drive.cho', 'distinct = !all;', 'distinct = false;'),
    ('union: integers are not widened', 'src/drive.cho', '                            types[c] = widest(t, types[c]);', '                            types[c] = t;'),
    ('union: any two types are taken', 'src/drive.cho', '                        if is_integer(t) && is_integer(types[c]) {', '                        if true {'),
    ('union: an ORDER BY over the whole is the last SELECT\'s', 'src/drive.cho', ' && (parse.kw(sql, toks, i, n, "order") || parse.kw(sql, toks, i, n, "limit")', ' && (parse.kw(sql, toks, i, n, "limit")'),
    ('union: a different number of columns is taken', 'src/drive.cho', '                if exec.columns_of(w) != ni {', '                if false {'),
    # a parameter in a join (docs/m3-engine.md 6cs)
    ('quiet: a parameter is not quiet', 'src/execs.cho', 'let ok = tag == 0 || tag == 1 || tag == 2 || tag == 8', 'let ok = tag == 0 || tag == 1 || tag == 8'),
    # an EXISTS with a disjunction among its conjuncts (docs/m3-engine.md 6cr)
    ('spread: a disjunction among conjuncts is not spread', 'src/subq.cho', '        if nj > 0 && dj < 0 {', '        if nj > 0 {'),
    ('spread: the other conjuncts are left out', 'src/subq.cho', '                        if k != dj {', '                        if false {'),
    ("spread: the disjunction is kept beside its disjunct", 'src/subq.cho', '                        if k != dj {', '                        if true {'),
    ('spread: a disjunct is not cut at its ANDs', 'src/subq.cho', '                    m = conjuncts(sql, toks, n, a0, a1, cj2, m);', '                    cj2[2 * m] = a0;\n                    cj2[2 * m + 1] = a1;\n                    m = m + 1;'),
    ('spread: a constant disjunct is false', 'src/subq.cho', '                            if exec.count_of(w) > 0 {\n                                q = put_text(out, q, "true");', '                            if false {\n                                q = put_text(out, q, "true");'),
    # split_part (docs/m3-engine.md 6cq)
    ('split_part: no such function', 'src/calls.cho', '    if name_is(e, at + 3, nl, "split_part") {\n        return 13;', '    if name_is(e, at + 3, nl, "split_part") {\n        return 0;'),
    ('split_part: a position 0 is a field', 'src/eval.cho', '        if ws[top - 12 + 2] == 0 {\n            code = 23;', '        if false {\n            code = 23;'),
    ('split_part: the position is a text', 'src/eval.cho', ' || which == 13 && m == 2 || which >= 17 && m == 1 {', ' || which >= 17 && m == 1 {'),
    ('split_part: a negative position counts from the left', 'src/bytefn.cho', '    if n < 0 {\n        want = count + n + 1;\n    }', '    if n < 0 {\n        want = 0 - n;\n    }'),
    ('split_part: a field beyond the last is the last', 'src/bytefn.cho', '    if want < 1 || want > count {', '    if want < 1 {'),
    ('split_part: an empty delimiter is no field from the end', 'src/bytefn.cho', '        if n == 1 || n == 0 - 1 {', '        if n == 1 {'),
    ('split_part: a field ends after its delimiter', 'src/bytefn.cho', '            if field == want {\n                return (start, i);', '            if field == want {\n                return (start, i + dn);'),
    # pg_advisory_xact_lock (docs/m3-engine.md 6cp)
    ('lock: the call is refused', 'src/drive.cho', '} else if kind == 5 && advisory_op(e) != 0 {', '} else if false {'),
    ('lock: two keys are refused', 'src/drive.cho', ' || is_call(e, "pg_advisory_xact_lock", 2) {\n        return 1;', ' {\n        return 1;'),
    ('lock: a null key is a void', 'src/execd.cho', '                null = true;', '                null = false;'),
    ('lock: hashtext is not looked for', 'src/execd.cho', '        } else if hashed(e, at) {', '        } else if false {'),
    ('lock: a key of any type is taken', 'src/execd.cho', "            } else if !(want == row.t_text() && ty == row.t_text()", "            } else if false && !(want == row.t_text() && ty == row.t_text()"),
    ('lock: a parameter key is a text', 'src/execd.cho', '        var want = row.t_int();', '        var want = row.t_text();'),
    ('lock: a void is a text', 'src/answer.cho', '    if ty == row.t_void() {\n        return 2278;', '    if ty == row.t_void() {\n        return 25;'),
    ('lock: a void is null', 'src/execd.cho', '    } else if !null {\n        // an empty text', '    } else if false {\n        // an empty text'),
    # a join in an `in`, a UNION in an `in`, a subquery in a join's WHERE (docs/m3-engine.md 6cy)
    ('quiet: a cast of constants is not quiet', 'src/execs.cho', '        if tag == 10 {\n            end = constant_end(e, at);', '        if false {\n            end = constant_end(e, at);'),
    ('quiet: coalesce is not quiet', 'src/execs.cho', ' || to_text || co || tag == 9 || tag == 4', ' || to_text || tag == 9 || tag == 4'),
    ('quiet: a column is a constant', 'src/execs.cho', 'if p >= len(e) || int_of(e[p]) == 0 || int_of(e[p]) == 3', 'if p >= len(e) || int_of(e[p]) == 3'),
    ('quiet: a call is a constant', 'src/execs.cho', ' || int_of(e[p]) == 3 || int_of(e[p]) == 4 {', ' || int_of(e[p]) == 3 {'),
    ('in: a UNION is not cut', 'src/subq.cho', '} else if depth == 0 && parse.kw(sql, contents(b.tb), i, n, "union") {', '} else if false {'),
    ('in: UNION ALL is a part', 'src/subq.cho', '                if parse.kw(sql, contents(b.tb), i + 1, n, "all") {', '                if false {'),
    # (6dq 4: written down as equivalent since 6do, the two steps are reached where the first try is refused, a join in an `in` whose WHERE is not quiet; each
    # judged by the histories' run, whose 6dq part holds such statements and a UNION of an integer and a text of digits, PostgreSQL's 42804)
    ('in: parts of two types are put together', 'src/subq.cho', ' || ty >= 0 && pt != ty && !(wide && is_int(pt)) {', ' {'),
    ("in: a part's null is lost", 'src/subq.cho', '                    if int_of(exec.rows_of(w)[at]) == 0 {\n                        nulls = true;', '                    if int_of(exec.rows_of(w)[at]) == 0 {'),
    ("in: the other table's conjuncts are dropped", 'src/subq.cho', 'q = put_where(sql, cj, side, nj, 3 - item, contents(b.q2), q);', 'q = q;'),
    ("in: the item table's conjuncts are dropped", 'src/subq.cho', '        q = put_where(sql, cj, side, nj, item, contents(b.q2), q);\n        if has_side(side, nj, item) {', '        if has_side(side, nj, item) {'),
    ('in: no value of the other table is every value', 'src/subq.cho', 'q = put_more(contents(b.q2), q, "false");', 'q = put_more(contents(b.q2), q, "true");'),
    ('in: the sides of the ON are taken the wrong way', 'src/subq.cho', '    if l != item {', '    if l == item {'),
    ('in: a column with no table said is either', 'src/subq.cho', '            } else if qualifier || !column && !call', '            } else if qualifier || false && !call'),
    # a SELECT with no FROM whose items are constants (docs/m3-engine.md 6cn)
    # (moved to src/nofrom.cho by 6dk 2; 6cn's `values bound are no matter` is gone with what it held: a parameter of such a SELECT is answered since 6dk 2, and the one
    # refusal left of parameters is the one below, judged with 6dk's)
    ('nofrom: the SELECT is lowered as any other', 'src/drive.cho', '    } else if head == parse.n_select() && nofrom.shape(', '    } else if false && nofrom.shape('),
    ('nofrom: a clause is no matter', 'src/nofrom.cho', '    return nc == 1 || nodes[6 * kids[nodes[6 * top + 2] + 1]] == parse.n_where();', '    return true;'),
    ('statements: a parameter twice with no cast is answered', 'src/drive.cho', '        if ptype.any(w) && !ptype.settled(w) {\n            // (a parameter used twice', '        if false {\n            // (a parameter used twice'),
    # statements (docs/m3-engine.md 6dk), each judged by its part of the differential (ENGINE_CHECK_ONLY=statements); `insert ... select ... from` (1)
    ('statements: an insert ... select is not spotted', 'src/insel.cho', '            return s;\n', '            return 0 - 1;\n'),
    ('statements: a constant item is computed', 'src/insel.cho', 'if !union && ce > start {', 'if false {'),
    ('statements: ON CONFLICT is part of the SELECT', 'src/insel.cho', ' || kw(sql, toks, i, n, "on") && kw(sql, toks, i + 1, n, "conflict")', ''),
    ('statements: the parameters take the first columns', 'src/insel.cho', 'contents(w.vti)[vtab.source_cols() + np] = c;', 'contents(w.vti)[vtab.source_cols() + np] = np;'),
    ('statements: one row whatever the source has', 'src/execw.cho', 'nd = vtab.rows(contents(w.vti), src);', 'nd = 1;'),
    ('statements: the parameters are bound once', 'src/execw.cho', '        if src >= 0 {\n            at = at0;', '        if src >= 0 && r == 0 {\n            at = at0;'),
    ('statements: a row that raises stops nothing', 'src/execw.cho', '            stop = true;\n', ''),
    ('statements: no row ends at the row', 'src/execw.cho', '            at = pc;\n', ''),
    # a writing `with` (3) and the CTEs read only (inlined)
    ('statements: a CTE is not inlined', 'src/cte.cho', ' && derived.place(sql, toks, i, n) > 0 && !is(', ' && false && !is('),
    ('statements: WITH RECURSIVE is read as WITH', 'src/cte.cho', '    if kw(sql, toks, 1, n, "recursive") {', '    if false {'),
    ('statements: a name spelled twice is taken', 'src/cte.cho', '            if same_name(sql, toks, d[6 * j], i) {', '            if false {'),
    ("statements: W's changes are dropped", 'src/drive.cho', '                                out = r1;\n', ''),
    ('statements: S reads the tree W wrote', 'src/drive.cho', 'run(heap, pg, w, m, text[0..ql], root, 0, true, tk, reads);', 'run(heap, pg, w, m, text[0..ql], r1, 0, true, tk, reads);'),
    ("statements: W's changes are not kept aside", 'src/drive.cho', '                            exec.copy(contents(cvw), 0, cfill, contents(w.chg), 0);\n', ''),
    ('statements: a returned name twice is taken', 'src/drive.cho', ' || named(def, at, nb[0..l])', ''),
    # (held to the three seeds: the second found it)
    ('with: the draws of a refused statement stay', 'src/drive.cho', '                if rc < 0 {\n                    exec.seq_give(w, sqv);\n                }\n', ''),
    ('with: a SELECT that does not lower keeps the draws', 'src/drive.cho', '} else if contents(m.how)[0] != o_error() {', '} else if contents(m.how)[0] == o_refused() {'),
    ('nofrom: a string is of no type', 'src/execd.cho', '            if contents(w.ws)[b] == 0 {\n                contents(w.ws)[b] = row.t_text();\n', '            if contents(w.ws)[b] == 0 {\n'),
    ('nofrom: a refusal of a constant is answered', 'src/execd.cho', '            let s = exec.stat(w, r);\n            if s < 0 {\n                return s;\n            }\n        } else if contents(w.ws)[b + 1] == 2 {', '            let s = exec.stat(w, r);\n        } else if contents(w.ws)[b + 1] == 2 {'),
    ('nofrom: no row', 'src/execd.cho', '    w.count = 1;\n    w.nitems = ni;', '    w.count = 0;\n    w.nitems = ni;'),
    # ---- a cast to text is quiet (docs/m3-engine.md 6cd)
    ('quiet: a cast to text is not quiet', 'src/execs.cho', ' || tag == 7 && (int_of(e[at + 1]) != 1 || minus_int(e, at)) || to_text || co || tag == 9 || tag == 4', ' || tag == 7 && (int_of(e[at + 1]) != 1 || minus_int(e, at)) || co || tag == 9 || tag == 4'),
    ('quiet: every cast is quiet', 'src/execs.cho', "        let to_text = tag == 10 && at + 7 <= len(e) && commit.be(e, at + 1, 2) == 4 && int_of(e[at + 3]) == 't'", "        let to_text = tag == 10 && at + 7 <= len(e) && int_of(e[at + 3]) == 't' || tag == 10"),
    ('scalar: an aggregate over no row is null', 'src/subq.cho', '            if agg {\n                m = put_const(w, b, uty, exec.row_at(w, 0), dflt, 0);', '            if false {\n                m = put_const(w, b, uty, exec.row_at(w, 0), dflt, 0);'),
    ('scalar: an aggregate is not grouped by the keys', 'src/subq.cho', '        if agg {\n            ng = nc;', '        if agg {\n            ng = 0;'),
    ('scalar: a key two rows have is taken', 'src/subq.cho', '        if q >= 0 && !agg {\n            // a key two rows have', '        if false {\n            // a key two rows have'),
    ('scalar: a null key is a value', 'src/subq.cho', '                let m = put_const(w, b, exec.type_of(w, c), at, out, p);\n                if m == 0 - 2 {\n                    null = true;', '                let m = put_const(w, b, exec.type_of(w, c), at, out, p);\n                if m == 0 - 9 {\n                    null = true;'),
    ("names: a call's item is named after its last token", 'src/pass.cho', '        nt = a;\n    } else if f - a >= 2', '        nt = f - 1;\n    } else if f - a >= 2'),
    ('names: a name is not folded to lower case', 'src/pass.cho', "            if toks[4 * nt] == lex.t_ident() && c >= 'A' && c <= 'Z' {\n                c = c + 32;", "            if toks[4 * nt] == lex.t_ident() && c >= 'A' && c <= 'Z' {\n                c = c;"),
    ('names: a correlated whole item is not named', 'src/pass.cho', '                o = kq;\n                if whole {\n                    o = item_name(', '                o = kq;\n                if false {\n                    o = item_name('),
    ('names: an uncorrelated whole item is not named', 'src/pass.cho', '                o = subq.put_text(contents(b.text), o, ")");\n                if whole {\n                    o = item_name(', '                o = subq.put_text(contents(b.text), o, ")");\n                if false {\n                    o = item_name('),
    ('names: under a cast or an ELSE is answered', 'src/pass.cho', '            if !ok || depth != 0 || through {', '            if !ok || depth != 0 {'),
    # (6dq 4: 'names: an item with its own name is refused', equivalent since 6dp, is gone with its term: `named_item` was implied by the last term of `ok`)
    ('in: a null among the values is left out', 'src/pass.cho', '                    if nulls {\n                        // a null among the values', '                    if false {\n                        // a null among the values'),
    ('in: an empty subquery is a null', 'src/pass.cho', '                o = subq.put_text(contents(b.text), o, "(false and ");', '                o = subq.put_text(contents(b.text), o, "(");'),
    ('in: NOT IN of an empty subquery is IN', 'src/pass.cho', '                    if nt < i - 1 {\n                        o = subq.put_text(contents(b.text), o, "(not ");', '                    if false {\n                        o = subq.put_text(contents(b.text), o, "(not ");'),
    ('in: the values are computed after the statement', 'src/subq.cho', '            } else if r != 0 || exec.columns_of(w) != 1 ||', '            } else if r != 0 || exec.columns_of(w) != 9 ||'),
    ('string_agg: DESC is ascending', 'src/oagg.cho', '    if desc {\n        return 0 - c;\n    }', '    if false {\n        return 0 - c;\n    }'),
    ('string_agg: nulls are always last', 'src/oagg.cho', '    let first = dir / 2 % 2 == 1 || desc && dir / 4 % 2 == 0;', '    let first = false;'),
    ('string_agg: equal keys of different values are an answer', 'src/oagg.cho', '                    if !exec.same(contents(w.ck), pv, pe - pv, contents(w.ck), cv, ce - cv) {\n                        w.orderdep = true;', '                    if false {\n                        w.orderdep = true;'),
    ('string_agg: a separator before the first value', 'src/oagg.cho', '                        } else if any && sn > 0 {', '                        } else if sn > 0 {'),
    ("string_agg: a group's values stay for the next", 'src/execs.cho', 'fn reset_aggs[&q](w: &!q exec.Work) -> [] int {\n    contents(w.pos)[p_marks() + 3] = 0;', 'fn reset_aggs[&q](w: &!q exec.Work) -> [] int {'),
    ('string_agg: a value of any type', 'src/execs.cho', '                if kind <= 6 && ty != 0 && ty != 3 {', '                if false {'),
    ('string_agg: the direction is not written', 'src/lower.cho', '                r = wn(out, sc, nodes[6 * kids[first + step - 1] + 1], 8);', '                r = wn(out, sc, 0, 8);'),
    ('chr: two bytes start one too high', 'src/eval.cho', '            ar[start] = byte_of(192 + n / 64);', '            ar[start] = byte_of(193 + n / 64);'),
    ('chr: a surrogate is a character', 'src/eval.cho', '        } else if n == 0 || n > 55295 || start + 4 > len(ar) {', '        } else if n == 0 || n > 65535 || start + 4 > len(ar) {'),
    ('parse: DESC in a call is ascending', 'src/parse.cho', '                            os[at + 1] = 0 - 11 - v;', '                            os[at + 1] = 0 - 10 - v;'),
    ('keyed: no value is an untyped null', 'src/subq.cho', '            q = put_text(out, q, "null::");\n            q = put_text(out, q, type_name(exec.type_of(w, c)));', '            q = put_text(out, q, "null");'),
    ('keyed: a null inner value is a value', 'src/subq.cho', '            if m == 0 - 2 {\n                null = true;', '            if m == 0 - 9 {\n                null = true;'),
    ('keyed: no coalesce', 'src/subq.cho', '    var q = put_text(out, o, "coalesce(");', '    var q = put_text(out, o, "(");'),
    ('keyed: a quote is not doubled', 'src/subq.cho', '        if int_of(contents(b.vtx)[k]) == 39 {', '        if int_of(contents(b.vtx)[k]) == 0 {'),
    ('keyed: a kept conjunct is dropped', 'src/subq.cho', '                    kept[2 * nk] = x0;\n                    kept[2 * nk + 1] = i;\n                    nk = nk + 1;', '                    kept[2 * nk] = x0;\n                    kept[2 * nk + 1] = i;'),
    ('keyed: a conjunct of the inner tables alone is a correlation', 'src/subq.cho', '                if l != r {', '                if l {'),
    ('keyed: the rows of two correlations are and-ed', 'src/subq.cho', '        } else if any {\n            mark = put_text(out, mark, " or ");', '        } else if any {\n            mark = put_text(out, mark, " and ");'),
    ('keyed: a disjunct with no correlation is false', 'src/subq.cho', '                    if exec.count_of(w) > 0 {\n                        q = put_text(out, q, "true");', '                    if exec.count_of(w) > 99 {\n                        q = put_text(out, q, "true");'),
    ('keyed: a disjunct keeps its parentheses', 'src/subq.cho', "            var a1 = i;\n            if a1 - a0 >= 2 && tok_is(sql, toks, a0, n, '(') && after_close(sql, toks, a0, n) == a1 {", '            var a1 = i;\n            if false {'),
    ('spread: a disjunct keeps its parentheses', 'src/subq.cho', "                    var a1 = i;\n                    if a1 - a0 >= 2 && tok_is(sql, toks, a0, n, '(') && after_close(sql, toks, a0, n) == a1 {", '                    var a1 = i;\n                    if false {'),
    ('exists: a whole item is not named exists', 'src/pass.cho', '            if whole {\n                if o + 16 > 16384 {', '            if false {\n                if o + 16 > 16384 {'),
    ('exists: the first item is refused', 'src/pass.cho', '|| parse.kw(sql, contents(b.t2), i - 1, n, "select") || parse.kw(sql, contents(b.t2), i - 1, n, "distinct")', '|| parse.kw(sql, contents(b.t2), i - 1, n, "distinct")'),
    ('keyed: a LIMIT is taken', 'src/subq.cho', '} else if parse.kw(sql, toks, i, n, "group") || parse.kw(sql, toks, i, n, "having") || parse.kw(sql, toks, i, n, "order") || parse.kw(sql, toks, i, n, "limit") || parse.kw(sql, toks, i, n, "offset")', '} else if parse.kw(sql, toks, i, n, "group") || parse.kw(sql, toks, i, n, "having") || parse.kw(sql, toks, i, n, "order") || parse.kw(sql, toks, i, n, "offset")'),
    ('nullif: the else is b', 'src/lower.cho', '            sc[4] = 1;\n            return kids[first];\n        }\n        if step == 1 && nodes', '            sc[4] = 1;\n            return kids[first + 1];\n        }\n        if step == 1 && nodes'),
    ('nullif: a <> b', 'src/lower.cho', '                    r = w8(out, sc, 5);\n                }\n                if r >= 0 {\n                    r = w8(out, sc, 0);\n                }', '                    r = w8(out, sc, 5);\n                }\n                if r >= 0 {\n                    r = w8(out, sc, 1);\n                }'),
    ('nullif: not read as a call', 'src/parse.cho', 'word_is(sql, a, l, "least") || word_is(sql, a, l, "nullif") || word_is(sql, a, l, "left")', 'word_is(sql, a, l, "least") || word_is(sql, a, l, "left")'),
    ('ptype: a use that meets no type is let through', 'src/ptype.cho', '            if contents(w.pty)[v] <= 0 || contents(w.pty)[100 + v] != 0 ||', '            if contents(w.pty)[v] <= 0 ||'),
    ('ptype: two types are one', 'src/ptype.cho', '    } else if had != ty {\n        contents(w.pty)[v] = 0 - 1;', '    } else if false {\n        contents(w.pty)[v] = 0 - 1;'),
    ('ptype: the other side of a comparison is always after it', 'src/ptype.cho', '                            if sdone[sp - 1] == 1 {\n                                other = par + 2;', '                            if sdone[sp - 1] == 9 {\n                                other = par + 2;'),
    ('ptype: a value inserted meets no type', 'src/ptype.cho', '                q = expr(p, w, root, e, kinds, q, ty);\n                if q < 0 {\n                    return q;\n                }\n                name = name_end', '                q = expr(p, w, root, e, kinds, q, 0);\n                if q < 0 {\n                    return q;\n                }\n                name = name_end'),
    ('ptype: a value assigned meets no type', 'src/ptype.cho', '                q = expr(p, w, root, e, kinds, q, ty);\n                if q < 0 {\n                    return q;\n                }\n                i = i + 1;', '                q = expr(p, w, root, e, kinds, q, 0);\n                if q < 0 {\n                    return q;\n                }\n                i = i + 1;'),
    ('ptype: a parameter with no place is an integer', 'src/ptype.cho', '                    if sp == 0 {\n                        ty = ctx;', '                    if sp == 0 {\n                        ty = 5;'),
    ("ptype: a subquery's uses are not noted", 'src/subq.cho', '    let pr = ptype.record(pg, w, root, contents(b.ir)[0..ln], contents(b.sc));\n    if pr < 0 {\n        return pr;\n    }\n    var lr = ln;', '    let pr = 0;\n    if pr < 0 {\n        return pr;\n    }\n    var lr = ln;'),
    ('ptype: a repeated bare parameter is refused as before', 'src/ptype.cho', '                if later && bare {', '                if later && bare && false {'),
    ('ptype: what is known of the parameters is kept from the statement before', 'src/ptype.cho', '    if !part {\n        // a statement, tested whole', '    if false {\n        // a statement, tested whole'),
    ('exists: one row is false', 'src/pass.cho', '                if exec.count_of(w) > 0 {\n                    vn = subq.put_text(contents(b.vtx), 0, "true");', '                if exec.count_of(w) > 1 {\n                    vn = subq.put_text(contents(b.vtx), 0, "true");'),
    ('exists: a subquery that raises is answered', 'src/pass.cho', '            if rc != 0 {\n                // one that names the statement around it, by one equality (6ci)', '            if rc < 0 {\n                // one that names the statement around it, by one equality (6ci)'),
    ("exists: its own parentheses are the statement's", 'src/pass.cho', '            i = after;\n        } else if parse.kw(sql, contents(b.t2), i, n, "nextval")', '            i = i + 1;\n        } else if parse.kw(sql, contents(b.t2), i, n, "nextval")'),
    ('upsert: the target is not looked at first', 'src/execw.cho', '            skipped = h == upsert.target(w) + 1;', '            skipped = false;'),
    ('upsert: a target that is an index skips a taken key', 'src/execw.cho', 'mode == upsert.m_skip_target() && upsert.target(w) < 0;', 'mode == upsert.m_skip_target();'),
    ('upsert: with a target, another index is skipped', 'src/execw.cho', '            if dup == 1 && mode != upsert.m_skip_any() {', '            if dup == 1 && mode == upsert.m_none() {'),
    ('upsert: the updated row may take a value another holds', 'src/execw.cho', '        let dup = uniq.taken_by_other(p, w, root, contents(w.cur)[0..gl], contents(w.key2), kl);', '        let dup = 0;'),
    ('upsert: the updated row counts as another', 'src/execw.cho', '        let dup = uniq.taken_by_other(p, w, root, contents(w.cur)[0..gl], contents(w.key2), kl);', '        let dup = uniq.taken(p, w, root, contents(w.cur)[0..gl], contents(w.key2), kl);'),
    ('upsert: the updated row is not checked', 'src/execw.cho', '    let cv = checks.verdict(p, w, contents(w.cur)[0..gl], range_out(w, contents(w.cur)[0..gl]));\n    if cv != 0 {\n        return cv;\n    }\n    if w.nix > 0 {\n        let dup = uniq.taken_by_other', '    let cv = 0;\n    if cv != 0 {\n        return cv;\n    }\n    if w.nix > 0 {\n        let dup = uniq.taken_by_other'),
    ('upsert: the assignments are not made', 'src/upsert.cho', '        if src >= 0 {\n            let va = row.value_at(def, proposed, src);', '        if src >= 0 && false {\n            let va = row.value_at(def, proposed, src);'),
    ('upsert: an assignment to the key is taken', 'src/upsert.cho', '        if col < 0 || row.col_pk(def, col) != 0 || tables.generated', '        if col < 0 || tables.generated'),
    ('upsert: a column assigned twice is taken', 'src/upsert.cho', '            if contents(w.pos)[at + 3 + 2 * j] == col {\n                return exec.unsupported();', '            if contents(w.pos)[at + 3 + 2 * j] == col && false {\n                return exec.unsupported();'),
    ('upsert: the updated row references nothing', 'src/execw.cho', '    let rs = refs.row_stored(p, w, root, contents(w.cur)[0..gl]);\n    if rs < 0 {\n        return rs;\n    }\n    let cr = exec.change(p, w, contents(w.tmp)[112000', '    let rs = 0;\n    if rs < 0 {\n        return rs;\n    }\n    let cr = exec.change(p, w, contents(w.tmp)[112000'),
    ('upsert: several rows are taken', 'src/execw.cho', '    if mode == upsert.m_update() && nr > 1 {', '    if mode == upsert.m_update() && nr > 99 {'),
    ('upsert: a target with no unique index is taken', 'src/upsert.cho', '    if tgt == 0 - 2 {\n        // no unique constraint matches it (42P10)\n        return exec.unsupported();', '    if tgt == 0 - 2 {\n        // no unique constraint matches it (42P10)\n        tgt = 0 - 1;'),
    # ---- a generated column (docs/m3-engine.md 6cc), judged by tests/engine_check.py against PostgreSQL
    ('gencol: the value is not computed', 'src/gencol.cho', '    let n = contents(w.cki)[k_count()];\n    if n == 0 {\n        return exec.copy(r, 0, len(r), out, 0);', '    let n = 0;\n    if n == 0 {\n        return exec.copy(r, 0, len(r), out, 0);'),
    ("gencol: the value is not assigned to the column's type", 'src/gencol.cho', '        let ar = eval.assign(contents(w.ws), b, row.col_type(contents(w.ctx)[64..64 + dl], c), contents(w.ar), contents(w.info));', '        let ar = 0;'),
    ('gencol: the value is put in the column before', 'src/gencol.cho', '            if contents(w.cki)[k_count() + 1 + 3 * i] == c {\n                from = i;', '            if contents(w.cki)[k_count() + 1 + 3 * i] == c + 1 {\n                from = i;'),
    ('gencol: the row is not bound for the expression', 'src/gencol.cho', '    let br = largex.bind_row(p, w, r);\n    if br < 0 {\n        return br;\n    }\n    // each value', '    let br = btree.get(p, contents(w.sc), 0, r[0..0], contents(w.uval)) * 0;\n    if br < 0 {\n        return br;\n    }\n    // each value'),
    ('gencol: a column is not marked', 'src/gencol.cho', '            tables.mark_generated(contents(w.ent)[0..total], c);', ''),
    ('gencol: an expression that names a generated column is taken', 'src/gencol.cho', '        if nc2 < 0 || tables.generated(contents(w.ent)[0..total], nc2) {', '        if nc2 < 0 {'),
    ('gencol: a key column is generated', 'src/gencol.cho', '            if row.col_pk(contents(w.ent)[6..6 + dl], c) != 0 || m % 32 / 8 == 1', '            if m % 32 / 8 == 1'),
    ('gencol: a type not assigned is taken', 'src/gencol.cho', '    if !eval.assignable(ty, row.col_type(contents(w.ent)[6..6 + dl], c)) {', '    if false {'),
    ('log: a table dropped keeps its generated columns', 'src/execc.cho', '    let gf = gencol.forget(p, w, nroot, w.tid);\n    if gf < 0 {\n        return gf;\n    }\n    nroot = gf;\n', ''),
    ('gencol: an insert does not read them', 'src/execw.cho', '    let ngc = gencol.load(p, w, root);\n    if ngc < 0 {\n        return ngc;\n    }\n    // its ON CONFLICT', '    let ngc = 0;\n    // its ON CONFLICT'),
    ('gencol: an update does not compute them again', 'src/execw.cho', '                        let gl = gencol.fill(p, w, contents(w.nrow)[0..ra], contents(w.tmp)[126976..131072]);', '                        let gl = exec.copy(contents(w.nrow), 0, ra, contents(w.tmp), 126976) - 126976;'),
    ("gencol: an update's error of the value is no error", 'src/execw.cho', '                        if gencol.code_of(gl) != 0 {\n                            exec.note(w, gencol.code_of(gl));\n                            bad = true;', '                        if gencol.code_of(gl) != 0 {\n                            bad = true;'),
    ('gencol: a value given to one is taken', 'src/execw.cho', '        if c == ic && ld <= 0 && tables.declared(contents(w.ent)[0..el0], c) != 3 || tables.generated(contents(w.ent)[0..el0], c) {', '        if c == ic && ld <= 0 && tables.declared(contents(w.ent)[0..el0], c) != 3 {'),
    ('gencol: one is set by an update', 'src/execw.cho', '        if c == tables.identity_col(contents(w.ent)[0..el0]) || tables.generated(contents(w.ent)[0..el0], c) {', '        if c == tables.identity_col(contents(w.ent)[0..el0]) {'),
    ('gencol: a table with one is renamed', 'src/execd.cho', '    if r1 != 0 || r2 != 0 || r3 != 0 {', '    if r1 != 0 || r2 != 0 {'),
    ('log: a generated column is no line of the schema', 'src/tables.cho', 'let isgen = int_of(key2[4]) == 12;', 'let isgen = false;'),
    # ---- its functions (6cc), judged by tests/bytefn_check.py
    ('bytefn: hex is upper case', 'src/bytefn.cho', "    return 'a' + v - 10;\n}\n\nfn b64", "    return 'A' + v - 10;\n}\n\nfn b64"),
    ('bytefn: base64 has no line breaks', 'src/bytefn.cho', '        if p >= lend {', '        if false {'),
    ('bytefn: a line of base64 is 72 characters', 'src/bytefn.cho', '    var lend = at + 76;', '    var lend = at + 72;'),
    ('bytefn: base64 is not padded', 'src/bytefn.cho', "        out[p + 3] = byte_of('=');\n        p = p + 4;\n    }\n    return p;", '        p = p + 3;\n    }\n    return p;'),
    ('bytefn: one byte left is two characters of value', 'src/bytefn.cho', '        if pos == 0 {\n            out[p + 2] = byte_of(b64(buf / 64 % 64));', '        if pos <= 1 {\n            out[p + 2] = byte_of(b64(buf / 64 % 64));'),
    ('bytefn: + and / are swapped', 'src/bytefn.cho', "    if v == 62 {\n        return '+';", "    if v == 62 {\n        return '/';"),
    ('bytefn: whitespace is no whitespace to hex', 'src/bytefn.cho', '        while i < b {\n            let c = int_of(src[i]);\n            if space(c) {', '        while i < b {\n            let c = int_of(src[i]);\n            if false {'),
    ('bytefn: an odd count of hex digits is read', 'src/bytefn.cho', '                if hi < 0 || i + 1 >= b {', '                if hi < 0 {\n                    return refused();\n                }\n                if i + 1 >= b {\n                    return p;\n                }\n                if false {'),
    ('bytefn: hex is lower case only', 'src/bytefn.cho', "    if c >= 'A' && c <= 'F' {\n        return c - 'A' + 10;\n    }", ''),
    ('bytefn: = may come first', 'src/bytefn.cho', '                    } else {\n                        return refused();\n                    }', '                    } else {\n                        end = 1;\n                    }'),
    ('bytefn: base64 cut short is read', 'src/bytefn.cho', '    if pos != 0 {\n        return refused();\n    }\n    return p;', '    return p;'),
    ('bytefn: base64 that ends with = keeps its zero bytes', 'src/bytefn.cho', '                if end == 0 || end > 1 {', '                if true {'),
    ('bytefn: a character after = ends the input', 'src/bytefn.cho', '                v = b64v(c);\n                if v < 0 {', '                v = b64v(c);\n                if end != 0 {\n                    return refused();\n                }\n                if v < 0 {'),
    ('bytefn: whitespace is a character of base64', 'src/bytefn.cho', '        i = i + 1;\n        if !space(c) {', '        i = i + 1;\n        if true {'),
    ("bytefn: a format's name is in lower case only", 'src/bytefn.cho', "        if c >= 'A' && c <= 'Z' {\n            c = c + 32;\n        }", ''),
    ('bytefn: escape is an unknown format', 'src/bytefn.cho', '    if same_word(name, a, b, "escape") || same_word(name, a, b, "base64url") {', '    if same_word(name, a, b, "base64url") {'),
    ('bytefn: substr counts bytes', 'src/bytefn.cho', '        let lead = i == b || int_of(s[i]) < 128 || int_of(s[i]) >= 192;', '        let lead = true;'),
    ('bytefn: substr from before 1 does not shorten it', 'src/bytefn.cho', '        last = from + count;', '        last = first + count;\n        if first < 1 {\n            last = 1 + count;\n        }'),
    ('bytefn: substr takes one more', 'src/bytefn.cho', '            if last >= 0 && ch == last {', '            if last >= 0 && ch == last + 1 {'),
    ('bytefn: substr with no count takes none', 'src/bytefn.cho', '    } else if first < 1 {\n        first = 1;\n    }', '    } else {\n        return (a, a);\n    }'),
    ('bytefn: sha256 is of one byte less', 'src/bytefn.cho', '    crypto.sha256(src[a..b], out[at..at + 32]);', '    crypto.sha256(src[a..b - 1], out[at..at + 32]);'),
    ('bytefn: a negative substring length is taken', 'src/eval.cho', '            if count < 0 {\n                code = 24;\n            }', '            if count < 0 {\n                count = 0 - 1;\n            }'),
    ('bytefn: an unknown format is null', 'src/eval.cho', "        // a format that is neither `hex` nor `base64` (PostgreSQL's `escape` among them, which is not built)\n        code = 23;", '        return set(ws, out, ty, 1, 0, 0, all_const);'),
    ('bytefn: sha256 of a text is taken', 'src/eval.cho', '        } else if (which == 9 || which == 11) && m == 0 || which == 16 && ws[v] == 4 {', '        } else if which == 9 && m == 0 || which == 16 && ws[v] == 4 {'),
    ('bytefn: a null is the empty text', 'src/eval.cho', '    if null {\n        return set(ws, out, ty, 1, 0, 0, all_const);\n    }\n    let sa = ws[top + 2];\n    let sn = ws[top + 3];\n    var f = 0;', '    let sa = ws[top + 2];\n    let sn = ws[top + 3];\n    var f = 0;'),
    ('bytefn: decode is a text', 'src/eval.cho', '    if which == 10 || which == 11 {\n        ty = 4;', '    if which == 11 {\n        ty = 4;'),
    # ---- a check added to a table, and one dropped by its name (docs/m3-engine.md 6cb), judged by tests/engine_check.py against PostgreSQL
    ('constraint: a check dropped is kept', 'src/execc.cho', '        let nw = exec.del_key(p, w, root, contents(w.key), kl);\n        if nw < 0 {\n            return nw;\n        }\n        w.root = nw;\n        return 0;', '        return 0;'),
    ('constraint: a name that is no check is dropped as nothing', 'src/execc.cho', '        if g == btree.not_found() {\n            return exec.unsupported();\n        }\n        if g < 0 {\n            return exec.tree_err(g);\n        }\n        let nw = exec.del_key', '        if g < 0 && g != btree.not_found() {\n            return exec.tree_err(g);\n        }\n        let nw = exec.del_key'),
    ('constraint: a check is added to a table that has a range', 'src/execc.cho', '        if tables.range_at(contents(w.ent)[0..el], c) >= 0 {\n            // a range of 6x has a name', '        if false {\n            // a range of 6x has a name'),
    ('constraint: the names the table has are not read', 'src/execc.cho', '    let had = checks.preload(p, w, root, id);', '    let had = 0;'),
    ('constraint: the rows the table has are not held to it', 'src/execc.cho', '            let h = checks.hold(p, w, contents(w.cur)[0..rl]);', '            let h = 0;'),
    ("constraint: a row that fails and one that raises are the first's", 'src/execc.cho', '    if mixed {\n        // a row that fails it', '    if false {\n        // a row that fails it'),
    ('constraint: a row that fails it is no error', 'src/execc.cho', '    if first != 0 {\n        return first;\n    }\n    w.root = nw;', '    w.root = nw;'),
    ('constraint: a check added is not kept', 'src/execc.cho', '    w.root = nw;\n    return 0;\n}\n\n// ALTER TABLE ... ADD COLUMN', '    w.root = root;\n    return 0;\n}\n\n// ALTER TABLE ... ADD COLUMN'),
    ("constraint: an error of the expression's types is no error", 'src/execc.cho', '    if w.code != 0 {\n        return exec.verdict(w);\n    }\n    let (na, nn)', '    let (na, nn)'),
    ('constraint: a name a key may have is taken', 'src/execc.cho', '    if nn > 5 && (exec.same(contents(w.rows), na + nn - 5, 5, "_pkey", 0, 5)', '    if false && (exec.same(contents(w.rows), na + nn - 5, 5, "_pkey", 0, 5)'),
    ('constraint: the names the table has are new ones', 'src/checks.cho', '                    contents(w.rows)[fill] = byte_of(nk - 9);\n                    exec.copy(next, 9, nk - 9, contents(w.rows), fill + 1);', '                    contents(w.rows)[fill] = byte_of(nk - 10);\n                    exec.copy(next, 9, nk - 10, contents(w.rows), fill + 1);'),
    ('constraint: only the first name the table has is read', 'src/checks.cho', '                    n = n + 1;\n                    kl = exec.copy(next, 0, nk, key, 0);', '                    n = n + 1;\n                    kl = exec.copy(next, 0, nk, key, 0);\n                    more = false;'),
    ('constraint: a check with a name is one without', 'src/stmt.cho', '            var name = 0 - 1;\n            if ca == 3 {\n                name = st[9];\n            }\n            let at = pos;', '            var name = 0 - 1;\n            let at = pos;'),
    ('ref: a row whose reference says cascade stays', 'src/refs.cho', '                        } else if f == 0 && act == 1 {\n                            del = true;', '                        } else if f == 0 && act == 1 {\n                            del = false;'),
    ('ref: a row whose reference says set null goes', 'src/refs.cho', '                        } else if f == 0 {\n                            marks[col] = 1;\n                            nulls = nulls + 1;', '                        } else if f == 0 {\n                            del = true;'),
    ('ref: the rows that reference a row that went with another are left', 'src/refs.cho', '                        if status == 0 && contents(w.cki)[k_failed() + 3] > 0 {', '                        if false {'),
    ('ref: a column that may not be null is made null', 'src/refs.cho', 'if tables.not_null(contents(w.ent)[0..el], c) || row.col_pk(contents(w.ctx)[64..64 + dl], c) != 0 {', 'if row.col_pk(contents(w.ctx)[64..64 + dl], c) != 0 {'),
    ('ref: a column of the key is made null', 'src/refs.cho', 'if tables.not_null(contents(w.ent)[0..el], c) || row.col_pk(contents(w.ctx)[64..64 + dl], c) != 0 {', 'if tables.not_null(contents(w.ent)[0..el], c) {'),
    ('ref: a row with a column made null is not held to its checks', 'src/refs.cho', '                        status = checks.hold(p, w, contents(w.nrow)[0..ra]);', '                        status = 0;'),
    ("ref: the bounds of the statement's WHERE are the other table's too", 'src/refs.cho', '        w.lon = 0 - 1;\n        w.hin = 0 - 1;\n', ''),
    ('ref: what is left that references nothing is no error', 'src/refs.cho', '        if status == 0 && left == 1 {\n            status = exec.e_ref();', '        if status == 0 && left == 1 {\n            status = 0;'),
    ('ref: a row held by one reference goes with another', 'src/refs.cho', '        } else if status == 0 && first % 2 == 1 {', '        } else if false {'),
    ('ref: a row that went with another is no change', 'src/refs.cho', '                        status = exec.change(p, w, contents(w.cur)[0..rl], true, contents(w.cur)[0..0], false);\n                        went = went + 1;', '                        went = went + 1;'),
    ('ref: a column made null is no change', 'src/refs.cho', '                            status = exec.change(p, w, contents(w.cur)[0..rl], true, contents(w.nrow)[0..ra], true);', '                            status = 0;'),
    ('ref: a second reference of a column is read', 'src/stmt.cho', '            if refd {', '            if false {'),
    ('ref: `on delete restrict` is read as nothing', 'src/stmt.cho', '            } else {\n                // (`restrict` among them', '            } else if parse.kw(sql, toks, p + 2, end, "restrict") {\n                p = p + 3;\n            } else {\n                // (`restrict` among them'),
    # ---- a column that references another table's key (docs/m3-engine.md 6ca), judged by tests/engine_check.py against PostgreSQL
    ('ref: a reference that finds nothing is no error', 'src/refs.cho', '            if f == 0 {\n                contents(w.cki)[k_failed()] = 1;', '            if f == 0 {\n                contents(w.cki)[k_failed()] = 0;'),
    ('ref: a null references a row', 'src/refs.cho', '        if int_of(r[va]) != 0 {', '        if true {'),
    ('ref: a row that is referenced may go', 'src/refs.cho', '                                    strict = true;', '                                    soft = true;'),
    ('ref: a key that changes is a row deleted, for what references it', 'src/refs.cho', '(int_of(act[0]) == 0 || !deleted)', 'int_of(act[0]) == 0'),
    ('ref: only the first table that references is walked', 'src/refs.cho', '                kl = exec.copy(next, 0, 14, key, 0);\n                let child = commit.be(next, 9, 4);\n                let col = int_of(next[13]);', '                kl = exec.copy(next, 0, 14, key, 0);\n                more = false;\n                let child = commit.be(next, 9, 4);\n                let col = int_of(next[13]);'),
    ('ref: only the first reference of a table is held', 'src/refs.cho', '                n = n + 1;\n                kl = exec.copy(next, 0, 11, key, 0);', '                n = n + 1;\n                kl = exec.copy(next, 0, 11, key, 0);\n                more = false;'),
    ('ref: a table may reference itself', 'src/refs.cho', '            if tl == len(name) && exec.same(contents(w.rows), fill + 7, tl, name, 0, tl) {', '            if false {'),
    ('ref: two types that are not the same', 'src/refs.cho', '                } else if row.col_type(contents(w.cur)[6..6 + tdl], tc) != ty {', '                } else if false {'),
    ('ref: a column that is not the key', 'src/refs.cho', 'row.key_columns(contents(w.cur)[6..6 + tdl]) != 1 || row.col_pk(contents(w.cur)[6..6 + tdl], tc) != 1 {', 'false {'),
    ('ref: a table that is not there is a refusal', 'src/refs.cho', '                exec.note(w, exec.e_no_table());', '                return exec.unsupported();'),
    ('ref: a column that is not there is a refusal', 'src/refs.cho', '                    exec.note(w, exec.e_no_column());', '                    return exec.unsupported();'),
    ('ref: with no column named, the first is referenced', 'src/refs.cho', '                        if row.col_pk(contents(w.cur)[6..6 + tdl], c) == 1 {', '                        if c == 0 {'),
    ('ref: what `on delete` says is not kept', 'src/refs.cho', 'byte_of(kids[nodes[6 * node + 2] + 1]);', 'byte_of(0);'),
    ('ref: a table that is referenced is dropped', 'src/execc.cho', '    if by != 0 {\n        if by < 0 {\n            return by;\n        }\n        return exec.unsupported();\n    }\n    let rf = refs.forget', '    let rf = refs.forget'),
    ('ref: a table dropped leaves its references', 'src/execc.cho', '    let rf = refs.forget(p, w, nroot, w.tid);\n    if rf < 0 {\n        return rf;\n    }\n    nroot = rf;\n', ''),
    ('ref: a table that is referenced is truncated', 'src/execd.cho', '    if by != 0 {\n        if by < 0 {\n            return by;\n        }\n        return exec.unsupported();\n    }\n    var nroot = root;', '    var nroot = root;'),
    ('ref: a table that is referenced is renamed', 'src/execd.cho', '    if r1 != 0 || r2 != 0 || r3 != 0 {', '    if r1 != 0 || r3 != 0 {'),
    ('ref: a table that references is renamed', 'src/execd.cho', '    if r1 != 0 || r2 != 0 || r3 != 0 {', '    if r2 != 0 || r3 != 0 {'),
    ('ref: a row of a table that is referenced is erased', 'src/execw.cho', '    if by != 0 {\n        if by < 0 {\n            return by;\n        }\n        return exec.unsupported();\n    }\n    let at = 3 + w.nlen;', '    let at = 3 + w.nlen;'),
    ("ref: an insert's reference that found nothing is forgotten", 'src/execw.cho', '    if refs.failed(w) {\n        refs.said_out(w);\n        return exec.e_ref();\n    }\n    w.root = nroot;\n    return 0;\n}', '    w.root = nroot;\n    return 0;\n}'),
    ("ref: an update's reference that found nothing is forgotten", 'src/execw.cho', '    if refs.failed(w) {\n        refs.said_out(w);\n        return exec.e_ref();\n    }\n    if moves {', '    if moves {'),
    ('ref: a key that changes is not looked for', 'src/execw.cho', '    if moves {\n        let gn = refs.gone(p, w, nroot, false);', '    if false {\n        let gn = refs.gone(p, w, nroot, false);'),
    ('ref: a row deleted is not looked for', 'src/execw.cho', '    let gn = refs.gone(p, w, nroot, true);\n    if gn != 0 {\n        return gn;\n    }\n', ''),
    ("ref: an update's new row is not looked up", 'src/execw.cho', '                    let rs = refs.row_stored(p, w, root, contents(w.nrow)[0..ra]);\n                    if rs < 0 {\n                        return rs;\n                    }\n', ''),
    ("log: a reference's line says it is a check", 'src/tables.cho', 'at = lit(out, at, "ref ");', 'at = lit(out, at, "check ");'),
    # ---- a check that is an expression (docs/m3-engine.md 6bz), judged by tests/engine_check.py against PostgreSQL; the schema's lines by tests/engine_log.py
    ('check: a check that is null fails', 'src/checks.cho', '        if contents(w.ws)[b + 1] == 0 && contents(w.ws)[b + 2] == 0 {\n            cmsg.check(w, i);\n            return exec.e_check();', '        if contents(w.ws)[b + 1] != 2 && contents(w.ws)[b + 2] == 0 {\n            cmsg.check(w, i);\n            return exec.e_check();'),
    ('check: a check that raises is 23514', 'src/checks.cho', '            return contents(w.ws)[b + 2] - 1;', '            return exec.e_check();'),
    ('check: a check that raises passes', 'src/checks.cho', '        if contents(w.ws)[b + 1] == 2 {\n            return contents(w.ws)[b + 2] - 1;\n        }\n', ''),
    ('check: only the first check is held', 'src/checks.cho', '            return exec.e_check();\n        }\n        i = i + 1;', '            return exec.e_check();\n        }\n        i = n;'),
    ('check: no row is held to a check', 'src/checks.cho', '    if n == 0 {\n        return 0;\n    }\n    let b = eval.max_nodes();\n    let br = bind_row(p, w, r);', '    if n >= 0 {\n        return 0;\n    }\n    let b = eval.max_nodes();\n    let br = bind_row(p, w, r);'),
    ('check: the row bound before is the one held', 'src/checks.cho', '    let br = bind_row(p, w, r);\n    if br < 0 {\n        return br;\n    }\n    var i = 0;', '    let br = btree.get(p, contents(w.sc), 0, r[0..0], contents(w.uval)) * 0;\n    if br < 0 {\n        return br;\n    }\n    var i = 0;'),
    ('check: a range beside a check that raises is 23514', 'src/checks.cho', '    if h != 0 && h != exec.e_check() {\n        return exec.ambiguous();\n    }\n', ''),
    ('check: a row outside its range passes if its checks do', 'src/checks.cho', '    if h < 0 || !ranged {\n        return h;\n    }', '    if h < 0 || !ranged || h == 0 {\n        return h;\n    }'),
    ('check: a check is named for the column it is written on', 'src/checks.cho', '        col = 0 - 1;\n        if contents(w.lsc)[11] == 0 {\n            col = contents(w.lsc)[10];\n        }\n', ''),
    ('check: a check of two columns is named for the first', 'src/checks.cho', '        if contents(w.lsc)[11] == 0 {\n            col = contents(w.lsc)[10];', '        if true {\n            col = contents(w.lsc)[10];'),
    ('check: every check without a name has the same one', 'src/checks.cho', '        while nl <= tables.max_name() && taken(w, at, nl) {', '        while false {'),
    ('check: a name given twice is kept once', 'src/checks.cho', "        if taken(w, at, nl) {\n            // PostgreSQL's 42710: not an error the engine has\n            return exec.unsupported();\n        }\n", ''),
    ('check: an expression that is no boolean is kept', 'src/checks.cho', '        if contents(w.ws)[b] != 2 {\n            exec.note(w, 6);\n            return 0;\n        }\n', ''),
    ("check: a column that is not the table's is a refusal", 'src/checks.cho', '        if ln == 0 - lower.e_unknown_column() {\n            exec.note(w, exec.e_no_column());\n            return 0;\n        }\n', ''),
    ('check: a literal alone is kept', 'src/checks.cho', '        if contents(w.ws)[b] == 0 {', '        if false {'),
    ('check: the checks of every table are read', 'src/checks.cho', 'int_of(next[4]) != 9 || commit.be(next, 5, 4) != id {\n                        more = false;\n                    } else if !tables.check_ok', 'int_of(next[4]) != 9 {\n                        more = false;\n                    } else if !tables.check_ok'),
    ('check: a name of 64 bytes is kept', 'src/checks.cho', '        if nl > tables.max_name() {\n            // (PostgreSQL cuts a name that is too long: not reproduced)\n            return exec.unsupported();\n        }\n', ''),
    ('log: a range is kept as an expression too', 'src/checks.cho', '                ranged = true;', '                ranged = false;'),
    ('log: a table dropped leaves its checks', 'src/execc.cho', '    let fr = checks.forget(p, w, nroot, w.tid);\n    if fr < 0 {\n        return fr;\n    }\n    nroot = fr;\n', ''),
    ('log: a check is no line of the schema', 'src/tables.cho', '                if typed {\n                    if at + 6 + 9', '                if false {\n                    if at + 6 + 9'),
    ("log: a check's line does not say its expression", 'src/tables.cho', 'crypto.sha256(ent[0..nv], key2[0..32]);', 'crypto.sha256(ent[0..1], key2[0..32]);'),
    ("log: a check's line does not say its name", 'src/tables.cho', "                    out[at] = byte_of(' ');\n                    at = at + 1;\n                    while i < nk {\n                        out[at] = key2[i];\n                        at = at + 1;\n                        i = i + 1;\n                    }\n", "                    out[at] = byte_of(' ');\n                    at = at + 1;\n"),
    ("check: an insert does not read the table's checks", 'src/execw.cho', "int_of(e[0]) != 1 {\n        return exec.malformed();\n    }\n    let r0 = exec.bind_table(p, w, root, e, 1);\n    if r0 != 0 {\n        return r0;\n    }\n    // the table's checks, which every row stored is held to (docs/m3-engine.md 6bz)\n    let nck = checks.load(p, w, root);", "int_of(e[0]) != 1 {\n        return exec.malformed();\n    }\n    let r0 = exec.bind_table(p, w, root, e, 1);\n    if r0 != 0 {\n        return r0;\n    }\n    // the table's checks, which every row stored is held to (docs/m3-engine.md 6bz)\n    let nck = 0;"),
    ("check: an update does not read the table's checks", 'src/execw.cho', "int_of(e[0]) != 2 {\n        return exec.malformed();\n    }\n    let r0 = exec.bind_table(p, w, root, e, 1);\n    if r0 != 0 {\n        return r0;\n    }\n    // the table's checks, which every row stored is held to (docs/m3-engine.md 6bz)\n    let nck = checks.load(p, w, root);", "int_of(e[0]) != 2 {\n        return exec.malformed();\n    }\n    let r0 = exec.bind_table(p, w, root, e, 1);\n    if r0 != 0 {\n        return r0;\n    }\n    // the table's checks, which every row stored is held to (docs/m3-engine.md 6bz)\n    let nck = 0;"),
    ('check: a check with a name on a column is one without', 'src/stmt.cho', '                if ca == 3 {\n                    name = st[9];\n                }\n', ''),
    ('check: a check with a name on the table is one without', 'src/stmt.cho', '            if ca == 3 {\n                name = st[9];\n            }\n            engine_form(st, parse.e_unsupported_statement());\n            let at = pos;\n            pos = parse.expr(sql, toks, pos + ca, end, nodes, kids, vs, os, st);\n            if pos < 0 {\n                return pos;\n            }\n            let r = check_link(nodes, kids, tmp, st, name, st[2], 0 - 1);\n            if r < 0 {\n                return parse.fail(st, at, 0 - r);\n            }\n        } else if', '            engine_form(st, parse.e_unsupported_statement());\n            let at = pos;\n            pos = parse.expr(sql, toks, pos + ca, end, nodes, kids, vs, os, st);\n            if pos < 0 {\n                return pos;\n            }\n            let r = check_link(nodes, kids, tmp, st, name, st[2], 0 - 1);\n            if r < 0 {\n                return parse.fail(st, at, 0 - r);\n            }\n        } else if'),
    ("check: a column's second check is its first again", 'src/stmt.cho', '                r = check_link(nodes, kids, tmp, st, name, st[2], col);\n                if r < 0 {\n                    return parse.fail(st, p, 0 - r);\n                }\n', ''),
    ('check: the checks are in the order they were written, backwards', 'src/stmt.cho', '    if st[13] >= 0 {\n        nodes[6 * st[13] + 4] = id;\n    } else {\n        st[11] = id;\n    }\n    st[13] = id;\n    return 0;', '    nodes[6 * id + 4] = st[11];\n    st[11] = id;\n    st[13] = id;\n    return 0;'),
    ('check: an expression names only the first column it names', 'src/lower.cho', '        } else if !same_name(sql, toks, sc[10], col) {\n            sc[11] = 1;\n        }', '        }'),
    ('check: a column added may have a check that is an expression', 'src/execc.cho', '            } else if c0 != 0 {\n                return exec.unsupported();\n            }', '            }'),
    ('check: a column added may have a second check', 'src/execc.cho', '        if nodes[6 * ch + 1] != 0 - 2 || nodes[6 * ch] == stmt.n_gen() {', '        if nodes[6 * ch] == stmt.n_gen() {'),
    ('check: a table with a check may be renamed', 'src/execd.cho', '        if nck < 0 {\n            return nck;\n        }\n        return exec.unsupported();', '        if nck < 0 {\n            return nck;\n        }'),
    ("check: a statement on a sequence's name says there is no such table", 'src/execd.cho', '    if g1 >= 0 || g2 >= 0 {\n        return exec.unsupported();\n    }\n    return exec.e_no_table();', '    return exec.e_no_table();'),
    ('check: a range of a text column is two integers', 'src/execc.cho', '            if integer && range_of(', '            if range_of('),
    # ---- the pattern operators and the lengths of a text (docs/m3-engine.md 6by), judged by tests/regex_check.py against PostgreSQL
    ('regex: ^ at the start is no anchor', 'src/regex.cho', "    if n > 0 && int_of(p[0]) == '^' {\n        out[1] = 1;", "    if n > 0 && int_of(p[0]) == '^' {\n        out[1] = 0;"),
    ('regex: $ at the end is no anchor', 'src/regex.cho', '            out[2] = 1;', '            out[2] = 0;'),
    ('regex: * needs one', 'src/regex.cho', '                lo = 0;\n                hi = 0 - 1;', '                lo = 1;\n                hi = 0 - 1;'),
    ('regex: + takes none', 'src/regex.cho', "            } else if i < n && int_of(p[i]) == '+' {\n                hi = 0 - 1;", "            } else if i < n && int_of(p[i]) == '+' {\n                lo = 0;\n                hi = 0 - 1;"),
    ('regex: ? may come any number of times', 'src/regex.cho', "            } else if i < n && int_of(p[i]) == '?' {\n                lo = 0;", "            } else if i < n && int_of(p[i]) == '?' {\n                lo = 0;\n                hi = 0 - 1;"),
    ('regex: {m,} is {m}', 'src/regex.cho', "                if int_of(p[i]) == ',' {\n                    hi = 0 - 1;", "                if int_of(p[i]) == ',' {\n                    hi = m;"),
    ('regex: the n of {m,n} is not read', 'src/regex.cho', '                        hi = m2;', '                        hi = 0 - 1;'),
    ('regex: a group is read as its characters', 'src/regex.cho', "            if c == '(' || c == ')' || c == '^' ||", "            if c == '^' ||"),
    # ('regex: an alternation is read as its characters' is retired: since 6dt 7 a branch holds no `|` for `compile` to refuse; the `regex:` mutants of 6dt 7 hold the cut)
    ('regex: a backslash before a letter is the letter', 'src/regex.cho', "            if c == '\\\\' {\n                if i + 1 >= n || is_alnum(int_of(p[i + 1])) {", "            if c == '\\\\' {\n                if i + 1 >= n {"),
    ('regex: a backslash before a letter in brackets is the letter', 'src/regex.cho', "            if int_of(p[k]) == '\\\\' {\n                if k + 1 >= b || is_alnum(int_of(p[k + 1])) {", "            if int_of(p[k]) == '\\\\' {\n                if k + 1 >= b {"),
    ('regex: [^ is not all but', 'src/regex.cho', '                    kind = 3;', '                    kind = 2;'),
    ('regex: a pattern of any number of atoms', 'src/regex.cho', '            if atoms == max_atoms() {', '            if false {'),
    ('regex: a dot takes nothing', 'src/regex.cho', '    if prog[o] == 1 {\n        return true;', '    if prog[o] == 1 {\n        return false;'),
    ('regex: a range is its two ends', 'src/regex.cho', '            if c >= lo && c <= hi {', '            if c == lo || c == hi {'),
    ('regex: no class has a character beyond ASCII', 'src/regex.cho', '            if c < 160 && in_named', '            if c < 128 && in_named'),
    ('regex: cntrl is below 32 only', 'src/regex.cho', '        yes = c < 32 || c >= 127 && c <= 159;', '        yes = c < 32;'),
    ('regex: space is the space only', 'src/regex.cho', "        yes = c == ' ' || c >= 9 && c <= 13;", "        yes = c == ' ';"),
    ('regex: a digit is punctuation', 'src/regex.cho', '        yes = c > 32 && c < 127 && !lower && !upper && !digit;', '        yes = c > 32 && c < 127 && !lower && !upper;'),
    ('regex: blank is the space only', 'src/regex.cho', "        yes = c == ' ' || c == 9;", "        yes = c == ' ';"),
    ('regex: a match begins at the start only', 'src/regex.cho', '            if q == 0 || prog[1] == 0 {', '            if q == 0 {'),
    ('regex: a match need not end at $', 'src/regex.cho', '            if prog[2] == 1 {\n                found = int_of(ends[m]);', '            if false {\n                found = int_of(ends[m]);'),
    ('regex: an atom takes as many as there are', 'src/regex.cho', '                    if ps >= 0 && ps > b && (hi < 0 || q - ps <= hi) {', '                    if ps >= 0 && ps > b {'),
    ('regex: a character is a byte', 'src/regex.cho', '                        let (cp, l) = char_at(s, ca, sl);', '                        let (cp, l) = (int_of(s[ca]), 1);'),
    ('regex: {256} is read', 'src/regex.cho', '                if m < 0 || m > 255 || e >= n {', '                if m < 0 || e >= n {'),
    ('regex: {3,2} is read', 'src/regex.cho', '                        if m2 < m || m2 > 255 {', '                        if m2 > 255 {'),
    ('regex: a range that runs backwards is read', 'src/regex.cho', '                if hi < lo {\n                    return unsupported();\n                }', ''),
    ('regex: a class of any name is read', 'src/regex.cho', '            if e + 1 >= b || !named_ok(p, k + 2, e) {', '            if e + 1 >= b {'),
    ('regex: [= is read as characters', 'src/regex.cho', "        } else if int_of(p[k]) == '[' && k + 1 < b && (int_of(p[k + 1]) == '.' || int_of(p[k + 1]) == '=') {", "        } else if int_of(p[k]) == '[' && k + 1 < b && int_of(p[k + 1]) == '.' {"),
    ('regex: !~ is ~', 'src/eval.cho', '    if which == 5 || which == 25 {\n        found = 1 - found;', '    if which == 25 {\n        found = 1 - found;'),
    ('regex: length counts bytes', 'src/eval.cho', '            if c < 128 || c >= 192 {\n                chars = chars + 1;', '            if true {\n                chars = chars + 1;'),
    ('regex: octet_length counts characters', 'src/eval.cho', '    if which == 7 {\n        return set(ws, out, ty, 0, sn, 0, all_const);', '    if false {\n        return set(ws, out, ty, 0, sn, 0, all_const);'),
    ('regex: char_length is octet_length', 'src/calls.cho', 'name_is(e, at + 3, nl, "length") || name_is(e, at + 3, nl, "char_length")', 'name_is(e, at + 3, nl, "length")'),
    ('regex: a pattern from a column outside the subset is no match', 'src/eval.cho', '        // a pattern outside the subset: refused, whatever the rows\n        return unsupported();', '        // a pattern outside the subset: refused, whatever the rows\n        found = 0;'),
    ('regex: !~ is lowered as ~', 'src/lower.cho', 'r = wname_lit(out, sc, "textregexne");', 'r = wname_lit(out, sc, "textregexeq");'),
    ('answer: a bigint is announced as an integer', 'src/answer.cho',
     '    if ty == row.t_int() {\n        return 20;',
     '    if ty == row.t_int() {\n        return 23;'),
    ('answer: true is sent as f', 'src/answer.cho',
     "            out[oat] = byte_of('t');",
     "            out[oat] = byte_of('f');"),
    ('answer: a negative number is sent without its sign', 'src/answer.cho',
     "        if v < 0 {\n            out[oat] = byte_of('-');\n            n = 1;\n        }",
     ''),
    ('answer: a number is sent as its last digit', 'src/answer.cho',
     "            out[oat + n] = byte_of('0' - w / div % 10);\n            n = n + 1;\n            div = div / 10;",
     "            out[oat + n] = byte_of('0' - w / div % 10);\n            n = n + 1;\n            div = 0;"),
    ('answer: the value after a text is read from inside it', 'src/answer.cho',
     '    return at + 3 + commit.be(rows, at + 1, 2);',
     '    return at + 3;'),
    ("answer: INSERT's tag has no zero", 'src/answer.cho',
     'at = word(out, 0, "INSERT 0 ");',
     'at = word(out, 0, "INSERT ");'),
    ('answer: a tag counts only its last digit', 'src/answer.cho',
     "            out[at] = byte_of('0' + n / div % 10);\n            at = at + 1;\n            div = div / 10;",
     "            out[at] = byte_of('0' + n / div % 10);\n            at = at + 1;\n            div = 0;"),
    ("answer: DROP TABLE's tag is CREATE TABLE's", 'src/answer.cho',
     'at = word(out, 0, "DROP TABLE");',
     'at = word(out, 0, "CREATE TABLE");'),
    ('history: a key written twice in a transaction keeps its second-to-last value', 'src/exec.cho', "    if g >= 0 {\n        // the key's first record in this transaction is there: what it holds now is let go with no record (docs/m3-engine.md 6dh)\n        return lose(p, w, root, k, kn);\n    }\n    if g != btree.not_found() {\n        return tree_err(g);\n    }\n    let o = btree.get(", '    if false {\n        return lose(p, w, root, k, kn);\n    }\n    if g != btree.not_found() && g < 0 {\n        return tree_err(g);\n    }\n    let o = btree.get('),
    ('history: in a transaction of several statements what is known is still not looked up', 'src/exec.cho',
     '    if !w.once {\n        return remember(p, w, root, k, kn);\n    }',
     ''),
    ('in place: the last byte of the entries after is not moved', 'src/btree.cho',
     '    if newlen > oldlen {\n        var m = end - 1;',
     '    if newlen > oldlen {\n        var m = end - 2;'),
    ('in place: a new entry is not counted', 'src/btree.cho',
     '    if !found {\n        build.put_be(pg, o + 1, count + 1, 2);',
     '    if false {\n        build.put_be(pg, o + 1, count + 1, 2);'),
    ('in place: an entry that does not fit is written past the page', 'src/btree.cho',
     '    if end - oldlen + newlen > o + 4096 {',
     '    if end - oldlen + newlen > o + 8192 {'),
    ('in place: a removed entry is still counted', 'src/btree.cho',
     '    build.put_be(pg, o + 1, count - 1, 2);',
     '    build.put_be(pg, o + 1, count, 2);'),
    ('in place: a shorter value leaves the entries after where they were', 'src/btree.cho',
     '    } else if newlen < oldlen {\n        var m = at + oldlen;\n        while m < end {',
     '    } else if newlen < oldlen {\n        var m = end;\n        while m < end {'),
    ('history: a known old value is recorded as nothing', 'src/exec.cho',
     '    if has_old {\n        contents(w.uval)[0] = byte_of(1);\n        n = copy(old, 0, len(old), contents(w.uval), 1);\n    }',
     ''),
    ('history: an inserted row is recorded as having been there', 'src/execw.cho',
     'contents(w.cur)[0..rl], contents(w.cur)[0..0], 0);',
     'contents(w.cur)[0..rl], contents(w.cur)[0..0], 1);'),
    ('cache: a commit does not write what is only in memory', 'src/pager.cho',
     '    let fr = flush(p);\n    if fr < 0 {\n        return fr;\n    }',
     '    let fr = 0;\n    if fr < 0 {\n        return fr;\n    }'),
    ('scan: a leaf is read one entry past its end', 'src/btree.cho',
     '    if st[0] == 1 && st[3] == root && st[2] < st[4] {',
     '    if st[0] == 1 && st[3] == root && st[2] <= st[4] {'),
    ('scan: the leaf kept is not moved along', 'src/btree.cho',
     '        st[1] = at + 3 + kl + vl;\n        st[2] = st[2] + 1;\n        return kl * 1024 + vl;',
     '        st[2] = st[2] + 1;\n        return kl * 1024 + vl;'),
    ('tree: the path walked in memory is not noted', 'src/btree.cho',
     '            setp(sc, d, id, ix0);\n',
     ''),
    ("names: an expression's column is named after nothing", 'src/colname.cho',
     '    return put_text(out, at, "?column?");',
     '    return put_text(out, at, "column");'),
    ('names: a CASE is named after its first branch', 'src/colname.cho',
     '            if nodes[6 * x + 5] == 1 && nodes[6 * x + 3] > 0 {\n                x = kids[nodes[6 * x + 2] + nodes[6 * x + 3] - 1];\n            } else {\n                going = false;\n            }\n        } else {\n            going = false;\n        }\n    }\n    if weak == 1 {\n        return put_text(out, at, cast_name(code));',
     '            if nodes[6 * x + 5] == 1 && nodes[6 * x + 3] > 0 {\n                x = kids[nodes[6 * x + 2]];\n            } else {\n                going = false;\n            }\n        } else {\n            going = false;\n        }\n    }\n    if weak == 1 {\n        return put_text(out, at, cast_name(code));'),
    ('names: a cast is named case', 'src/colname.cho',
     '    if weak == 1 {\n        return put_text(out, at, cast_name(code));',
     '    if weak == 3 {\n        return put_text(out, at, cast_name(code));'),
    ('names: an alias is ignored', 'src/outnames.cho',
     '            if nodes[6 * it + 1] >= 0 {\n                let n = lower.name_text(sql, toks, nodes[6 * it + 1], out, at + 2);',
     '            if false {\n                let n = lower.name_text(sql, toks, nodes[6 * it + 1], out, at + 2);'),
    ('names: a qualified column is named after its table', 'src/colname.cho',
     '            if kind == parse.n_col() && nodes[6 * x + 4] >= 0 {\n                tok = nodes[6 * x + 4];\n            }\n            let n = name_text(sql, toks, tok, out, at);',
     '            let n = name_text(sql, toks, tok, out, at);'),
    ('names: a star names only its first column', 'src/outnames.cho',
     '                    c = c + 1;\n                    ca = lower.nth_column(schema, line, c, sc);\n                }\n                e = e + 1;\n            }\n        } else {\n            if at + 2 > len(out) {',
     '                    c = c + 1;\n                    ca = 0 - 1;\n                }\n                e = e + 1;\n            }\n        } else {\n            if at + 2 > len(out) {'),
    ('alter: the rows there do not get the default', 'src/execc.cho',
     '            if has_default {\n                if ra + dlen2 > exec.max_stored_row() {',
     '            if false {\n                if ra + dlen2 > exec.max_stored_row() {'),
    ('alter: a column that takes no null is added to rows with none to give', 'src/execc.cho',
     '        } else if nulls && marks % 2 == 1 {\n            exec.note(w, exec.e_not_null());\n            more = false;',
     '        } else if false {\n            exec.note(w, exec.e_not_null());\n            more = false;'),
    ('alter: a default of null satisfies not null', 'src/execc.cho',
     '        if int_of(contents(w.tmp)[xl + 1]) == 0 {\n            nulls = true;\n        }',
     ''),
    ('alter: the definition is not changed', 'src/execc.cho',
     '    let ekl = tables.entry_key(e[4..4 + nl], contents(w.key));\n    let nw = exec.put_key(p, w, nroot, contents(w.key), ekl, contents(w.ent)[0..total]);\n    if nw < 0 {\n        return nw;\n    }\n    w.root = nw;',
     '    w.root = nroot;'),
    ('alter: a second key is taken', 'src/execc.cho',
     '    let da = column_defs(w, sql, toks, nodes, kids, stmt, n0, n0 + 1, 6 + dl, xl, 1, 0 - 1);',
     '    let da = column_defs(w, sql, toks, nodes, kids, stmt, n0, n0 + 1, 6 + dl, xl, 0, 0 - 1);'),
    ("alter: the new column's name is not compared with the old ones", 'src/execc.cho',
     '        while k < c {\n            let ol = commit.be(contents(w.ent), oa + 2, 2);',
     '        while k < c - c0 {\n            let ol = commit.be(contents(w.ent), oa + 2, 2);'),
    ('index: a name that is taken is taken again', 'src/execd.cho',
     '    let g = btree.get(p, contents(w.sc), root, contents(w.key2)[0..kl], contents(w.cur));\n    if g >= 0 {\n        there = true;',
     '    let g = btree.get(p, contents(w.sc), root, contents(w.key2)[0..kl], contents(w.cur));\n    if false {\n        there = true;'),
    ("index: a table's name is free for an index", 'src/execd.cho',
     '    if gt >= 0 {\n        there = true;',
     '    if false {\n        there = true;'),
    ("index: an index's name is free for a table", 'src/execc.cho',
     '    if gi >= 0 {\n        exec.note(w, exec.e_table_exists());',
     '    if false {\n        exec.note(w, exec.e_table_exists());'),
    ('index: a column that is not there is indexed', 'src/execd.cho',
     '        if !found {\n            exec.note(w, exec.e_no_column());',
     '        if false {\n            exec.note(w, exec.e_no_column());'),
    ("index: a dropped table's indexes stay", 'src/execc.cho',
     '                if exec.same(contents(w.cur), 0, tl, e, 4, nl) {\n                    let nw = exec.del_key(p, w, nroot, contents(w.key2), nk);',
     '                if false {\n                    let nw = exec.del_key(p, w, nroot, contents(w.key2), nk);'),
    ('index: a dropped table takes every index with it', 'src/execc.cho',
     '                if exec.same(contents(w.cur), 0, tl, e, 4, nl) {\n                    let nw = exec.del_key(p, w, nroot, contents(w.key2), nk);',
     '                if true {\n                    let nw = exec.del_key(p, w, nroot, contents(w.key2), nk);'),
    ('index: the lowering is not told of it', 'src/tables.cho',
     '            } else if int_of(key2[4]) == 1 {\n                // an index (`index_key`): a line `index NAME on TABLE`\n                if at + 6 + (nk - 5) + 4 + nv + 1 > len(out) {\n                    return btree.err_big();\n                }\n                at = lit(out, at, "index ");',
     '            } else if int_of(key2[4]) == 1 {\n                // an index (`index_key`): a line `index NAME on TABLE`\n                if at + 6 + (nk - 5) + 4 + nv + 1 > len(out) {\n                    return btree.err_big();\n                }\n                at = lit(out, at, "indez ");'),
    ('pages: a page a root names is written in place', 'src/btree.cho',
     '    if old < 1 || !pager.is_fresh(p, old) {\n        id = pager.alloc(p);\n    }',
     '    if old < 1 {\n        id = pager.alloc(p);\n    }'),
    ('pages: a page handed out before the statement is still its own', 'src/pager.cho',
     '        contents(p.fresh)[contents(p.flist)[i]] = byte_of(0);',
     '        contents(p.fresh)[contents(p.flist)[i]] = byte_of(1);'),
    ('pages: a page above the leaf is written where the leaf was', 'src/btree.cho',
     '            emit_at(sc, w2(), 2, ncount, w1(), total);\n            let id = new_page(p, sc, w2(), was(sc, level));',
     '            emit_at(sc, w2(), 2, ncount, w1(), total);\n            let id = new_page(p, sc, w2(), was(sc, d));'),
    ('pages: the right half of a split leaf is written where the leaf was', 'src/btree.cho',
     '    let rid = new_page(p, sc, w4(), 0);',
     '    let rid = new_page(p, sc, w4(), was(sc, d));'),
    ('history: the value before is not kept', 'src/exec.cho',
     '        contents(w.uval)[0] = byte_of(1);\n        n = 1 + o;',
     '        contents(w.uval)[0] = byte_of(1);\n        n = 1;'),
    ('history: a key that was not there is recorded as there', 'src/exec.cho',
     '    } else if o == btree.not_found() {\n        contents(w.uval)[0] = byte_of(0);',
     '    } else if o == btree.not_found() {\n        contents(w.uval)[0] = byte_of(1);'),
    ('history: AS OF t undoes t as well', 'src/facts.cho',
     '            if 9223372036854775807 - commit.be(contents(w.key2), 4, 8) <= t {',
     '            if 9223372036854775807 - commit.be(contents(w.key2), 4, 8) < t {'),
    ('history: AS OF puts back the entry, not the value', 'src/facts.cho',
     '                    nw = btree.put(p, contents(w.sc), out, contents(w.key2)[12..nk], contents(w.cur)[1..nv]);',
     '                    nw = btree.put(p, contents(w.sc), out, contents(w.key2)[12..nk], contents(w.cur)[0..nv]);'),
    ('history: AS OF removes nothing that was not there', 'src/facts.cho',
     '                if int_of(contents(w.cur)[0]) == 0 {\n                    nw = btree.del(p, contents(w.sc), out, contents(w.key2)[12..nk]);\n                    if nw == btree.not_found() {\n                        nw = out;\n                    }',
     '                if int_of(contents(w.cur)[0]) == 0 {\n                    nw = out;\n                    if nw == btree.not_found() {\n                        nw = out;\n                    }'),
    ('history: entries are kept oldest first', 'src/exec.cho',
     '    build.put_be(out, 4, 9223372036854775807 - txn, 8);',
     '    build.put_be(out, 4, txn, 8);'),
    ("history: a transaction's number is given twice", 'src/facts.cho',
     '    build.put_be(contents(w.uval), 0, t, 8);',
     '    build.put_be(contents(w.uval), 0, t - 1, 8);'),
    ('history: a value set leaves no entry', 'src/exec.cho',
     '    let r = remember(p, w, root, k, kn);\n    if r < 0 {\n        return r;\n    }\n    let nw = btree.put(',
     '    let r = root;\n    if r < 0 {\n        return r;\n    }\n    let nw = btree.put('),
    ('history: a key removed leaves no entry', 'src/exec.cho',
     '    let r = remember(p, w, root, k, kn);\n    if r < 0 {\n        return r;\n    }\n    let nw = btree.del(',
     '    let r = root;\n    if r < 0 {\n        return r;\n    }\n    let nw = btree.del('),
    ("history: a dropped table's entry is not kept", 'src/execc.cho',
     '    let rm = exec.remember(p, w, nroot, contents(w.key), ekl);',
     '    let rm = nroot;'),
    ("history: a new table's entry is not kept", 'src/execc.cho',
     '    let r2 = exec.remember(p, w, r1, contents(w.key), ekl);',
     '    let r2 = r1;'),
    ('erase: the row stays', 'src/execw.cho',
     '    if d >= 0 {\n        nroot = d;\n        w.count = 1;',
     '    if d >= 0 {\n        w.count = 1;'),
    ('erase: the past stays', 'src/execw.cho', '    var more = ig >= 0;', '    var more = ig < 0 - 9999;'),
    ('erase: a condition beside the key is ignored', 'src/execw.cho',
     '    if w.nconj != 1 || kn < 0 || w.hin != kn ||',
     '    if kn < 0 || w.hin != kn ||'),
    ('order by: two minus signs before a constant are an expression', 'src/execs.cho',
     '    return n > 0 && int_of(e[p]) == 1;',
     '    return n == 1 && int_of(e[p]) == 1;'),
    ('order by: a constant under a minus is ordered by', 'src/execs.cho',
     '        } else if minus_constant(e, at) {\n',
     '        } else if false {\n'),
    ('grouped: a constant under a minus is grouped by', 'src/execs.cho',
     '        } else if minus_constant(e, ga) {\n',
     '        } else if false {\n'),
    ('join: arithmetic counted as unable to raise', 'src/execs.cho', 'tag == 5 && (int_of(e[at + 1]) <= 7 || int_of(e[at + 1]) == 16 || like_lit(e, at)) || tag == 7', 'tag == 5 || tag == 7'),
    ('join: a WHERE that can raise is taken', 'src/execs.cho',
     '        if !calm && !probe.only_marked(w) {\n            return exec.unsupported();\n        }',
     '        if false {\n            return exec.unsupported();\n        }'),
    ('join: an ON that can raise is taken', 'src/execs.cho',
     '            if !quiet(e, onpos, end) {\n                return exec.unsupported();\n            }',
     '            if false {\n                return exec.unsupported();\n            }'),
    ('join: a left join with no match gives no row', 'src/execs.cho',
     '            } else if contents(w.pos)[t + 4] == 2 && contents(w.pos)[t + 6] == 0 {',
     '            } else if false {'),
    ('join: an inner join with no match gives a row of nulls', 'src/execs.cho',
     '            } else if contents(w.pos)[t + 4] == 2 && contents(w.pos)[t + 6] == 0 {',
     '            } else if contents(w.pos)[t + 6] == 0 {'),
    ('join: a left join gives a row of nulls beside its matches', 'src/execs.cho',
     '                if bound {\n                    contents(w.pos)[t + 6] = 1;\n                    probe.matched(w, level);\n                }',
     '                if bound {\n                    probe.matched(w, level);\n                }'),
    ('join: the ON is not asked', 'src/execs.cho',
     '                    bound = contents(w.ws)[b + 1] == 0 && contents(w.ws)[b + 2] == 1;',
     '                    bound = true;'),
    ('join: an ON that is null joins', 'src/execs.cho',
     '                    bound = contents(w.ws)[b + 1] == 0 && contents(w.ws)[b + 2] == 1;',
     '                    bound = contents(w.ws)[b + 1] != 0 || contents(w.ws)[b + 2] == 1;'),
    ('join: a table is read once, not once for each row before it', 'src/execs.cho',
     '                level = level + 1;\n                contents(w.pos)[exec.p_tab() + 8 * level + 3] = 0;',
     '                level = level + 1;'),
    ("join: every table's rows are the second table's", 'src/execs.cho', '        contents(w.pos)[t + 1] = n;\n        if vtab.is_tid(tid) {', '        contents(w.pos)[t + 1] = 0;\n        if vtab.is_tid(tid) {'),
    ('join: grouping by a column frees no column', 'src/execs.cho',
     '        if int_of(e[inner]) == 0 && (inner != ga || w.ntab > 1) {',
     '        if int_of(e[inner]) == 0 && inner != ga {'),
    ("join: the key's bounds are taken from any table's column", 'src/via.cho',
     "    if w.ntab != 1 {\n        // under a join a column of that name may be another table's\n        return 0;\n    }",
     ''),
    ('grouped: the min of text by its first bytes', 'src/oagg.cho',
     '        let d = int_of(x[xa + 3 + i]) - int_of(y[ya + 3 + i]);\n        if d != 0 {\n            return d;\n        }\n        i = i + 1;\n    }\n    return xn - yn;',
     '        let d = int_of(x[xa + 3 + i]) - int_of(y[ya + 3 + i]);\n        if d != 0 {\n            return d;\n        }\n        i = i + 1;\n    }\n    return 0;'),
    ("grouped: a literal item's type is unknown", 'src/execs.cho',
     '        } else if i < ni {\n            var ty = contents(w.ws)[b];\n            if ty == 0 {\n                ty = 3;\n            }',
     '        } else if i < ni {\n            var ty = contents(w.ws)[b];'),
    ('grouped: sum is min', 'src/execs.cho',
     '    if exec.same(e, at + 3, nl, "sum", 0, 3) {\n        return 2;',
     '    if exec.same(e, at + 3, nl, "sum", 0, 3) {\n        return 3;'),
    ('grouped: min and max the other way', 'src/execs.cho',
     '            take = kind == 3 && c < 0 || kind == 4 && c > 0;',
     '            take = kind == 3 && c > 0 || kind == 4 && c < 0;'),
    ('grouped: nulls are counted', 'src/execs.cho',
     '    if int_of(contents(w.chg)[off]) == 0 {\n        return 0;\n    }\n    let kind = contents(w.pos)[ab + 2];',
     '    let kind = contents(w.pos)[ab + 2];'),
    ('grouped: what is below zero is not summed', 'src/execs.cho',
     '        } else if v < 0 {\n            if contents(w.pos)[ab + 7]',
     '        } else if false {\n            if contents(w.pos)[ab + 7]'),
    ('grouped: the sum of no rows is 0', 'src/execs.cho',
     '            } else if real && (kind == 2 || kind == aggd.k_sum()) && cnt > 0 {',
     '            } else if real && (kind == 2 || kind == aggd.k_sum()) {'),
    ('grouped: the min of no rows is what was left there', 'src/execs.cho',
     '            } else if real && cnt > 0 {',
     '            } else if real {'),
    ('grouped: a sum is an integer', 'src/execs.cho',
     '                if kind == 2 && (ty == 5 || ty == 6) {\n                    contents(w.pos)[ab + 4] = 1;',
     '                if kind == 2 && (ty == 5 || ty == 6) {\n                    contents(w.pos)[ab + 4] = 5;'),
    ('grouped: min has the type of a count', 'src/execs.cho',
     '                    contents(w.pos)[ab + 4] = ty;',
     '                    contents(w.pos)[ab + 4] = 1;'),
    ('grouped: a sum of bigint is answered', 'src/execs.cho',
     '                if ty == 0 || kind == 2 && ty == 1 {',
     '                if ty == 0 {'),
    ('grouped: no aggregate for the type is 42804', 'src/execs.cho',
     '                    // no such aggregate for this type\n                    exec.note(w, 5);',
     '                    // no such aggregate for this type\n                    exec.note(w, 6);'),
    ('grouped: a column that is not grouped is read', 'src/execs.cho',
     '        exec.note(w, exec.e_grouping());',
     '        exec.note(w, 0);'),
    ('grouped: grouping by the key frees no column', 'src/execs.cho',
     '        if keyed {\n            return exec.unsupported();\n        }',
     '        if false {\n            return exec.unsupported();\n        }'),
    ('grouped: a cast in GROUP BY is not seen through', 'src/execs.cho',
     '        if int_of(e[inner]) == 0 && (inner != ga || w.ntab > 1) {',
     '        if int_of(e[inner]) == 0 && w.ntab > 1 {'),
    ('grouped: an error is certain beside a HAVING without aggregates', 'src/execs.cho',
     '        if bounded || hfree {',
     '        if bounded {'),
    ('grouped: an error is certain under DISTINCT', 'src/execs.cho',
     '    // as in `select`: a DISTINCT may be answered from the first row\n    var bounded = distinct || int_of(e[at]) == 1;',
     '    // as in `select`: a DISTINCT may be answered from the first row\n    var bounded = int_of(e[at]) == 1;'),
    ('select: an error is certain under DISTINCT', 'src/execs.cho',
     '    // a DISTINCT over items that cannot differ is a LIMIT 1 to PostgreSQL: it stops at the first row\n    var bounded = distinct || int_of(e[at]) == 1;',
     '    // a DISTINCT over items that cannot differ is a LIMIT 1 to PostgreSQL: it stops at the first row\n    var bounded = int_of(e[at]) == 1;'),
    ('grouped: GROUP BY 2 is GROUP BY 1', 'src/execs.cho',
     '            ga = contents(w.pos)[exec.p_item() + place - 1];\n            ge = contents(w.pos)[exec.p_iend() + place - 1];',
     '            ga = contents(w.pos)[exec.p_item()];\n            ge = contents(w.pos)[exec.p_iend()];'),
    ('grouped: HAVING lets every group through', 'src/execs.cho',
     '        if contents(w.ws)[b + 1] != 0 || contents(w.ws)[b + 2] != 1 {\n            return n;\n        }\n    }\n    if n >= exec.max_rows() {',
     '    }\n    if n >= exec.max_rows() {'),
    ('grouped: an error in HAVING is a group left out', 'src/execs.cho',
     '        if contents(w.ws)[b + 1] == 2 {\n            exec.note(w, contents(w.ws)[b + 2] - 1);\n            return n;\n        }',
     '        if contents(w.ws)[b + 1] == 2 {\n            return n;\n        }'),
    ('grouped: a HAVING that is no boolean is 42883', 'src/execs.cho',
     '        } else if contents(w.ws)[b] != 2 {\n            exec.note(w, 6);\n        } else if folded_away(w, e, hpos) {',
     '        } else if contents(w.ws)[b] != 2 {\n            exec.note(w, 5);\n        } else if folded_away(w, e, hpos) {'),
    ('grouped: every row is a group', 'src/execs.cho',
     '            while j < m && (j == i || order(contents(w.chg), contents(w.pos), first, contents(w.idx2)[j], 1, ng, 0) == 0) {',
     '            while j < m && j == i {'),
    ('grouped: the rows are not sorted by group', 'src/execs.cho',
     '        sort_groups(w, m, ng);\n',
     ''),
    ("grouped: the aggregates read the group's values", 'src/execs.cho',
     '                var off = nth(contents(w.chg), contents(w.idx2)[j], ng);',
     '                var off = nth(contents(w.chg), contents(w.idx2)[j], 0);'),
    ("grouped: every GROUP BY expression has the first one's value", 'src/execs.cho',
     '                let off = nth(contents(w.chg), rec, which);',
     '                let off = nth(contents(w.chg), rec, 0);'),
    ('grouped: count(*) counts nothing', 'src/execs.cho',
     '                        contents(w.chg)[fill] = byte_of(2);\n                        contents(w.chg)[fill + 1] = byte_of(1);',
     '                        contents(w.chg)[fill] = byte_of(0);\n                        contents(w.chg)[fill + 1] = byte_of(1);'),
    ('grouped: the slots stay on while the rows are read', 'src/execs.cho',
     '    contents(w.cx)[eval.slots_at()] = 0;\n    var at = lat;',
     '    var at = lat;'),
    ('grouped: an error in an item is a group left out', 'src/execs.cho', '        if contents(w.ws)[b + 1] == 2 {\n            exec.note(w, contents(w.ws)[b + 2] - 1);\n            bad = true;\n        } else if !bad {\n            if contents(w.ws)[b] == row.t_numeric() && k < w.nitems', '        if contents(w.ws)[b + 1] == 2 {\n            bad = true;\n        } else if !bad {\n            if contents(w.ws)[b] == row.t_numeric() && k < w.nitems'),
    ("grouped: an error in a row's argument is a row left out", 'src/execs.cho', '                        if contents(w.ws)[b + 1] == 2 {\n                            exec.note(w, contents(w.ws)[b + 2] - 1);\n                            bad = true;\n                        } else if !bad {\n                            if k >= ng && contents(w.pos)', '                        if contents(w.ws)[b + 1] == 2 {\n                            bad = true;\n                        } else if !bad {\n                            if k >= ng && contents(w.pos)'),
    ('grouped: a query with only a HAVING is not grouped', 'src/execs.cho',
     '    if ng > 0 || hpos != 0 || calls {',
     '    if ng > 0 || calls {'),
    ('slots: what is inside a given expression is computed', 'src/eval.cho',
     '        if p > cx[s] && p < cx[s + 1] {\n            return 0 - 2;',
     '        if p > cx[s] && p < cx[s + 1] {\n            return 0 - 1;'),
    ('slots: a given value is not used', 'src/eval.cho',
     '        if cx[s] == p {\n            return j;\n        }',
     '        if cx[s] == p {\n            return 0 - 1;\n        }'),
    ('slots: a given value is a constant', 'src/eval.cho',
     '            set(ws, base + 6 * sp, cx[s + 2], cx[s + 3], cx[s + 4], cx[s + 5], 0);',
     '            set(ws, base + 6 * sp, cx[s + 2], cx[s + 3], cx[s + 4], cx[s + 5], 1);'),
    ('bounds: rows skipped although a condition can raise', 'src/via.cho',
     '            if !quiet {\n                return 0;\n            }',
     '            if false {\n                return 0;\n            }'),
    ('bounds: arithmetic counted as unable to raise', 'src/via.cho',
     'tag == 5 && int_of(e[p + 1]) <= 7 ||',
     'tag == 5 ||'),
    ('bounds: the first key is left out', 'src/exec.cho',
     '        w.klen = 4 + n;\n        w.fresh = true;',
     '        w.klen = 4 + n;\n        w.fresh = false;'),
    ('bounds: the last key is left out', 'src/exec.cho',
     ' a key of one column that does is `h`\n    return false;',
     ' a key of one column that does is `h`\n    return true;'),
    ('bounds: constant < key read as key < constant', 'src/via.cho',
     '                if op == 2 || op == 3 {\n                    op = op + 2;',
     '                if op == 2 || op == 3 {\n                    op = op + 0;'),
    ('bounds: constant > key read as key > constant', 'src/via.cho',
     '                } else if op == 4 || op == 5 {\n                    op = op - 2;',
     '                } else if op == 4 || op == 5 {\n                    op = op - 0;'),
    ('bounds: > sets the upper bound', 'src/via.cho',
     '            if n >= 0 && (op == 0 || op == 2 || op == 3) {',
     '            if n >= 0 && (op == 0 || op == 4 || op == 5) {'),
    ('bounds: < sets the lower bound', 'src/via.cho',
     '            if n >= 0 && (op == 0 || op == 4 || op == 5) {',
     '            if n >= 0 && (op == 0 || op == 2 || op == 3) {'),
    ('bounds: an integer key without its sign flipped', 'src/via.cho',
     '                    contents(w.nrow)[0] = byte_of((int_of(contents(w.nrow)[0]) + 128) % 256);',
     '                    contents(w.nrow)[0] = byte_of((int_of(contents(w.nrow)[0]) + 0) % 256);'),
    # ('bounds: a text key without its end': equivalent since 6cu, whose bound is a beginning: without its end it reads the keys that begin with the value's
    # bytes too, more rows and never fewer, each judged by the WHERE; dropped)
    ('bounds: any column is the key', 'src/exec.cho',
     '    return same(nm, 0, len(nm), e, at + 5 + tn, cn);',
     '    return true;'),
    ('note: a second code is not seen', 'src/exec.cho',
     '    } else if w.code != code {\n        w.multi = true;',
     '    } else if w.code == code {\n        w.multi = true;'),
    ('verdict: several codes answered as one', 'src/exec.cho',
     '    if w.multi {\n        return ambiguous();',
     '    if false {\n        return ambiguous();'),
    ('where: a false condition passes', 'src/exec.cho',
     '    if st == 0 && a == 1 {\n        return 1;\n    }\n    if w.nconj <= 1 {',
     '    if st == 0 {\n        return 1;\n    }\n    if w.nconj <= 1 {'),
    ('where: an error of the one condition is no error', 'src/exec.cho',
     '        if st == 2 {\n            note(w, a - 1);\n            return 2;\n        }\n        return 0;',
     '        return 0;'),
    ('where: an error beside a false condition is certain', 'src/exec.cho',
     '    if others > 0 {\n        w.orderdep = true;\n        return 0;\n    }',
     '    if false {\n        w.orderdep = true;\n        return 0;\n    }'),
    ('where: a false condition is not another condition', 'src/exec.cho',
     '        } else if sj != 0 || contents(w.ws)[b + 2] != 1 {',
     '        } else if sj != 0 {'),
    ('where: errors beside true conditions are no error', 'src/exec.cho',
     '    if errs % 2 == 1 {\n        note(w, 1);\n    }',
     '    if errs % 2 == 3 {\n        note(w, 1);\n    }'),
    ('select: an error under a limit is certain', 'src/execs.cho',
     '        if bounded {\n',
     '        if false {\n'),
    ('order: nulls first going up', 'src/execs.cho',
     '        if tx == 0 {\n            return 1;\n        }\n        return 0 - 1;',
     '        if tx == 0 {\n            return 0 - 1;\n        }\n        return 1;'),
    ('order: integers the other way', 'src/execs.cho',
     '        if a < b {\n            return 0 - 1;\n        }\n        if a > b {\n            return 1;\n        }',
     '        if a < b {\n            return 1;\n        }\n        if a > b {\n            return 0 - 1;\n        }'),
    ('order: text by its first bytes only', 'src/execs.cho',
     '        let d = int_of(rows[x + 3 + i]) - int_of(rows[y + 3 + i]);\n        if d != 0 {\n            return d;\n        }\n        i = i + 1;\n    }\n    return xn - yn;',
     '        let d = int_of(rows[x + 3 + i]) - int_of(rows[y + 3 + i]);\n        if d != 0 {\n            return d;\n        }\n        i = i + 1;\n    }\n    return 0;'),
    ('order: text as numbers of bytes', 'src/execs.cho',
     '        let d = int_of(rows[x + 3 + i]) - int_of(rows[y + 3 + i]);\n        if d != 0 {\n            return d;\n        }',
     '        let d = int_of(rows[x + 3 + i]) - int_of(rows[y + 3 + i]);\n        if d != 0 && xn == yn {\n            return d;\n        }'),
    ('order: desc ignored', 'src/execs.cho',
     '        if pos[exec.p_odir() + j] == 1 {',
     '        if pos[exec.p_odir() + j] == 2 {'),
    ('order: only the first expression', 'src/execs.cho',
     '        if c != 0 {\n            return c;\n        }\n        j = j + 1;',
     '        if c != 0 || j == 0 {\n            return c;\n        }\n        j = j + 1;'),
    ('distinct: every row kept', 'src/execs.cho',
     '            if kept == 0 || order(contents(w.rows), contents(w.pos), contents(w.idx)[kept - 1], cur, 1, ni, no) != 0 {',
     '            if true {'),
    ('distinct: rows compared on their first item', 'src/execs.cho',
     '        let ea = nth(rows, a, nitems);\n        let eb = nth(rows, b, nitems);',
     '        let ea = nth(rows, a, 1);\n        let eb = nth(rows, b, 1);'),
    ('offset: ignored', 'src/execs.cho',
     '        first = offset;\n',
     '        first = 0;\n'),
    ('limit: 0 is no limit', 'src/execs.cho',
     '    if limit >= 0 && limit < count {',
     '    if limit > 0 && limit < count {'),
    ('limit: a negative one is no error', 'src/bounds.cho',
     '    if v < 0 {\n        exec.note(w, which);\n        return end;\n    }',
     '    if v < 0 {\n        return end;\n    }'),
    ('limit: null is zero', 'src/bounds.cho',
     '    if st == 1 && (ty == 0 || ty == 1 || ty == 5 || ty == 6) {\n        return end;\n    }',
     '    if st == 1 && (ty == 0 || ty == 1 || ty == 5 || ty == 6) {\n        contents(w.info)[2] = 0;\n        return end;\n    }'),
    ('order by 2 is order by 1', 'src/execs.cho',
     '            slot = place - 1;',
     '            slot = 0;'),
    ("select: a literal's type is unknown", 'src/execs.cho',
     '        } else {\n            var ty = contents(w.ws)[b];\n            if ty == 0 {\n                ty = 3;\n            }\n            ty = otype.item(w, e, contents(w.pos)[exec.p_item() + i], ty);',
     '        } else {\n            var ty = contents(w.ws)[b];\n            ty = otype.item(w, e, contents(w.pos)[exec.p_item() + i], ty);'),
    ('select: an error in a row is no error', 'src/execs.cho',
     '                    if contents(w.ws)[b + 1] == 2 {\n                        exec.note(w, contents(w.ws)[b + 2] - 1);\n                        bad = true;',
     '                    if contents(w.ws)[b + 1] == 2 {\n                        bad = true;'),
    ('an error of types is always 42883', 'src/exec.cho',
     '        note(w, 0 - r);\n        return 0;',
     '        note(w, 5);\n        return 0;'),
    ('where: a condition that is no boolean is 42883', 'src/exec.cho',
     '        } else if ty != 2 {\n            note(w, 6);',
     '        } else if ty != 2 {\n            note(w, 5);'),
    ('scan: the rows of the next table too', 'src/exec.cho',
     '    if nk < 4 || commit.be(contents(w.key2), 0, 4) != w.tid {\n        return 0 - 1;\n    }\n    if w.hin >= 0 {',
     '    if nk < 4 {\n        return 0 - 1;\n    }\n    if w.hin >= 0 {'),
    ('text: a byte that is no UTF-8 is taken', 'src/bytefn.cho',
     '        } else {\n            return false;\n        }\n        if i + more >= n {\n            return false;\n        }',
     '        } else {\n            more = 0;\n        }\n        if i + more >= n {\n            return false;\n        }'),
    ('text: a sequence cut short is taken', 'src/bytefn.cho',
     '        if i + more >= n {\n            return false;\n        }',
     '        if i + more >= n {\n            return true;\n        }'),
    ('change: the image before left out', 'src/exec.cho',
     '        build.put_be(contents(w.chg), at, il, 4);\n        at = at + 4 + il;\n    } else {\n        build.put_be(contents(w.chg), at, 4294967295, 4);\n        at = at + 4;\n    }\n    if at + 4 > rows_size() {',
     '        build.put_be(contents(w.chg), at, 0, 4);\n        at = at + 4;\n    } else {\n        build.put_be(contents(w.chg), at, 4294967295, 4);\n        at = at + 4;\n    }\n    if at + 4 > rows_size() {'),
    ('a null is taken where not null is said', 'src/execw.cho',
     '(row.col_pk(contents(w.ctx)[64..64 + dl], c) > 0 || tables.not_null(contents(w.ent)[0..el], c))',
     'row.col_pk(contents(w.ctx)[64..64 + dl], c) > 0'),
    ('a null is taken in a key', 'src/execw.cho',
     '(row.col_pk(contents(w.ctx)[64..64 + dl], c) > 0 || tables.not_null(contents(w.ent)[0..el], c))',
     'tables.not_null(contents(w.ent)[0..el], c)'),
    ("a constant's error waits for a row", 'src/execw.cho',
     '    if contents(w.ws)[b + 4] != 1 {\n        if !eval.assignable(contents(w.ws)[b], to) {',
     '    if true {\n        if !eval.assignable(contents(w.ws)[b], to) {'),
    ('a value of another type is 42883', 'src/execw.cho',
     '        if !eval.assignable(contents(w.ws)[b], to) {\n            exec.note(w, 6);',
     '        if !eval.assignable(contents(w.ws)[b], to) {\n            exec.note(w, 5);'),
    ('insert: defaults ignored', 'src/execw.cho',
     '                    } else if da < 0 {\n                        if ra + 1 > exec.max_stored_row() {',
     '                    } else if true {\n                        if ra + 1 > exec.max_stored_row() {'),
    ('insert: a key that is there is overwritten', 'src/execw.cho',
     '        } else if g >= 0 {\n            cmsg.pkey(w);\n            return exec.e_unique();\n        }',
     '        } else if g >= 0 {\n        }'),
    ('insert: a null is a unique violation', 'src/execw.cho',
     '        if null_in(w, contents(w.cur)[0..rl]) {\n            cmsg.not_null(w, contents(w.cur)[0..rl]);\n            return exec.e_not_null();',
     '        if null_in(w, contents(w.cur)[0..rl]) {\n            cmsg.not_null(w, contents(w.cur)[0..rl]);\n            return exec.e_unique();'),
    ('insert: the key is checked before the null', 'src/execw.cho',
     '        if null_in(w, contents(w.cur)[0..rl]) {\n            cmsg.not_null(w, contents(w.cur)[0..rl]);\n            return exec.e_not_null();\n        }\n',
     ''),
    ('insert: rows counted twice', 'src/execw.cho',
     '            w.count = w.count + 1;\n        }\n        r = r + 1;',
     '            w.count = w.count + 2;\n        }\n        r = r + 1;'),
    ('update: a row that did not change is a change', 'src/execw.cho',
     '                if !bad && !exec.same(contents(w.cur), 0, rl, contents(w.nrow), 0, ra) {',
     '                if !bad {'),
    ('update: a changed key stays where it was', 'src/execw.cho',
     '                        moved = !exec.same(contents(w.key), 0, okl, contents(w.key2), 0, kl);',
     '                        moved = false;'),
    ('update: two rows take one key', 'src/execw.cho',
     '                            // two rows of this statement take one key\n                            cmsg.pkey(w);\n                            exec.note(w, exec.e_unique());',
     '                            // two rows of this statement take one key\n                            cmsg.pkey(w);\n                            exec.note(w, 0);'),
    ('update: a null assigned is no error', 'src/execw.cho',
     '                    } else if null_in(w, contents(w.nrow)[0..ra]) {\n                        cmsg.not_null(w, contents(w.nrow)[0..ra]);\n                        exec.note(w, exec.e_not_null());\n                        bad = true;',
     '                    } else if null_in(w, contents(w.nrow)[0..ra]) {\n                        bad = true;'),
    ('update: only matched rows that changed are counted', 'src/execw.cho',
     '            if pass == 1 {\n                w.count = w.count + 1;\n                var bad = false;',
     '            if pass == 1 {\n                var bad = false;'),
    ('update: a taken key that a row leaves is an error', 'src/execw.cho',
     '                if g2 >= 0 {\n                    w.orderdep = true;',
     '                if g2 >= 0 {\n                    exec.note(w, exec.e_unique());'),
    ('update: a taken key that a row keeps is no error', 'src/execw.cho',
     '                } else if g2 == btree.not_found() {\n                    cmsg.pkey(w);\n                    exec.note(w, exec.e_unique());',
     '                } else if g2 == btree.not_found() {\n                    cmsg.pkey(w);\n                    exec.note(w, 0);'),
    ('update: the old keys are not left', 'src/execw.cho',
     '                    nw = exec.del_key(p, w, out, contents(w.tmp)[65536..65539 + nk], 3 + nk);\n                    if nw >= 0 && og > 32 {',
     '                    nw = out;\n                    if nw >= 0 && og > 32 {'),
    ('delete: the row stays', 'src/execw.cho', '                nroot = nw;\n                let cr = exec.change(p, w, contents(w.cur)[0..rl], true, contents(w.cur)[0..0], false);', '                let cr = exec.change(p, w, contents(w.cur)[0..rl], true, contents(w.cur)[0..0], false);'),
    ('delete: no change recorded', 'src/execw.cho', '                let cr = exec.change(p, w, contents(w.cur)[0..rl], true, contents(w.cur)[0..0], false);\n                if cr < 0 {\n                    return cr;\n                }\n                let rr = exec.ret_row', '                let rr = exec.ret_row'),
    ('create: smallint is integer', 'src/execc.cho',
     '            ty = row.t_int2();',
     '            ty = row.t_int4();'),
    ('create: not null forgotten', 'src/execc.cho',
     '        var marks = flags % 2;',
     '        var marks = 0;'),
    ('create: a table that is there is made again', 'src/execc.cho',
     '    let g = tables.find(p, contents(w.sc), root, e[4..4 + nl], contents(w.key), contents(w.cur));\n    if g >= 0 {\n        exec.note(w, exec.e_table_exists());',
     '    let g = tables.find(p, contents(w.sc), root, e[4..4 + nl], contents(w.key), contents(w.cur));\n    if false {\n        exec.note(w, exec.e_table_exists());'),
    ('create: two keys taken', 'src/execc.cho',
     '            if keys > 1 {\n                exec.note(w, exec.e_two_keys());\n                place = 0;',
     '            if keys > 1 {\n                place = 0;'),
    ('create: a column twice taken', 'src/execc.cho',
     '                exec.note(w, exec.e_column_twice());\n            }\n            oa = oa + 4 + ol;\n            k = k + 1;',
     '                exec.note(w, 0);\n            }\n            oa = oa + 4 + ol;\n            k = k + 1;'),
    ('create: a default of another type taken as null', 'src/execc.cho',
     '                    let s = exec.stat(w, r2);\n                    if s < 0 {\n                        return s;\n                    }\n                } else if contents(w.ws)[b + 1] == 2 {',
     '                    let s = 0;\n                    if s < 0 {\n                        return s;\n                    }\n                } else if contents(w.ws)[b + 1] == 2 {'),
    ('tables: every table has number 1', 'src/tables.cho',
     '            build.put_be(b, 0, id + 1, 4);',
     '            build.put_be(b, 0, id, 4);'),
    ("tables: a default read as the next column's marks", 'src/tables.cho',
     '        if m / 2 % 2 == 1 {\n            at = at + stored_len(ent, at);\n        }\n        if m / 4 % 2 == 1 {\n            at = at + 16;\n        }\n        k = k + 1;',
     '        if false {\n            at = at + stored_len(ent, at);\n        }\n        if m / 4 % 2 == 1 {\n            at = at + 16;\n        }\n        k = k + 1;'),
    ('assign: an integer is not stored as text', 'src/eval.cho',
     '    return from == to || from == 0 || is_int(from) && is_int(to) || is_time(from) && is_time(to) || to == 3 || from == 17 && to == 16 || from == 30 && is_int(to);',
     '    return from == to || from == 0 || is_int(from) && is_int(to) || is_time(from) && is_time(to) || from == 17 && to == 16 || from == 30 && is_int(to);'),
    ('params: the second parameter is read where the third is', 'src/eval.cho',
     '            set(ws, out, 0, 0, cx[params_at() + 2 * idx - 1], pn, constant);',
     '            set(ws, out, 0, 0, cx[params_at() + 2 * idx + 1], pn, constant);'),
    ('params: a null parameter is an empty text', 'src/eval.cho',
     '        if pn < 0 {\n            set(ws, out, 0, 1, 0, 0, constant);',
     '        if pn < 0 {\n            set(ws, out, 0, 0, 0, 0, constant);'),
    ('params: a parameter is a literal (one that meets no type is read as text)', 'src/eval.cho',
     '        ws[out + 5] = 1;\n',
     ''),
    ('params: a parameter that meets a type is not counted as met', 'src/eval.cho',
     '        ws[v + 5] = 0;\n        info[3] = info[3] + 1;',
     '        ws[v + 5] = 0;'),
    ('params: a parameter that met no type is let through', 'src/eval.cho',
     '                if info[3] != open {',
     '                if info[3] > open {'),
    ('params: a parameter tested by IN is read as a literal', 'src/eval.cho',
     '        if ws[x + 5] == 1 {',
     '        if ws[x + 5] == 2 {'),
    ('params: a parameter among integers of two widths is read at the widest', 'src/eval.cho',
     '        if mixed && text {',
     '        if mixed && text && t == 0 {'),
    ('params: a statement need not name every parameter bound', 'src/ptype.cho', '    return part || seen == count;', '    return part || seen <= count;'),
    ('params: a parameter used twice needs no cast', 'src/ptype.cho', '                    contents(w.pty)[200 + v] = 1;\n', '                    contents(w.pty)[200 + v] = 0;\n'),
    ('params: a parameter used twice may have two casts', 'src/ptype.cho', '            } else if i + 2 >= n || toks[4 * (i + 1)] != lex.t_cast() || !same_word(sql, toks, first + 2, i + 2) {', '            } else if i + 2 >= n || toks[4 * (i + 1)] != lex.t_cast() {'),
    ('params: BETWEEN is one use of the value it tests', 'src/ptype.cho', '                    later = k < n && is_word(sql, toks, k, "between");', '                    later = false;'),
    ('params: the arena starts over the parameters', 'src/exec.cho',
     '    return w.pend;\n}',
     '    return 0;\n}'),
    ('params: a negative LIMIT bound to a parameter is no error', 'src/bounds.cho',
     '        if v0 < 0 {\n            exec.note(w, which);\n            return end;\n        }',
     ''),
    ('schema: the marks after a column with a range are read 8 bytes early', 'src/tables.cho',
     '        if m / 4 % 2 == 1 {\n            at = at + 16;\n        }\n        k = k + 1;',
     '        if m / 4 % 2 == 1 {\n            at = at + 8;\n        }\n        k = k + 1;'),
    ("schema: a range is read where the column's default is", 'src/tables.cho',
     '        return at + 1 + stored_len(ent, at + 1);',
     '        return at + 1;'),
    ('schema: a value below its range is stored', 'src/execw.cho',
     '            if v < row.int_at(contents(w.ent), ra) || v > row.int_at(contents(w.ent), ra + 8) {',
     '            if v > row.int_at(contents(w.ent), ra + 8) {'),
    ('schema: a value above its range is stored', 'src/execw.cho',
     '            if v < row.int_at(contents(w.ent), ra) || v > row.int_at(contents(w.ent), ra + 8) {',
     '            if v < row.int_at(contents(w.ent), ra) {'),
    ('schema: an insert does not look at the ranges', 'src/execw.cho', 'checks.verdict(p, w, contents(w.cur)[0..rl], range_out(w, contents(w.cur)[0..rl]));', 'checks.verdict(p, w, contents(w.cur)[0..rl], false);'),
    ('schema: an update does not look at the ranges', 'src/execw.cho', 'checks.verdict(p, w, contents(w.nrow)[0..ra], range_out(w, contents(w.nrow)[0..ra]));', 'checks.verdict(p, w, contents(w.nrow)[0..ra], false);'),
    ('schema: a check written before the default is read as the default', 'src/execc.cho',
     '        if flags / 64 % 2 == 1 {',
     '        if flags / 64 % 2 == 2 {'),
    ('schema: NOT BETWEEN is a range', 'src/execc.cho',
     'nodes[6 * cn] != parse.n_between() || nodes[6 * cn + 1] != 0 || nodes[6 * cn + 3] != 3',
     'nodes[6 * cn] != parse.n_between() || nodes[6 * cn + 3] != 3'),
    ('schema: a check of another column is a range of this one', 'src/execc.cho',
     '    if sl < 0 || !exec.same(contents(w.nrow), 0, sl, contents(w.ent), na, nl) {',
     '    if sl < 0 {'),
    ('schema: a negative bound is read without its sign', 'src/execc.cho',
     '            sign = 0 - 1;\n            bn = kids[nodes[6 * bn + 2]];\n        }\n        let tok = nodes[6 * bn + 1];\n        if nodes[6 * bn] != parse.n_num() || parse.tlen(toks, tok) > 18 {\n            return false;',
     '            sign = 1;\n            bn = kids[nodes[6 * bn + 2]];\n        }\n        let tok = nodes[6 * bn + 1];\n        if nodes[6 * bn] != parse.n_num() || parse.tlen(toks, tok) > 18 {\n            return false;'),
    ('schema: IF NOT EXISTS makes a table over an index of its name', 'src/execc.cho',
     '        if g0 >= 0 || g1 >= 0 {',
     '        if g0 >= 0 {'),
    ('schema: every column of a table key is its first', 'src/execc.cho',
     '                        contents(w.ent)[oa + 1] = byte_of(j + 1);',
     '                        contents(w.ent)[oa + 1] = byte_of(1);'),
    ('schema: a table key beside a column key is no error', 'src/execc.cho',
     '        if keys > 0 {\n            exec.note(w, exec.e_two_keys());\n        }\n        var j = 0;',
     '        var j = 0;'),
    ('schema: ADD COLUMN IF NOT EXISTS adds a column that is there', 'src/execc.cho',
     '        if how == 1 && at >= 0 {',
     '        if how == 3 && at >= 0 {'),
    ('schema: a change of type to another type is nothing', 'src/execc.cho',
     'code == 3 && ty == row.t_int()',
     'code == 3'),
    ('schema: a default outside the range is given to the rows there are', 'src/execc.cho',
     '        } else if outside {',
     '        } else if outside && nulls {'),
    ("schema: a row gets the new column's range after its default", 'src/execc.cho',
     '                ra = exec.copy(contents(w.tmp), xl + 1, dlen2, contents(w.nrow), ra);',
     '                ra = exec.copy(contents(w.tmp), xl + 1, xa - xl - 1, contents(w.nrow), ra);'),
    ('schema: the condition of an index is one of its columns', 'src/execd.cho',
     '        ncols = ncols - 1;',
     '        ncols = ncols - 0;'),
    ('schema: any column is a condition of an index', 'src/execd.cho',
     '        if !isbool {',
     '        if !isbool && cl < 0 {'),
    ('schema: CREATE INDEX IF NOT EXISTS says a name is taken', 'src/execd.cho',
     '    if there && !ine {',
     '    if there {'),
    ('identity: no column is an identity column', 'src/tables.cho',
     '        if int_of(ent[marks_at(ent, i)]) / 8 % 2 == 1 {',
     '        if int_of(ent[marks_at(ent, i)]) / 8 % 2 == 2 {'),
    ("identity: a table's counter is read as a table", 'src/tables.cho',
     '            } else if int_of(key2[4]) == 2 || int_of(key2[4]) == 3 || int_of(key2[4]) == 4 || int_of(key2[4]) == 11 {',
     '            } else if int_of(key2[4]) == 3 || int_of(key2[4]) == 4 || int_of(key2[4]) == 11 {'),
    ('identity: every row of an insert draws the same value', 'src/execw.cho',
     '                    exec.put_i64(contents(w.nrow), ra + 1, last + r);',
     '                    exec.put_i64(contents(w.nrow), ra + 1, last);'),
    ('identity: the row an insert failed at gives its value back', 'src/execw.cho',
     '            drawn = exec.failed_row(w) + 1;',
     '            drawn = exec.failed_row(w);'),
    ('identity: a failed statement and a rollback give the values back', 'src/exec.cho',
     '        if last >= 0 && last < v {\n            let nw = seq_put(p, w, nroot, id, v);',
     '        if last >= 0 && last > v {\n            let nw = seq_put(p, w, nroot, id, v);'),
    ('identity: a new counter starts at two', 'src/execc.cho',
     '        let sr = exec.seq_put(p, w, nw, tables.id_of(contents(w.ent)), 1);',
     '        let sr = exec.seq_put(p, w, nw, tables.id_of(contents(w.ent)), 2);'),
    ('identity: an update sets an identity column', 'src/execw.cho',
     '        if c == tables.identity_col(contents(w.ent)[0..el0]) || tables.generated',
     '        if c == tables.identity_col(contents(w.ent)[0..el0]) + 100 || tables.generated'),
    ('identity: an insert gives an identity column a value', 'src/execw.cho',
     '        if c == ic && ld <= 0 && tables.declared(contents(w.ent)[0..el0], c) != 3 || tables.generated(contents(w.ent)[0..el0], c) {\n            // a value given to an identity column',
     '        if c == ic + 100 && ld <= 0 && tables.declared(contents(w.ent)[0..el0], c) != 3 || tables.generated(contents(w.ent)[0..el0], c) {\n            // a value given to an identity column'),
    # `generated by default as identity` (docs/m3-engine.md 6es): judged by the differential (its fixed statements, refusals and seeds)
    ('identity: generated by default is not read', 'src/stmt.cho', '            p = p + 5;', '            p = p + 4;'),
    ('identity: generated by default is marked always', 'src/stmt.cho', '            bydef = 512;', '            bydef = 0;'),
    ('identity: generated by default is kept as always', 'src/execc.cho', '                marks = marks + 8 + 192;', '                marks = marks + 8 + 128;'),
    ('identity: a generated by default identity takes no value', 'src/execw.cho',
     '        if c == ic && ld <= 0 && tables.declared(contents(w.ent)[0..el0], c) != 3 || tables.generated',
     '        if c == ic && ld <= 0 || tables.generated'),
    ('identity: a generated always identity takes a value', 'src/execw.cho',
     '        if c == ic && ld <= 0 && tables.declared(contents(w.ent)[0..el0], c) != 3 || tables.generated',
     '        if c == ic && ld <= 0 && tables.declared(contents(w.ent)[0..el0], c) != 2 || tables.generated'),
    ('identity: a value given moves the counter', 'src/execw.cho', '    } else if ic >= 0 && sr >= 0 && ld <= 0 && !given {', '    } else if ic >= 0 && sr >= 0 && ld <= 0 {'),
    ('identity: only the last column listed says whether the identity is given', 'src/execw.cho', '        given = given || c == ic;', '        given = c == ic;'),
    ('identity: a null given to an identity is stored', 'src/tables.cho', '    return m % 2 == 1 || m / 8 % 2 == 1;', '    return m % 2 == 1;'),
    ('identity: DEFAULT is a null', 'src/lower.cho',
     '            if !stmt.defaulted(nodes, kids, values, e) {\n                r0 = emit_expr', '            if true {\n                r0 = emit_expr'),
    ("identity: DEFAULT's column is still named", 'src/lower.cho',
     '            if !stmt.defaulted(nodes, kids, values, c) {\n                r0 = wname_tok', '            if true {\n                r0 = wname_tok'),
    ("identity: DEFAULT's column is named when none are listed", 'src/lower.cho',
     '        if cols == 0 && !stmt.defaulted(nodes, kids, values, c) {', '        if cols == 0 {'),
    ('identity: DEFAULT is counted as a value', 'src/stmt.cho', '        if !defaulted(nodes, kids, values, e) {\n            n = n + 1;', '        if true {\n            n = n + 1;'),
    ('identity: DEFAULT in some rows only is taken', 'src/stmt.cho', '    if !defaults_agree(nodes, kids, values) {', '    if false {'),
    ('identity: DEFAULT in a later row is not looked at', 'src/stmt.cho',
     '            if defaulted(nodes, kids, values, e) != (nodes[6 * x] == parse.n_null() && nodes[6 * x + 1] == 1) {',
     '            if defaulted(nodes, kids, values, e) && !(nodes[6 * x] == parse.n_null() && nodes[6 * x + 1] == 1) {'),
    ('identity: OVERRIDING SYSTEM VALUE is not read', 'src/stmt.cho', '        engine_form(st, parse.e_unsupported_statement());\n        pos = pos + 3;', '        engine_form(st, parse.e_unsupported_statement());\n        pos = pos + 2;'),
    ('identity: OVERRIDING USER VALUE is taken as SYSTEM', 'src/stmt.cho', '        if !parse.kw(sql, toks, pos + 1, end, "system") {', '        if false {'),
    ('identity: a text column is an identity column', 'src/execc.cho',
     'if ty != row.t_int() && ty != row.t_int4() && ty != row.t_int2() || contents(w.pos)[exec.p_ddl() + 2] != 0 {',
     'if contents(w.pos)[exec.p_ddl() + 2] != 0 {'),
    ('identity: a table has two identity columns', 'src/execc.cho',
     'if ty != row.t_int() && ty != row.t_int4() && ty != row.t_int2() || contents(w.pos)[exec.p_ddl() + 2] != 0 {',
     'if ty != row.t_int() && ty != row.t_int4() && ty != row.t_int2() {'),
    ('identity: an identity column is added to a table', 'src/execc.cho',
     'if flags / 32 % 2 == 1 && (c0 != 0 || flags / 8 % 2 == 1',
     'if flags / 32 % 2 == 1 && (flags / 8 % 2 == 1'),
    ('conflict: ON CONFLICT DO NOTHING raises the conflict', 'src/execw.cho',
     '        if skipped || g >= 0 && skip_key {',
     '        if skipped {'),
    ('conflict: every insert leaves out a row whose key is there', 'src/execw.cho',
     '        let skip_key = mode == upsert.m_skip_any() ||',
     '        let skip_key = true ||'),
    ('eval: digits out of range and then a letter are text that is no number', 'src/bytefn.cho',
     '    if i != end && digits >= 5 {',
     '    if i != end && digits >= 50 {'),
    ('eval: four digits and then a letter are not answered', 'src/bytefn.cho',
     '    if i != end && digits >= 5 {',
     '    if i != end && digits >= 4 {'),
    ('returning: an update returns the row as it was', 'src/execw.cho',
     '                        let rr = exec.ret_row(w, contents(w.nrow)[0..ra]);',
     '                        let rr = exec.ret_row(w, contents(w.cur)[0..rl]);'),
    ('returning: a delete returns nothing', 'src/execw.cho',
     '                let rr = exec.ret_row(w, contents(w.cur)[0..rl]);\n                if rr < 0 {\n                    return rr;\n                }\n                w.count = w.count + 1;',
     '                w.count = w.count + 1;'),
    ('returning: an insert returns nothing', 'src/execw.cho',
     '            let rr = exec.ret_row(w, contents(w.cur)[0..rl]);\n            if rr < 0 {\n                return rr;\n            }\n            w.count = w.count + 1;',
     '            w.count = w.count + 1;'),
    ('returning: an item that can raise an error is read', 'src/execs.cho',
     '            if !quiet(e, contents(w.pos)[exec.p_item() + i], contents(w.pos)[exec.p_iend() + i]) {\n                return exec.unsupported();\n            }\n            i = i + 1;\n        }\n    }\n    if ng > 0',
     '            i = i + 1;\n        }\n    }\n    if ng > 0'),
    ("returning: reading the items forgets what the statement changed", 'src/exec.cho',
     '    if w.ret < 2 {\n        // (the SELECT',
     '    if w.ret < 9 {\n        // (the SELECT'),
    ('coalesce: an error in an argument after the one that is taken is raised', 'src/eval.cho',
     '        while m < ops && failed == 0 && (which != 1 || chosen < 0) {',
     '        while m < ops && failed == 0 {'),
    ('coalesce: GREATEST is the least', 'src/eval.cho',
     '                    if which == 2 && c > 0 || which == 3 && c < 0 {',
     '                    if which == 2 && c < 0 || which == 3 && c < 0 {'),
    ('coalesce: LEAST is the first that is not null', 'src/eval.cho',
     '                    if which == 2 && c > 0 || which == 3 && c < 0 {',
     '                    if which == 2 && c > 0 {'),
    ('coalesce: COALESCE of a constant is not a constant', 'src/eval.cho',
     '                if !(ws[v + 4] == 1 && ws[v + 1] == 1) {\n                    folded = ws[v + 4];',
     '                if !(ws[v + 4] == 1 && ws[v + 1] == 1) {\n                    folded = 0;'),
    ('coalesce: COALESCE is an aggregate', 'src/execs.cho',
     '        if int_of(e[at]) == 4 && eval.scalar_fn(e, at) == 0 {',
     '        if int_of(e[at]) == 4 {'),
    ('grouped: an aggregate that PostgreSQL folds away is computed', 'src/execs.cho',
     '    return constant && cnt > 0 && has_call(e, at, end) && !aggd.quiet(e, at, end);',
     '    return constant && cnt < 0 && has_call(e, at, end) && !aggd.quiet(e, at, end);'),
    ('subquery: a row is stored whatever its condition', 'src/execw.cho',
     '    if held == 0 {\n        stored = 0;\n    }',
     ''),
    ('subquery: WHERE NULL holds', 'src/exec.cho',
     '        // `where null`\n        return 0;',
     '        // `where null`\n        return 1;'),
    ("subquery: a subquery's value is a constant of the plan", 'src/eval.cho',
     '        if cx[inner_at()] != 0 && idx >= cx[inner_at()] {\n            constant = 0;',
     '        if cx[inner_at()] != 0 && idx >= cx[inner_at()] {\n            constant = 1;'),
    ("subquery: a condition that is wrong comes after a row that is wrong", 'src/execw.cho',
     '        held = exec.guard_holds(w);\n        if held < 0 {\n            return held;\n        }',
     '        held = exec.guard_holds(w);'),
    ('sequence: a row that fails gives the value back', 'src/execw.cho',
     '    if exec.draw_id(w) != 0 && sr >= 0 {',
     '    if exec.draw_id(w) != 0 && sr == 0 {'),
    ('sequence: a nextval beside a condition is answered', 'src/execw.cho',
     '    if exec.draw_id(w) != 0 && exec.guard_len(w) > 0 {',
     '    if exec.draw_id(w) != 0 && exec.guard_len(w) > 99999 {'),
    ('sequence: it starts at its least value, whatever START says', 'src/execc.cho',
     '    let sr = exec.seq_put(p, w, nroot, id, first);',
     '    let sr = exec.seq_put(p, w, nroot, id, low);'),
    ('sequence: a start below the least value is taken', 'src/execc.cho',
     '    if low < 0 || first < low || high >= 0',
     '    if low < 0 || high >= 0'),
    ("sequence: a sequence takes a table's name", 'src/execc.cho',
     '    let g1 = tables.find(p, contents(w.sc), root, contents(w.nrow)[0..nl], contents(w.key), contents(w.cur));\n    if g1 >= 0 {\n        there = true;',
     '    let g1 = tables.find(p, contents(w.sc), root, contents(w.nrow)[0..nl], contents(w.key), contents(w.cur));\n    if g1 > 9999 {\n        there = true;'),
    ("sequence: a table takes a sequence's name", 'src/execc.cho',
     '    if gq >= 0 {\n        exec.note(w, exec.e_table_exists());',
     '    if gq > 9999 {\n        exec.note(w, exec.e_table_exists());'),
    ("sequence: an index takes a sequence's name", 'src/execd.cho',
     '    if gq >= 0 {\n        there = true;',
     '    if gq > 9999 {\n        there = true;'),
    ('sequence: IF NOT EXISTS says the name is taken', 'src/execc.cho',
     '        if ine {\n            // IF NOT EXISTS: a notice',
     '        if false {\n            // IF NOT EXISTS: a notice'),
    ('sequence: a sequence is read as a table', 'src/tables.cho',
     '            } else if int_of(key2[4]) == 2 || int_of(key2[4]) == 3 || int_of(key2[4]) == 4 || int_of(key2[4]) == 11 {',
     '            } else if int_of(key2[4]) == 2 || int_of(key2[4]) == 4 || int_of(key2[4]) == 11 {'),
    ('sequence: an error before the rows is answered beside a draw', 'src/execw.cho',
     '        if exec.draw_id(w) != 0 || ic >= 0 && exec.params_inner_bound(w) {',
     '        if ic >= 0 && exec.params_inner_bound(w) {'),
    ("identity: an error before the rows is answered beside a subquery's value", 'src/execw.cho',
     '        if exec.draw_id(w) != 0 || ic >= 0 && exec.params_inner_bound(w) {',
     '        if exec.draw_id(w) != 0 {'),
    ('drive: a subquery of several rows gives its first', 'src/pass.cho', '                if exec.count_of(w) > 1 {\n                    // more than one row', '                if false {\n                    // more than one row'),
    ('drive: a subquery of several columns gives its first', 'src/pass.cho', '                if exec.columns_of(w) != 1 {\n                    return 0 - 2;\n                }\n                if exec.count_of(w) > 1 {', '                if false {\n                    return 0 - 2;\n                }\n                if exec.count_of(w) > 1 {'),
    ('drive: a subquery that fails is a null', 'src/pass.cho', '            if rc != 0 {\n                // one that names the statement around it (6cl)', '            if rc < 0 {\n                // one that names the statement around it (6cl)'),
    ('drive: a subquery of no row is an empty text', 'src/pass.cho', '                if vn < 0 {\n                    added = exec.param_add(w, contents(b.vtx)[0..0], true);', '                if vn < 0 {\n                    added = exec.param_add(w, contents(b.vtx)[0..0], false);'),
    ('drive: a nextval in a later row is drawn', 'src/pass.cho', "                if k + 2 < i && subq.tok_is(sql, contents(b.t2), k, n, ')') && subq.tok_is(sql, contents(b.t2), k + 1, n, ',') && subq.tok_is(sql, contents(b.t2), k + 2, n, '(') {\n                    ok = false;\n                }\n", ''),
    ('drive: a nextval under a CASE is drawn', 'src/pass.cho', '                if parse.kw(sql, contents(b.t2), k, n, "case") {\n                    ok = false;\n                }\n', ''),
    ('drive: a nextval after a COALESCE, an AND, an OR or an IN is drawn', 'src/pass.cho', '                if k < i && (parse.kw(sql, contents(b.t2), k, n, "coalesce") || parse.kw(sql, contents(b.t2), k, n, "and") || parse.kw(sql, contents(b.t2), k, n, "or") || parse.kw(sql, contents(b.t2), k, n, "in")) {\n                    ok = false;\n                }\n', ''),
    ('drive: a second nextval takes the place of the first', 'src/pass.cho', 'var ok = (ins && exec.draw_id(w) == 0 && i >= 2 || sel)', 'var ok = (ins && i >= 2 || sel)'),
    # (6dn: a SELECT draws too; what this mutant meant is now any statement but an INSERT and a SELECT, an UPDATE's among them)
    ('drive: a nextval outside an insert is drawn', 'src/pass.cho', 'var ok = (ins && exec.draw_id(w) == 0 && i >= 2 || sel)', 'var ok = (exec.draw_id(w) == 0 && i >= 2 || sel)'),
    ('drive: the value drawn is given again', 'src/pass.cho', '!draw.add(w, id, v + 1)', '!draw.add(w, id, v)'),
    # a SELECT that draws from sequences (docs/m3-engine.md 6dn): judged by its part of the differential (ENGINE_CHECK_ONLY=nextval), the log's by tests/engine_log.py
    # (equivalent, not written, each run and every statement agreeing: the pass's guard of a `nextval` inside a subquery, and the walk that finds one,
    # since the scalar subquery left with the draw's parameter in it is refused `subquery` (six shapes tried: alone, added, beside an item, with a FROM, in
    # `exists`, in a WHERE); `whole`'s refusal of a cast it does not follow (a modifier, an array, a type of two words), since no SELECT with no FROM takes
    # such a cast (`::varchar(5)`, `::numeric(10,2)`, `::int[]`, `::double precision`, `::character varying` all refused after it); `drawn`'s refusal of an
    # error when the statement is planned, since every such error comes of a derived table, a DISTINCT ON or an `insert ... select`, none of which draws, and
    # an INSERT's is refused `engine-order-dependent` after it as well; `drawn`'s of a call that stands for an error, since `drive.settle` refuses that call
    # beside any error; `select_shape`'s ORDER BY, since a SELECT with no FROM and an ORDER BY is refused by its lowering; `create_sequence`'s kind of child,
    # since a sequence's children are a number (`maxvalue`) and a name (IF NOT EXISTS) and nothing else)
    ('nextval: a SELECT with a FROM draws', 'src/pass.cho', 'let sel = !ins && !top_with && draw.select_shape(sql, contents(b.t2), n) && ', 'let sel = !ins && !top_with && '),
    ('nextval: a SELECT under a with draws', 'src/pass.cho', 'let sel = !ins && !top_with && ', 'let sel = !ins && '),
    ('nextval: an item with a null or a call draws', 'src/pass.cho', '                if wh < 0 || !draw.item_ok(sql, contents(b.t2), s0, e0, n) {', '                if wh < 0 {'),
    ('nextval: an unknown sequence anywhere is 42P01', 'src/pass.cho', '                if !draw.first_alone(sql, contents(b.t2), i, n, id >= 0) {', '                if false {'),
    ('nextval: past its maximum is drawn', 'src/pass.cho', '            let past = id >= 0 && high >= 0 && v > high;', '            let past = false;'),
    ('nextval: a draw after a call that stands for an error is made', 'src/pass.cho', '            if id < 0 || past || draw.pending(w) != 0 {', '            if id < 0 || past {'),
    ('nextval: the item is not named', 'src/pass.cho', '            if wh == 1 {', '            if false {'),
    ('nextval: the parentheses named past stay open', 'src/pass.cho', "                    if subq.tok_is(sql, contents(b.t2), i, n, ')') {\n                        depth0 = depth0 - 1;\n                    }\n", ''),
    ('nextval: 21000 after a draw is answered', 'src/pass.cho', '(o == 0 - 3 && derived.why(b) > 0 || o >= 0 && derived.more_rows(b))', '(o == 0 - 3 && derived.why(b) > 0)'),
    ("nextval: a SELECT's draws are not made", 'src/drive.cho', '            rc = draw.apply(pg, w);', '            rc = 0;'),
    ('nextval: an error beside a draw is answered', 'src/drive.cho', '        } else if rc > 0 && draw.count(w) > 0 {', '        } else if false {'),
    ('nextval: 42P01 is not settled', 'src/drive.cho', '    if pend == draw.none_such() && (hw[0] == o_ok() || hw[0] == o_error()) || pend', '    if pend'),
    ('nextval: 42P01 over an error is the error', 'src/drive.cho', '    if pend == draw.none_such() && (hw[0] == o_ok() || hw[0] == o_error()) || pend', '    if pend == draw.none_such() && hw[0] == o_ok() || pend'),
    ('nextval: 2200H over an error', 'src/drive.cho', '|| pend == draw.past_max() && hw[0] == o_ok() {', '|| pend == draw.past_max() && (hw[0] == o_ok() || hw[0] == o_error()) {'),
    ('nextval: the error beside a call past its maximum is answered', 'src/drive.cho', '    } else if pend != 0 && hw[0] == o_error() {', '    } else if false {'),
    ('nextval: a draw is not noted', 'src/draw.cho', '        if !exec.seq_note(w, id, v) {', '        if false {'),
    ('nextval: a draw is not written', 'src/draw.cho', '        w.root = pr;\n', ''),
    ('nextval: two draws of a sequence are one', 'src/draw.cho', '        if d[4 + 2 * i] == id {\n            d[5 + 2 * i] = v;\n            return true;', '        if d[4 + 2 * i] == id {\n            return true;'),
    ("nextval: a second draw of a sequence gives the first's value", 'src/draw.cho', '            return d[5 + 2 * i];', '            return last;'),
    ('nextval: nine draws are taken', 'src/draw.cho', '    if d[3] >= max_calls() {', '    if d[3] >= 2 * max_calls() {'),
    ('nextval: a maximum is not read', 'src/draw.cho', '        high = row.int_at(contents(w.uval), 12);', '        high = 0 - 1;'),
    ('nextval: WHERE is taken', 'src/draw.cho', ' || parse.kw(sql, toks, i, n, "where")', ''),
    ('nextval: an item ends at any comma', 'src/draw.cho', '        } else if d == 0 && subq.tok_is(sql, toks, k, n, \',\') {\n            if k < i {', '        } else if subq.tok_is(sql, toks, k, n, \',\') {\n            if k < i {'),
    ('nextval: a parameter in the item is taken', 'src/draw.cho', 'if t == lex.t_param() || parse.kw(sql, toks, k, n, "null")', 'if parse.kw(sql, toks, k, n, "null")'),
    ('nextval: a null in the item is taken', 'src/draw.cho', 'if t == lex.t_param() || parse.kw(sql, toks, k, n, "null") || ', 'if t == lex.t_param() || '),
    ('nextval: an AND in the item is taken', 'src/draw.cho', ' || parse.kw(sql, toks, k, n, "and") || parse.kw(sql, toks, k, n, "or")', ' || parse.kw(sql, toks, k, n, "or")'),
    ('nextval: a call in the item is taken', 'src/draw.cho', '!parse.kw(sql, toks, k, n, "nextval") && !parse.kw(sql, toks, k, n, "greatest") && !parse.kw(sql, toks, k, n, "least") {', 'false {'),
    ("nextval: an item's subqueries are looked into", 'src/draw.cho', '            k = a;\n', '            k = k + 1;\n'),
    ("nextval: parentheses around the call are not followed", 'src/draw.cho', "        } else if a - 1 >= s0 && subq.tok_is(sql, toks, a - 1, n, '(') && z < e0", "        } else if false && z < e0"),
    ('nextval: an error is first wherever the call is', 'src/draw.cho', '    if i != 1 || z < n', '    if z < n'),
    ('nextval: an error is first before a cast', 'src/draw.cho', " && parse.tkind(toks, z) != lex.t_ident() && parse.tkind(toks, z) != lex.t_operator() {", " && false {"),
    ("nextval: 2200H beside another nextval", 'src/draw.cho', '    if only {', '    if false {'),
    ('nextval: a maximum is not kept', 'src/execc.cho', '        el = 20;\n', ''),
    ('nextval: a start above the greatest is taken', 'src/execc.cho', 'high >= 0 && (first > high || low >= high)', 'high >= 0 && low >= high'),
    ('nextval: a least value at the greatest is taken', 'src/execc.cho', 'high >= 0 && (first > high || low >= high)', 'high >= 0 && (first > high || low > high)'),
    ('nextval: maxvalue is refused', 'src/stmt.cho', '        } else if parse.kw(sql, toks, pos, end, "maxvalue") && high < 0', '        } else if false && high < 0'),
    ('nextval: 2200H is another code', 'src/codes.cho', '        return "2200H";', '        return "22003";'),
    ('log: a draw is not recorded', 'src/draw.cho', '            kept = subq.keep_bytes(b, ir[0..at]);', '            kept = true;'),
    ('log: a draw is no commit', 'src/exec.cho', 'if nl == 7 && same(said, at + 7, 7, "nextval", 0, 7) || nl == 12', 'if nl == 12'),
    ('drive: a statement with a subquery need not name every parameter bound', 'src/pass.cho', '    if !ptype.params_fit(w, sql, contents(b.t2), n, again) {', '    if !ptype.params_fit(w, sql, contents(b.t2), n, true) {'),
    ('facts: a row touched twice is a fact from its second touch', 'src/facts.cho',
     '            exec.copy(contents(w.cur), 0, 33, contents(w.uval), 0);\n        } else if g != btree.not_found() {',
     '        } else if g != btree.not_found() {'),
    ('facts: a row made and removed in a transaction is a fact', 'src/facts.cho',
     '            nw = root;\n            if g == 66 {\n                nw = btree.del(p, contents(w.sc), root, contents(w.key)[0..fk]);\n            }',
     '            nw = root;'),
    ('facts: an insert is a delete', 'src/facts.cho',
     '                if !was {\n                    kind = 0;\n                    ol = 0;',
     '                if !was {\n                    kind = 2;\n                    ol = 0;'),
    ('facts: the image after is hashed as the image before', 'src/facts.cho',
     '            let o = 33 * side;',
     '            let o = 0;'),
    ('facts: the count is one more than the facts', 'src/facts.cho',
     '    state.changes(n, contents(w.uval)[0..32], out);\n    return n;',
     '    state.changes(n + 1, contents(w.uval)[0..32], out);\n    return n;'),
    ('salts: a row that is changed keeps its salt', 'src/exec.cho',
     '        copy(contents(w.salts), 0, 16, contents(w.nsalts), 0);\n        salt(w, 16);',
     '        copy(contents(w.salts), 0, 32, contents(w.nsalts), 0);'),
    ("salts: a row that is changed gets a new key salt", 'src/exec.cho',
     '        copy(contents(w.salts), 0, 16, contents(w.nsalts), 0);\n        salt(w, 16);',
     '        salt(w, 0);\n        salt(w, 16);'),
    ("ddl: a row given a column gets a new key salt", 'src/execc.cho',
     'contents(w.nrow)[0..ra], contents(w.cur)[0..rl], 1);\n            if nw < 0 {\n                return nw;\n            }\n            nroot = nw;\n            let cr = exec.change_def(',
     'contents(w.nrow)[0..ra], contents(w.cur)[0..rl], 0);\n            if nw < 0 {\n                return nw;\n            }\n            nroot = nw;\n            let cr = exec.change_def('),
    ('ddl: the image of a row given a column is of the definition before', 'src/execc.cho',
     'contents(w.nrow)[0..ra], true, da - 6);', 'contents(w.nrow)[0..ra], true, 0);'),
    ('ddl: a column added reports no row', 'src/execc.cho', 'let cr = exec.change_def(p, w, contents(w.cur)[0..rl], true, contents(w.nrow)[0..ra], true, da - 6);', 'let cr = 0;'),
    ('ddl: a table dropped reports no row', 'src/execc.cho', '            // each row that goes with the table is a row deleted, and a fact of the commit (6ai)\n            let cr = exec.change(p, w, contents(w.cur)[0..rl], true, contents(w.cur)[0..0], false);', '            // each row that goes with the table is a row deleted, and a fact of the commit (6ai)\n            let cr = 0;'),
    ('salts: every salt is the first', 'src/exec.cho',
     '    w.scount = w.scount + 1;\n    build.put_be(contents(w.seed), 32, w.scount, 8);',
     '    build.put_be(contents(w.seed), 32, w.scount, 8);'),
    ('salts: the salts of the row read are those of the row read before', 'src/exec.cho',
     '    copy(contents(w.cur), 0, 32, contents(w.salts), 0);\n    shift(contents(w.cur), 32, nv);',
     '    shift(contents(w.cur), 32, nv);'),
    ('salts: a row is written with no seed', 'src/exec.cho',
     '    if !w.seeded {\n        return no_entropy();\n    } else if how == 0 || how == 3 {',
     '    if how == 0 || how == 3 {'),
    ('salts: a row that moves is written with no seed', 'src/exec.cho',
     '    if !w.seeded {\n        return no_entropy();\n    }\n    salt(w, 0);',
     '    salt(w, 0);'),
    ('salts: a row that moves keeps the salts of the last row written', 'src/exec.cho',
     '    salt(w, 0);\n    salt(w, 16);\n    return 0;',
     '    return 0;'),
    ("salts: a change says the old row had the new row's salt", 'src/exec.cho',
     '        at = copy(contents(w.salts), 16, 16, contents(w.chg), at + 1);',
     '        at = copy(contents(w.nsalts), 16, 16, contents(w.chg), at + 1);'),
    ("facts: the commitment is over the old row's salt", 'src/facts.cho',
     'state.key_commit(contents(w.chg)[ia..ia + 16],',
     'state.key_commit(contents(w.chg)[ia + 17..ia + 33],'),
    ("facts: an image is hashed with the key's salt", 'src/facts.cho',
     'state.row_hash2(contents(w.chg)[sa + 1..sa + 17],',
     'state.row_hash2(contents(w.chg)[ia..ia + 16],'),
    ('joins: a joined row is read with its salts in front', 'src/execs.cho',
     'fill = exec.copy(contents(w.cur), 32, nv, contents(w.jbuf), fill + 2);',
     'fill = exec.copy(contents(w.cur), 0, nv, contents(w.jbuf), fill + 2);'),
    ("assign: a constant's error is a refusal", 'src/eval.cho',
     '    let constant = ws[v + 4];\n    ws[v + 4] = 0;',
     '    let constant = ws[v + 4];'),
    ('session: in a transaction a key is written once', 'src/session.cho',
     'exec.set_once(w, ss[0] == idle());',
     'exec.set_once(w, true);'),
    ("session: a statement in a transaction runs on the branch's tree", 'src/session.cho',
     '        return branch;\n    }\n    return ss[1];',
     '        return branch;\n    }\n    return branch;'),
    ("session: a statement writes with the branch's last number", 'src/session.cho',
     'exec.set_txn(w, last + 1);',
     'exec.set_txn(w, last);'),
    ("session: BEGIN does not start from the branch's tree", 'src/session.cho',
     '            ss[1] = branch;\n            ss[2] = 0;',
     '            ss[2] = 0;'),
    ('session: what a failed statement drew is given back', 'src/session.cho',
     '            root = exec.seq_replay(p, w, branch);\n        } else if after != branch {',
     '            root = branch;\n        } else if after != branch {'),
    ("session: a statement's commit takes no number", 'src/session.cho',
     'root = facts.mark_txn(p, w, after, last + 1);',
     'root = after;'),
    ('session: what was drawn is not forgotten when nothing can roll back', 'src/session.cho',
     '            exec.seq_forget(w);\n        }\n        return root;',
     '        }\n        return root;'),
    ('session: BEGIN in a failed transaction is answered as in an open one', 'src/session.cho',
     '            ss[5] = 4;',
     '            ss[5] = 1;'),
    ('session: the COMMIT of a failed transaction commits', 'src/session.cho',
     'if after == is_commit() && ss[0] == open_txn() {',
     'if after == is_commit() {'),
    ("session: a transaction's commit takes no number", 'src/session.cho',
     'root = facts.mark_txn(p, w, ss[1], last + 1);',
     'root = ss[1];'),
    ('session: a transaction that wrote has no facts', 'src/session.cho',
     '            ss[2] = facts.take(p, w, ss[2]);\n            ss[3] = 1;\n',
     '            ss[2] = facts.take(p, w, ss[2]);\n'),
    ('session: what a rolled back transaction drew is given back', 'src/session.cho',
     '            ss[5] = 3;\n            root = exec.seq_replay(p, w, branch);',
     '            ss[5] = 3;\n            root = branch;'),
    ('session: an error leaves the transaction open', 'src/session.cho',
     '        ss[0] = failed();',
     '        ss[0] = open_txn();'),
    ("session: a statement's tree is not the transaction's next", 'src/session.cho',
     '        ss[1] = after;\n',
     ''),
    ("session: a transaction's facts are its last statement's", 'src/session.cho',
     'ss[2] = facts.take(p, w, ss[2]);',
     'ss[2] = facts.take(p, w, 0);'),
    ('session: a failed transaction runs its statements', 'src/session.cho',
     '    if ss[0] == failed() {\n        return 3;',
     '    if ss[0] == failed() {\n        return 0;'),
    ('session: a ROLLBACK leaves the transaction open', 'src/session.cho',
     '        ss[0] = idle();\n',
     ''),
    ("log: a transaction's commit is sealed on the branch's tree", 'src/session.cho',
     'root = seal_on(heap, p, w, ss, root, ss[2], key, who, rec, branch);',
     'root = seal_on(heap, p, w, ss, branch, ss[2], key, who, rec, branch);'),
    ("session: a transaction's facts stay for the next", 'src/session.cho',
     '            ss[2] = 0;\n            ss[3] = 0;\n            ss[5] = 1;',
     '            ss[3] = 0;\n            ss[5] = 1;'),
    ("session: a transaction that wrote nothing is a commit after one that wrote", 'src/session.cho',
     '            ss[2] = 0;\n            ss[3] = 0;\n            ss[5] = 1;',
     '            ss[2] = 0;\n            ss[5] = 1;'),
    ('run: a failed transaction runs its statements', 'src/drive.cho',
     '    if mode == 3 {\n        // the transaction has failed',
     '    if false {\n        // the transaction has failed'),
    ('run: a sequence is made on a tree read AS OF', 'src/drive.cho',
     "        // CREATE SEQUENCE has no IR: it is the engine's alone\n        if mode != 0 || exec.params_bound(w) > 0 {",
     "        // CREATE SEQUENCE has no IR: it is the engine's alone\n        if exec.params_bound(w) > 0 {"),
    ('run: a tree read AS OF is written to', 'src/drive.cho',
     '        if mode == 1 && kind != 6 {',
     '        if false {'),
    ('run: the items of a RETURNING are not read before the statement', 'src/drive.cho',
     '                exec.ret_set(w, 3);\n',
     ''),
    ('run: a RETURNING returns no rows', 'src/drive.cho',
     '                        returned = rn;\n',
     ''),
    ('run: ON CONFLICT DO NOTHING is not passed on', 'src/upsert.cho',
     '    if oc < 1 {\n        return 0;\n    }',
     '    if oc < 2 {\n        return 0;\n    }'),
    ('run: COMMIT is a ROLLBACK', 'src/drive.cho',
     '        if head == parse.n_commit() {\n            return session.is_commit();',
     '        if head == parse.n_commit() {\n            return session.is_rollback();'),
    ('run: an error is a refusal', 'src/drive.cho',
     '    if rc > 0 {\n        done(hw, o_error(), rc);',
     '    if rc > 0 {\n        done(hw, o_refused(), rc);'),
    ("run: the names of a RETURNING are the statement's", 'src/drive.cho',
     '            top2 = returned;\n',
     ''),
    ('run: the parameters bound are not held against the statement', 'src/drive.cho', 'if !ptype.params_fit(w, sql, contents(m.tb), n, part) {', 'if false {'),
    ('run: the guard of the statement before stays', 'src/drive.cho',
     '    exec.set_guard(w, 0);\n',
     ''),
    ('run: the tree after a statement is the tree before', 'src/drive.cho', '    return st;\n}', '    return root;\n}'),
    ('run: a refusal where the statement is lowered is one where it is read', 'src/drive.cho',
     '        if ln < 0 {\n            done(hw, o_lower(), 0 - ln);',
     '        if ln < 0 {\n            done(hw, o_parse(), 0 - ln);'),
    ('truncate: the rows stay', 'src/execd.cho',
     '    // the table stays: what is left is its tree with no row of it\n    w.root = nroot;',
     '    // the table stays: what is left is its tree with no row of it\n    w.root = root;'),
    ('truncate: reports no row', 'src/execd.cho', '            // each row is a row deleted, and a fact of the commit (6ao)\n            let cr = exec.change(p, w, contents(w.cur)[0..rl], true, contents(w.cur)[0..0], false);', '            // each row is a row deleted, and a fact of the commit (6ao)\n            let cr = 0;'),
    ("truncate: what follows the table's name is ignored", 'src/stmt.cho',
     '    if pos < end {\n        return parse.fail(st, pos, parse.e_unsupported_statement());\n    }\n    let root = parse.mk(nodes, kids, st, parse.n_truncate(),',
     '    let root = parse.mk(nodes, kids, st, parse.n_truncate(),'),
    ("truncate: the word TABLE is the table's name", 'src/stmt.cho',
     '    if parse.kw(sql, toks, at, end, "table") {\n        at = at + 1;\n    }\n    let pos = plain_name(sql, toks, at, end, st);',
     '    let pos = plain_name(sql, toks, at, end, st);'),
    ("truncate: its tag is another command's", 'src/answer.cho',
     '            at = word(out, 0, "TRUNCATE TABLE");',
     '            at = word(out, 0, "DELETE");'),
    ('truncate: on a tree read AS OF', 'src/drive.cho',
     '        // TRUNCATE has no IR either\n        if mode != 0 || exec.params_bound(w) > 0 {',
     '        // TRUNCATE has no IR either\n        if exec.params_bound(w) > 0 {'),
    ('insert: with no columns listed a row must have a value for every column', 'src/lower.cho',
     '            width = first;\n',
     ''),
    ('insert: more values than the table has columns are taken', 'src/lower.cho',
     '            if first > width {\n                return fail(sc, 0, parse.e_syntax());\n            }',
     ''),
    ('rename: the rows are not said to leave the table of the old name', 'src/execd.cho', '            let cr = exec.change(p, w, contents(w.cur)[0..rl], true, contents(w.cur)[0..0], false);\n            if cr < 0 {\n                return cr;\n            }\n        }\n    }\n    // the entry moves', '            let cr = 0;\n            if cr < 0 {\n                return cr;\n            }\n        }\n    }\n    // the entry moves'),
    ('rename: the rows are not said to enter the table of the new name', 'src/execd.cho', '            let cr = exec.change(p, w, contents(w.cur)[0..0], false, contents(w.nrow)[0..rl], true);', '            let cr = 0;'),
    ("rename: a row keeps its key's salt under the new name", 'src/execd.cho',
     'contents(w.nrow)[0..rl], contents(w.cur)[0..rl], 3);',
     'contents(w.nrow)[0..rl], contents(w.cur)[0..rl], 1);'),
    ('rename: onto a name that is taken', 'src/execd.cho',
     '    if g1 >= 0 || g2 >= 0 || g3 >= 0 {\n        return exec.e_table_exists();\n    }',
     ''),
    ('rename: onto the name of an index', 'src/execd.cho',
     '    if g1 >= 0 || g2 >= 0 || g3 >= 0 {',
     '    if g1 >= 0 || g3 >= 0 {'),
    ('rename: the old name stays', 'src/execd.cho',
     '    nroot = exec.del_key(p, w, nroot, contents(w.key), kl);\n    if nroot < 0 {\n        return nroot;\n    }\n    // its indexes are',
     '    // its indexes are'),
    ('rename: its indexes stay with the old name', 'src/execd.cho',
     '                if exec.same(contents(w.cur), 0, tl, contents(w.lit), 2, ol) {',
     '                if false {'),
    ('rename: what follows the new name is ignored', 'src/stmt.cho',
     '        if pos < end {\n            return parse.fail(st, pos, parse.e_syntax());\n        }\n        let root = parse.mk(nodes, kids, st, parse.n_rename(),',
     '        let root = parse.mk(nodes, kids, st, parse.n_rename(),'),
    ('rename: on a tree read AS OF', 'src/drive.cho',
     "        // nor has a table's renaming\n        if mode != 0 || exec.params_bound(w) > 0 {",
     "        // nor has a table's renaming\n        if exec.params_bound(w) > 0 {"),
    ('log: a record is not kept in the tree', 'src/facts.cho',
     '            nw = btree.put(p, contents(w.sc), nw, contents(w.key)[0..rk], out[ra..ra + pl]);\n            if nw < 0 {\n                return exec.tree_err(nw);\n            }\n',
     ''),
    ('log: a record of several parts keeps its first', 'src/facts.cho',
     '            if pl > 700 {\n                pl = 700;\n            }\n            let rk = tables.record_key(place, part, contents(w.key));',
     '            if pl > 700 {\n                pl = 700;\n            }\n            let rk = tables.record_key(place, 0, contents(w.key));'),
    ('log: the facts of every commit are kept under the first', 'src/facts.cho',
     '                    let dk = tables.fact_key(seq, contents(w.lit));',
     '                    let dk = tables.fact_key(0, contents(w.lit));'),
    ('log: a commit signed with another key is recorded', 'src/facts.cho',
     '        } else if lr != 32 || !exec.same(contents(w.cur), 0, 32, sig, 0, 32) {',
     '        } else if false {'),
    ('log: a commit that cannot be recorded is made', 'src/session.cho',
     '        ss[7] = 0 - 1;\n        return nw;',
     '        ss[7] = 0 - 1;\n        return root;'),
    ('log: the facts read back go on into what follows them', 'src/facts.cho',
     '    if nk < 5 || commit.be(contents(w.key2), 0, 4) != tables.log_space() || int_of(contents(w.key2)[4]) != 6 {\n        return 0;',
     '    if false {\n        return 0;'),
    ('log: a record read back is cut at its first part', 'src/facts.cho',
     '            at = exec.copy(contents(w.cur), 0, r, out, at);\n            part = part + 1;',
     '            at = exec.copy(contents(w.cur), 0, r, out, at);\n            more = false;'),
    ('facts: the key is the table and the key with nothing between', 'src/facts.cho',
     '        contents(w.key)[fk] = byte_of(0);\n        state.key_commit(',
     '        contents(w.key)[fk] = byte_of(1);\n        state.key_commit('),
    ('session: a statement that wrote has no facts', 'src/session.cho',
     '                note_facts(ss, fr);\n            }\n            root = facts.mark_txn(p, w, after, last + 1);',
     '            }\n            root = facts.mark_txn(p, w, after, last + 1);'),
    ('log: the facts of a commit are not kept', 'src/facts.cho',
     '                if int_of(contents(w.key2)[0]) > 3 {\n                    let dk = tables.fact_key(seq, contents(w.lit));',
     '                if false {\n                    let dk = tables.fact_key(seq, contents(w.lit));'),
    ('log: what the statements were is kept among the facts', 'src/facts.cho',
     '                if int_of(contents(w.key2)[0]) > 3 {\n                    let dk = tables.fact_key(seq, contents(w.lit));',
     '                if true {\n                    let dk = tables.fact_key(seq, contents(w.lit));'),
    ('log: what the statements were is counted among the facts', 'src/facts.cho',
     '            if int_of(contents(w.key2)[0]) <= 3 {',
     '            if false {'),
    ('stmts: a commit names no statement', 'src/facts.cho',
     '                    il = exec.copy(contents(w.cur), 0, 32, ids, il);',
     '                    il = il;'),
    ('stmts: a commit has no effect', 'src/facts.cho',
     '                el = exec.copy(contents(w.key2), 2, nk - 2, effs, el + 3);',
     '                el = el;'),
    ("stmts: an effect's kind is a read", 'src/facts.cho',
     '                effs[el] = contents(w.key2)[1];',
     '                effs[el] = byte_of(0);'),
    ("stmts: a statement's record is not kept with the log", 'src/facts.cho',
     '                    let sk = tables.kept_key(8, st, part - 1, contents(w.lit));\n                    nw = btree.put(p, contents(w.sc), nw, contents(w.lit)[0..sk], contents(w.cur)[0..r % 1024]);',
     '                    let sk = tables.kept_key(8, st, part - 1, contents(w.lit));'),
    ("stmts: every statement's record is kept under the first's id", 'src/facts.cho',
     '                    // whose parts follow\n                    exec.copy(contents(w.cur), 0, 32, st, 0);',
     '                    // whose parts follow'),
    ("stmts: a statement's constants are kept", 'src/facts.cho',
     'contents(vw)[0..info[1]], info[2], salt, id, true);',
     'contents(vw)[0..info[1]], info[2], salt, id, false);'),
    ('stmts: a transaction has one statement, its last', 'src/facts.cho',
     '                            build.put_be(num, 0, count + 1, 4);',
     '                            build.put_be(num, 0, count, 4);'),
    ('stmts: the effects of a statement are not noted', 'src/facts.cho',
     '                        root = put(p, w, root, kl, "e");',
     '                        root = root;'),
    # a SELECT with no FROM is recorded as the `Call` of each call (docs/m3-engine.md 6dk 2; 6cn's two of `wire`, which held its being in no record, moved here)
    ('stmts: a SELECT with no FROM is not recorded', 'src/drive.cho', 'kept = keep_each(w, contents(m.ir)[0..hw[5]]) && keep_each(w, reads);', 'kept = keep_each(w, reads);'),
    ('stmts: a call with no FROM is a constant', 'src/nofrom.cho', '        if int_of(e[p]) == 4 {', '        if false {'),
    ("stmts: a writing with's commit names only its SELECT", 'src/drive.cho', 'if !keep_each(w, saved[0..sl]) || !keep_each(w, saved[sl..s2]) {', 'if !keep_each(w, saved[sl..s2]) {'),
    ("stmts: a writing with's commit names only its write", 'src/drive.cho', 'if !keep_each(w, saved[0..sl]) || !keep_each(w, saved[sl..s2]) {', 'if !keep_each(w, saved[0..sl]) {'),
    ('stmts: a transaction of any length is committed', 'src/facts.cho',
     '                    if r % 1024 != 32 || il + 32 > len(ids) {',
     '                    if r % 1024 != 32 {'),
    ("stmts: a statement of a transaction that wrote nothing is not one of its commit's", 'src/session.cho',
     '        if ss[2] >= 0 && len(key) > 0 {\n            // every statement of a transaction that ran',
     '        if ss[2] >= 0 && len(key) > 0 && exec.changes_of(w) > 0 {\n            // every statement of a transaction that ran'),
    ('stmts: a statement of its own is in no commit', 'src/session.cho',
     '                if fr >= 0 && len(key) > 0 {\n                    // a commit says what ran (6au)\n                    fr = facts.say(heap, p, w, fr);\n                }',
     ''),
    ('stmts: a commit too large for its record stops everything', 'src/session.cho',
     '            if root == exec.too_big() {\n                root = too_large(p, w, ss, branch);\n            } else {\n                exec.seq_forget(w);\n            }',
     '            exec.seq_forget(w);'),
    ('stmts: what a statement returns is not a statement', 'src/drive.cho',
     '                        if rc == 0 && !exec.stmt_add(w, ir2[0..l2]) {',
     '                        if false {'),
    ('stmts: a truncate is told as no statement', 'src/drive.cho',
     '        kept = keep_named(w, sql, contents(m.tb), contents(m.nb)[6 * top + 1], 3, 0 - 1);',
     '        kept = true;'),
    ('stmts: a truncate is told as a definition', 'src/drive.cho',
     '        kept = keep_named(w, sql, contents(m.tb), contents(m.nb)[6 * top + 1], 3, 0 - 1);',
     '        kept = keep_named(w, sql, contents(m.tb), contents(m.nb)[6 * top + 1], 4, 1);'),
    ('stmts: a renaming is told of the old name only', 'src/drive.cho',
     '        kept = keep_named(w, sql, contents(m.tb), contents(m.nb)[6 * top + 1], 4, 1) && keep_named(w, sql, contents(m.tb), contents(m.nb)[6 * top + 4], 4, 1);',
     '        kept = keep_named(w, sql, contents(m.tb), contents(m.nb)[6 * top + 1], 4, 1);'),
    ('stmts: a statement is not told at all', 'src/drive.cho', '        kept = keep_stmt(w, contents(m.ir)[0..hw[5]]);', '        kept = true;'),
    ('stmts: the statement before is told again', 'src/drive.cho', '    exec.stmts_clear(w);\n    cmsg.clear(w);\n    if !part {', '    cmsg.clear(w);\n    if !part {'),
    ('log: a commit has the number after its parent', 'src/facts.cho',
     'seq = commit.be(contents(w.cur), 0, 8) + 1;', 'seq = commit.be(contents(w.cur), 0, 8);'),
    ('log: a commit names its parent', 'src/facts.cho',
     '            np = 1;\n            exec.copy(contents(w.cur), 0, 72, head, 0);', '            exec.copy(contents(w.cur), 0, 72, head, 0);'),
    ("log: the state follows from the parent's state", 'src/facts.cho',
     'state.state(np, psts[0..32 * np], chg, st);', 'state.state(np, pids[0..32 * np], chg, st);'),
    ('log: the head keeps the state of its commit', 'src/facts.cho',
     '        exec.copy(st, 0, 32, head, 40);\n', ''),
    ('log: the head keeps the number of its commit', 'src/facts.cho',
     '        build.put_be(head, 0, seq, 8);\n', ''),
    ('log: the id is what is signed', 'src/facts.cho',
     'build.sign(seed, head[8..40], sig);', 'build.sign(seed, st, sig);'),
    ('log: the head is written whole', 'src/facts.cho',
     'nw = btree.put(p, contents(w.sc), mroot, contents(w.key)[0..hk2], head);', 'nw = btree.put(p, contents(w.sc), mroot, contents(w.key)[0..hk2], head[0..40]);'),
    ('log: the head is no table of the schema', 'src/tables.cho',
     '} else if int_of(key2[4]) == 2 || int_of(key2[4]) == 3 || int_of(key2[4]) == 4 || int_of(key2[4]) == 11 {', '} else if int_of(key2[4]) == 2 || int_of(key2[4]) == 3 || int_of(key2[4]) == 11 {'),
    ('log: the head a client is given counts one commit too few', 'src/facts.cho',
     '            n = commit.be(contents(w.cur), 0, 8) + 1;\n            exec.copy(contents(w.cur), 8, 32, ident, 0);',
     '            n = commit.be(contents(w.cur), 0, 8);\n            exec.copy(contents(w.cur), 8, 32, ident, 0);'),
    ("log: the id a client is given is the state's, not the commit's", 'src/facts.cho',
     'exec.copy(contents(w.cur), 8, 32, ident, 0);',
     'exec.copy(contents(w.cur), 40, 32, ident, 0);'),
    ('log: with no commit a client is given an id of zeros', 'src/facts.cho',
     '        if n == 0 {\n            rows[9] = byte_of(0);',
     '        if n < 0 {\n            rows[9] = byte_of(0);'),
    ("log: any call of a name that long is the head's", 'src/drive.cho',
     '        if int_of(e[3 + i]) != int_of(name[i]) {\n            return false;\n        }\n        i = i + 1;\n    }\n    let c = 3 + len(name);',
     '        if false {\n            return false;\n        }\n        i = i + 1;\n    }\n    let c = 3 + len(name);'),
    ('log: the head is given under no column names', 'src/drive.cho',
     '    if called {\n',
     '    if false {\n'),
    ("log: the archive leaves the statements' records", 'src/facts.cho',
     '    while i < info[commit.f_stmts_n()] {',
     '    while i < 0 {'),
    ('log: the archive leaves the facts', 'src/facts.cho',
     'int_of(contents(w.key2)[4]) != 6 || commit.be(contents(w.key2), 5, 8) != seq {',
     'int_of(contents(w.key2)[4]) != 6 || commit.be(contents(w.key2), 5, 8) != seq + 1 {'),
    ('log: the archive takes the facts of the commits after too', 'src/facts.cho',
     'int_of(contents(w.key2)[4]) != 6 || commit.be(contents(w.key2), 5, 8) != seq {',
     'int_of(contents(w.key2)[4]) != 6 || commit.be(contents(w.key2), 5, 8) < seq {'),
    ('log: the archive leaves the records', 'src/facts.cho',
     '    var part = 0;\n    more = true;\n    while more {\n        let rk = tables.record_key(seq, part, contents(w.key));',
     '    var part = 0;\n    more = false;\n    while more {\n        let rk = tables.record_key(seq, part, contents(w.key));'),
    ('log: a call of the archive takes out as many commits as it is asked', 'src/facts.cho',
     '    if stop > at + archive_step() {',
     '    if false {'),
    ('log: the archive does not say where the log now begins', 'src/facts.cho',
     '            build.put_be(num, 0, at, 8);\n            let fk = tables.floor_key(contents(w.key));',
     '            build.put_be(num, 0, 0, 8);\n            let fk = tables.floor_key(contents(w.key));'),
    ('log: one commit more than there are is archived', 'src/facts.cho',
     '    if upto > n {\n        return exec.archive_ahead();',
     '    if upto > n + 1 {\n        return exec.archive_ahead();'),
    ('log: the trim takes the entries of the transaction that is open too', 'src/facts.cho',
     '        build.put_be(from, 4, 9223372036854775807 - last, 8);',
     '        build.put_be(from, 4, 0, 8);'),
    ("log: the trim leaves the last transaction's entries", 'src/facts.cho',
     '        build.put_be(from, 4, 9223372036854775807 - last, 8);',
     '        build.put_be(from, 4, 9223372036854775807 - last + 1, 8);'),
    ('log: a call of the trim takes out all there is', 'src/facts.cho',
     '        while more && gone < trim_step() {',
     '        while more {'),
    ('log: the trim does not say up to where', 'src/facts.cho',
     '        if gone > 0 {\n            let num = alloc_slice[g](8, byte_of(0));',
     '        if false {\n            let num = alloc_slice[g](8, byte_of(0));'),
    ('log: the tree as of a trimmed transaction is read as it is now', 'src/facts.cho',
     '    if fr == 8 && t < commit.be(contents(w.cur), 0, 8) {\n        return exec.trimmed();',
     '    if false {\n        return exec.trimmed();'),
    ('log: the trim is a commit of what the statement before changed', 'src/facts.cho',
     "    w.rfill = 18;\n    // it changed no row: what the statement before reported is not this one's (a commit of the log is made of a statement's changes)\n    w.nchg = 0;\n    w.cfill = 0;",
     '    w.rfill = 18;'),
    ('log: a commit says no schema', 'src/facts.cho',
     '        if len(schema) == 32 {\n            exec.copy(schema, 0, 32, sch, 0);',
     '        if false {\n            exec.copy(schema, 0, 32, sch, 0);'),
    ('log: a commit says the schema it ended with, not the one it began with', 'src/session.cho',
     '        nw = schema_hash(heap, p, w, before, sh);',
     '        nw = schema_hash(heap, p, w, root, sh);'),
    ('log: a statement that defines and changes no row is no commit', 'src/session.cho',
     '            let wrote = exec.changes_of(w) > 0 || len(key) > 0 && exec.stmts_define(w);',
     '            let wrote = exec.changes_of(w) > 0;'),
    ('log: a transaction of definitions alone is no commit', 'src/session.cho',
     '        if len(key) > 0 && exec.stmts_define(w) {\n            // a definition makes the transaction one that commits to the log, rows changed or not (6bc)\n            ss[3] = 1;',
     '        if false {\n            // a definition makes the transaction one that commits to the log, rows changed or not (6bc)\n            ss[3] = 1;'),
    ('log: every statement kept is taken for a definition', 'src/exec.cho',
     '        if int_of(said[at + 4]) == 4 {\n            return true;',
     '        if int_of(said[at + 4]) >= 0 {\n            return true;'),
    ('scrub: the key of an erased row stays in the internal pages', 'src/execw.cho',
     '    let sr = btree.scrub(p, contents(w.sc), nroot, contents(w.tmp)[65536..65540 + kn]);',
     '    let sr = nroot;'),
    ("scrub: the keys of an erased row's history stay in the internal pages", 'src/execw.cho',
     '                let sw = btree.scrub(p, contents(w.sc), nw, contents(w.key2)[0..nk]);',
     '                let sw = nw;'),
    ('scrub: a key found in an internal page is left there', 'src/btree.cho', '                    if nl != kl || cmp(key[0..kl], sc[ra..ra + nl]) != 0 {', '                    if nl > kl {'),
    ('scrub: only the first internal page of the path is looked at', 'src/btree.cho', '        while level < d && done {\n            let po = level * 4096;\n            let lr = pager.read_page(p, was(sc, level), sc[po..po + 4096]);', '        while level < 1 && done {\n            let po = level * 4096;\n            let lr = pager.read_page(p, was(sc, level), sc[po..po + 4096]);'),
    ('scrub: only a bound that is all of the key is looked for, not one the key begins with', 'src/btree.cho', '                if kl <= len(key) && cmp(key[0..kl], sc[at + 1..at + 1 + kl]) == 0 {', '                if kl == len(key) && cmp(key[0..kl], sc[at + 1..at + 1 + kl]) == 0 {'),
    ('scrub: after the first bound of a page that stays the others are not looked at', 'src/btree.cho', '                at = at + 5 + kl;\n                i = i + 1;\n            }\n            level = level + 1;', '                at = at + 5 + kl;\n                i = count;\n            }\n            level = level + 1;'),
    ('scrub: purge: a page handed out is not remembered', 'src/pager.cho', '        if p.nb < born_max() {\n            contents(p.born)[id] = byte_of(1);', '        if p.nb < born_max() {\n            contents(p.born)[id] = byte_of(0);'),
    ('scrub: purge: what the base had is dead though a kept page holds it', 'src/pstore.cho', '                        } else if int_of(mk[id]) == 0 {\n                            mk[id] = byte_of(2);\n                            if ng >= gmax {', '                        } else if int_of(mk[id]) <= 1 {\n                            mk[id] = byte_of(2);\n                            if ng >= gmax {'),
    ('scrub: purge: a page born since the base is garbage though the tree names it', 'src/pstore.cho', '                        } else if int_of(mk[id]) == 0 && id != sup[0] && id != sup[17] && b != 0 {', '                        } else if int_of(mk[id]) <= 1 && id != sup[0] && id != sup[17] && b != 0 {'),
    ('scrub: purge: the catalogs the superblocks name are garbage', 'src/pstore.cho', '                        } else if int_of(mk[id]) == 0 && id != sup[0] && id != sup[17] && b != 0 {', '                        } else if int_of(mk[id]) == 0 && b != 0 {'),
    ('scrub: purge: the catalogs of the base are left', 'src/pstore.cho', '                    i = 0;\n                    while i < 2 && err == 0 {\n                        let id = pager.base_catalog(p, i);', '                    i = 0;\n                    while i < 0 && err == 0 {\n                        let id = pager.base_catalog(p, i);'),
    ('scrub: purge: one superblock naming the tree is enough', 'src/pstore.cho', '        if sup[1 + i] != roots[i] || sup[18 + i] != roots[i] || i > 0 && roots[i] != 0 {', '        if sup[1 + i] != roots[i] || i > 0 && roots[i] != 0 {'),
    ('scrub: purge: a second tree is not looked for', 'src/pstore.cho', '        if sup[1 + i] != roots[i] || sup[18 + i] != roots[i] || i > 0 && roots[i] != 0 {', '        if sup[1 + i] != roots[i] || sup[18 + i] != roots[i] {'),
    ('scrub: purge: every sweep leaves a base', 'src/pstore.cho', '            pager.rebase(p, roots[0], one_state(roots, sup), sup[0], sup[17]);', '            pager.rebase(p, roots[0], true, sup[0], sup[17]);'),
    ('scrub: purge: the tree it ended at is not the next base', 'src/pstore.cho', '        if err == 0 {\n            pager.rebase(p, roots[0], true, sup[0], sup[17]);\n        } else if err != no_base() {', '        if err != 0 && err != no_base() {'),
    ('scrub: purge: what was born and is not in the tree is left', 'src/pstore.cho', '                                mk[id] = byte_of(b + 1);\n                                gl[ng] = id;\n                                ng = ng + 1;', '                                mk[id] = byte_of(b + 1);\n                                gl[ng] = id;'),
    ('scrub: by key: the entry that finds a history entry is not under the key', 'src/exec.cho', '    let il = tables.past_key(k, kn, w.txn, contents(w.ukey));', '    let il = tables.past_key(k, 0, w.txn, contents(w.ukey));'),
    ('scrub: by key: an erase goes by the entries though the tree has no mark', 'src/execw.cho', '    if ig >= 0 {\n        w.root = nroot;\n        return 0;\n    }', '    if ig != 0 - 9999 {\n        w.root = nroot;\n        return 0;\n    }'),
    ('scrub: by key: a new tree has no mark', 'src/facts.cho', '    if nw >= 0 && t == 1 {', '    if nw >= 0 && t == 0 {'),
    ('scrub: by key: a trim that finds no history left gives no mark', 'src/facts.cho', '        if gone == 0 && root != 0 {', '        if gone < 0 && root != 0 {'),
    ('scrub: by key: a trim gives the mark while history is left', 'src/facts.cho', '        if gone == 0 && root != 0 {', '        if root != 0 {'),
    ("scrub: by key: an erase leaves the entry that found the row's history", 'src/execw.cho', '                    let xd = btree.del(p, contents(w.sc), nroot, contents(w.key2)[0..nk]);\n                    if xd < 0 {', '                    let xd = nroot;\n                    if xd < 0 {'),
    ('scrub: by key: an erase that reads all of the history leaves the entries by key', 'src/execw.cho', '                let xd = btree.del(p, contents(w.sc), nroot, contents(w.ukey)[0..xl]);', '                let xd = btree.not_found();'),
    ('scrub: by key: an erase by the entries leaves the history they name', 'src/execw.cho', '                    let hd = btree.del(p, contents(w.sc), nroot, contents(w.ukey)[0..hl]);', '                    let hd = btree.not_found();'),
    ('log: a trim leaves the entries that found what it took', 'src/facts.cho', '                var xd = btree.del(p, contents(w.sc), nw, contents(w.key)[0..xl]);', '                var xd = btree.not_found();'),
    ('scrub: before: in a file with no entries by key the past stays', 'src/execw.cho', '            if exec.same(contents(w.key2), 12, nk - 12, contents(w.tmp), 65536, 4 + kn) {', '            if false {'),
    ("scrub: before: in a file with no entries by key every key's past goes", 'src/execw.cho', '            if exec.same(contents(w.key2), 12, nk - 12, contents(w.tmp), 65536, 4 + kn) {', '            if true {'),
    ("scrub: by key: an erase goes on past the row's entries", 'src/execw.cho', '            if nk < pl || !exec.same(contents(w.key2), 0, pl, contents(w.tmp), 66000, pl) {', '            if nk < pl {'),
    ("scrub: by key: the keys of an erased row's history stay in the internal pages", 'src/execw.cho', '                        let hs = btree.scrub(p, contents(w.sc), hd, contents(w.ukey)[0..hl]);', '                        let hs = hd;'),
    ('scrub: by key: the keys of the entries by key stay in the internal pages', 'src/execw.cho', '                    let xs = btree.scrub(p, contents(w.sc), xd, contents(w.key2)[0..nk]);', '                    let xs = xd;'),
    ('scrub: a trim leaves the keys of the history it took in the internal pages', 'src/facts.cho', '                    d = btree.scrub(p, contents(w.sc), d, contents(w.key2)[0..nk]);', '                    d = d + 0;'),
    ('scrub: a trim leaves the keys of the entries by key it took in the internal pages', 'src/facts.cho', '                    xd = btree.scrub(p, contents(w.sc), xd, contents(w.key)[0..xl]);', '                    xd = xd + 0;'),
    ('log: an archive that took commits out is not a commit of the log', 'src/exec.cho', 'nl == 18 && same(said, at + 7, 18, "cancho_log_archive", 0, 18)', 'nl == 99 && same(said, at + 7, 18, "cancho_log_archive", 0, 18)'),
    ('log: a trim that took history out is not a commit of the log', 'src/exec.cho', 'nl == 19 && same(said, at + 7, 19, "cancho_history_trim", 0, 19)', 'nl == 99 && same(said, at + 7, 19, "cancho_history_trim", 0, 19)'),
    ('log: the schema a commit says it began with is the one of names alone', 'src/session.cho', 'contents(t), true);', 'contents(t), false);'),
    ("log: the schema has a column's place in the key and not its type", 'src/tables.cho', 'at = small(out, at + 1, row.col_type(def, c));', 'at = small(out, at + 1, 0);'),
    ("log: the schema has a column's type and not its place in the key", 'src/tables.cho', 'at = small(out, at + 1, row.col_pk(def, c));', 'at = small(out, at + 1, 0);'),
    ("log: the schema has a column's type and key and not what the entry marks it with", 'src/tables.cho', 'at = small(out, at + 1, int_of(ent[marks_at(ent[0..nv], c)]));', 'at = small(out, at + 1, 0);'),
    ('log: the schema says a column has a default and not which', 'src/tables.cho', "                        if da >= 0 {\n                            out[at] = byte_of('=');", "                        if da >= 9999 {\n                            out[at] = byte_of('=');"),
    ("index: a row written has no entry in its table's indexes", 'src/exec.cho', '    return indexed(p, w, nw, k, kn, v, true, old, how != 0);', '    return nw;'),
    ('index: a row removed keeps its entries', 'src/exec.cho', '    return indexed(p, w, nw, k, kn, old, false, old, true);', '    return nw;'),
    ('index: a row changed keeps the entry it had', 'src/index.cho', '            if ol > 0 {\n                let d = btree.del(p, sc, nroot, a[0..ol]);', '            if ol > 9999 {\n                let d = btree.del(p, sc, nroot, a[0..ol]);'),
    ('index: an index made on a table with rows has no entries', 'src/execd.cho', '            if xl > 0 {\n                contents(w.ixb)[0] = byte_of(xl', '            if xl > 9999 {\n                contents(w.ixb)[0] = byte_of(xl'),
    ('index: a dropped index leaves its entries', 'src/execd.cho', '    if z >= 0 && z + 5 <= g {\n        let id = commit.be(contents(w.cur), z + 1, 4);', '    if z >= 9999 && z + 5 <= g {\n        let id = commit.be(contents(w.cur), z + 1, 4);'),
    ('index: a row moved to another key leaves its entry under the old one', 'src/execw.cho', '                    if nw >= 0 && og > 32 {', '                    if nw >= 0 && og > 99999 {'),
    ('index: a row moved to another key has no entry under the new one', 'src/execw.cho', '                    if nw >= 0 && nv > 32 {', '                    if nw >= 0 && nv > 99999 {'),
    ("index: a renamed table's indexes are names again, their entries nobody's", 'src/execd.cho', '                    vl = exec.copy(contents(w.cur), tl, nv - tl, contents(w.ent), vl);', '                    vl = vl + 0;'),
    ("index: a table's indexes are not looked for when it is bound", 'src/exec.cho', '    w.nix = xn;', '    w.nix = 0;'),
    ('scrub: index: an erased row keeps its index entries', 'src/execw.cho', '            if there {\n                let d = btree.del(p, contents(w.sc), nroot, contents(w.ixa)[0..l]);', '            if false {\n                let d = btree.del(p, contents(w.sc), nroot, contents(w.ixa)[0..l]);'),
    ("scrub: index: the keys of an erased row's index entries stay in the internal pages", 'src/execw.cho', '            let s = btree.scrub(p, contents(w.sc), nroot, contents(w.ixa)[0..l]);', '            let s = nroot;'),
    ("scrub: index: what an erased row's indexes had of its earlier forms is not looked for", 'src/execw.cho', '                        nroot = unindexed(p, w, nroot, 33, hg, kn, false);', '                        nroot = nroot + 0;'),
    ("via: the past is read by the present's index", 'src/via.cho', 'if !w.quiet || w.past || w.ret >= 2', 'if !w.quiet || w.ret >= 2'),
    ('via: an index is read though a condition of the WHERE can raise', 'src/via.cho', 'if !w.quiet || w.past || w.ret >= 2', 'if w.past || w.ret >= 2'),
    ('via: an index is read though the key bounds the scan', 'src/via.cho', ' || w.nix == 0 || w.lon >= 0 || w.hin >= 0 {', ' || w.nix == 0 {'),
    ('via: any comparison with a constant is read as an equality', 'src/via.cho', 'if op == 0 && ranges == 0 || op >= 2 && op <= 5 && ranges == 1 {', 'if op >= 0 && op <= 5 && ranges == 0 || op >= 2 && op <= 5 && ranges == 1 {'),
    ('via: a partial index is read as if it had every row', 'src/via.cho', '            while j < w.nconj && int_of(contents(w.ix)[at + 4]) % 2 == 0 {', '            while j < w.nconj {'),
    ("via: any index of the table is read, whatever its first column", 'src/via.cho', '                    if cat >= 0 && exec.is_col(w, e, cat, col) {', '                    if cat >= 0 {'),
    ('via: a null constant is read as a value', 'src/via.cho', 'if exec.ev_open(w, e, vat, kinds, 0) < 0 || contents(w.ws)[b + 1] != 0 {', 'if exec.ev_open(w, e, vat, kinds, 0) < 0 {'),
    ('via: a string or a parameter is not read as the integer the column has', 'src/via.cho', '    if inty && vt == 0 {', '    if inty && vt == 99 {'),
    ('via: a parameter is not a constant', 'src/via.cho', 'if exec.ev_open(w, e, vat, kinds, 0) < 0 || contents(w.ws)[b + 1] != 0 {', 'if exec.ev(w, e, vat, kinds, 0) != 0 || contents(w.ws)[b + 1] != 0 {'),
    ('via: a text is read by the entries of its first byte', 'src/via.cho', '        contents(w.nrow)[2] = byte_of(vn);\n        exec.copy(contents(w.ar), va, vn, contents(w.nrow), 3);', '        contents(w.nrow)[2] = byte_of(1);\n        exec.copy(contents(w.ar), va, vn, contents(w.nrow), 3);'),
    ("via: the row read is the one of the entry's first bytes", 'src/via.cho', '    exec.copy(contents(w.key2), off, nk - off, contents(w.key), 4);\n    let rk = 4 + nk - off;', '    exec.copy(contents(w.key2), 5, nk - 5, contents(w.key), 4);\n    let rk = 4 + nk - 5;'),
    ("via: the row's salts are left in front of it", 'src/via.cho', '        let c = contents(w.cur)[32 + i];', '        let c = contents(w.cur)[i];'),
    ('via: an entry written with a row does not say where its key begins', 'src/index.cho', '                a[0] = byte_of(nl - len(pk));', '                a[0] = byte_of(1);'),
    ('via: an entry made with the index does not say where its key begins', 'src/execd.cho', 'contents(w.ixb)[0] = byte_of(xl - (w.klen - 4));', 'contents(w.ixb)[0] = byte_of(1);'),
    ('via: a select begins as a read of the table whatever it chose', 'src/execs.cho', '    // the rows\n    var n = 0;\n    via.start(w);', '    // the rows\n    var n = 0;\n    exec.scan_start(w);'),
    ('via: a grouped select begins as a read of the table whatever it chose', 'src/execs.cho', '    var cf = 0;\n    via.start(w);', '    var cf = 0;\n    exec.scan_start(w);'),
    ('via: a select does not look for an index', 'src/execs.cho', '    via.choose(w, e, kinds);\n    exec.no_rows(w);\n    i = 0;\n    while i < no {', '    exec.no_rows(w);\n    i = 0;\n    while i < no {'),
    ('via: a grouped select does not look for an index', 'src/execs.cho', '    via.choose(w, e, kinds);\n    exec.no_rows(w);\n    i = 0;\n    while i < ng {', '    exec.no_rows(w);\n    i = 0;\n    while i < ng {'),
    ('via: a parameter in the WHERE is taken for what can raise', 'src/via.cho', "tag == 2 && (contents(w.cx)[eval.inner_at()] == 0 || commit.be(e, p + 1, 4) < contents(w.cx)[eval.inner_at()]) ||", 'tag == 99 ||'),
    ("log: via: a table as of a commit is read by the present's index", 'src/drive.cho', '            w.past = true;\n            rc = execs.select(pg, w, view, ir2[0..l2], sc2);', '            rc = execs.select(pg, w, view, ir2[0..l2], sc2);'),
    ('unique: a null is equal to a null', 'src/index.cho', '        if int_of(r[va]) == 0 {\n            return 0;\n        }\n        i = i + 1;\n    }\n    let el = entry(ix, at, def, r, pk, a);', '        i = i + 1;\n    }\n    let el = entry(ix, at, def, r, pk, a);'),
    ('unique: two texts that begin alike are taken for one value', 'src/index.cho', '        if same_cols(ix, at, def, v[32..g], r) {\n            found = nk - off;\n        }', '        found = nk - off;'),
    ('unique: an update between texts that begin alike is not looked at', 'src/index.cho', '    return eo == en && same_cols(ix, at, def, old, new);', '    return eo == en;'),
    ('unique: a row that leaves a partial index or enters it is not looked at', 'src/index.cho', '    return eo == en && same_cols(ix, at, def, old, new);', '    return same_cols(ix, at, def, old, new);'),
    ('unique: no index is a unique one', 'src/index.cho', '    return int_of(ix[at + 4]) / 2 % 2 == 1;', '    return int_of(ix[at + 4]) / 2 % 2 == 9;'),
    ('unique: a partial unique index is read as a whole one', 'src/index.cho', '    if int_of(ix[at + 4]) % 2 == 1 {\n        let ca', '    if int_of(ix[at + 4]) == 1 {\n        let ca'),
    ("unique: the entries looked at do not end where the value's do", 'src/index.cho', '        i = 0;\n        while i < pl {\n            if int_of(o[i]) != int_of(a[i]) {\n                return 0;\n            }\n            i = i + 1;\n        }\n', ''),
    ("unique: a unique index's catalog entry is not one", 'src/index.cho', '&& z + 8 + n == len(cv) && int_of(cv[z + 5]) <= 7;', '&& z + 8 + n == len(cv) && int_of(cv[z + 5]) <= 1;'),
    ('unique: CREATE UNIQUE INDEX makes an index that is not', 'src/execd.cho', 'iflags / 4 % 2 + 2 * (iflags % 2), cond,', 'iflags / 4 % 2, cond,'),
    ('unique: an index is made over rows that are not unique', 'src/execd.cho', '            if xl > 0 && iflags % 2 == 1 {', '            if xl > 0 && iflags % 2 == 9 {'),
    ('unique: ON CONFLICT DO NOTHING raises the conflict', 'src/execw.cho', '            if dup == 1 && mode != upsert.m_skip_any() {', '            if dup == 1 {'),
    ('unique: a row left out by ON CONFLICT DO NOTHING is stored', 'src/execw.cho', '        if !skipped && dup == 0 {', '        if !skipped {'),
    ("unique: an insert's rows are looked up in the tree before the statement", 'src/execw.cho', 'dup = uniq.taken(p, w, nroot, contents(w.cur)[0..rl], contents(w.key2), kl);', 'dup = uniq.taken(p, w, root, contents(w.cur)[0..rl], contents(w.key2), kl);'),
    ('unique: an insert does not look', 'src/execw.cho', '        if !skipped && w.nix > 0 {\n            dup = uniq.taken', '        if !skipped && w.nix > 99 {\n            dup = uniq.taken'),
    ('unique: an update does not look', 'src/execw.cho', '                    if uniq.any(w) {\n                        if moved {', '                    if false {\n                        if moved {'),
    ('unique: a row that takes another key and another value in a unique index is moved', 'src/execw.cho', '                            if kp != 1 {\n                                return exec.unsupported();', '                            if kp == 99 {\n                                return exec.unsupported();'),
    ('unique: no row that takes another key keeps its values', 'src/uniq.cho', '        i = i + 1;\n    }\n    return 1;\n}', '        i = i + 1;\n    }\n    return 0;\n}'),
    ('unique: a row that takes another key is taken to keep its values without a look', 'src/uniq.cho', '            if !index.stays(contents(w.ix), at, contents(w.ctx)[64..64 + dl], old, new, eo, en) {\n                return 0;\n            }', ''),
    ('unique: a value still held when the update ends is no error', 'src/execw.cho', '    if seen != 0 && !w.orderdep {', '    if seen != 0 && false {'),
    ('unique: a holder that gives its value up later is the error all the same', 'src/uniq.cho', '    if moved && out != 0 {', '    if moved && false {'),
    ('unique: a value a row gave up earlier in the statement is free in any order', 'src/uniq.cho', '                    if h0 > 0 {\n                        w.orderdep = true;\n                    }', '                    if h0 > 99999 {\n                        w.orderdep = true;\n                    }'),
    ('unique: the holder of a value an update takes is not remembered', 'src/uniq.cho', '                    out = s;\n', '                    out = out + 0;\n'),
    ('unique: an update looks the new value up in the tree before the statement only', 'src/uniq.cho', 'let h = index.holder(p, contents(w.sc), nroot, w.tid, contents(w.ix), at, contents(w.ctx)[64..64 + dl], new, k[4..kn]', 'let h = index.holder(p, contents(w.sc), root, w.tid, contents(w.ix), at, contents(w.ctx)[64..64 + dl], new, k[4..kn]'),
    ('unique: only the first index of a table is looked at by an insert', 'src/uniq.cho', '                found = cmsg.held_several();\n            }\n        }\n        i = i + 1;', '                found = cmsg.held_several();\n            }\n        }\n        i = i + 99;'),
    ('log: unique: a unique index and one that is not are one schema', 'src/tables.cho', 'if typed && i + 5 < nv && int_of(ent[i + 5]) / 2 % 2 == 1 {', 'if typed && i + 5 < nv && int_of(ent[i + 5]) / 2 % 2 == 9 {'),
    ('neg: a minus sign over anything is a negative number as written', 'src/eval.cho', '&& int_of(e[p + 1]) == 1 && int_of(e[p + 2]) == 1 && int_of(e[p + 3]) == 1 && row.int_at(e, p + 4) >= 0;', '&& int_of(e[p + 1]) == 1;'),
    ('neg: a negative number is not a constant an indexed column is compared with', 'src/eval.cho', '|| c == 2 && neg_const(e, at);', '|| c == 99 && neg_const(e, at);'),
    ('neg: a negative number in the WHERE is taken for what can raise', 'src/via.cho', 'tag == 7 && (int_of(e[p + 1]) != 1 || eval.neg_const(e, p)) ||', 'tag == 7 && int_of(e[p + 1]) != 1 ||'),
    ('via: (6ey) a cast of a bound parameter is no constant to read an index by', 'src/via.cho', '    return eval.constant(e, at, c) || c == 2 && int_of(e[at]) == 10 && bound_param(', '    return eval.constant(e, at, c) || false && int_of(e[at]) == 10 && bound_param('),
    ('insub: (6ez) a parameter its text casts at each use is written again', 'src/pparts.cho', '                        if nk >= 1 && cast_everywhere(text, contents(sub.tb), nk, k) == s[10 + k] {',
     '                        if false {'),
    ('via: (6ey) a cast of a bound parameter in the WHERE is taken for what can raise', 'src/via.cho', ' || cast_quiet(w, e, kinds, p);', ';'),
    ('constraint: UNIQUE on a column added later is read and nothing is made', 'src/execc.cho', '            if c0 != 0 || nu >= 8 {', '            if nu >= 8 {'),
    ('constraint: any number of unique columns is taken', 'src/execc.cho', '            if c0 != 0 || nu >= 8 {', '            if c0 != 0 {'),
    ('constraint: CREATE TABLE makes no index for a unique column', 'src/execc.cho', '    nw = uniq.constraints(p, w, nw, e[4..4 + nl], nc);\n', '    nw = nw + 0;\n'),
    ("constraint: the unique columns of the table made before are this one's too", 'src/execc.cho', '    contents(w.ua)[0] = byte_of(0);\n', ''),
    ('constraint: a name longer than a name may be is taken', 'src/uniq.cho', '            if nl + 1 + cl + 4 > 63 {', '            if nl + 1 + cl + 4 > 6300 {'),
    ("constraint: a name that is taken is the constraint's all the same", 'src/uniq.cho', '        if g >= 0 || gt >= 0 || gq >= 0 {\n            return exec.unsupported();\n        }\n', ''),
    ("constraint: every unique column's index is named after the first column", 'src/uniq.cho', '        while c < col && c < nc {', '        while c < 0 && c < nc {'),
    ("constraint: its index is not marked as a constraint's", 'src/uniq.cho', 'vl = index.value(name, idn[0], 6, 0, contents(w.ub), m, contents(w.uv));', 'vl = index.value(name, idn[0], 2, 0, contents(w.ub), m, contents(w.uv));'),
    ("constraint: its index is not a unique one", 'src/uniq.cho', 'vl = index.value(name, idn[0], 6, 0, contents(w.ub), m, contents(w.uv));', 'vl = index.value(name, idn[0], 4, 0, contents(w.ub), m, contents(w.uv));'),
    ("constraint: DROP INDEX drops a constraint's index", 'src/execd.cho', 'if z >= 0 && z + 5 < g && int_of(contents(w.cur)[z + 5]) / 4 % 2 == 1 {', 'if z >= 0 && z + 5 < g && int_of(contents(w.cur)[z + 5]) / 4 % 2 == 9 {'),
    ("constraint: a constraint's index is no index of the catalog", 'src/index.cho', '&& z + 8 + n == len(cv) && int_of(cv[z + 5]) <= 7;', '&& z + 8 + n == len(cv) && int_of(cv[z + 5]) <= 3;'),
    ("constraint: UNIQUE (...) of a table is read as its key", 'src/stmt.cho', 'let id = close_list(nodes, kids, tmp, st, parse.n_cols(), mark, 0 - 2);', 'let id = close_list(nodes, kids, tmp, st, parse.n_cols(), mark, 0 - 1);'),
    ('constraint: a column written after a UNIQUE (...) is taken', 'src/execc.cho', '            if lists {\n                return exec.unsupported();\n            }\n', ''),
    ('constraint: UNIQUE (...) of a table makes nothing', 'src/execc.cho', '        if nodes[6 * un] == parse.n_cols() && nodes[6 * un + 1] == 0 - 2 {', '        if nodes[6 * un] == parse.n_cols() && nodes[6 * un + 1] == 0 - 99 {'),
    ('constraint: a column the table has not is its first', 'src/execc.cho', '                if at < 0 {\n                    exec.note(w, exec.e_no_column());\n                    at = 0;', '                if at < 0 {\n                    at = 0;'),
    ('constraint: a column twice in a UNIQUE (...) is taken', 'src/execc.cho', '                    if int_of(contents(w.ua)[uf + 1 + q]) == at && w.code == 0 {', '                    if int_of(contents(w.ua)[uf + 1 + q]) == 999 && w.code == 0 {'),
    ('constraint: the constraint after one of two columns is read from its middle', 'src/uniq.cho', '        ua = ua + 1 + m;', '        ua = ua + 2;'),
    ("constraint: every column of a UNIQUE (...) is the table's first", 'src/uniq.cho', '            contents(w.ub)[j] = byte_of(col);', '            contents(w.ub)[j] = byte_of(0);'),
    ('range: constant < column is read as column < constant', 'src/via.cho', '                        if op == 2 || op == 3 {\n                            op = op + 2;\n                        } else if op == 4 || op == 5 {\n                            op = op - 2;\n                        }\n                    }\n                    if cat >= 0 && exec.is_col(w, e, cat, col) {', '                    }\n                    if cat >= 0 && exec.is_col(w, e, cat, col) {'),
    ('range: a lower bound is not taken, and the read begins with the index', 'src/via.cho', '                            lo = part(w, e, kinds, vat, ct, id, 128);', '                            lo = 0 - 1;'),
    ('range: an upper bound is taken for a lower', 'src/via.cho', '                        if op == 0 || op == 2 || op == 3 {\n                            hi = part', '                        if op == 0 {\n                            hi = part'),
    ("range: a read with no lower bound begins at the index's nulls", 'src/via.cho', '                    contents(w.via)[132] = byte_of(1);', '                    contents(w.via)[132] = byte_of(0);'),
    ("range: a read with no upper bound ends before the index's values", 'src/via.cho', '                    contents(w.via)[4] = byte_of(1);', '                    contents(w.via)[4] = byte_of(0);'),
    ('range: any range is read by the index, however much of it', 'src/via.cho', '    if other >= 3 * m {\n        return 1;\n    }', '    if other >= 0 {\n        return 1;\n    }'),
    ('range: no range is read by the index', 'src/via.cho', '        if use == 0 {\n            w.vian = 0 - 1;', '        if use != 99 {\n            w.vian = 0 - 1;'),
    ('range: the entries before a range are not counted', 'src/via.cho', '    if other >= 0 && other < 3 * m {', '    if other >= 0 && other < 0 {'),
    ('range: the entries of the range are counted again as those before it', 'src/via.cho', '        if c > 0 || strict && c == 0 {', '        if c > 0 {'),
    ('range: the entries after a range are not counted', 'src/via.cho', '    var other = count(p, w, root, 0, 4, false, 3 * m);', '    var other = count(p, w, root, 0, w.vian, false, 3 * m);'),
    ('range: the read does not end at the upper bound', 'src/via.cho', '    } else if beside(w, nk, 0, w.vian) > 0 {\n        return 0 - 1;\n    }', '    }'),
    ('range: a range is taken before an equality', 'src/via.cho', 'if op == 0 && ranges == 0 || op >= 2 && op <= 5 && ranges == 1 {', 'if op == 0 && ranges == 0 || op >= 2 && op <= 5 && ranges <= 1 {'),
    ('range: whether the range is worth it is asked at every row', 'src/via.cho', '        contents(w.via)[511] = byte_of(0);\n        let use = worth(p, w, root);', '        let use = worth(p, w, root);'),
    ('range: an entry before a bound is taken to be after it', 'src/via.cho', '        if d < 0 {\n            return 0 - 1;\n        }\n        i = i + 1;', '        i = i + 1;'),
    ('order: ascending, the nulls are read first', 'src/via.cho', '            contents(w.via)[4] = byte_of(1 - dir);\n            contents(w.via)[132] = byte_of(1 - dir);', '            contents(w.via)[4] = byte_of(dir);\n            contents(w.via)[132] = byte_of(dir);'),
    ('order: the read ends with its first part: no nulls after the values, no values after the nulls', 'src/via.cho', "    if r == 0 - 1 && how != 0 && int_of(contents(w.via)[509]) == 0 {", "    if r == 0 - 1 && how == 99 && int_of(contents(w.via)[509]) == 0 {"),
    ('order: the read does not end when it has the rows of the LIMIT', 'src/via.cho', '    if how != 0 {\n        w.viar = w.viar - 1;\n    }', ''),
    ('order: the OFFSET is not among the rows to read', 'src/execs.cho', '        if offset > 0 {\n            need = limit + offset;\n        }', ''),
    ('order: any number of rows is read one by one', 'src/execs.cho', '        if calm && need <= 1024 {', '        if calm {'),
    ('order: an item that can raise does not keep the read from ending early', 'src/execs.cho', '        if calm && need <= 1024 {', '        if need <= 1024 {'),
    ('order: a WHERE does not keep the index from giving the first rows', 'src/execs.cho', '    if wpos == 0 && !distinct && w.ntab == 1 && no == 1 && limit >= 0 {', '    if !distinct && w.ntab == 1 && no == 1 && limit >= 0 {'),
    ('order: DISTINCT rows are the first rows of the index', 'src/execs.cho', '    if wpos == 0 && !distinct && w.ntab == 1 && no == 1 && limit >= 0 {', '    if wpos == 0 && w.ntab == 1 && no == 1 && limit >= 0 {'),
    ('order: the first of several ORDER BY items is the order', 'src/execs.cho', '    if wpos == 0 && !distinct && w.ntab == 1 && no == 1 && limit >= 0 {', '    if wpos == 0 && !distinct && w.ntab == 1 && no >= 1 && limit >= 0 {'),
    ('order: with no LIMIT no row is read', 'src/execs.cho', '    if wpos == 0 && !distinct && w.ntab == 1 && no == 1 && limit >= 0 {', '    if wpos == 0 && !distinct && w.ntab == 1 && no == 1 {'),
    ('order: a text column is read in the order of its entries', 'src/via.cho', 'if int_of(contents(w.ix)[at + 4]) % 2 == 0 && ct != row.t_text() && ct != row.t_bool() && ct != row.t_bytea() && exec.is_col(w, e, oa, col) {', 'if int_of(contents(w.ix)[at + 4]) % 2 == 0 && ct != row.t_bool() && ct != row.t_bytea() && exec.is_col(w, e, oa, col) {'),
    ('order: a partial index gives the first rows', 'src/via.cho', 'if int_of(contents(w.ix)[at + 4]) % 2 == 0 && ct != row.t_text() && ct != row.t_bool() && ct != row.t_bytea() && exec.is_col(w, e, oa, col) {', 'if ct != row.t_text() && ct != row.t_bool() && ct != row.t_bytea() && exec.is_col(w, e, oa, col) {'),
    ("order: any index of the table gives the order, whatever its column", 'src/via.cho', 'if int_of(contents(w.ix)[at + 4]) % 2 == 0 && ct != row.t_text() && ct != row.t_bool() && ct != row.t_bytea() && exec.is_col(w, e, oa, col) {', 'if int_of(contents(w.ix)[at + 4]) % 2 == 0 && ct != row.t_text() && ct != row.t_bool() && ct != row.t_bytea() {'),
    ('order: an expression is taken for the column it begins with', 'src/via.cho', ' || w.nix == 0 || int_of(e[oa]) != 0 || dir != 0 && dir != 1 {', ' || w.nix == 0 || dir != 0 && dir != 1 {'),
    ("order: the past is read by the present's index", 'src/via.cho', '    if w.vian >= 0 || w.past || w.ret >= 2 || w.nix == 0 || int_of(e[oa]) != 0', '    if w.vian >= 0 || w.ret >= 2 || w.nix == 0 || int_of(e[oa]) != 0'),
    ('order: descending, the values are read forwards from after them', 'src/via.cho', '            contents(w.via)[508] = byte_of(1);\n', ''),
    ("order: descending, the values are read from before them", 'src/via.cho', '            contents(w.via)[260] = byte_of(2);', '            contents(w.via)[260] = byte_of(1);'),
    ('order: descending, the read does not end at the least value', 'src/via.cho', '        if beside(w, nk, 128, w.vial) < 0 {\n            return 0 - 1;\n        }', '        if beside(w, nk, 128, w.vial) < 0 - 9 {\n            return 0 - 1;\n        }'),
    ('order: descending, the same entry is read again and again', 'src/via.cho', '    exec.copy(contents(w.key2), 0, nk, contents(w.via), 256);\n    w.viak = nk;\n    return r;', '    return r;'),
    ('time: a year that divides by 100 is a leap year', 'src/time.cho', '        if y % 4 == 0 && (y % 100 != 0 || y % 400 == 0) {', '        if y % 4 == 0 {'),
    ('time: April has 31 days', 'src/time.cho', '    if m == 4 || m == 6 || m == 9 || m == 11 {', '    if m == 6 || m == 9 || m == 11 {'),
    ('time: an offset to the west is read as one to the east', 'src/time.cho', '            if west {\n                off = 0 - off;\n            }\n', ''),
    ('time: an offset moves a moment the wrong way', 'src/time.cho', '        v = v - off;', '        v = v + off;'),
    ('time: an offset moves a time of no zone', 'src/time.cho', '    if tz {\n        v = v - off;', '    if true {\n        v = v - off;'),
    ('time: a fraction of fewer than six digits is that many microseconds', 'src/time.cho', '                while places < 6 {\n                    us = us * 10;\n                    places = places + 1;\n                }\n', ''),
    ('time: an hour of 24 and a second of 60 are read', 'src/time.cho', '    if h == 24 || sec == 60 {\n        return unread();\n    }\n', ''),
    ('time: a month of 13 is read', 'src/time.cho', '    if mo < 1 || mo > 12 || d < 1', '    if mo < 1 || mo > 13 || d < 1'),
    ('time: a day past the end of its month is read', 'src/time.cho', ' || d < 1 || d > days_in(y, mo) || h > 24', ' || d < 1 || d > 31 || h > 24'),
    ('time: an offset of any number of hours is read', 'src/time.cho', '            if oh < 0 || om < 0 || oh > 15 || om > 59 {', '            if oh < 0 || om < 0 || oh > 99 || om > 59 {'),
    ('time: seven digits of a fraction are read', 'src/time.cho', '                if places < 1 || places > 6 {', '                if places < 1 || places > 7 {'),
    ('time: what follows a time is not looked at', 'src/time.cho', '        if at != end {\n            return unread();\n        }\n', ''),
    ('time: the year 0 is read', 'src/time.cho', '    if y < 1 {\n        return unread();\n    }\n', ''),
    ('time: a moment an offset puts outside the years held is read', 'src/time.cho', '        if v < 0 || v >= end_days() * day_us() {\n            return unread();\n        }\n', ''),
    ('time: every day is counted from a day later', 'src/time.cho', '    return era * 146097 + doe - 306;', '    return era * 146097 + doe - 305;'),
    ('time: the trailing zeros of a fraction are written', 'src/time.cho', '        while us % 10 == 0 {', '        while us % 10 == 99 {'),
    ('time: jsonb has a space where it has a T', 'src/time.cho', "    if json {\n        at = put(out, at, 'T');", "    if !json {\n        at = put(out, at, 'T');"),
    ("time: jsonb's zone is written as the text's", 'src/time.cho', "        if json {\n            at = put(out, at, ':');", "        if false {\n            at = put(out, at, ':');"),
    ('time: January and February are of the year before', 'src/time.cho', '        m = mp - 9;\n        y = y + 1;', '        m = mp - 9;'),
    ('time: a time of no zone is written with one', 'src/time.cho', "    if tz {\n        at = put(out, at, '+');", "    if true {\n        at = put(out, at, '+');"),
    ('time: a time before the year 1 is written', 'src/time.cho', '    if abs < 0 || abs >= end_days() * day_us() {\n        return 0 - 1;\n    }\n    let days', '    if abs >= end_days() * day_us() {\n        return 0 - 1;\n    }\n    let days'),
    ('times: a text with a field out of range is an integer out of range', 'src/eval.cho', '                return set(ws, v, to, 2, 21, 0, 0);', '                return set(ws, v, to, 2, 3, 0, 0);'),
    ('times: a time of no zone and a moment are not compared', 'src/eval.cho', '    if is_time(tx) && is_time(ty) {\n        // a time of no zone beside a moment: read as that moment in UTC\n        return 8;\n    }\n', ''),
    ('times: two times are compared as texts', 'src/eval.cho', '    if is_int(t) || t == 2 || is_time(t) {', '    if is_int(t) || t == 2 {'),
    ('times: arithmetic on a time or an interval has no operator', 'src/eval.cho', 'if is_time(tx) || is_time(ty) || tx == 15 || ty == 15 {', 'if false {'),
    ('times: a moment is not stored in a column of no zone', 'src/eval.cho', '|| is_int(from) && is_int(to) || is_time(from) && is_time(to) || to == 3 || from == 17', '|| is_int(from) && is_int(to) || to == 3 || from == 17'),
    ('times: a moment cast to text has no zone, and a time of no zone has one', 'src/eval.cho', '        let end = time.format(a, from == 8, false, ar, start);', '        let end = time.format(a, from == 7, false, ar, start);'),
    ('times: a text read as a time of no zone is moved by its offset', 'src/eval.cho', '            let rc = time.parse(ar, a, b, to == 8, ws[v + 3..v + 4]);', '            let rc = time.parse(ar, a, b, to == 7, ws[v + 3..v + 4]);'),
    ('times: a CASE of the two types is a mismatch', 'src/eval.cho', '                } else if is_time(t) && is_time(bt) && t != bt {\n                    return unsupported();\n', '                } else if false {\n                    return unsupported();\n'),
    ('times: a COALESCE of the two types is a mismatch', 'src/eval.cho', '                } else if is_time(t) && is_time(mt) && t != mt {\n                    return unsupported();\n', '                } else if false {\n                    return unsupported();\n'),
    ('times: timestamp names the type of moments', 'src/eval.cho', '    if name_is(e, at, n, "timestamp") {\n        return 7;', '    if name_is(e, at, n, "timestamp") {\n        return 8;'),
    ("times: the row's image writes a moment with no zone", 'src/row.cho', 'ty == 8, true, out, w), \'"\');', 'ty == 7, true, out, w), \'"\');'),
    ('times: a client is told a moment is a time of no zone', 'src/answer.cho', '    if ty == row.t_ts() {\n        return 1114;', '    if ty == row.t_ts() {\n        return 1184;'),
    ('times: a client is sent a moment with no zone', 'src/answer.cho', 'ty == row.t_tstz(), false, out, oat);', 'ty == row.t_ts(), false, out, oat);'),
    ('times: a field out of range has no SQLSTATE of its own', 'src/codes.cho', '    if code == 20 {\n        return "22008";\n    }\n', ''),
    ('times: the least and the greatest of times are not computed', 'src/execs.cho', '|| ty == 3 || row.is_time(ty)) {', '|| ty == 3) {'),
    ('times: an index is not read by a time', 'src/via.cho', '    if inty && (vt == 1 || vt == 5 || vt == 6 || row.is_time(vt)) {', '    if inty && (vt == 1 || vt == 5 || vt == 6) {'),
    ('times: a column of moments is made one of no zone', 'src/execc.cho', '        } else if code == 10 {\n            ty = row.t_tstz();', '        } else if code == 10 {\n            ty = row.t_ts();'),
    ('now: with no clock now() is the year 2000', 'src/eval.cho', ' && len(cx) > now_at() + 1 && cx[now_at() + 1] == 1 {', ' && len(cx) > now_at() + 1 {'),
    ('now: now() is a time of no zone', 'src/eval.cho', '        set(ws, out, 8, 0, cx[now_at()], 0, 0);', '        set(ws, out, 7, 0, cx[now_at()], 0, 0);'),
    ('now: a row takes its default now() with no clock to say it', 'src/execw.cho', '                        if !exec.clock_set(w) || ra + 9 > exec.max_stored_row() {', '                        if ra + 9 > exec.max_stored_row() {'),
    ('now: a column that is no time takes DEFAULT now()', 'src/execc.cho', '            if !row.is_time(ty) || c0 != 0 {\n                return exec.unsupported();\n            }\n            marks = marks + 16;', '            if c0 != 0 {\n                return exec.unsupported();\n            }\n            marks = marks + 16;'),
    ('now: a column added to a table takes DEFAULT now(), and its rows nothing', 'src/execc.cho', '            if !row.is_time(ty) || c0 != 0 {\n                return exec.unsupported();\n            }\n            marks = marks + 16;', '            if !row.is_time(ty) {\n                return exec.unsupported();\n            }\n            marks = marks + 16;'),
    ('now: DEFAULT now() is no default', 'src/execc.cho', '            marks = marks + 16;\n            literal = false;', '            literal = false;'),
    ('now: an entry with a column of DEFAULT now() is not one', 'src/tables.cho', '        if m / 16 % 2 == 1 && m / 2 % 2 == 1 ||', '        if m / 16 % 2 == 1 ||'),
    ('pgcat: an entry with a serial is not one', 'src/tables.cho', ' || decl > 0 && m / 8 % 2 == 0 {', ' || decl == 1 || decl > 0 && m / 8 % 2 == 0 {'),
    ('pgcat: an entry with generated by default is not one', 'src/tables.cho', ' || decl > 0 && m / 8 % 2 == 0 {', ' || decl == 3 || decl > 0 && m / 8 % 2 == 0 {'),
    ('pgcat: an entry with an identity declared is not one', 'src/tables.cho', ' || decl > 0 && m / 8 % 2 == 0 {', ' || decl > 0 {'),
    ('pgcat: a serial is read as declared always', 'src/tables.cho', '    return int_of(ent[marks_at(ent, i)]) / 64;', '    return int_of(ent[marks_at(ent, i)]) / 64 * 2;'),
    ('pgcat: generated by default is not read', 'src/tables.cho', '    return int_of(ent[marks_at(ent, i)]) / 64;', '    return int_of(ent[marks_at(ent, i)]) / 64 % 3;'),
    ('pgcat: generated by default has no attidentity', 'src/pgdesc.cho', '    } else if decl == 3 {\n        ia = "d";', '    } else if false {\n        ia = "d";'),
    ('pgcat: generated always is not read', 'src/tables.cho', '    return int_of(ent[marks_at(ent, i)]) / 64;', '    return int_of(ent[marks_at(ent, i)]) / 64 % 2;'),
    ('pgcat: a serial is not marked as declared so', 'src/stmt.cho', '        flags = 32 + 256;', '        flags = 32;'),
    ('pgcat: a serial is kept as declared always', 'src/execc.cho', '                marks = marks + 8 + 64;', '                marks = marks + 8 + 128;'),
    ("pgcat: generated always has no attidentity", 'src/pgdesc.cho', '        ia = "a";', '        ia = "";'),
    ("pgcat: generated always has a default", 'src/pgdesc.cho', 'notnull, hasdef || decl == 1, ia, gl);', 'notnull, hasdef || decl > 0, ia, gl);'),
    ("pgcat: generated by default has a default", 'src/pgdesc.cho', 'notnull, hasdef || decl == 1, ia, gl);', 'notnull, hasdef || decl % 2 == 1, ia, gl);'),
    ("pgcat: a serial's default is not known", 'src/pgdesc.cho', '    } else if decl == 1 {\n        region g {', '    } else if false {\n        region g {'),
    ("pgcat: a serial's sequence is not quoted", 'src/pgdesc.cho', '            ql = pgexpr.ident(q, 0, nm[1..l]);', '            ql = exec.copy(nm, 1, l - 1, q, 0);'),
    ('now: any call is a default, and is now()', 'src/stmt.cho', ' && nodes[6 * root + 3] == 0 && parse.word_is(sql, parse.tstart(toks, nodes[6 * root + 1]), parse.tlen(toks, nodes[6 * root + 1]), "now") {', ' && nodes[6 * root + 3] == 0 {'),
    ('via: an UPDATE does not look for an index', 'src/execw.cho', '    // the rows are found as a SELECT finds them: by an index, if the WHERE has a value or a small range of one (6bo)\n    via.choose(w, e, kinds);\n', ''),
    ('via: a DELETE does not look for an index', 'src/execw.cho', '    via.choose(w, e, kinds);\n    if w.code != 0 {\n        return exec.verdict(w);\n    }\n    var nroot = root;', '    if w.code != 0 {\n        return exec.verdict(w);\n    }\n    var nroot = root;'),
    ('via: an UPDATE reads the table whatever it chose', 'src/execw.cho', '        let rl = via.next(p, w, root);\n        if rl == 0 - 1 {\n            more = false;\n        } else if rl < 0 {\n            return rl;\n        } else {\n            let pass = exec.passes(w, e, kinds, wpos);\n            if pass < 0 {\n                return pass;\n            }\n            if pass == 1 {\n                w.count = w.count + 1;', '        let rl = exec.scan_next(p, w, root);\n        if rl == 0 - 1 {\n            more = false;\n        } else if rl < 0 {\n            return rl;\n        } else {\n            let pass = exec.passes(w, e, kinds, wpos);\n            if pass < 0 {\n                return pass;\n            }\n            if pass == 1 {\n                w.count = w.count + 1;'),
    ('via: a DELETE reads the table whatever it chose', 'src/execw.cho', '        let rl = via.next(p, w, root);\n        if rl == 0 - 1 {\n            more = false;\n        } else if rl < 0 {\n            return rl;\n        } else {\n            let pass = exec.passes(w, e, kinds, wpos);\n            if pass < 0 {\n                return pass;\n            }\n            if pass == 1 {\n                let kl = w.klen;', '        let rl = exec.scan_next(p, w, root);\n        if rl == 0 - 1 {\n            more = false;\n        } else if rl < 0 {\n            return rl;\n        } else {\n            let pass = exec.passes(w, e, kinds, wpos);\n            if pass < 0 {\n                return pass;\n            }\n            if pass == 1 {\n                let kl = w.klen;'),
    ('log: a table as of a commit is read as it is now', 'src/drive.cho',
     '        } else if kind == 6 && view > 0 {',
     '        } else if kind == 6 && view < 0 {'),
    ('log: a table as of a commit is read as of the transaction after it', 'src/drive.cho',
     '                view = facts.as_of(pg, w, root, view);',
     '                view = facts.as_of(pg, w, root, view + 1);'),
    ('log: one table as it was is read beside one as it is, on the tree as it was', 'src/drive.cho',
     '    if !same || with != tables {',
     '    if !same {'),
    ('log: two commits in a statement are read as of the first', 'src/drive.cho',
     '                    same = int_of(sql[parse.tstart(contents(m.tb), tok) + i]) == int_of(sql[parse.tstart(contents(m.tb), first) + i]);',
     '                    same = i < 64;'),
    ("log: the tree a statement read the past on becomes the branch's", 'src/drive.cho',
     "        // the tree read is not the branch's: the statement leaves the branch as it found it\n        w.root = root;",
     "        // the tree read is not the branch's: the statement leaves the branch as it found it"),
    ('log: a commit does not say which transaction it was', 'src/facts.cho',
     '        build.put_be(sig, 0, txn, 8);\n        let ak = tables.asof_key(head[8..40], contents(w.key));',
     '        build.put_be(sig, 0, 0, 8);\n        let ak = tables.asof_key(head[8..40], contents(w.key));'),
    ('log: the archive leaves which transaction a commit was', 'src/facts.cho',
     '        let ak = tables.asof_key(ident, contents(w.key));\n        let d = btree.del(',
     '        let ak = tables.asof_key(rec[0..32], contents(w.key));\n        let d = btree.del('),
    ('log: the statement run on the past still names the tables with their commit', 'src/lower.cho',
     '    if mode > 0 {\n        sc[7] = mode;\n    }',
     '    if mode > 1 {\n        sc[7] = mode;\n    }'),
    ('large: values up to 1,024 bytes stay in the row', 'src/large.cho',
     'pub fn threshold() -> [] int {\n    return 512;',
     'pub fn threshold() -> [] int {\n    return 1024;'),
    ('large: a part is 1,024 bytes', 'src/large.cho',
     'pub fn part_size() -> [] int {\n    return 768;',
     'pub fn part_size() -> [] int {\n    return 1024;'),
    ('large: the last part runs past the value', 'src/large.cho',
     '            if e > at + n {\n                e = at + n;\n            }\n            let kl = part_key(id, k, key);',
     '            if e > at + n + 2 {\n                e = at + n + 2;\n            }\n            let kl = part_key(id, k, key);'),
    ('large: a part is read for the one before it', 'src/large.cho',
     '            let kl = part_key(id, k, key);\n            let r = btree.get(p, sc, root, key[0..kl], v);',
     '            let kl = part_key(id, k / 2, key);\n            let r = btree.get(p, sc, root, key[0..kl], v);'),
    ('large: a text has as many characters as bytes', 'src/large.cho',
     '    var c = n;\n    if tag == 3 {\n        c = chars(src, at, n);\n    }',
     '    var c = n;'),
    ('large: the counter does not move', 'src/large.cho',
     '            build.put_be(v, 0, id + 1, 8);',
     '            build.put_be(v, 0, id, 8);'),
    ('large: the counter is not read', 'src/large.cho',
     '        if r == 8 {\n            id = commit.be(v, 0, 8);',
     '        if false {\n            id = commit.be(v, 0, 8);'),
    ('large: a staged value is stored as it is', 'src/large.cho',
     '        } else if row.is_staged(tag) {\n            let vn = ref_bytes(r, at);',
     '        } else if false {\n            let vn = ref_bytes(r, at);'),
    ('large: a reference is read from the staging', 'src/large.cho',
     '                if row.is_ref(tag) {\n                    w = read_parts(',
     '                if false {\n                    w = read_parts('),
    ('large: a staged value is read from the tree', 'src/large.cho',
     '                if row.is_ref(tag) {\n                    w = read_parts(',
     '                if row.is_ref(tag) || row.is_staged(tag) {\n                    w = read_parts('),
    ('large: a row is bound as it is stored', 'src/large.cho',
     '        } else if row.is_ref(tag) || row.is_staged(tag) {\n            let vn = ref_bytes(r, at);\n            if vn > max_value() {\n                w = btree.err_bad();\n            } else if w + 3 + vn > len(out) {',
     '        } else if false {\n            let vn = ref_bytes(r, at);\n            if vn > max_value() {\n                w = btree.err_bad();\n            } else if w + 3 + vn > len(out) {'),
    ('large: a detached value keeps its reference', 'src/large.cho',
     '                    w = put_ref(out, w, tag + 2, vn, ref_chars(r, at), from);',
     '                    w = put_ref(out, w, tag, vn, ref_chars(r, at), ref_id(r, at));'),
    ('large: a value set to what it was is written again', 'src/largex.cho',
     '        if va >= 0 && exec.same(contents(w.ctx), s + va + 3, l - 3, src, from + 3, l - 3) {',
     '        if false {'),
    ('large: a row moved to another key keeps its ids', 'src/execw.cho',
     '                            let dn = largex.detach(p, w, root, contents(w.nrow)[0..ra], contents(w.tmp)[126976..131072]);',
     '                            let dn = exec.copy(contents(w.nrow), 0, ra, contents(w.tmp), 126976) - 126976;'),
    ('large: an image is of the values the tree before the statement does not hold', 'src/exec.cho',
     '        ol = large.resolve(p, contents(w.sc), w.lroot, contents(w.big), old, contents(w.lx)[0..m]);',
     '        ol = large.resolve(p, contents(w.sc), 0, contents(w.big), old, contents(w.lx)[0..m]);'),
    ('large: a version let go is not noted', 'src/exec.cho',
     "        // the key's first record in this transaction is there: what it holds now is let go with no record (docs/m3-engine.md 6dh)\n        return lose(p, w, root, k, kn);",
     "        // the key's first record in this transaction is there: what it holds now is let go with no record (docs/m3-engine.md 6dh)\n        return root;"),
    ('large: a version names no value', 'src/exec.cho',
     '        if row.is_ref(int_of(v[at])) {\n            let f = contents(w.lin)[1];',
     '        if false {\n            let f = contents(w.lin)[1];'),
    ('large: a trimmed version is not noted', 'src/facts.cho',
     '                if r % 1024 > 33 && int_of(contents(w.cur)[0]) == 1 {\n                    let lr = exec.lose_row(',
     '                if false {\n                    let lr = exec.lose_row('),
    ('large: an erased row is not noted', 'src/execw.cho',
     '        let lr = exec.lose_row(w, contents(w.tmp)[65536..65540 + kn], 4 + kn, contents(w.full)[0..g0], 32);',
     '        let lr = 0;'),
    ("large: an erased row's past is not noted", 'src/execw.cho',
     '                        let lr = exec.lose_row(w, contents(w.tmp)[65536..65540 + kn], 4 + kn, contents(w.full)[0..hg], 33);',
     '                        let lr = 0;'),
    ('large: a value the row names is taken out', 'src/largex.cho',
     '        if r >= 32 && names(v[0..r], 32, id) {\n            out = 1;',
     '        if false {\n            out = 1;'),
    ('large: the past is not asked whether it names a value', 'src/largex.cho',
     '        var more = out == 0;\n        while more {\n            let e = btree.next_after(p, contents(w.sc), root, at[0..kl], false, next, v);',
     '        var more = false;\n        while more {\n            let e = btree.next_after(p, contents(w.sc), root, at[0..kl], false, next, v);'),
    ('large: the parts are not taken out', 'src/largex.cho',
     '                let d = large.drop_parts(p, contents(w.sc), out, id, n);',
     '                let d = large.drop_parts(p, contents(w.sc), out, id, 0);'),
    ('large: nothing is settled after a statement', 'src/drive.cho',
     '    let st = largex.settle(pg, w, exec.root_of(w));',
     '    let st = exec.root_of(w);'),
    ('large: a large value is put in an index', 'src/row.cho',
     '    if tag > 4 {\n        // a large value is not in an index (6dh): the row is too big for it\n        return 0 - 1;\n    }',
     ''),
    # intervals, at time zone and to_char (docs/m3-engine.md 6di): judged by their part of tests/engine_check.py (ENGINE_CHECK_ONLY=interval, below)
    ('interval: a unit given twice is taken', 'src/interval.cho', '        if shares(fmask, tmask) {', '        if false {'),
    ('interval: ago negates nothing', 'src/interval.cho', '    if ago {\n        if usec == i64min()', '    if false {\n        if usec == i64min()'),
    ('interval: a week is a day', 'src/interval.cho', '                        days = v * 7;', '                        days = v;'),
    ("interval: a time's sign is dropped", 'src/interval.cho', '            if items[i + 5] == 2 {\n                t = 0 - t;', '            if false {\n                t = 0 - t;'),
    ('interval: a minute of 60 is taken', 'src/interval.cho', '                if mi > 59 || sec > 60 {', '                if mi > 60 || sec > 60 {'),
    ('interval: months past 32 bits are taken', 'src/interval.cho', '    if !fits32(months) {\n        return e_range();', '    if false {\n        return e_range();'),
    ('interval: a number past 64 bits is a value', 'src/interval.cho', '            if items[i + 4] == 1 {\n                return e_field();', '            if false {\n                return e_field();'),
    ("interval: a negative fraction of seconds is positive", 'src/interval.cho', "                    if c == '-' {\n                        frac = 0 - frac;", "                    if false {\n                        frac = 0 - frac;"),
    ('interval: a word that is no unit is no error', 'src/interval.cho', '        if kind == 3 {\n            return e_format();', '        if false {\n            return e_format();'),
    ('interval: a text of no field is an interval of nothing', 'src/interval.cho', '    if count == 0 {\n        return e_format();', '    if false {\n        return e_format();'),
    ('interval: hours are minutes', 'src/interval.cho', '                    scale = 3600000000;', '                    scale = 60000000;'),
    ('interval: milliseconds are microseconds', 'src/interval.cho', '                    scale = 1000;', '                    scale = 1;'),
    ('interval: a part after a negative one has no plus', 'src/interval.cho', '    if st[1] == 1 && v > 0 {', '    if false {'),
    ('interval: minus one is singular', 'src/interval.cho', "    if v != 1 {\n        at = put(out, at, 's');", "    if v > 1 {\n        at = put(out, at, 's');"),
    ("interval: a fraction keeps its trailing zeros", 'src/interval.cho', '            while f % 10 == 0 {', '            while false {'),
    ('interval: a year is ten months', 'src/interval.cho', '    var at = part(out, at0, months / 12, "year", st);\n    at = part(out, at, months % 12, "mon", st);',
     '    var at = part(out, at0, months / 10, "year", st);\n    at = part(out, at, months % 10, "mon", st);'),
    ('interval: an empty interval is written as nothing', 'src/interval.cho', '    if st[0] == 1 || hour != 0', '    if hour != 0'),
    ('interval: a month is 31 days, on one side', 'src/interval.cho', '    let da = days_of(ba) + 30 * months_of(ba) + qa;', '    let da = days_of(ba) + 31 * months_of(ba) + qa;'),
    ('interval: a negative time is not carried to a day before', 'src/interval.cho', '    if ra < 0 {\n        qa = qa - 1;', '    if false {\n        qa = qa - 1;'),
    ("interval: the day is not cut to the month's last", 'src/interval.cho', '        if d > days_in(year, mon) {\n            d = days_in(year, mon);', '        if false {\n            d = days_in(year, mon);'),
    ('interval: every year is a leap year', 'src/interval.cho', '    return y % 4 == 0 && (y % 100 != 0 || y % 400 == 0);', '    return true;'),
    ('interval: months past December stay in the year', 'src/interval.cho', '            year = year + (mon - 1) / 12;', '            year = year + 0;'),
    ('interval: months before January stay in the year', 'src/interval.cho', '            year = year + mon / 12 - 1;', '            year = year + mon / 12;'),
    ("interval: a year past PostgreSQL's is refused, not its error", 'src/interval.cho', '        if year >= 294277 || year < 0 - 4713 {\n            return e_range();', '        if year >= 294277 || year < 0 - 4713 {\n            return unread();'),
    ("interval: a day past PostgreSQL's is refused, not its error", 'src/interval.cho', '        if nd >= pg_end() {\n            return e_range();', '        if nd >= pg_end() {\n            return unread();'),
    ("interval: a time before PostgreSQL's first is not its error", 'src/interval.cho', '    if !ok || r < pg_first() * day_us() || r >= pg_end() * day_us() {', '    if !ok {'),
    ('interval: a time minus months adds them', 'src/interval.cho', '            if m != i32min() {\n                m = 0 - m;', '            if false {\n                m = 0 - m;'),
    ('interval: a difference of times is all microseconds', 'src/interval.cho', '        return set(ws, out, 15, 0, diff - whole * day_us(), pack(0, whole), all_const);', '        return set(ws, out, 15, 0, diff, pack(0, 0), all_const);'),
    ('interval: an interval minus an interval adds it', 'src/interval.cho', '        if op == 9 {\n            sign = 0 - 1;', '        if op == 9 {\n            sign = 1;'),
    ('interval: a product multiplies the months alone', 'src/interval.cho', '    r[1] = d * n;', '    r[1] = d;'),
    ('interval: a product past 2^53 is taken', 'src/interval.cho', '    if u > exact() || u < 0 - exact() || u != 0 && abs(n) > exact() / abs(u) {', '    if false {'),
    ('interval: a division that leaves a remainder is answered', 'src/interval.cho', '        } else if m % n != 0 || d % n != 0 || u % n != 0 || ', '        } else if '),
    ('interval: a division by zero is refused', 'src/interval.cho', '            rc = e_zero();', '            return unread();'),
    ('interval: a literal beside a time is not refused', 'src/interval.cho', '    if tx == 0 || ty == 0 {\n        // a literal of no type', '    if false {\n        // a literal of no type'),
    ('interval: an interval plus a time has no operator', 'src/interval.cho', '    } else if op == 8 && tx == 15 && is_time(ty) {\n        t = ty;', '    } else if false {\n        t = ty;'),
    ('interval: minus an interval is the interval', 'src/interval.cho', '    return set(ws, out, 15, 0, 0 - u, pack(0 - m, 0 - d), all_const);', '    return set(ws, out, 15, 0, u, pack(m, d), all_const);'),
    ("tochar: a day's name is the next day's", 'src/interval.cho', '    out[7] = wd;', '    out[7] = (wd + 1) % 7;'),
    ('tochar: the day of the year starts at 0', 'src/interval.cho', '    out[8] = days - day_number(y, 1, 1) + 1;', '    out[8] = days - day_number(y, 1, 1);'),
    ('tochar: HH12 at midnight is 0', 'src/tochar.cho', '            if v == 0 {\n                v = 12;', '            if false {\n                v = 12;'),
    ('tochar: noon is AM', 'src/tochar.cho', '        let pm = tm[3] >= 12;', '        let pm = tm[3] > 12;'),
    ('tochar: a month is not padded', 'src/tochar.cho', '        var pad = 9;\n        if fm || id >= 33 {', '        var pad = 0;\n        if fm || id >= 33 {'),
    ('tochar: FM pads', 'src/tochar.cho', '        if fm {\n            w = 0;', '        if false {\n            w = 0;'),
    ('tochar: MS is the microseconds', 'src/tochar.cho', '            return num(out, at, tm[6] / 1000, 3);', '            return num(out, at, tm[6], 3);'),
    ('tochar: TZ of a time of no zone is UTC', 'src/tochar.cho', '        if !tz {\n            return at;', '        if false {\n            return at;'),
    ('tochar: the first keyword of a letter is taken whatever follows', 'src/tochar.cho', '            same = int_of(f[at + k]) == int_of(list[i + k]);', '            same = true;'),
    ('tochar: a quoted text is read for keywords', 'src/tochar.cho', "        } else if i < fe && int_of(f[i]) == '\"' {", '        } else if false {'),
    ('tochar: a backslash outside quotes is dropped', 'src/tochar.cho', "            if int_of(f[i]) == '\\\\' && i + 1 < fe && int_of(f[i + 1]) == '\"' {", "            if int_of(f[i]) == '\\\\' && i + 1 < fe {"),
    ('tochar: the suffixes are not refused', 'src/tochar.cho', '            if starts(f, i, fe, "TH") || starts(f, i, fe, "th") || starts(f, i, fe, "SP") {', '            if false {'),
    ('tochar: a keyword it does not write is written', 'src/tochar.cho', '        if id >= 100 {\n            return 0 - 2;', '        if false {\n            return 0 - 2;'),
    ('tochar: FM is read as text', 'src/tochar.cho', '            fm = true;\n            i = i + 2;', '            fm = true;\n            i = i + 0;'),
    ('tochar: an empty format is an empty text', 'src/tochar.cho', "        // PostgreSQL's to_char answers null for an empty format\n        return set(ws, out, 3, 1, 0, 0, all_const);",
     "        // PostgreSQL's to_char answers null for an empty format\n        return set(ws, out, 3, 0, 0, 0, all_const);"),
    ('tochar: any zone is UTC', 'src/tochar.cho', '        if !utc(ar, sa, sn) {', '        if false {'),
    ('tochar: Etc/GMT is not UTC', 'src/tochar.cho', ' || is(ar, a, n, "etc/gmt");', ';'),
    ('tochar: at time zone keeps the type', 'src/tochar.cho', '        ty = 15 - tt;', '        ty = tt;'),
    ("tochar: timezone's arguments in the order of to_char", 'src/tochar.cho', '    if which == 15 {\n        t = top - 6;\n        s = top;', '    if which == 15 {\n        t = top;\n        s = top - 6;'),
    ('interval: interval names no type', 'src/eval.cho', '    if name_is(e, at, n, "interval") {\n        return 15;', '    if name_is(e, at, n, "interval") {\n        return 0 - 1;'),
    ('interval: intervals are compared as texts', 'src/eval.cho', '    if t == 15 {\n        return interval.cmp(', '    if false {\n        return interval.cmp('),
    ('interval: a text is not cast to an interval', 'src/eval.cho', ' || is_time(to) || to == 15) {\n        // from text', ' || is_time(to)) {\n        // from text'),
    ('interval: an interval is not cast to text', 'src/eval.cho', '    if from == 15 && to == 3 {\n        return interval.to_text(ws, v, ar, info);', '    if false {\n        return interval.to_text(ws, v, ar, info);'),
    ("interval: a constant that is no interval is its error", 'src/eval.cho', '            if rc < 0 || rc > 0 && constant {', '            if rc < 0 {'),
    ("interval: an interval's minus is an integer's", 'src/eval.cho', '        } else if op == 1 && ws[x] == 15 {', '        } else if false {'),
    ('interval: to_char is no function', 'src/calls.cho', '    if name_is(e, at + 3, nl, "to_char") {\n        return 14;', '    if name_is(e, at + 3, nl, "to_char") {\n        return 0;'),
    ("interval: AT TIME ZONE's arguments in the order written", 'src/lower.cho', '                return kids[first + 1];\n            }\n            return kids[first];\n        }',
     '                return kids[first];\n            }\n            return kids[first + 1];\n        }'),
    ("interval: AT TIME ZONE's column is ?column?", 'src/colname.cho', '            return put_text(out, at, "timezone");', '            return put_text(out, at, "?column?");'),
    ('interval: an interval is stored', 'src/exec.cho', '    if ty == row.t_interval() || ty == row.t_numeric() {', '    if ty == row.t_numeric() {'),
    ('interval: an interval sorted by is answered as its text', 'src/execs.cho', ' && !distinct && !sorted_by(w, k, no) && ', ' && !distinct && '),
    ('interval: a distinct interval is answered as its text', 'src/execs.cho', 'row.t_interval() && k < ni && !distinct && ', 'row.t_interval() && k < ni && '),
    ('interval: an aggregate of intervals has no function', 'src/execs.cho', '                if ty == row.t_interval() {\n                    // sum, min and max', '                if false {\n                    // sum, min and max'),
    ('interval: a select of constants stores an interval', 'src/execd.cho', '            if contents(w.ws)[b] == row.t_interval() && interval.to_text(', '            if false && interval.to_text('),
    ('interval: a UNION of intervals is answered', 'src/drive.cho', '                                if types[c] == row.t_interval() || row.is_json(types[c]) || types[c] == row.t_numeric() {', '                                if row.is_json(types[c]) || types[c] == row.t_numeric() {'),
    ('interval: an interval is described as a text', 'src/answer.cho', '        return 1186;', '        return 25;'),
    ("interval: a subquery's interval is not read back", 'src/subq.cho', '    if ty == 15 {\n        // an interval', '    if false {\n        // an interval'),
    ('interval: a generated column of to_char is taken', 'src/gencol.cho', '    if timeish(', '    if false && timeish('),
    ('interval: a generated column making an interval is taken', 'src/gencol.cho', '            if eval.eval(e, p, kinds, ctx, cx, 1, ws, ar, info) == 0 && ws[b] == row.t_interval() {', '            if false {'),
    # subqueries in FROM, within each other, DISTINCT ON and a scalar subquery's 21000 (docs/m3-engine.md 6dj): judged by their part of the differential, which runs
    # alone (`derived:`), and what is told of a statement over derived tables by the log's verifiers (`log:`)
    ('derived: a derived table is never found', 'src/vtab.cho', '            if same {\n                return k;', '            if false {\n                return k;'),
    ("derived: a derived table's row runs to the end of all of them", 'src/vtab.cho', '    if r + 1 < vi[2] {\n        z = vi[head() + r + 1];', '    if false {\n        z = vi[head() + r + 1];'),
    ("derived: a UNION's integers are not widened", 'src/vtab.cho', '    if i == c && c < n {\n        vt[at] = byte_of(ty);', '    if false {\n        vt[at] = byte_of(ty);'),
    ("derived: a UNION's one of each keeps the rows it was given", 'src/vtab.cho', '    vi[2] = f;\n    vi[8 + 8 * k + 1] = 0;', '    vi[8 + 8 * k + 1] = 0;'),
    ("derived: a joined derived table's rows are one", 'src/vtab.cho', '        f = f + 2 + nv;\n        m = m + 1;', '        f = f + 2 + nv;'),
    ("derived: a derived table's line of the schema has no column", 'src/vtab.cho', '        var c = 0;\n        while c < nc {\n            let cn = row.col_name(d, c);', '        var c = nc;\n        while c < nc {\n            let cn = row.col_name(d, c);'),
    ('derived: no subquery is deep', 'src/derived.cho', '                    sd = sd + st[pd];', '                    sd = sd + 0;'),
    ('derived: a subquery five deep is answered', 'src/pass.cho', '    if deep > derived.max_depth() {', '    if false {'),
    ('derived: a subquery may stand three deep', 'src/derived.cho', 'pub fn max_depth() -> [] int {\n    return 4;', 'pub fn max_depth() -> [] int {\n    return 3;'),
    ("derived: a name of the derived tables' is the statement's to spell", 'src/derived.cho', "        if toks[4 * i] == lex.t_quoted() && toks[4 * i + 2] > 0 && int_of(sql[toks[4 * i + 1]]) == '#' {", '        if false {'),
    ('derived: a subquery with another inside it is computed first', 'src/derived.cho', '            if j > i && kw(sql, toks, j + 1, n, "select") {\n                return false;', '            if false {\n                return false;'),
    ('derived: an alias after AS is not read', 'src/derived.cho', '        al = j + 1;\n        j = j + 2;', '        j = j + 2;'),
    ('derived: a column list is not read', 'src/derived.cho', '        c0 = j + 1;\n        c1 = ca - 1;', '        c1 = ca - 1;'),
    ('derived: two columns of one name are read by a star', 'src/derived.cho', ' && (spelled(sql, toks, n, i, close, x) || star(sql, toks, n, i, close)) {', ' && spelled(sql, toks, n, i, close, x) {'),
    ('derived: two columns of one name are read by their name', 'src/derived.cho', ' && (spelled(sql, toks, n, i, close, x) || star(sql, toks, n, i, close)) {', ' && star(sql, toks, n, i, close) {'),
    ("derived: a derived table's name is not quoted", 'src/derived.cho', '    var q = subq.put_text(out, o, "\\"");\n    q = build.put_bytes(out, q, nm);\n    q = subq.put_text(out, q, "\\"");', '    var q = o;\n    q = build.put_bytes(out, q, nm);'),
    ('derived: an error computing a derived table is answered', 'src/derived.cho', '    if rc > 0 {\n        return exec.order_dependent();\n    }\n    if rc < 0 {\n        return rc;\n    }\n    let ni = exec.columns_of(w);', '    if rc != 0 {\n        return rc;\n    }\n    let ni = exec.columns_of(w);'),
    ("derived: a UNION's columns of two types are taken", 'src/derived.cho', '                    vtab.set_type(contents(w.vti), contents(w.vt), c, widest(t, was));\n                } else {\n                    return exec.unsupported();', '                    vtab.set_type(contents(w.vti), contents(w.vt), c, widest(t, was));\n                } else {'),
    ('derived: UNION is UNION ALL', 'src/derived.cho', '            distinct = !all;', '            distinct = false;'),
    ('derived: UNION ALL is UNION', 'src/derived.cho', '            distinct = !all;', '            distinct = true;'),
    ("derived: a UNION's ORDER BY is the last SELECT's", 'src/derived.cho', '        if any && clause_at(text, contents(b.dt), a, u, nt) {', '        if false {'),
    ('derived: DISTINCT ON keeps every row', 'src/derived.cho', '        kept = kept + 1;\n        r = g;', '        kept = kept + 1;\n        r = r + 1;'),
    ('derived: DISTINCT ON takes the first of rows that tie', 'src/derived.cho', "                    // a row that ties the first and differs from it: which PostgreSQL gives is its plan's\n                    return exec.order_dependent();", '                    g = g + 0;'),
    ("derived: DISTINCT ON's ORDER BY may begin with another", 'src/derived.cho', '            if skipped {\n                return codes.e_distinct_on();\n            }', '            if false {\n                return codes.e_distinct_on();\n            }'),
    ("derived: DISTINCT ON's expression may be in no ORDER BY", 'src/derived.cho', '            if !found {\n                return codes.e_distinct_on();', '            if false {\n                return codes.e_distinct_on();'),
    ("derived: DISTINCT ON's OFFSET is not applied", 'src/derived.cho', '        if kept >= off && (lim < 0 || kept < off + lim) {', '        if lim < 0 || kept < off + lim {'),
    ("derived: DISTINCT ON's LIMIT is not applied", 'src/derived.cho', '        if kept >= off && (lim < 0 || kept < off + lim) {', '        if kept >= off {'),
    ('derived: a derived table is a scalar subquery', 'src/pass.cho', ' && derived.place(sql, contents(b.t2), i, n) != 0 {', ' && false {'),
    ('derived: the next pass reads the statement again', 'src/pass.cho', '        o = pass(pg, w, b, contents(b.nx)[0..o], root, true, force);', '        o = pass(pg, w, b, sql, root, true, force);'),
    ('derived: one pass fewer', 'src/pass.cho', '    while o >= 0 && k < deep {', '    while o >= 0 && k + 1 < deep {'),
    ("derived: a statement's DISTINCT ON is the parser's", 'src/pass.cho', '        if n2 >= 0 && top_distinct_on(contents(b.text)[0..o], contents(b.t2), n2) {', '        if false {'),
    ('derived: parentheses in a list of items are in none', 'src/pass.cho', '            contents(b.dx)[8 + depth0] = contents(b.dx)[8 + depth0 - 1];', '            contents(b.dx)[8 + depth0] = 0;'),
    ("derived: a subquery's items name no column", 'src/pass.cho', '        } else if parse.kw(sql, contents(b.t2), i, n, "select") && !(depth0 == 0 && parse.kw(sql, contents(b.t2), 0, n, "insert")) || depth0 == 0', '        } else if depth0 == 0 && parse.kw(sql, contents(b.t2), i, n, "select") && !(depth0 == 0 && parse.kw(sql, contents(b.t2), 0, n, "insert")) || depth0 == 0'),
    ('derived: two rows anywhere among the items wait for 21000', 'src/pass.cho', '                    if !((whole || named_item || tw) && depth0 - wraps == 0 && ', '                    if !(depth0 - wraps == 0 && '),
    ('derived: a time is not a value bound', 'src/pass.cho', '                if !added || num > 99 || len(subq.type_name(ty)) == 0 {', '                if !added || num > 99 || len(subq.type_name(ty)) == 0 || ty > 6 {'),
    ('derived: 21000 is never raised', 'src/drive.cho', '            exec.stmts_clear(w);\n            done(hw, o_error(), codes.e_more_rows());', '            exec.stmts_clear(w);'),
    ('derived: 21000 over no row', 'src/drive.cho', '        if hw[0] == o_ok() && hw[2] == 6 && exec.count_of(w) > 0 {', '        if hw[0] == o_ok() && hw[2] == 6 {'),
    ('derived: an error beside a 21000 is answered', 'src/drive.cho', '        } else if hw[0] == o_error() {\n            done(hw, o_refused(), exec.order_dependent());', '        } else if false {\n            done(hw, o_refused(), exec.order_dependent());'),
    ('derived: an error when planned is a refusal', 'src/drive.cho', '    if c > 0 {\n        done(hw, o_error(), c);', '    if c > 0 {\n        done(hw, o_refused(), c);'),
    ('derived: a joined derived table is looked for in the tree', 'src/exec.cho', '    if vk >= 0 {\n        if again {', '    if false {\n        if again {'),
    ("derived: a derived table's scan begins where the last ended", 'src/exec.cho', '    contents(w.vti)[3] = 0;\n', ''),
    ("derived: a derived table's row is not bound", 'src/exec.cho', '        contents(w.cx)[5] = n;\n        return len(one);', '        return len(one);'),
    ('derived: the schema has no derived table', 'src/exec.cho', '    if m < 0 {\n        return too_big();\n    }\n    return m;', '    if m < 0 {\n        return too_big();\n    }\n    return n;'),
    ('derived: a parameter meets no type in a derived table', 'src/ptype.cho', '        if vk >= 0 {\n            let vd = vtab.def(', '        if false {\n            let vd = vtab.def('),
    ('log: a statement over derived tables is told as itself', 'src/drive.cho', 'fn keep_stmt[&q, &e](w: &!q exec.Work, e: &e [byte]) -> [] bool {\n    if !vtab.reads_derived(e) {', 'fn keep_stmt[&q, &e](w: &!q exec.Work, e: &e [byte]) -> [] bool {\n    if true {'),
    ('log: what a statement over derived tables read is not told', 'src/drive.cho', '        if sl == 0 {\n            kept = true;\n        } else if sl > 0 {\n            kept = exec.stmt_add(w, sh[0..sl]);', '        if sl >= 0 {\n            kept = true;\n        } else if sl > 0 {\n            kept = exec.stmt_add(w, sh[0..sl]);'),
    ("log: a join's ON is not read", 'src/vtab.cho', '        let (o2, m2) = take_cols(e, p + 4 + nl, q, out, o, m, 6);', '        let (o2, m2) = (o, m);'),
    ('log: a WHERE is not read', 'src/vtab.cho', '    let (o3, m3) = opt_cols(e, p, w, out, o, m);', '    let (o3, m3) = (o, m);'),
    ('log: the reading names the derived tables', 'src/vtab.cho', "        if int_of(e[p + 2]) != '#' {\n            if o + 4 + nl > len(out) {", '        if true {\n            if o + 4 + nl > len(out) {'),
    ('log: a subquery over derived tables is kept as itself', 'src/subq.cho', 'fn keep_read[&b](b: &!b Sub, ln: int) -> [] bool {\n    if vtab.reads_derived(contents(b.ir)[0..ln]) {', 'fn keep_read[&b](b: &!b Sub, ln: int) -> [] bool {\n    if false {'),
    # functions and aggregates (docs/m3-engine.md 6dl), each judged by its part of the differential (ENGINE_CHECK_ONLY=functions); a table joined with itself (1)
    ('functions: a repeated table is not told apart', 'src/lower.cho', '    if tok < 0 && sc[7] == 2 && e < 10 && repeats(sc, e) {', '    if false {'),
    # (equivalent, not written: `repeats` passing over an entry read as of a commit, since no statement that reads one is lowered apart (it runs over `lower_plain`'s
    # IR, 6be); and the lowering's refusal of `f(distinct a, b)` and of a distinct `string_agg`, since the executor refuses both too, by the argument count and the kind)
    ('functions: two entries of one name are taken', 'src/lower.cho', '        if same_name(sql, toks, seen, by) {\n            return fail(sc, seen, e_cannot_lower());', '        if false {\n            return fail(sc, seen, e_cannot_lower());'),
    ('functions: an alias is the only name an entry has', 'src/lower.cho', '    var seen = alias;\n    if seen < 0 {\n        seen = table;\n    }', '    var seen = alias;'),
    ('functions: the statement is run as it is kept', 'src/apart.cho', '    if !repeats(e) {\n        return execs.select(p, w, root, e, sc);', '    if true {\n        return execs.select(p, w, root, e, sc);'),
    ('functions: a FROM names no table twice', 'src/apart.cho', '            if same_at(e, p, q) {\n                return true;', '            if false {\n                return true;'),
    ("functions: a subquery's tables are not told apart", 'src/subq.cho', '    if apart.repeats(contents(b.ir)[0..ln]) {', '    if false {'),
    ('functions: a name told apart is looked for whole', 'src/exec.cho', '    let n = tables.find(p, contents(w.sc), root, e[at + 2..at + 2 + sl], contents(w.key), contents(w.lit));', '    let n = tables.find(p, contents(w.sc), root, e[at + 2..at + 2 + nl], contents(w.key), contents(w.lit));'),
    ('functions: a table told apart is refused as bound before', 'src/exec.cho', '    let again = sl < nl;', '    let again = false;'),
    # (equivalent, not written: the refusal of a derived table named twice in the executor's IR, since none is: each, a CTE's every use among them, is an
    # entry of its own under its own name, and two of one name are 42712 in the lowering; measured with tests that join a CTE with itself)
    # md5 (2)
    ("functions: md5's first constant", 'src/bytefn.cho', '    k[0] = 0xd76aa478;', '    k[0] = 0xd76aa479;'),
    ("functions: md5's first shift", 'src/bytefn.cho', '        if c == 0 {\n            return 7;', '        if c == 0 {\n            return 8;'),
    ('functions: md5 pads with a zero', 'src/bytefn.cho', '    if p == n {\n        return 128;', '    if p == n {\n        return 0;'),
    ("functions: md5's length is in bytes", 'src/bytefn.cho', '        return 8 * n >> 8 * (p - total + 8) & 255;', '        return n >> 8 * (p - total + 8) & 255;'),
    ('functions: md5 pads one block short', 'src/bytefn.cho', '    let total = (n + 8) / 64 * 64 + 64;', '    let total = (n + 9) / 64 * 64 + 64;'),
    ("functions: md5's digits are written low first", 'src/bytefn.cho', '            out[o] = byte_of(hexd(v / 16));\n            out[o + 1] = byte_of(hexd(v % 16));', '            out[o] = byte_of(hexd(v % 16));\n            out[o + 1] = byte_of(hexd(v / 16));'),
    ('functions: md5 of a bytea is 42883', 'src/eval.cho', ' || which == 16 && ws[v] == 4 {', ' {'),
    ('functions: md5 is not a function', 'src/calls.cho', '    if name_is(e, at + 3, nl, "md5") {\n        return 16;', '    if false {\n        return 16;'),
    # left and right (3)
    ('functions: left of a negative count keeps that many', 'src/bytefn.cho', '        if n < 0 {\n            k = l + n;\n        }', '        if n < 0 {\n            k = 0 - n;\n        }'),
    ('functions: right of the least integer skips nothing', 'src/bytefn.cho', '    if n < 0 {\n        skip = 0 - n;', '    if n == 0 - 2147483648 {\n        skip = 0;\n    } else if n < 0 {\n        skip = 0 - n;'),
    ('functions: right counts one too many', 'src/bytefn.cho', '        skip = l - n;', '        skip = l - n - 1;'),
    ('functions: left counts bytes', 'src/bytefn.cho', '        if int_of(s[i]) < 128 || int_of(s[i]) >= 192 {\n            n = n + 1;', '        if true {\n            n = n + 1;'),
    ('functions: left and right are the same', 'src/eval.cho', 'bytefn.left_right(ar, sa, sa + sn, ws[top - 6 + 2], which == 18);', 'bytefn.left_right(ar, sa, sa + sn, ws[top - 6 + 2], false);'),
    ("functions: left's count may be a bigint", 'src/eval.cho', '        if ws[v] == 0 || want == 5 && ws[v] == 6 {', '        if ws[v] == 0 || want == 5 && (ws[v] == 6 || which >= 17 && ws[v] == 1) {'),
    ('functions: left is a reserved word', 'src/parse.cho', ' || word_is(sql, a, l, "left") || word_is(sql, a, l, "right"))) {', ' || word_is(sql, a, l, "right"))) {'),
    # distinct aggregates (4)
    ('functions: distinct is not read in a call', 'src/parse.cho', '                        if kw(sql, toks, pos + 2, end, "distinct") {', '                        if false {'),
    ('functions: distinct is not lowered', 'src/lower.cho', '        if step == 1 && nodes[6 * node + 4] == 2 {', '        if false {'),
    ('functions: count(distinct x) is count(x)', 'src/execs.cho', '                if which == 1 {\n                    which = aggd.k_count();', '                if which == 1 {\n                    which = 1;'),
    ('functions: max(distinct x) is refused', 'src/execs.cho', '                } else if which != 3 && which != 4 {', '                } else if which != 3 {'),
    ('functions: a distinct aggregate with no GROUP BY keeps no rows', 'src/execs.cho', '                if !bad && ng == 0 && !keep {', '                if !bad && ng == 0 {'),
    ('functions: count(distinct x) is read as null', 'src/execs.cho', '            if real && (kind == 1 || kind == aggd.k_count()) {', '            if real && kind == 1 {'),
    ('functions: equal values are counted each', 'src/aggd.cho', '                if prev < 0 || cmp_bytes(contents(w.chg), prev, at) != 0 {', '                if true {'),
    ('functions: the values are not sorted', 'src/aggd.cho', '            while width < m {', '            while false {'),
    ('functions: a merge takes the left run whole', 'src/aggd.cho', '            if j >= hi || i < mid && cmp_bytes(rows, a[i], a[j]) <= 0 {', '            if j >= hi || i < mid {'),
    # (equivalent, not written: a distinct sum adding the values below zero to those above, since only a sum of integer or smallint is taken, whose
    # two parts cannot leave the range, and the answer is their sum either way)
    ("functions: a group's distinct aggregates are not computed", 'src/execs.cho', '                r = aggd.finish(w, na, i, j, ng);', '                r = 0;'),
    # a text and an integer (5)
    ('functions: a text and an integer are not joined', 'src/eval.cho', '            if (ws[x] == 3 || ws[x] == 0) && cat_text(ws[y]) || cat_text(ws[x]) && (ws[y] == 3 || ws[y] == 0) {', '            if false {'),
    # the IR kept for a self-join is lower's (judged by the log's verifiers)
    ('log: a self-join is kept as it is run', 'src/lower.cho', '    return lower_as(sql, toks, nodes, kids, root, schema, rs, out, sc, 0);', '    return lower_as(sql, toks, nodes, kids, root, schema, rs, out, sc, 2);'),
    # building JSON (docs/m3-engine.md 6dm): each judged by its part of the differential (JSONFIXED, JSONUNSUP, JSONPINNED), which runs alone
    # (equivalent, not written: a number or a word of JSON followed by a letter taken as ending there, since no byte that may follow a value is one, so the
    # text is 22P02 either way; an implicit cast of a text to json, which no path asks for (coalesce and CASE meet types by `unify`, and the functions refuse a
    # text before they convert); a text that is not JSON as a constant's error, which the evaluator refuses for any error of constants (6bp) before it is
    # answered; a bytea given to json_build_object, which `put_value` refuses (-2) as the check before it does; json_agg's entries sorted by an unstable merge,
    # since two equal keys are refused as an order unless their values are the same; json_agg over no row given a value, since json_agg counts its nulls and
    # so every group it is in has a count; a UNION of json run, whose rows `exec.enc` refuses as the check before it does)
    ("json: a json value is answered by the encoder", 'src/exec.cho', '    if row.is_json(ty) {\n        // json and jsonb, null or not (docs/m3-engine.md 6dm 1)\n        return 0 - 2;\n    }', '    if false {\n        return 0 - 2;\n    }'),
    ("json: json is described as text", 'src/answer.cho', '        // (answered as its text, docs/m3-engine.md 6dm 1)\n        return 114;', '        return 25;'),
    ("json: jsonb is described as json", 'src/answer.cho', '        return 3802;', '        return 114;'),
    ("json: the type json is not named", 'src/eval.cho', '    if name_is(e, at, n, "json") {\n        return 16;', '    if false {\n        return 16;'),
    ("json: the type jsonb is not named", 'src/eval.cho', '    if name_is(e, at, n, "jsonb") {\n        return 17;', '    if false {\n        return 17;'),
    ("json: a cast to json is eval's", 'src/eval.cho', '    if row.is_json(from) || row.is_json(to) {\n        // json and jsonb (docs/m3-engine.md 6dm 2 and 6)', '    if row.is_json(to) {\n        // json and jsonb (docs/m3-engine.md 6dm 2 and 6)'),
    ("json: jsonb compares as json", 'src/eval.cho', '        // json has no comparison (42883); jsonb\'s is its own, not here (6dm 1)\n        if tx == 17 || ty == 17 {', '        // json has no comparison (42883); jsonb\'s is its own, not here (6dm 1)\n        if false {'),
    ("json: jsonb's minus is json's", 'src/eval.cho', '            if tx == 17 || ty == 17 {\n                // jsonb has operators of these names (`-`), not here', '            if false {\n                // jsonb has operators of these names (`-`), not here'),
    ("json: a json in a list is compared", 'src/eval.cho', '            if row.is_json(mt) {\n                return unsupported();\n            }', ''),
    ("json: greatest of jsonb is json's", 'src/eval.cho', '            // GREATEST and LEAST compare: json cannot (42883), jsonb by its own order (6dm 1)\n            if t == 17 {', '            // GREATEST and LEAST compare: json cannot (42883), jsonb by its own order (6dm 1)\n            if false {'),
    ("json: upper is lower", 'src/calls.cho', '    if name_is(e, at + 3, nl, "upper") {\n        return 22;', '    if name_is(e, at + 3, nl, "upper") {\n        return 21;'),
    ("json: lower is not known", 'src/calls.cho', '    if name_is(e, at + 3, nl, "lower") {\n        return 21;', '    if false {\n        return 21;'),
    # src/json.cho
    ("json: a control byte in a string is valid", 'src/json.cho', '        if c < 32 {\n            return 0 - 1;\n        }\n        if c == \'\\\\\' {\n            if i + 1 >= end {', '        if c < 0 {\n            return 0 - 1;\n        }\n        if c == \'\\\\\' {\n            if i + 1 >= end {'),
    ("json: a \\u0000 is read", 'src/json.cho', '                if cp == 0 || cp >= 56320 && cp <= 57343 {', '                if cp >= 56320 && cp <= 57343 {'),
    ("json: a lone high surrogate is read", 'src/json.cho', '                    if lo < 56320 || lo > 57343 {\n                        return 0 - 2;', '                    if false {\n                        return 0 - 2;'),
    ("json: any escape is valid", 'src/json.cho', '            } else {\n                return 0 - 1;\n            }\n        } else {\n            i = i + 1;\n        }\n    }\n    return 0 - 1;', '            } else {\n                i = i + 2;\n            }\n        } else {\n            i = i + 1;\n        }\n    }\n    return 0 - 1;'),
    ("json: a number may begin with zeros", 'src/json.cho', '    if int_of(ar[i]) == \'0\' {\n        i = i + 1;\n    } else {', '    if false {\n        i = i + 1;\n    } else {'),
    ("json: a point needs no digit after it", 'src/json.cho', '        i = i + 1;\n        if i >= end || !is_digit(int_of(ar[i])) {\n            return 0 - 1;\n        }\n        while i < end && is_digit(int_of(ar[i])) {\n            i = i + 1;\n        }\n    }\n    if i < end && (int_of(ar[i]) == \'e\'', '        i = i + 1;\n        while i < end && is_digit(int_of(ar[i])) {\n            i = i + 1;\n        }\n    }\n    if i < end && (int_of(ar[i]) == \'e\''),
    ("json: nesting is not bounded", 'src/json.cho', '                    if depth >= 100 {\n                        result = 2;', '                    if depth >= 101 {\n                        result = 2;'),
    ("json: an empty array may close after a comma", 'src/json.cho', '                if c == \']\' && state == 1 {', '                if c == \']\' {'),
    ("json: an object closes with a bracket", 'src/json.cho', '                } else if c == \'}\' && obj || c == \']\' && !obj {', '                } else if c == \'}\' || c == \']\' {'),
    ("json: text after the value is valid", 'src/json.cho', '            } else if depth == 0 {\n                result = 1;', '            } else if depth == 0 {\n                result = 0;'),
    ("json: a key needs no colon", 'src/json.cho', '                        i = e;\n                        state = 4;', '                        i = e;\n                        state = 0;'),
    ("json: the least integer is written wrong", 'src/json.cho', '        var d = t % 10;\n        if d < 0 {\n            d = 0 - d;\n        }\n        w = put(ar, w, \'0\' + d);', '        var d = t % 10;\n        w = put(ar, w, \'0\' + d);'),
    ("json: a text value is not escaped", 'src/json.cho', '        w = jsonb.put_escaped(ar, w, int_of(ar[a + k]));', '        w = put(ar, w, int_of(ar[a + k]));'),
    ("json: a time is written as its text", 'src/json.cho', '        w = time.format(v, tz, true, ar, w);', '        w = time.format(v, tz, false, ar, w);'),
    ("json: a boolean is written as a word of the other", 'src/json.cho', '        if ws[v + 2] == 1 {\n            return puts(ar, at, "true");', '        if ws[v + 2] == 0 {\n            return puts(ar, at, "true");'),
    ("json: an integer key is not quoted", 'src/json.cho', '        var w = put(ar, at, \'"\');\n        w = put_value(ws, v, ar, w);\n        return put(ar, w, \'"\');', '        return put_value(ws, v, ar, at);'),
    ("json: a json key is taken", 'src/json.cho', '    if is_json(ty) {\n        return 0 - 4;\n    }', ''),
    ("json: a cast from an integer to json is no_operator", 'src/json.cho', '        if explicit {\n            // (an integer or a boolean and `json`', '        if false {\n            // (an integer or a boolean and `json`'),
    ("json: a cast to jsonb is not canonical", 'src/json.cho', '    if to == 16 {\n        ws[v] = 16;\n        return 0;\n    }', '    if true {\n        ws[v] = to;\n        return 0;\n    }'),
    ("json: jsonb_pretty takes json", 'src/json.cho', '        } else if ws[x] != 17 {', '        } else if !is_json(ws[x]) {'),
    ("json: lower takes an integer", 'src/json.cho', '    } else if ws[x] != 3 {\n        return no_operator();', '    } else if ws[x] != 3 && !is_int(ws[x]) {\n        return no_operator();'),
    ("json: lower's null is not null", 'src/json.cho', '    if ws[x + 1] == 1 {\n        return set(ws, out, ty, 1, 0, 0, all_const);', '    if false {\n        return set(ws, out, ty, 1, 0, 0, all_const);'),
    ("json: lower changes no letter", 'src/json.cho', '        if which == 21 && c >= \'A\' && c <= \'Z\' {\n            c = c + 32;', '        if which == 21 && c >= \'A\' && c <= \'Y\' {\n            c = c + 32;'),
    ("json: upper changes past z", 'src/json.cho', '        } else if which == 22 && c >= \'a\' && c <= \'z\' {', '        } else if which == 22 && c >= \'a\' {'),
    ("json: an odd count builds", 'src/json.cho', '    if failed == 0 && ops % 2 == 1 {\n        failed = 23;', '    if false {\n        failed = 23;'),
    ("json: a null key is 22023", 'src/json.cho', '        if w == 0 - 3 {\n            failed = 29;', '        if w == 0 - 3 {\n            failed = 23;'),
    ("json: the arguments' errors come after the count", 'src/json.cho', '        if failed == 0 && ws[v + 1] == 2 {\n            failed = ws[v + 2];', '        if failed == 0 && ws[v + 1] == 2 && ops % 2 == 0 {\n            failed = ws[v + 2];'),
    ("json: members are parted by a comma alone", 'src/json.cho', '            w = puts(ar, w, ", ");\n        }\n        w = put_key(ws, kv, ar, w);', '            w = puts(ar, w, ",");\n        }\n        w = put_key(ws, kv, ar, w);'),
    ("json: an object is a constant", 'src/json.cho', '    return set(ws, out, 16, 0, start, w - start, 0);', '    return set(ws, out, 16, 0, start, w - start, all_const);'),
    ("json: 22004 is 22023", 'src/codes.cho', '    if code == e_null_key() {\n        return "22004";', '    if code == e_null_key() {\n        return "22023";'),
    # src/jsonb.cho
    ("json: a control byte is escaped as a letter", 'src/jsonb.cho', '        var w = puts(out, at, "\\\\u00");', '        var w = puts(out, at, "\\\\x00");'),
    ("json: a slash stays escaped", 'src/jsonb.cho', '    if e != \'u\' {\n        return (e, at + 2);\n    }', '    if e != \'u\' && e != \'/\' {\n        return (e, at + 2);\n    }\n    if e == \'/\' {\n        return (\'\\\\\', at + 1);\n    }'),
    ("json: a surrogate pair is two characters", 'src/jsonb.cho', '        return (65536 + (cp - 55296) * 1024 + (lo - 56320), at + 12);', '        return (cp, at + 6);'),
    ("json: a two-byte character is written as one byte", 'src/jsonb.cho', '        return put(out, put(out, at, 192 + cp / 64), 128 + cp % 64);', '        return put(out, at, cp % 256);'),
    ("json: an exponent is not applied", 'src/jsonb.cho', '    let pt = ni + ex;', '    let pt = ni;'),
    ("json: a minus zero keeps its sign", 'src/jsonb.cho', '    if neg && !zero {', '    if neg {'),
    ("json: an integer part keeps its zeros", 'src/jsonb.cho', '        if d != \'0\' || any {', '        if true {'),
    ("json: no exponent is too big", 'src/jsonb.cho', '    if ex > 1000 || ex < 0 - 1000 || nf - ex > 16383 {', '    if false {'),
    ("json: keys order by bytes alone", 'src/jsonb.cho', '    if kn != kn2 {\n        return kn - kn2;\n    }', ''),
    ("json: the merge is not stable", 'src/jsonb.cho', '                    left = key_cmp(out, mem[a], mem[a + 1], mem[b], mem[b + 1]) <= 0;', '                    left = key_cmp(out, mem[a], mem[a + 1], mem[b], mem[b + 1]) < 0;'),
    ("json: a key given twice is kept twice", 'src/jsonb.cho', '                        last = key_cmp(ar, mem[r], mem[r + 1], mem[r2], mem[r2 + 1]) != 0;', '                        last = true;'),
    ("json: a canonical key is not escaped", 'src/jsonb.cho', '                            w = put_escaped(ar, w, int_of(ar[mem[r] + q]));', '                            w = put(ar, w, int_of(ar[mem[r] + q]));'),
    ("json: a canonical array is parted by a comma alone", 'src/jsonb.cho', '                } else {\n                    o = puts(ar, o, ", ");\n                }', '                } else {\n                    o = puts(ar, o, ",");\n                }'),
    ("json: an empty object asks for a key after it", 'src/jsonb.cho', "                // (an empty object's `{` asked for a key)\n                want_key = false;\n", ""),
    ("json: an object is not moved down", 'src/jsonb.cho', '                    o = d + (w - start);', '                    o = w;'),
    ("json: too many members are taken", 'src/jsonb.cho', '                    if nm >= max_members() {\n                        bad = 0 - 2;', '                    if nm >= 4 * max_members() {\n                        bad = 0 - 2;'),
    ("json: pretty indents by two", 'src/jsonb.cho', '    while k < 4 * depth && w >= 0 {', '    while k < 2 * depth && w >= 0 {'),
    ("json: pretty keeps an empty container on one line", 'src/jsonb.cho', '            let next = int_of(ar[a + i + 1]);\n            w = put(ar, w, 10);', '            let next = int_of(ar[a + i + 1]);\n            if next != \'}\' && next != \']\' {\n                w = put(ar, w, 10);\n            }'),
    ("json: pretty keeps the space after a comma", 'src/jsonb.cho', '            // (the space after it in the canonical text)\n            i = i + 2;', '            // (the space after it in the canonical text)\n            i = i + 1;'),
    ("json: pretty reads a quote escaped in a string as its end", 'src/jsonb.cho', '            if c == \'\\\\\' {\n                w = put(ar, w, int_of(ar[a + i + 1]));\n                i = i + 1;\n            } else if c == \'"\' {', '            if c == \'"\' {'),
    # json_agg (src/execs.cho, src/oagg.cho, src/lower.cho)
    ("json: json_agg is not an aggregate", 'src/execs.cho', '    if exec.same(e, at + 3, nl, "json_agg", 0, 8) {\n        return 10;', '    if false {\n        return 10;'),
    ("json: json_agg's order is not lowered", 'src/lower.cho', ' || parse.word_is(sql, a, l, "json_agg") && before == 1 && count > 1) {', ') {'),
    ("json: json_agg's direction is ignored", 'src/oagg.cho', '        contents(w.pos)[a + 4] = row.int_at(e, d + 2);', '        contents(w.pos)[a + 4] = 0;'),
    ("json: json_agg's key is string_agg's", 'src/oagg.cho', '    if pos[exec.p_agg() + 8 * j + 2] == 5 {\n        k = j + 2;', '    if true {\n        k = j + 2;'),
    ("json: json_agg has no brackets", 'src/oagg.cho', '                if kind == 10 {\n                    contents(w.ck)[o] = byte_of(\'[\');\n                    o = o + 1;\n                }', ''),
    ("json: json_agg's elements are parted by a comma alone", 'src/oagg.cho', '                            contents(w.ck)[o + 1] = byte_of(\' \');\n                            o = o + 2;', '                            o = o + 1;'),
    ("json: an ordered aggregate is sorted the other way", 'src/oagg.cho', '    if desc {\n        return 0 - c;\n    }\n    return c;', '    if !desc {\n        return 0 - c;\n    }\n    return c;'),
    ("json: json_agg's value is its text", 'src/execs.cho', '                            if k >= ng && contents(w.pos)[exec.p_agg() + 8 * (k - ng) + 2] == 10 && json.element(', '                            if false && json.element('),
    ("json: json_agg's type is text", 'src/execs.cho', '                contents(w.pos)[ab + 4] = row.t_json();', '                contents(w.pos)[ab + 4] = row.t_text();'),
    ("json: json_agg of a literal is answered", 'src/execs.cho', '                if ty == 0 || ty == 4 || ty == row.t_interval() {\n                    return exec.unsupported();', '                if ty == 4 || ty == row.t_interval() {\n                    return exec.unsupported();'),
    ("json: a json answer is sent as json in a group", 'src/execs.cho', '            if row.is_json(contents(w.ws)[b]) && k < w.nitems && !distinct && !sorted_by(w, k, w.norder) {', '            if false {'),
    ("json: a json answer is sent as json", 'src/execs.cho', '                        if row.is_json(contents(w.ws)[b]) && k < ni && !distinct && !sorted_by(w, k, no) {', '                        if false {'),
    ("json: a json answer is sorted as text", 'src/execs.cho', '                        if row.is_json(contents(w.ws)[b]) && k < ni && !distinct && !sorted_by(w, k, no) {', '                        if row.is_json(contents(w.ws)[b]) && k < ni && !distinct {'),
    # composition
    ("json: a reused parameter met in subqueries is refused", 'src/drive.cho', '        if ptype.any(w) && !ptype.settled(w) {', '        if ptype.any(w) {'),
    ("json: a json no-FROM item is not text", 'src/execd.cho', '                // json and jsonb answered as their text, and never compared as a DISTINCT would (docs/m3-engine.md 6dm 1)\n                if nodes[6 * top + 1] != 0 {\n                    return exec.unsupported();\n                }\n                contents(w.ws)[b] = row.t_text();', '                // json and jsonb answered as their text, and never compared as a DISTINCT would (docs/m3-engine.md 6dm 1)\n                if nodes[6 * top + 1] != 0 {\n                    return exec.unsupported();\n                }'),
    ("json: a json no-FROM DISTINCT is answered", 'src/execd.cho', '                // json and jsonb answered as their text, and never compared as a DISTINCT would (docs/m3-engine.md 6dm 1)\n                if nodes[6 * top + 1] != 0 {\n                    return exec.unsupported();\n                }\n                contents(w.ws)[b] = row.t_text();', '                // json and jsonb answered as their text, and never compared as a DISTINCT would (docs/m3-engine.md 6dm 1)\n                contents(w.ws)[b] = row.t_text();'),
    ("json: a no-FROM item's error is a null", 'src/execd.cho', '        } else if contents(w.ws)[b + 1] == 2 {\n            // an error of a value', '        } else if false {\n            // an error of a value'),
    ("json: now() inside a call is a column's", 'src/nofrom.cho', '        if int_of(e[p]) == 3 && p >= inside || int_of(e[p]) == 0 {', '        if int_of(e[p]) == 3 || int_of(e[p]) == 0 {'),
    ("json: json_build_object makes a generated column", 'src/gencol.cho', ' || eval.scalar_fn(e, p) == 19)', ')'),
    ('json: arithmetic of a subquery is refused', 'src/pass.cho', '            let ok = subq.value_place(sql, contents(b.t2), i, n) || whole || arith || tw || named && depth == 0 && wlead && wgo;', '            let ok = subq.value_place(sql, contents(b.t2), i, n) || whole || tw || named && depth == 0 && wlead && wgo && wq > close + 1;'),
    ("json: a comma in a call leads an item", 'src/pass.cho', '            let lead = i > 0 && (level && subq.tok_is(', '            let lead = i > 0 && (subq.tok_is('),
    ("json: a comma in a call leads an item, again", 'src/pass.cho', ' || level2 && subq.tok_is(sql, contents(b.t2), i - 1, n, \',\');', ' || subq.tok_is(sql, contents(b.t2), i - 1, n, \',\');'),
    ("json: a parenthesis in the list is the list", 'src/pass.cho', '            if contents(b.dx)[8 + depth0] == 2 {\n                contents(b.dx)[8 + depth0] = 1;\n            }', ''),
    ("json: a cast call's name is its first token's", 'src/pass.cho', '        if subq.is_column(sql, toks, a, cs, n) {\n            nt = cs - 1;', '        if subq.is_column(sql, toks, a, cs, n) {\n            nt = a;'),
    ("json: any cast is named as its operand", 'src/pass.cho', '        if e != f {\n            return 0 - 1;\n        }', ''),
    ("json: a json value read back is a text", 'src/subq.cho', '        // a json value\'s text, read back as one (docs/m3-engine.md 6dm 1)\n        return "json";', '        return "text";'),
    # a `json` column (docs/m3-engine.md 6ec): judged by its part of the differential (ENGINE_CHECK_ONLY=jcol), which runs alone
    # (equivalent, not written: a null or a literal's error given to `jsonb.canonical` after `convert`, since `convert` leaves either with an empty text, whose
    # canonical text is written, so the answer is the same)
    ('jcol: json is no column type', 'src/execc.cho', "        } else if code == 13 {\n            // `json` (docs/m3-engine.md 6ec); `jsonb` is no column's type\n            ty = row.t_json();", "        } else if code == 13 {\n            // `json` (docs/m3-engine.md 6ec); `jsonb` is no column's type\n            ty = row.t_text();"),
    ('jcol: a json default stays json', 'src/execc.cho', '                    if ty == row.t_json() {\n                        // (stored as its text, 6ec)\n                        contents(w.ws)[b] = row.t_text();\n                    }', ''),
    ('jcol: a table key of json is taken', 'src/execc.cho', '        if int_of(contents(w.ent)[oa]) == row.t_json() && int_of(contents(w.ent)[oa + 1]) != 0 {', '        if false {'),
    ('jcol: a table unique of json is taken', 'src/execc.cho', '            if ent_type(w, int_of(contents(w.ua)[at + 1 + j])) == row.t_json() {', '            if false {'),
    ("jcol: a unique's second column is not read", 'src/execc.cho', '            if ent_type(w, int_of(contents(w.ua)[at + 1 + j])) == row.t_json() {', '            if ent_type(w, int_of(contents(w.ua)[at + 1])) == row.t_json() {'),
    ("jcol: the column's type is its neighbour's", 'src/execc.cho', '    while k < c {\n        oa = oa + 4 + commit.be(contents(w.ent), oa + 2, 2);', '    while k < c - 1 {\n        oa = oa + 4 + commit.be(contents(w.ent), oa + 2, 2);'),
    ("jcol: the table's keys are not looked at", 'src/execc.cho', '    json_keyed(w, nc);\n', ''),
    ('jcol: an index of json is taken', 'src/execd.cho', '                if row.col_type(contents(w.ctx)[64..64 + dl], c) == row.t_json() {', '                if false {'),
    ('jcol: an index if not exists of json is noted', 'src/execd.cho', '                    if iflags / 2 % 2 == 1 {\n                        return exec.unsupported();\n                    }\n                    exec.note(w, codes.e_no_opclass());', '                    exec.note(w, codes.e_no_opclass());'),
    ('jcol: no opclass is 42883', 'src/codes.cho', '    if code == e_no_opclass() {\n        return "42704";', '    if code == e_no_opclass() {\n        return "42883";'),
    ('jcol: a jsonb is not assigned to json', 'src/eval.cho', ' || to == 3 || from == 17 && to == 16 || from == 30 && is_int(to);', ' || to == 3 || from == 30 && is_int(to);'),
    ('jcol: json is assigned as anything', 'src/eval.cho', '    if to == 16 {\n        return json.assign(ws, v, ar, info);\n    }', ''),
    ('jcol: a text is assigned to json', 'src/json.cho', '    if from != 0 && !is_json(from) {\n        return 0 - 6;\n    }', '    if from != 0 && !is_json(from) && from != 3 {\n        return 0 - 6;\n    }'),
    ('jcol: a jsonb is stored as jsonb', 'src/json.cho', '    let r = convert(ws, v, 16, true, ar, info);\n    ws[v + 4] = constant;', '    let r = convert(ws, v, ws[v], true, ar, info);\n    ws[v + 4] = constant;'),
    ("jcol: a constant's error is the statement's", 'src/json.cho', '    ws[v + 4] = 0;\n    let r = convert(ws, v, 16, true, ar, info);', '    let r = convert(ws, v, 16, true, ar, info);'),
    ("jcol: a literal's failure is passed over", 'src/json.cho', '    if r < 0 || ws[v + 1] != 0 {\n        return r;\n    }\n    if jsonb.canonical', '    if ws[v + 1] != 0 {\n        return r;\n    }\n    if jsonb.canonical'),
    ('jcol: a value with no image is stored', 'src/json.cho', '    if jsonb.canonical(ar, ws[v + 2], ws[v + 3], info[0], len(ar)) < 0 {\n        return unsupported();\n    }', ''),
    ('jcol: a staged json stays json', 'src/execw.cho', '    if contents(w.ws)[b] == row.t_json() {\n        // a `json` is stored as its text (docs/m3-engine.md 6ec)\n        contents(w.ws)[b] = row.t_text();\n    }', ''),
    ('jcol: a generated json stays json', 'src/gencol.cho', '        if contents(w.ws)[b] == row.t_json() {\n            // (a `json` is stored as its text, docs/m3-engine.md 6ec)\n            contents(w.ws)[b] = row.t_text();\n        }', ''),
    ("jcol: the catalogue's data type is text", 'src/isch.cho', '        return "timestamp with time zone";\n    }\n    if ty == row.t_json() {\n        return "json";', '        return "timestamp with time zone";\n    }\n    if false {\n        return "json";'),
    ("jcol: the catalogue's udt is text", 'src/isch.cho', '        return "timestamptz";\n    }\n    if ty == row.t_json() {\n        return "json";', '        return "timestamptz";\n    }\n    if false {\n        return "json";'),
    ('jcol: a json default is not said', 'src/isch.cho', '        } else if tag == 3 && (ty == row.t_text() || ty == row.t_json()) {', '        } else if tag == 3 && ty == row.t_text() {'),
    ('jcol: a json default is said bare', 'src/isch.cho', '            if ty == row.t_json() || !bare_like(s) {', '            if !bare_like(s) {'),
    ('jcol: a json default is said as text', 'src/isch.cho', '                    l = put_s(t, l, "\'::json");', '                    l = put_s(t, l, "\'::text");'),
    ('jcol: a distinct json is answered', 'src/otype.cho', '        if distinct && contents(w.pos)[exec.p_itype() + i] == row.t_json() {', '        if false {'),
    ('jcol: an order by an item of json is answered', 'src/otype.cho', '        if slot < w.nitems && contents(w.pos)[exec.p_itype() + slot] == row.t_json() {', '        if false {'),
    ('jcol: an order by the last item is not looked at', 'src/otype.cho', '        if slot < w.nitems && contents(w.pos)[exec.p_itype() + slot] == row.t_json() {', '        if slot < w.nitems - 1 && contents(w.pos)[exec.p_itype() + slot] == row.t_json() {'),
    ('jcol: a group by json is answered', 'src/otype.cho', '        if contents(w.pos)[exec.p_gtype() + i] == row.t_json() {', '        if false {'),
    ("jcol: a select's keys are not looked at", 'src/execs.cho', '    otype.keys(w, distinct, 0);\n', ''),
    ("jcol: a grouped select's keys are not looked at", 'src/execs.cho', '    otype.keys(w, distinct, ng);\n', ''),
    ('jcol: an order by an expression of json is answered', 'src/execs.cho', '            } else if contents(w.ws)[b] == row.t_json() {\n                // (no order for `json`: 42883, docs/m3-engine.md 6ec 4)\n                exec.note(w, 5);', '            } else if false {\n                exec.note(w, 5);'),
    ('jcol: a grouped order by json is answered', 'src/execs.cho', '        } else if contents(w.ws)[b] == row.t_json() {\n            exec.note(w, 5);', '        } else if false {\n            exec.note(w, 5);'),
    ('jcol: count distinct of json is answered', 'src/execs.cho', '            } else if apart && contents(w.ws)[b] == row.t_json() {', '            } else if false {'),
    ('jcol: count of json is refused', 'src/execs.cho', '                            if k >= ng && contents(w.pos)[exec.p_agg() + 8 * (k - ng) + 2] == 1 && contents(w.ws)[b] == row.t_json() {', '                            if false {'),
    # correlated subqueries as joins against the room, an `in` that is any SELECT (docs/m3-engine.md 6do): judged by their part of the differential
    # (ENGINE_CHECK_ONLY=correlated)
    # (equivalent, not written, each built and run beside the build on the gate's tables: a grouped frame's items taken (the room's column is not grouped, and
    # the statement is refused `engine-unsupported` where it was refused `subquery`, within an aggregate's argument too); a frame whose FROM has a comma taken
    # (where the correlation names its last entry the answer is PostgreSQL's, 357 rows of 357; elsewhere the ON names what it cannot see, `unknown-table`); the
    # subquery's FROM or ON naming the frame taken (the room's SELECT is computed over the subquery's FROM alone, where the frame's names are none, and is refused);
    # a value's correlation beside its key taken (an aggregate cannot be grouped over it and is refused; a value of a unique key is PostgreSQL's, the same md5
    # over 300 rows; one of a key two rows have is refused by the duplicate). Each answers no statement otherwise than PostgreSQL; they guard refusals only.)
    # (found after the build, 6do As built: the buffers that grow with the statement in a region of 64 KiB, as 7b34b66 had them, trap; each judged by the long
    # statements of `corr_long`)
    ("corr: a round's text, tokens and output are a region's", 'src/corr.cho', '        let n = lex.tokenize(contents(b.cx)[0..l], contents(b.ck));\n', '        region r {\n            let rt = alloc_slice[r](4 * (l + 8), 0);\n            let rx = alloc_slice[r](2 * 16384, byte_of(0));\n            lex.tokenize(rx[0..l], rt);\n        }\n        let n = lex.tokenize(contents(b.cx)[0..l], contents(b.ck));\n'),
    ("corr: the statement's tokens are a region's", 'src/corr.cho', '    let nt = lex.tokenize(sql, contents(b.ck));\n', '    region h {\n        let ht = alloc_slice[h](4 * (len(sql) + 8), 0);\n        lex.tokenize(sql, ht);\n    }\n    let nt = lex.tokenize(sql, contents(b.ck));\n'),
    ("corr: the frame is any parenthesis", 'src/corr.cho', ' && is(sql, toks, fo, n, \'(\') && kw(sql, toks, fo + 1, n, "select")) {', ' && is(sql, toks, fo, n, \'(\')) {'),
    ("corr: a WHERE's subquery is not taken", 'src/corr.cho', '            place = 2;', '            place = 0;'),
    ("corr: an item's subquery is not taken", 'src/corr.cho', '        if i < fcl[0] {\n            place = 1;', '        if i < fcl[0] {\n            place = 0;'),
    ("corr: an ORDER BY's subquery is not taken", 'src/corr.cho', '            place = 3;', '            place = 0;'),
    ("corr: there is no key", 'src/corr.cho', '        if o > 0 && kk < 0 {', '        if false {'),
    ("corr: the key's sides are swapped", 'src/corr.cho', '                    oa = e + 1;\n                    oz = cj[2 * k + 1];', '                    oa = cj[2 * k];\n                    oz = e;'),
    ("corr: LIMIT 2 is LIMIT 1", 'src/corr.cho', "int_of(sql[toks[4 * (lim + 1) + 1]]) == '1';", "int_of(sql[toks[4 * (lim + 1) + 1]]) >= '1';"),
    ("corr: an EXISTS's LIMIT 0 keeps its rows", 'src/corr.cho', "int_of(sql[toks[4 * (lim + 1) + 1]]) != '0';", "int_of(sql[toks[4 * (lim + 1) + 1]]) >= '0';"),
    ("corr: DESC is ascending", 'src/corr.cho', '                desc = true;\n                oe1 = oe1 - 1;', '                oe1 = oe1 - 1;'),
    ("corr: an `in`'s null is false", 'src/corr.cho', '" then null::boolean else false end)");', '" then false else false end)");'),
    ("corr: an `in`'s second room is keyed by its item", 'src/corr.cho', '        if kind == k_in() && two == 0 {\n            keyed = true;', '        if kind == k_in() {\n            keyed = true;'),
    ("corr: a null left side of `in` meets no null", 'src/corr.cho', '\n            put(et, st, ".\\"#n\\" or (");', '\n            put(et, st, ".\\"#n\\" and (");'),
    ("corr: a count of no rows is null", 'src/corr.cho', '            if rooms[0] / 4096 == 1 {', '            if false {'),
    ("corr: a whole EXISTS item is not named", 'src/corr.cho', '                put(et, st, " as \\"exists\\"");', ''),
    ("corr: a whole `in` item is not named", 'src/corr.cho', '                put(et, st, " as \\"?column?\\"");', ''),
    ("corr: a whole value item is not named", 'src/corr.cho', '            if whole {\n                let q = pass.item_name(', '            if false {\n                let q = pass.item_name('),
    ("corr: `*` is not written as each table's", 'src/corr.cho', '        if r == 0 {\n            // the `*` of the items', '        if false {\n            // the `*` of the items'),
    ("corr: the kept conjuncts are dropped", 'src/corr.cho', '                if o == 0 {\n                    if wh {', '                if false {\n                    if wh {'),
    ("corr: a value's key of two rows is answered", 'src/corr.cho', '        if c == 0 && one && !ordered {', '        if false {'),
    ("corr: a tie in the order is answered", 'src/corr.cho', '            if exec.same(x, xa, xz - xa, y, ya, yz - ya) {', '            if false {'),
    ("corr: a room is not marked semi", 'src/corr.cho', 'oe0 >= 0);\n        if ck < 0 {\n            return ck;\n        }\n        var fl = vtab.semi();', 'oe0 >= 0);\n        if ck < 0 {\n            return ck;\n        }\n        var fl = 0;'),
    ("corr: the semi join reads every row", 'src/probe.cho', '        contents(w.pos)[t + 3] = contents(w.pos)[t + 2];', ''),
    ("corr: a keyed room is read whole", 'src/probe.cho', '    if fl / vtab.keyed() % 2 == 1 {', '    if false {'),
    ("corr: the bound is not kept", 'src/probe.cho', '    if !vtab.visit(contents(w.vti), hi - lo + 1) {', '    if false {'),
    ("corr: halving finds the last below", 'src/probe.cho', '                    if c < 0 {\n                        a = m + 1;', '                    if c <= 0 {\n                        a = m + 1;'),
    ("corr: halving stops at the first", 'src/probe.cho', '                    if c <= 0 {\n                        a2 = m + 1;', '                    if c < 0 {\n                        a2 = m + 1;'),
    ("corr: the key side is the ON's first", 'src/probe.cho', '        at = at + size;\n    }', '    }'),
    ("corr: a WHERE beside the room is held quiet", 'src/execs.cho', '        if !calm && !probe.only_marked(w) {', '        if !calm {'),
    ("corr: a WHERE beside any derived table is not held quiet", 'src/probe.cho', '        if !vtab.is_tid(tid) || vtab.flags(contents(w.vti), vtab.table_of(tid)) == 0 || ', '        if !vtab.is_tid(tid) || '),
    ("corr: the first level is not entered", 'src/execs.cho', '                let pr = probe.enter(w, e, kinds, 1);\n                if pr < 0 {\n                    return pr;\n                }', ''),
    ("corr: a match does not end a semi table", 'src/execs.cho', '                    probe.matched(w, level);\n', ''),
    ("corr: a room's join rows are not kept", 'src/execs.cho', '            vtab.set_join_rows(contents(w.vti), vtab.table_of(tid), n, n2 - n);\n', ''),
    ("corr: the visits are not counted from 0", 'src/vtab.cho', '    vi[4] = 0;\n    vi[136] = 0;', '    vi[4] = 0;'),
    ("corr: an `in`'s join is not run as any SELECT", 'src/subq.cho', '            let r = scalar(pg, w, b, sql, root);\n            if r == 0 {\n                return 0;\n            }\n', ''),
    ("corr: integers of two widths are not widened", 'src/subq.cho', '            } else if r == 0 && exec.columns_of(w) == 1 && !wide && ty >= 0 && pt != ty && is_int(pt) && is_int(ty) {', '            } else if false {'),
    ("corr: widened, the first part is not run again", 'src/subq.cho', '                ty = 1;\n                p = 0 - 1;', '                ty = 1;\n                p = 0;'),
    ("corr: a SELECT's text forms are not bounded", 'src/subq.cho', '        return 48;', '        return 4800;'),
    ("corr: a SELECT with no FROM is refused for any parameter", 'src/subq.cho', '        if ptype.any_in(w, sql, contents(b.tb), n) {', '        if ptype.any(w) {'),
    ("corr: the text written again has its parameters tested whole", 'src/pass.cho', '    var o = pass(pg, w, b, sql, root, !own, force);', '    var o = pass(pg, w, b, sql, root, false, force);'),
    ("corr: the text written again may not name the room", 'src/pass.cho', '    if own && derived.spells_derived(sql, contents(b.t2), n) {', '    if derived.spells_derived(sql, contents(b.t2), n) {'),
    ("corr: nothing is written again", 'src/drive.cho', '    if !corr.again(w, b, r) {', '    if true {'),
    ("corr: the pass's parameters are kept", 'src/drive.cho', '    corr.restore(w, p0, i0, e0);\n', ''),
    # the last shapes (docs/m3-engine.md 6dp): a UNION ordered or cut as a whole, two levels down, a key of `||`, several sort keys, a cast of a subquery
    ('shape: a UNION ordered as a whole is not taken', 'src/pass.cho', '    if last < 0 || tail < 0 {\n        return 0;\n    }', '    if true {\n        return 0;\n    }'),
    ('shape: an EXCEPT is taken as a UNION', 'src/pass.cho', '        } else if d == 0 && (parse.kw(sql, toks, i, n, "except") || parse.kw(sql, toks, i, n, "intersect")) {\n            return 0;', '        } else if false {\n            return 0;'),
    ("shape: a UNION's tail is not written", 'src/pass.cho', '    o = subq.put_range(sql, cut, len(sql), out, o);\n', ''),
    ("shape: a UNION's FETCH is taken", 'src/pass.cho', '        let lim = parse.kw(sql, toks, j, n, "limit");\n        if !lim && !parse.kw(sql, toks, j, n, "offset") || j + 1 >= n {', '        let lim = parse.kw(sql, toks, j, n, "limit");\n        if j + 1 >= n {'),
    ("shape: a UNION's parameters are not tested whole", 'src/pass.cho', '    if !ptype.params_fit(w, sql, toks, n, false) {\n        return 0 - 2;\n    }\n    let cut', '    if false {\n        return 0 - 2;\n    }\n    let cut'),
    ("shape: a UNION's text is prepared as any", 'src/drive.cho', '        r = pass.prepare_union(pg, w, b, sql, root);', '        r = pass.prepare(pg, w, b, sql, root);'),
    ("shape: an `in`'s UNION ordered as a whole is computed by its parts", 'src/subq.cho', '                np = 16;\n', ''),
    ('shape: `||` is not quiet', 'src/execs.cho', 'tag == 5 && (int_of(e[at + 1]) <= 7 || int_of(e[at + 1]) == 16 || like_lit(e, at))', 'tag == 5 && (int_of(e[at + 1]) <= 7 || like_lit(e, at))'),
    ('shape: `||` of any operator is quiet', 'src/execs.cho', 'tag == 5 && (int_of(e[at + 1]) <= 7 || int_of(e[at + 1]) == 16 || like_lit(e, at))', 'tag == 5 && (int_of(e[at + 1]) <= 7 || int_of(e[at + 1]) >= 9 || like_lit(e, at))'),
    ('shape: a json_agg of an even count is taken', 'src/execs.cho', 'which == 10 && (argc < 3 || argc % 2 != 1)', 'which == 10 && argc < 3'),
    ('shape: a string_agg of an odd count is taken', 'src/execs.cho', 'which == 5 && (argc < 4 || argc % 2 != 0)', 'which == 5 && argc < 4'),
    ('shape: an entry keeps its first key only', 'src/execs.cho', '        let kl = oagg.skip(contents(w.chg), key, nk) - key;', '        let kl = oagg.skip(contents(w.chg), key, 1 + 0 * nk + 0 * k0) - key;'),
    ('shape: only the first key is a part', 'src/oagg.cho', '        if next <= d {\n            return exec.malformed();\n        }\n        d = next;', '        if next <= d {\n            return exec.malformed();\n        }\n        d = end;'),
    ("shape: a string_agg's keys begin at its separator", 'src/oagg.cho', '        k = j + 2;', '        k = j + 1;'),
    ('shape: the later keys do not order', 'src/oagg.cho', '        let r = key_cmp(ck, xa, ya, pos[exec.p_agg() + 8 * (k + i) + 4]);\n        if r != 0 {', '        let r = key_cmp(ck, xa, ya, pos[exec.p_agg() + 8 * (k + i) + 4]);\n        if r != 0 || i >= 0 {'),
    ("shape: every key is under the first's direction", 'src/oagg.cho', 'key_cmp(ck, xa, ya, pos[exec.p_agg() + 8 * (k + i) + 4])', 'key_cmp(ck, xa, ya, pos[exec.p_agg() + 8 * k + 4])'),
    ("shape: an entry's keys are the aggregate's being finished", 'src/oagg.cho', '                let vp = skip(contents(w.ck), q + 1, qk);', '                let vp = skip(contents(w.ck), q + 1, nk + 0 * qk + 0 * q0);'),
    ('shape: equal keys are judged by the first', 'src/oagg.cho', '                if keys_cmp(contents(w.ck), pk, ck2, contents(w.pos), fk, nk) == 0 {', '                if keys_cmp(contents(w.ck), pk, ck2, contents(w.pos), fk, 1) == 0 {'),
    ("shape: an ordered call's count is one key's", 'src/lower.cho', '                    argc = 2 * count - before;', '                    argc = count + 1;'),
    ("shape: a string_agg of a json_agg's shape is lowered", 'src/lower.cho', 'parse.word_is(sql, a, l, "string_agg") && before == 2 && count > 2', 'parse.word_is(sql, a, l, "string_agg") && count > 2'),
    ("shape: a cast's `(n)` is not passed", 'src/pass.cho', "            if q + 2 < n && subq.tok_is(sql, toks, q, n, '(') && toks[4 * (q + 1)] == lex.t_number() && subq.tok_is(sql, toks, q + 2, n, ')') {\n                q = q + 3;", '            if false {\n                q = q + 3;'),
    ('shape: the parentheses around are not passed', 'src/pass.cho', "        if p > 0 && q < n && subq.tok_is(sql, toks, p - 1, n, '(') && subq.tok_is(sql, toks, q, n, ')') {\n            p = p - 1;", '        if false {\n            p = p - 1;'),
    ("shape: a cast subquery's item is not named", 'src/pass.cho', '                o = item_name(sql, contents(b.t2), n, sel, close, contents(b.text), o);\n', ''),
    ('shape: 21000 is not judged through the casts', 'src/pass.cho', '(whole || named_item || tw) && depth0 - wraps == 0', '(whole || named_item || tw) && depth0 == 0'),
    ('shape: the depth is not restored after the casts', 'src/pass.cho', '                depth0 = depth0 - wraps;\n', ''),
    ('shape: a wrapped item that goes on otherwise is taken', 'src/pass.cho', '            let through = named && (wq > close + 1 && wlead && !wend && !wgo ||', '            let through = named && (false ||'),
    ('shape: a cast subquery is not named in the rewrite', 'src/corr.cho', '        if tw {\n            // the name after the casts and parentheses (6dp 5)', '        if false {\n            // the name after the casts and parentheses (6dp 5)'),
    ("shape: a whole item is one among a call's arguments", 'src/corr.cho', '    let whole = place == 1 && dd == 0 &&', '    let whole = place == 1 &&'),
    ('shape: a WHERE two levels down is not lifted', 'src/corr.cho', '            r = lift(pg, w, b, sql, toks, n, i, c, root, ed, et, st, fcl, onm, pe);', '            r = 1;'),
    ('shape: a lifted table is keyed though not sorted', 'src/corr.cho', '        var fl = vtab.counted();', '        var fl = vtab.keyed();'),
    ('shape: the lifted rows are not distinct', 'src/corr.cho', '        put(et, st, "select distinct ");\n        // the key the first column', '        put(et, st, "select ");\n        // the key the first column'),
    ('shape: the lifted key keeps its nulls', 'src/corr.cho', '            put(et, st, ") is not null order by 1");', '            put(et, st, ") is not null or true order by 1");'),
    ("shape: the lifted SELECT's own conjuncts are dropped", 'src/corr.cho', '        var wh = false;\n        k = 0;\n        while k < nk {', '        var wh = false;\n        k = 0;\n        while k < 0 {'),
    ('shape: a pair further out is taken as near', 'src/corr.cho', '                    pr[5 * np + 4] = rf / 4;', '                    pr[5 * np + 4] = 0;'),
    ('shape: the pairs further out are not written', 'src/corr.cho', '                put_raw(et, st, sql, toks, n, pr[5 * k + 2], pr[5 * k + 3]);\n                put(et, st, ")");\n                more = true;', '                put(et, st, "true)");\n                more = true;'),
    ('shape: a far name is not seen', 'src/corr.cho', '        } else if r < 0 {\n            far = 4;', '        } else if r < 0 {\n            far = 0;'),
    # (equivalent, each built and run beside the build, not written: 'an ORDER BY before a UNION is taken as the whole's', since the derived table it writes
    # holds that ORDER BY before its UNION, which the derived table's reading refuses with the tag the build gives, `engine-unsupported`; 'a UNION's ORDER BY
    # key may be an expression', since a key of more than one token is refused by the clause after it and every key of one token it lets through (a string,
    # a parameter, `null`, `true`) is refused by the derived table, with the same tag; 'a NOT EXISTS two levels down is lifted', since such a subquery's
    # conjunct begins at its NOT and so never stands alone; 'a subquery not standing alone is lifted', since the pairs further out then stand under the OR or
    # the NOT it stood under, where 6do takes no key, and the statement is refused `subquery` as by the build; 'a lifted table is read uncounted', since a
    # lifted table that is counted has no key and is joined `on true`, so each row of it visited is a row the join gives, whose bound (262,144) is met before
    # the visits' (1,000,000): measured over 10,000 by 2,000 and 600 by 2,000, both refused `engine-too-big` by the build and by the mutant)
    ("shape: the token before the first is read", 'src/parse.cho', 'pub fn kw[&s, &t](sql: &s [byte], toks: &t [int], i: int, end: int, lit: &static [byte]) -> [] bool {\n    if i < 0 || i >= end {', 'pub fn kw[&s, &t](sql: &s [byte], toks: &t [int], i: int, end: int, lit: &static [byte]) -> [] bool {\n    if i >= end {'),
    # found after the build (6dp 7): a UNION ordered as a whole whose first SELECT gives two items one name, its columns renamed by a column list
    ("shape: a UNION whose items share a name is written as before", 'src/pass.cho', '        if ok && two {', '        if false {'),
    ("shape: a UNION's column list is not written", 'src/pass.cho', '    if nk > 0 {\n        o = put_cols(out, o, nk, "(");', '    if false {\n        o = put_cols(out, o, nk, "(");'),
    ("shape: only neighbours' names are compared", 'src/pass.cho', '            var y = x + 1;\n            while y < k {', '            var y = x + 1;\n            while y < k && y == x + 1 {'),
    ("shape: a `*` among a UNION's items is named", 'src/pass.cho', '                if k >= 128 || star || q + 16 > len(nm) {', '                if k >= 128 || q + 16 > len(nm) {'),
    ("shape: an item ends at a comma in parentheses", 'src/pass.cho', "            if end || d == 0 && subq.tok_is(sql, toks, i, n, ',') {", "            if end || subq.tok_is(sql, toks, i, n, ',') {"),
    # found after the build (6dp 8): strpos, and the type of a parameter beside a string literal or under lower, upper or strpos
    ('shape: strpos is no call the evaluator computes', 'src/calls.cho', '    if name_is(e, at + 3, nl, "strpos") {\n        return 23;', '    if name_is(e, at + 3, nl, "strpos") {\n        return 0;'),
    ('shape: strpos takes one operand', 'src/eval.cho', '    if which <= 5 || which >= 23 {', '    if which <= 5 || which >= 24 {'),
    ("shape: strpos's operands are read the other way", 'src/eval.cho', 'bytefn.strpos(ar, sa, sa + sn, ar, ta, ta + ws[top - 6 + 3])', 'bytefn.strpos(ar, ta, ta + ws[top - 6 + 3], ar, sa, sa + sn)'),
    ('shape: strpos counts bytes', 'src/bytefn.cho', '            return chars(s, a, i) + 1;', '            return i - a + 1;'),
    ('shape: strpos does not look at the last place', 'src/bytefn.cho', '    while i + (d - c) <= b {', '    while i + (d - c) < b {'),
    ('shape: two unknowns leave a parameter untyped', 'src/eval.cho', '        met(ws, x, info);\n        met(ws, y, info);\n', ''),
    ('shape: a string literal gives a parameter no type', 'src/ptype.cho', '                                // or a string literal, which makes both text, as PostgreSQL\'s two unknowns are (docs/m3-engine.md 6dp 8)\n                                ty = 3;', '                                ty = 0;'),
    ('shape: a boolean literal gives a parameter text', 'src/ptype.cho', ' && int_of(e[other + 1]) == 2 && eval.noted(kinds, other) == 0 {', ' && int_of(e[other + 1]) == 2 {'),
    ("shape: lower's argument gives no type", 'src/ptype.cho', '                            // an argument of `lower`, `upper` or `strpos`, a text to PostgreSQL (6dp 8)\n                            ty = 3;', '                            ty = 0;'),
    ("shape: any call's argument is a text", 'src/ptype.cho', 'eval.scalar_fn(e, par) >= 21 && eval.scalar_fn(e, par) <= 23', 'eval.scalar_fn(e, par) >= 1'),
    # found after the build (6dp 9): the calls that are quiet in a join's WHERE
    ("shape: no call is quiet", 'src/execs.cho', ' || co || tag == 9 || tag == 4 && quiet_call(e, at);', ' || co || tag == 9;'),
    ('shape: strpos is not quiet', 'src/execs.cho', '    if f == 6 || f == 7 || f == 16 || f == 21 || f == 22 || f == 23 || f == 26 {', '    if f == 6 || f == 7 || f == 16 || f == 21 || f == 22 || f == 26 {'),
    ('shape: chr is quiet', 'src/execs.cho', '    if f == 6 || f == 7 || f == 16 || f == 21 || f == 22 || f == 23 || f == 26 {', '    if f == 6 || f == 7 || f == 12 || f == 16 || f == 21 || f == 22 || f == 23 || f == 26 {'),
    ('shape: a field 0 is quiet', 'src/execs.cho', '    return f != 13 || row.int_at(e, p + 2) > 0;', '    return true;'),
    ("shape: a count of a column is quiet", 'src/execs.cho', '    if p + 10 > len(e) || int_of(e[p]) != 1 || int_of(e[p + 1]) != 1 {\n        return false;\n    }\n    return f != 13', '    if p + 10 > len(e) {\n        return false;\n    }\n    return f != 13'),
    ("shape: the count read is the first argument", 'src/execs.cho', '    while k < ops && p > 0 {', '    while k < 1 && p > 0 {'),
    ("shape: an argument is one node", 'src/execs.cho', '        owed = owed - 1 + ops;\n        p = p + size;\n    }\n    return p;\n}\n\n// Where the expression at `at` ends if', '        owed = owed - 1 + 0 * ops;\n        p = p + size;\n    }\n    return p;\n}\n\n// Where the expression at `at` ends if'),
    # hardening (docs/m3-engine.md 6dq), judged by its part of the differential (ENGINE_CHECK_ONLY=hard)
    ('hard: a long name read into 64 bytes', 'src/gencol.cho', '        let next = alloc_slice[g](btree.max_key(), byte_of(0));', '        let next = alloc_slice[g](64, byte_of(0));'),
    ('hard: exists refused as a reserved word', 'src/parse.cho', '                    if word_is(sql, a, l, "exists") && punct(sql, toks, pos + 1, end, \'(\') && starts_query(sql, toks, pos + 2, end) {', '                    if false {'),
    ('hard: a bare parameter item is refused', 'src/exec.cho', '    if r > 0 {\n        return eval.assign(contents(w.ws), eval.max_nodes(), 3, contents(w.ar), contents(w.info));', '    if r > 0 {\n        return unsupported();'),
    ("hard: a bare parameter item gives no type", 'src/ptype.cho', '        q = exprs(p, w, root, e, kinds, q + 4, ni, 3);', '        q = exprs(p, w, root, e, kinds, q + 4, ni, 0);'),
    ('hard: min of a literal is refused', 'src/execs.cho', '                if ty == 0 && (kind == 3 || kind == 4) {', '                if false {'),
    ('hard: 19 digits are no bigint', 'src/lower.cho', '    if n > 19 {', '    if n > 18 {'),
    ('hard: 19 digits past a bigint are taken', 'src/lower.cho', " || v > (9223372036854775807 - (ch - '0')) / 10 {", ' {'),
    ('hard: the digit added past the bound', 'src/lower.cho', "        v = v * 10 + (ch - '0');", "        v = v * 10 + ch - '0';"),
    ('hard: too many nodes are malformed', 'src/eval.cho', '        if n >= max_nodes() {\n            return (0 - 2, 0);', '        if n >= max_nodes() {\n            return (0 - 1, 0);'),
    ("hard: a scan's count is malformed", 'src/exec.cho', '    if cnt == 0 - 2 {\n        return too_big();', '    if cnt == 0 - 2 {\n        return malformed();'),
    # (6dq 5, equivalent, not written: 'too many is not too big' (`exec.stat`) and 'an evaluation past the nodes is malformed' (`eval.eval`), each run and every
    # statement agreeing. Every place that evaluates an expression over rows scans it first (`exec.scanned`, whose mutant is killed), and a SELECT with no FROM is
    # lowered into 4,096 bytes and a walk 256 deep, past either of which it is refused too big before `eval.eval` sees it (`exec.lowered`, killed): no
    # input reaches the evaluator with more than its 1,024 nodes, and its stack of values (1,024) never holds more than the nodes it scanned. The two stay
    # as guards, since a larger buffer would make them reachable.)
    ('hard: a lowering past its bytes is unsupported', 'src/exec.cho', '    if ln == 0 - parse.e_too_big() || ln == 0 - parse.e_nested_too_deep() {', '    if ln == 0 - parse.e_nested_too_deep() {'),
    ('hard: a lowering past its depth is unsupported', 'src/exec.cho', '    if ln == 0 - parse.e_too_big() || ln == 0 - parse.e_nested_too_deep() {', '    if ln == 0 - parse.e_too_big() {'),
    ('hard: two LIMITs are taken', 'src/stmt.cho', '        let is_lim = lim < 0 && parse.kw(sql, toks, pos, end, "limit");', '        let is_lim = parse.kw(sql, toks, pos, end, "limit");'),
    ('hard: OFFSET is read before LIMIT only', 'src/stmt.cho', '    while round < 2 {', '    while round < 1 {'),
    ('hard: a parenthesis first is not written', 'src/pass.cho', '    if !any || d != 0 {', '    if true {'),
    ('hard: a clause twice is taken once', 'src/pass.cho', '                    twice = true;', '                    twice = false;'),
    ("hard: a part's clauses are the UNION's", 'src/pass.cho', '                    } else if o >= 0 && fl[0] != 0 {', '                    } else if false {'),
    ('hard: a UNION in parentheses is a part', 'src/pass.cho', '                fl[1] = 1;', '                fl[1] = 0;'),
    ('hard: what is not a SELECT in parentheses is written', 'src/pass.cho', '        if o >= 0 && !parse.kw(sql, toks, lo, n, "select") {', '        if false {'),
    ('hard: a minus over a constant is not quiet', 'src/execs.cho', ' || tag == 7 && (int_of(e[at + 1]) != 1 || minus_int(e, at)) ||', ' || tag == 7 && int_of(e[at + 1]) != 1 ||'),
    ('hard: a field of split_part may be negative', 'src/execs.cho', '    if f != 13 && minus_int(e, p) {', '    if minus_int(e, p) {'),
    ('hard: a minus over anything is quiet', 'src/execs.cho', ' && int_of(e[at + 2]) == 1 && int_of(e[at + 3]) == 1;', ' && int_of(e[at + 3]) == 1 || at + 2 <= len(e) && int_of(e[at]) == 7 && int_of(e[at + 1]) == 1;'),
    ('hard: a negative count of left is not quiet', 'src/execs.cho', '    if f != 13 && minus_int(e, p) {\n        p = p + 2;\n    }', '    if false {\n        p = p + 2;\n    }'),
    # what the private sibling's checks found (docs/m3-engine.md 6dr), judged by its part of the differential (ENGINE_CHECK_ONLY=sibling)
    ('sib: on commit drop is not kept', 'src/front.cho', '            drop = true;\n            i = i + 3;', '            drop = false;\n            i = i + 3;'),
    ('sib: a second temporary table of one name is made', 'src/front.cho', '        if temp.find(w, nm[0..l]) > 0 {\n            // PostgreSQL', '        if false {\n            // PostgreSQL'),
    ('sib: a temporary table is written', 'src/front.cho', '    if mine && writes(w, sql, contents(b.fk), n) {', '    if false {'),
    ('sib: an unlogged table is a permanent one', 'src/front.cho', '    if kw(sql, toks, i, n, "unlogged") {\n        return codes.temp_table();', '    if false {\n        return codes.temp_table();'),
    ("sib: FILTER's condition is dropped", 'src/front.cho', '        at = put_s(out, at, ") then ");', '        at = put_s(out, at, " or true) then ");'),
    ('sib: count(*) FILTER counts every row', 'src/front.cho', '        at = put_s(out, at, ") then 1 end");', '        at = put_s(out, at, " or true) then 1 end");'),
    ('sib: DISTINCT is inside the CASE', 'src/front.cho', '        if kw(sql, toks, a, n, "distinct") || kw(sql, toks, a, n, "all") {\n            a = a + 1;', '        if false {\n            a = a + 1;'),
    ("sib: a series' step is ignored", 'src/front.cho', '            exec.put_i64(one, 1, v0 + j * v2);', '            exec.put_i64(one, 1, v0 + j);'),
    ('sib: a step of 0 is answered', 'src/front.cho', '    if v2 == 0 && !nulls {', '    if false {'),
    ('sib: a backward series is empty', 'src/front.cho', '        } else if v2 < 0 && v0 >= v1 {', '        } else if false {'),
    ('sib: a bigint series is an integer one', 'src/front.cho', '            def[2] = byte_of(1);\n        } else {\n            def[2] = byte_of(5);', '            def[2] = byte_of(5);\n        } else {\n            def[2] = byte_of(5);'),
    ("sib: a series' alias is not its column", 'src/front.cho', '            var cn = an;', '            var cn = 0 - 1;'),
    ('sib: a temporary table read without its name as alias', 'src/front.cho', '                if !aliased(sql, toks, i, n) {\n                    at = put_s(out, at, " ");', '                if false {\n                    at = put_s(out, at, " ");'),
    ('sib: public.N is the temporary table', 'src/front.cho', '                at = put(out, at, sql[last..tb(toks, i - 2)]);\n                at = put(out, at, sql[tb(toks, i)..te(toks, i)]);', '                at = put(out, at, sql[last..tb(toks, i - 2)]);\n                at = put_s(out, at, "\\"#d1\\" ");\n                at = put(out, at, sql[tb(toks, i)..te(toks, i)]);'),
    ('sib: the eighth temporary table is refused', 'src/temp.cho', 'pub fn max_own() -> [] int {\n    return 8;', 'pub fn max_own() -> [] int {\n    return 7;'),
    ('sib: on commit drop is kept past its commit', 'src/temp.cho', '(f % 2 == f_drop() || back && f / 2 % 2 == 1)', '(back && f / 2 % 2 == 1)'),
    ('sib: a rolled back temporary table is kept', 'src/temp.cho', '(f % 2 == f_drop() || back && f / 2 % 2 == 1)', '(f % 2 == f_drop())'),
    ('sib: a temporary table stays new after its commit', 'src/temp.cho', '                ti[a + 1] = f % 2;', '                ti[a + 1] = f;'),
    ('sib: two columns of one name are taken', 'src/temp.cho', '                        rc = 15;', '                        rc = 0;'),
    ("sib: a table dropped keeps its rows' count", 'src/temp.cho', '    ti[2] = ti[2] - nb;\n    ti[3] = ti[3] - nr;', '    ti[2] = ti[2] - nb;\n    ti[3] = ti[3] - 0;'),
    ('sib: the room forgets what it keeps', 'src/vtab.cho', '    vi[0] = vi[137];\n    vi[1] = vi[138];\n    vi[2] = vi[139];', '    vi[0] = 0;\n    vi[1] = rows_at();\n    vi[2] = 0;'),
    ('sib: a boolean is not cast for ||', 'src/eval.cho', '    return is_int(ty) || ty == 2 || ty == 7 || ty == 8 || ty == 15 || ty == 16 || ty == 30;', '    return is_int(ty) || ty == 7 || ty == 8 || ty == 15 || ty == 16 || ty == 30;'),
    ("sib: an aggregate's correlated argument takes no room", 'src/corr.cho', ' && !(place == 1 && in_aggregate(sql, toks, n, ps, i)) {', ' && !(place == 1 && false) {'),
    ("sib: coalesce's constant is dropped", 'src/corr.cho', '                if ca >= 0 {\n                    put(et, st, ", ");', '                if false {\n                    put(et, st, ", ");'),
    ('sib: a json_agg stays text', 'src/corr.cho', '                if js {\n                    put(et, st, "::json");', '                if false {\n                    put(et, st, "::json");'),
    ('sib: a default name is not cut', 'src/cmsg.cho', '    while n1 + n2 > 63 - over {', '    while false {'),
    ('sib: the shorter name is cut', 'src/cmsg.cho', '        if n1 > n2 {\n            n1 = n1 - 1;', '        if n1 < n2 {\n            n1 = n1 - 1;'),
    ('sib: two messages are one', 'src/cmsg.cho', '    } else if st == 1 && !exec.same(', '    } else if false && !exec.same('),
    ("sib: a key's name is the unique one's", 'src/cmsg.cho', 'table(w), "", "pkey")', 'table(w), "", "key")'),
    ("sib: a reference's name is the parent's", 'src/cmsg.cho', '        let l = object_name(nm, 0, child, row.col_name(cdef, col), "fkey");', '        let l = object_name(nm, 0, table(w), row.col_name(cdef, col), "fkey");'),
    ('sib: the first index is the one held', 'src/cmsg.cho', '                        if count == i {', '                        if count == 0 {'),
    ('sib: the first column is the null one', 'src/cmsg.cho', '        if int_of(r[at]) == 0 && (row.col_pk(', '        if (row.col_pk('),
    ('sib: the first check names the message', 'src/checks.cho', '            cmsg.check(w, i);', '            cmsg.check(w, 0);'),
    ("sib: a range's message is a check's", 'src/checks.cho', '    // (a range\'s name is not among the checks\': no message)\n    cmsg.unknown(w);', '    // (a range\'s name is not among the checks\': no message)\n    cmsg.clear(w);'),
    ('sib: an INSERT names no null column', 'src/execw.cho', '            cmsg.not_null(w, contents(w.cur)[0..rl]);', '            cmsg.unknown(w);'),
    ('sib: an UPDATE names no null column', 'src/execw.cho', '                        cmsg.not_null(w, contents(w.nrow)[0..ra]);', '                        cmsg.unknown(w);'),
    ("sib: an INSERT's unique index is not named", 'src/execw.cho', '                cmsg.unique_held(p, w, root);', '                cmsg.unknown(w);'),
    ("sib: an UPDATE's unique index is not named", 'src/uniq.cho', '                        cmsg.unique(p, w, root, i);', '                        cmsg.unknown(w);'),
    ("sib: an UPDATE's two indexes of one row name the first", 'src/uniq.cho', '                    if named {\n                        cmsg.unknown(w);', '                    if false {\n                        cmsg.unknown(w);'),
    ("sib: an INSERT's two indexes of one row name the first", 'src/uniq.cho', '            if h > 0 && found < 0 {\n                found = i;\n            } else if h > 0 {\n                // two', '            if h > 0 && found < 0 {\n                found = i;\n            } else if false {\n                // two'),
    ("sib: two references' columns name the first", 'src/refs.cho', '                } else if was != col {\n                    contents(w.cki)[k_out()] = 0 - 2;', '                } else if false {\n                    contents(w.cki)[k_out()] = 0 - 2;'),
    ("sib: an insert ... select names the row it met", 'src/execw.cho', '        if nd > 1 {\n            // (its rows are stored', '        if false {\n            // (its rows are stored'),
    ("sib: a row's reference is not named", 'src/refs.cho', '    return cmsg.fk_out(w, col);', '    return cmsg.unknown(w);'),
    ("sib: a DELETE's reference is not named", 'src/refs.cho', '                            cmsg.fk_in(w, cname[0..r % 1024], ent[6..6 + dl], col);', '                            cmsg.unknown(w);'),
    ('sib: two messages are not refused', 'src/drive.cho', '    if rc > 0 && cmsg.several(w) && cmsg.worded(rc) {', '    if false {'),
    ("sib: a statement keeps the last one's message", 'src/drive.cho', '    exec.stmts_clear(w);\n    cmsg.clear(w);', '    exec.stmts_clear(w);'),
    # what the sibling's checks found after 6dr (docs/m3-engine.md 6ds), judged by its part of the differential (ENGINE_CHECK_ONLY=nested); `nestrx:` by the
    # pattern operators' differential (tests/regex_check.py)
    # 1: the spelled form (src/spell.cho), and the aggregate items 6ci and 6do's room took
    ('nest: no correlation is probed', 'src/spell.cho', '        while k < nj && rc == 0 {\n            if own[k] == 0 {', '        while k < nj && rc == 0 {\n            if own[k] == 9 {'),
    ("nest: a probe's error is not refused", 'src/spell.cho', '    let rc = subq.scalar(pg, w, b, text[0..e], root);\n    if rc > 0 {\n        return exec.order_dependent();', '    let rc = subq.scalar(pg, w, b, text[0..e], root);\n    if rc > 0 {\n        return 0;'),
    ('nest: an inner table of 65 rows is taken', 'src/spell.cho', 'pub fn max_rows() -> [] int {\n    return 64;', 'pub fn max_rows() -> [] int {\n    return 65;'),
    ('nest: a write past the rows goes on as before', 'src/spell.cho', '        if write {\n            return (0 - 1, exec.too_big());', '        if false {\n            return (0 - 1, exec.too_big());'),
    ('nest: the own conjuncts do not choose the rows', 'src/spell.cho', 'items, ni, f0, w0, kept, nk, false, root);', 'items, ni, f0, w0, kept, 0, false, root);'),
    ('nest: a null correlation is true', 'src/spell.cho', '                        q = subq.put_text(out, q, "), false)");', '                        q = subq.put_text(out, q, "), true)");'),
    ("nest: the rows' disjuncts are and-ed", 'src/spell.cho', '            if r > 0 {\n                q = subq.put_text(out, q, " or ");', '            if r > 0 {\n                q = subq.put_text(out, q, " and ");'),
    ('nest: no row is true', 'src/spell.cho', '    if nd == 0 {\n        q = subq.put_text(out, q, "false");', '    if nd == 0 {\n        q = subq.put_text(out, q, "true");'),
    ('nest: a correlation is dropped from its disjunct', 'src/spell.cho', '            if own[k] == 0 {\n                if q + 24 > len(out) {', '            if own[k] == 0 && k > 0 {\n                if q + 24 > len(out) {'),
    ('nest: NOT IN is IN', 'src/spell.cho', '        q = subq.put_text(out, q, "(not ");', '        q = subq.put_text(out, q, "((");'),
    ("nest: in's item is not compared", 'src/spell.cho', '                q = subq.put_text(out, q, ") = ");', '                q = subq.put_text(out, q, ") <> ");'),
    ('nest: an OR is cut at its ANDs', 'src/subq.cho', '        } else if depth == 0 && parse.kw(sql, toks, k, n, "or") {\n            if z <= a', '        } else if false {\n            if z <= a'),
    ('nest: an inner column is written as itself', 'src/spell.cho', '            o = subq.put_range(buf, off[r * nc + k], off[r * nc + k + 1], out, o);\n            p = subq.raw_at(toks, refs[2 * k + 1], n, len(sql));', '            p = subq.raw_at(toks, refs[2 * k], n, len(sql));'),
    ('nest: a frame of a join is taken', 'src/spell.cho', '    if !one_table(sql, toks, t0, t1, n) {', '    if false {'),
    ('nest: a parameter of no type is taken', 'src/spell.cho', '        } else if toks[4 * i] == lex.t_param() && !(i + 1 < n && toks[4 * (i + 1)] == lex.t_cast()) {', '        } else if false {'),
    ("nest: an aggregate's EXISTS is spelled", 'src/spell.cho', '    if !subq.no_row_over_none(pg, w, b, sql, toks, n, s0 + 1, f0 - 1, f0, w0, root) {', '    if false {'),
    ("nest: an aggregate's EXISTS is keyed", 'src/subq.cho', ' || w0 <= f0 || !no_row_over_none(pg, w, b, sql, toks, n, s0 + 1, f0 - 1, f0, w0, root) {', ' || w0 <= f0 {'),
    ("nest: an aggregate's EXISTS is joined", 'src/corr.cho', '            if kind == k_exists() && !subq.no_row_over_none(', '            if false && !subq.no_row_over_none('),
    ('nest: every item gives no row over none', 'src/subq.cho', '== 0 && exec.count_of(w) == 0;', '== 0 && exec.count_of(w) >= 0;'),
    ("nest: the spelled EXISTS's refusal is dropped", 'src/pass.cho', 'false, root, contents(b.text), o);\n                    if why != 0 {', 'false, root, contents(b.text), o);\n                    if false {'),
    ("nest: NOT IN's not is lost", 'src/pass.cho', 'close, ls, nt, nt < i - 1, root, contents(b.text), o);', 'close, ls, nt, false, root, contents(b.text), o);'),
    ('nest: ORDER BY is no place of a value', 'src/subq.cho', ' || parse.kw(sql, toks, p, n, "on") || parse.kw(sql, toks, p, n, "by");', ' || parse.kw(sql, toks, p, n, "on");'),
    # 2: what is quiet in a join (src/execs.cho)
    ('nest: a LIKE pattern ending in a backslash is quiet', 'src/execs.cho', '    return slashes % 2 == 0;', '    return true;'),
    ('nest: NOT LIKE is not quiet', 'src/execs.cho', '    if op < 12 || op > 15 {', '    if op < 12 || op > 13 {'),
    ('nest: a LIKE pattern of a column is quiet', 'src/execs.cho', '    let pa = arg_at(e, at, 1);\n    if pa < 0 || pa + 6 > len(e) || int_of(e[pa]) != 1 || int_of(e[pa + 1]) != 2 {\n        return false;\n    }\n    var k', '    let pa = arg_at(e, at, 1);\n    if pa < 0 || pa + 6 > len(e) || int_of(e[pa]) != 1 && int_of(e[pa]) != 0 {\n        return false;\n    }\n    if int_of(e[pa]) == 0 {\n        return true;\n    }\n    var k'),
    ('nest: ~* is not quiet', 'src/execs.cho', '    if f == 4 || f == 5 || f == 24 || f == 25 {', '    if f == 4 || f == 5 || f == 25 {'),
    ('nest: repeat is not quiet', 'src/execs.cho', ' || f == 22 || f == 23 || f == 26 {', ' || f == 22 || f == 23 {'),
    ("nest: substr's count of a column is quiet", 'src/execs.cho', '        return ops == 2 || a2 >= 0 && int_lit(e, a2) && row.int_at(e, a2 + 2) >= 0;', '        return ops == 2 || a2 >= 0;'),
    ("nest: substr's start of a column is not quiet", 'src/execs.cho', '        if size < 1 || a1 < 0 {', '        if size < 1 || a1 < 0 || !int_lit(e, a1) {'),
    ("nest: an end before the first character is all of the text", 'src/bytefn.cho', '        if !over && last <= first {', '        if last >= 0 && last <= first {'),
    # 3 and 4: `~*`, `!~*`, repeat (src/parse.cho, src/lower.cho, src/eval.cho, src/bytefn.cho, src/regex.cho)
    ('nest: ~* is as tight as + and -', 'src/parse.cho', ' || code == o_irematch() || code == o_nirematch() {\n        return 7;', ' {\n        return 7;'),
    ('nest: ~* is ~', 'src/lower.cho', '                    r = wname_lit(out, sc, "texticregexeq");', '                    r = wname_lit(out, sc, "textregexeq");'),
    ('nest: !~* is not negated', 'src/eval.cho', '    if which == 5 || which == 25 {', '    if which == 5 {'),
    ('nest: ~* is an integer', 'src/eval.cho', '    if which >= 6 && which != 24 && which != 25 {', '    if which >= 6 && which != 25 {'),
    ('nest: ~* is no text function', 'src/eval.cho', '        if which >= 23 && which <= 25 {', '        if which == 23 {'),
    ('nest: repeat is no function', 'src/calls.cho', '    if name_is(e, at + 3, nl, "repeat") {\n        return 26;', '    if name_is(e, at + 3, nl, "repeat") {\n        return 0;'),
    ('nest: repeat past the arena is unsupported', 'src/eval.cho', '        if end < 0 {\n            return too_many();', '        if end < 0 {\n            return unsupported();'),
    ('nest: repeat once less', 'src/bytefn.cho', '    var k = 0;\n    while k < n {\n        var i = 0;\n        while i < sn {', '    var k = 1;\n    while k < n {\n        var i = 0;\n        while i < sn {'),
    ('nestrx: the case is never ignored', 'src/regex.cho', '    prog[room() - 1] = 1;', '    prog[room() - 1] = 0;'),
    ("nestrx: a character's other case is not taken", 'src/regex.cho', '        return c == prog[o + 1] || c2 == prog[o + 1];', '        return c == prog[o + 1];'),
    ("nestrx: a bracket's other case is not taken", 'src/regex.cho', ' == 1 || c2 != c && in_class(p, prog[o + 1], prog[o + 2], c2) == 1;', ' == 1;'),
    ('nest: letters beyond ASCII are folded', 'src/regex.cho', '    if c >= \'A\' && c <= \'Z\' {\n        return c + 32;\n    }\n    return c;', '    if c >= \'A\' && c <= \'Z\' {\n        return c + 32;\n    }\n    if c >= 192 && c <= 222 {\n        return c + 32;\n    }\n    if c >= 224 && c <= 254 {\n        return c - 32;\n    }\n    return c;'),
    # a read-only catalogue (docs/m3-engine.md 6dt), judged by its part of the differential (ENGINE_CHECK_ONLY=catalog); its patterns of branches (6dt 7) by the
    # pattern operators' differential (`regex:`, tests/regex_check.py)
    # 5: writes and the rest of the catalogue (src/isch.cho, src/front.cho)
    ('cat: a write to information_schema is taken', 'src/isch.cho', '            if name_is(sql, toks, j, n, "information_schema") || name_is(sql, toks, j, n, "pg_catalog") {', '            if name_is(sql, toks, j, n, "pg_catalog") {'),
    ("cat: a write to a bare name of pg_catalog's is taken", 'src/isch.cho', '        } else if in_pg_catalog(sql, toks, j, n) {\n            return true;', '        } else if false {\n            return true;'),
    ('cat: no write is looked at', 'src/front.cho', '    if isch.writes(sql, contents(b.fk), n) {', '    if false {'),
    ("cat: another view of information_schema is read as one of the two", 'src/isch.cho', '            if k == 0 || !place(sql, toks, i, n) ||', '            if !place(sql, toks, i, n) ||'),
    ("cat: pg_catalog's relations are read", 'src/isch.cho', '        } else if name_is(sql, toks, i, n, "pg_catalog") && is(sql, toks, i + 1, n, \'.\')', '        } else if name_is(sql, toks, i, n, "pg_catalogue") && is(sql, toks, i + 1, n, \'.\')'),
    ("cat: the names of pg_catalog's are not found", 'src/isch.cho', '            if same2(t[s..e], nm) {', '            if same2(t[a..e], nm) {'),
    ('cat: the views are not computed', 'src/isch.cho', '        } else if nv > 0 {\n            var flags = 0;', '        } else if false {\n            var flags = 0;'),
    ("cat: the catalogue's refusal is lost", 'src/front.cho', '    } else if ci != 0 - 1 {\n        return told(b, ci);', '    } else if false {\n        return told(b, ci);'),
    # 4: the connection's temporary tables
    ('cat: a view is read beside a temporary table', 'src/isch.cho', '    if held {\n        // the connection', '    if false {\n        // the connection'),
    # 1: the columns not built, not known, and `*`
    ('cat: a column not built is read', 'src/isch.cho', '        if unbuilt(sql, toks, i, n) {', '        if false {'),
    ('cat: a column not known is read', 'src/isch.cho', '            if unknown(sql, toks, i, n, flags) {', '            if false {'),
    ("cat: the identity's columns are known", 'src/isch.cho', '    if flags / 2 % 2 == 1 && (name_is(sql, toks, i, n, "is_identity")', '    if flags / 2 % 2 == 7 && (name_is(sql, toks, i, n, "is_identity")'),
    ('cat: generation_expression is known', 'src/isch.cho', '    return flags / 4 % 2 == 1 && name_is(sql, toks, i, n, "generation_expression");', '    return false;'),
    ("cat: one view's flags are the last's", 'src/isch.cho', '                        flags = either(flags, f);\n                    }\n                }\n                v = v + 1;', '                        flags = f;\n                    }\n                }\n                v = v + 1;'),
    ("cat: `*` is read", 'src/isch.cho', "int_of(sql[toks[4 * j + 1]]) == '*' && (j == s0 + 1", "int_of(sql[toks[4 * j + 1]]) == '#' && (j == s0 + 1"),
    # 2: PostgreSQL's own rows (the probe)
    ('cat: an outer join is read', 'src/isch.cho', '            if (kw(sql, toks, j, n, "left") || kw(sql, toks, j, n, "right") || kw(sql, toks, j, n, "full"))', '            if (kw(sql, toks, j, n, "lefty") || kw(sql, toks, j, n, "right") || kw(sql, toks, j, n, "full"))'),
    ("cat: a probe that counts PostgreSQL's rows is let through", 'src/isch.cho', '            if exec.row_byte(w, at) == 1 && row.int_at(exec.rows_of(w), at + 1) == 0 {', '            if exec.row_byte(w, at) == 1 {'),
    ("cat: the probe holds no row of PostgreSQL's", 'src/isch.cho', '                ok = o > 0 && vtab.add(contents(w.vti), contents(w.vt), one[0..o]);', '                ok = o > 0;'),
    ("cat: the probe holds the first column of each relation only", 'src/isch.cho', '                    c = e + 1;\n                }', '                    c = z;\n                }'),
    ('cat: an OR beside the ANDs is cut at them', 'src/isch.cho', '                    } else if !has_or {\n                        cut = true;', '                    } else {\n                        cut = true;'),
    ("cat: a BETWEEN's AND cuts the condition", 'src/isch.cho', '                    if between {\n                        between = false;\n                    } else if', '                    if false {\n                        between = false;\n                    } else if'),
    ('cat: the last condition is not probed', 'src/isch.cho', '            var cut = j == z;', '            var cut = false;'),
    ("cat: a column the probe has not is usable", 'src/isch.cho', '                if !single || !probed(sql, toks, j, n, kind) {\n                    return false;', '                if false {\n                    return false;'),
    ('cat: column_name is probed of `tables`', 'src/isch.cho', ' || kind == 2 && name_is(sql, toks, j, n, "column_name");', ' || name_is(sql, toks, j, n, "column_name");'),
    ('cat: the probe is the first view\'s for each', 'src/isch.cho', '                        rc = run_probe(pg, w, b, text[0..pl], kind, root);', '                        rc = run_probe(pg, w, b, text[0..pl], vs[1], root);'),
    # 1: the rows
    ("cat: a table's type is a view's", 'src/isch.cho', '                o = text_s(one, o, "BASE TABLE");', '                o = text_s(one, o, "VIEW");'),
    ('cat: a table is not insertable into', 'src/isch.cho', '                o = text_s(one, o, "YES");\n                o = text_s(one, o, "NO");', '                o = text_s(one, o, "NO");\n                o = text_s(one, o, "NO");'),
    ("cat: a key's column may be null", 'src/isch.cho', '    if tables.not_null(e, c) || row.col_pk(def, c) > 0 || ident {', '    if tables.not_null(e, c) || ident {'),
    ("cat: a text's octet length is null", 'src/isch.cho', '    if ty == row.t_text() {\n        o = int_v(out, o, 1073741824);', '    if false {\n        o = int_v(out, o, 1073741824);'),
    ("cat: an integer's precision is 64 bits", 'src/isch.cho', '            bits = 32;', '            bits = 64;'),
    ('cat: every type has a datetime precision', 'src/isch.cho', '    if row.is_time(ty) {\n        o = int_v(out, o, 6);', '    if true {\n        o = int_v(out, o, 6);'),
    ('cat: ordinal_position counts from 0', 'src/isch.cho', '    o = int_v(out, o, c + 1);', '    o = int_v(out, o, c);'),
    ('cat: dtd_identifier counts from 0', 'src/isch.cho', '    o = num_v(out, o, c + 1);', '    o = num_v(out, o, c);'),
    ('cat: a generated column is NEVER', 'src/isch.cho', '    if gen {\n        o = text_s(out, o, "ALWAYS");', '    if false {\n        o = text_s(out, o, "ALWAYS");'),
    ("cat: a time's udt_name is its data_type", 'src/isch.cho', '    if ty == row.t_ts() {\n        return "timestamp";', '    if ty == row.t_ts() {\n        return "timestamp without time zone";'),
    ("cat: an identity's is_nullable is YES", 'src/isch.cho', '    if tables.not_null(e, c) || row.col_pk(def, c) > 0 || ident {', '    if tables.not_null(e, c) && !ident || row.col_pk(def, c) > 0 && !ident {'),
    ("cat: only the first table's columns", 'src/isch.cho', '                    c = c + 1;\n                }\n            }\n        }\n    }\n    if rc < 0 {\n        return (rc, 0);\n    }\n    vtab.keep(contents(w.vti));\n    return (k, flags);', '                    c = c + 1;\n                }\n                going = false;\n            }\n        }\n    }\n    if rc < 0 {\n        return (rc, 0);\n    }\n    vtab.keep(contents(w.vti));\n    return (k, flags);'),
    ('cat: a counter of a table is a table', 'src/isch.cho', '        if !(t == 1 || t == 2 || t == 3 || t == 4 || t == 9 || t == 10 || t == 11 || t == 12) {', '        if !(t == 1 || t == 3 || t == 4 || t == 9 || t == 10 || t == 11 || t == 12) {'),
    # 1: column_default as PostgreSQL writes it
    ("cat: a negative integer's default is bare", 'src/isch.cho', '                l = put_s(t, l, "\'::integer");', '                l = put_s(t, l, "\'");'),
    ("cat: a text's default is not cast", 'src/isch.cho', '                l = put_s(t, l, "\'::text");', '                l = put_s(t, l, "\'");'),
    ("cat: a quote in a text's default is not doubled", 'src/isch.cho', "                    if int_of(s[i]) == '\\'' {", '                    if false {'),
    ('cat: a text a bare number could give is known', 'src/isch.cho', '            if ty == row.t_json() || !bare_like(s) {', '            if ty == row.t_json() || true {'),
    ("cat: a bigint's default in integer's range is known", 'src/isch.cho', '            } else if ty == row.t_int() && !small {', '            } else if ty == row.t_int() {'),
    ("cat: a time's default is a timestamp with time zone", 'src/isch.cho', '            if ty == row.t_tstz() {\n                l = put_s(t, l, "\'::timestamp with time zone");', '            if true {\n                l = put_s(t, l, "\'::timestamp with time zone");'),
    ("cat: now() is not the default", 'src/isch.cho', '        o = text_s(out, o, "now()");', '        o = null_v(out, o);'),
    ("cat: false is true", 'src/isch.cho', '            if int_of(e[da + 1]) == 1 {\n                l = put_s(t, 0, "true");', '            if true {\n                l = put_s(t, 0, "true");'),
    ("cat: a negative number is written as its digits", 'src/isch.cho', "        out[o + k] = byte_of('0' - x % 10);", "        out[o + k] = byte_of('0' + x % 10);"),
    # 3: the types (src/otype.cho, src/eval.cho, src/answer.cho, src/row.cho, src/derived.cho, src/temp.cho)
    ("cat: a view's column is answered as a text", 'src/otype.cho', '        if row.is_catalogue(c) {\n            return c;', '        if false {\n            return c;'),
    ('cat: coalesce of a view\'s column is a text', 'src/otype.cho', '    return word(f, "coalesce") || word(f, "nullif")', '    return word(f, "nullif")'),
    ("cat: a CASE of a view's column is a text", 'src/otype.cho', '    if tag == 9 && results_catalogue(w, e, at) ||', '    if tag == 9 && false ||'),
    ("cat: a grouped item's type is the evaluator's", 'src/execs.cho', '            ty = otype.item(w, e, expr_at(w, i), ty);', '            ty = ty + 0;'),
    ("cat: an item's type is the evaluator's", 'src/execs.cho', '            ty = otype.item(w, e, contents(w.pos)[exec.p_item() + i], ty);', '            ty = ty + 0;'),
    ("cat: a name is sent as a text", 'src/answer.cho', '        // the catalogue\'s `sql_identifier`, sent as its base type (docs/m3-engine.md 6dt 3)\n        return 19;', '        return 25;'),
    ("cat: a character varying is sent as a text", 'src/answer.cho', "        // its `character_data` and `yes_or_no`\n        return 1043;", '        return 25;'),
    ("cat: the evaluator reads a view's column as its own type", 'src/row.cho', '    if is_catalogue(ty) {\n        return 3;', '    if false {\n        return 3;'),
    ("cat: a derived table of a view's column is refused", 'src/derived.cho', '        if (ty < 1 || ty > 8) && !row.is_catalogue(ty) {', '        if ty < 1 || ty > 8 {'),
    ("cat: a temporary table of a view's column is refused", 'src/temp.cho', ' || (ty < 1 || ty > 8) && !row.is_catalogue(ty) {', ' || ty < 1 || ty > 8 {'),
    ("cat: catalog-type is engine-unsupported", 'src/codes.cho', '        return "catalog-type";', '        return "engine-unsupported";'),
    # 8: the work of a join's nested loop
    ("cat: a join's work is not bounded", 'src/execs.cho', '                if spent > max_work() {', '                if false {'),
    ("cat: a join's work is not kept", 'src/execs.cho', '                contents(w.pos)[exec.p_tab() + 1] = spent;', '                contents(w.pos)[exec.p_tab() + 2] = spent;'),
    # (not a mutant: without `join_load`'s 0 the count is found at 0 at each statement's start all the same, by a path not found; measured with
    # `tests/engine_catalog.py`'s 24 joins of about a tenth of the work each, docs/m3-engine.md 6dt as built)
    ("cat: the WHERE's sets of rows cost nothing", 'src/execs.cho', 'contents(w.pos)[exec.p_tab() + 1] + len(e) / 2;', 'contents(w.pos)[exec.p_tab() + 1];'),
    # pg_catalog's relations that psql's \d, \dt, \dn and \l read (docs/m3-engine.md 6ee), judged by its part of the differential (ENGINE_CHECK_ONLY=pgcat)
    ("pgcat: the probe holds no index of public's", 'src/pgcat.cho', '            ok = add(w, one, o);\n            at = at + 2 + l', '            ok = o > 0;\n            at = at + 2 + l'),
    ('pgcat: the probe holds no TOAST table', 'src/pgcat.cho', '        ok = ok && pr(w, one, "t", 99, false, "pg_toast", true) && pr(w', '        ok = ok && pr(w'),
    ('pgcat: a TOAST table is visible', 'src/pgcat.cho', 'pr(w, one, "t", 99, false, "pg_toast", true)', 'pr(w, one, "t", 99, true, "pg_toast", true)'),
    ('pgcat: the probe holds no view of information_schema', 'src/pgcat.cho', ' && named_rows(w, one, "v", 13256, false, "information_schema", jdbcrows.info_names(true));', ';'),
    ("pgcat: a probe that counts PostgreSQL's rows is let through", 'src/pgcat.cho', '            if exec.row_byte(w, at) == 1 && row.int_at(exec.rows_of(w), at + 1) == 0 {', '            if exec.row_byte(w, at) == 1 {'),
    ('pgcat: pg_class on the null side of a LEFT JOIN is read', 'src/pgcat.cho', '(kw(sql, toks, i0 - 2, n, "left") ||', '(kw(sql, toks, i0 - 2, n, "lefty") ||'),
    ('pgcat: a RIGHT JOIN is read', 'src/pgcat.cho', '            if kw(sql, toks, j, n, "right") ||', '            if kw(sql, toks, j, n, "righty") ||'),
    ('pgcat: an ON that says more joins the schemas', 'src/pgcat.cho', '            if kw(sql, toks, b, n, "on") && (after && !kw(sql, toks, e, n, "and")) {', '            if kw(sql, toks, b, n, "on") && after {'),
    ("pgcat: the schema's oid is written as the kind", 'src/pgcat.cho', '                p = isch.put_s(text, p, ".relnamespace");', '                p = isch.put_s(text, p, ".relkind");'),
    ("pgcat: the schema's name is written as the kind", 'src/pgcat.cho', '                p = isch.put_s(text, p, ".nspname");', '                p = isch.put_s(text, p, ".relkind");'),
    ('pgcat: two oids compared are refused', 'src/pgcat.cho', '    if eq(sql, toks, j + 3, n) && oid_at(sql, toks, n, occ, no, j + 4) {', '    if false && oid_at(sql, toks, n, occ, no, j + 4) {'),
    ('pgcat: every relation has one oid', 'src/pgcat.cho', '                    let o = class_row(one, rel_oid(num), name, "r", 2, ', '                    let o = class_row(one, rel_oid(0), name, "r", 2, '),
    ("pgcat: an oid in an expression is the evaluator's integer", 'src/otype.cho', '    if ty != row.t_bool() && any_oid(w, e, at) {', '    if false {'),
    ("pgcat: a CASE's conditions are its results", 'src/otype.cho', '        if i % 2 == 1 || i == 2 * pairs {', '        if true {'),
    ('pgcat: an oid is a text to the evaluator', 'src/row.cho', '    if ty == 21 || ty == 22 {\n        return 1;', '    if ty == 21 || ty == 22 {\n        return 3;'),
    ('pgcat: an oid is sent as an integer', 'src/answer.cho', '    if ty == row.t_oid() || ty == row.t_oidk() {\n        return 26;', '    if ty == row.t_oid() || ty == row.t_oidk() {\n        return 23;'),
    ('pgcat: a "char" is sent as a text', 'src/answer.cho', '        // `pg_catalog`\'s `"char"` and `oid` (docs/m3-engine.md 6ee 3)\n        return 18;', '        return 25;'),
    ('pgcat: the owner is read from another column', 'src/pgcat.cho', 'kind == 5 && isch.name_is(sql, toks, c, n, "relowner")', 'kind == 5 && isch.name_is(sql, toks, c, n, "relname")'),
    ('pgcat: pg_table_is_visible is another function', 'src/pgcat.cho', '    if isch.name_is(sql, toks, f, n, "pg_table_is_visible") {', '    if isch.name_is(sql, toks, f, n, "pg_table_is_visibl") {'),
    # (6eu) `array_to_string`'s second argument: a string of one byte, a newline (psql's `E'\\n'`, a plain string by the time it is read)
    ("pgcat: array_to_string takes a string that begins with a newline", 'src/pgcat.cho', "toks[4 * (i + 6) + 2] == 1 && int_of(sql[toks[4 * (i + 6) + 1]]) == 10", "toks[4 * (i + 6) + 2] >= 1 && int_of(sql[toks[4 * (i + 6) + 1]]) == 10"),
    ("pgcat: array_to_string takes a string of any one byte", 'src/pgcat.cho', "toks[4 * (i + 6) + 2] == 1 && int_of(sql[toks[4 * (i + 6) + 1]]) == 10", "toks[4 * (i + 6) + 2] == 1 && int_of(sql[toks[4 * (i + 6) + 1]]) >= 0"),
    ('pgcat: an unaliased call is named by its column', 'src/pgcat.cho', '    if !(e + 1 >= n || is(sql, toks, e + 1, n, \',\') || kw(sql, toks, e + 1, n, "from")', '    if true || !(e + 1 >= n || is(sql, toks, e + 1, n, \',\') || kw(sql, toks, e + 1, n, "from")'),
    ("pgcat: the branch's encoding is SQL_ASCII", 'src/pgcat.cho', '                o = isch.text_s(one, o, "UTF8");', '                o = isch.text_s(one, o, "SQL_ASCII");'),
    ('pgcat: a branch allows no connection', 'src/pgcat.cho', '                o = bool_v(one, o, false);\n                o = bool_v(one, o, true);', '                o = bool_v(one, o, false);\n                o = bool_v(one, o, false);'),
    ('pgcat: public is owned by postgres', 'src/pgcat.cho', 'ns(w, one, 2200, "public", 6171, "pg_database_owner")', 'ns(w, one, 2200, "public", 10, "postgres")'),
    ("pgcat: heap is an index's method", 'src/pgcat.cho', 'am(w, one, 2, "heap", "t")', 'am(w, one, 2, "heap", "i")'),
    ('pgcat: a table is temporary', 'src/pgcat.cho', '    o = isch.text_s(one, o, "p");', '    o = isch.text_s(one, o, "t");'),
    ('pgcat: an identity has no sequence', 'src/pgcat.cho', '                if ic >= 0 {\n                    let col = row.col_name(', '                if false {\n                    let col = row.col_name('),
    ("pgcat: a sequence's name past 63 bytes is taken", 'src/pgcat.cho', '            if l > 63 || hidden(name) || has(names, nl, name) {', '            if hidden(name) || has(names, nl, name) {'),
    ("pgcat: a sequence's name that is taken is taken again", 'src/pgcat.cho', '            if l > 63 || hidden(name) || has(names, nl, name) {', '            if l > 63 || hidden(name) {'),
    ('pgcat: a table named pg_ is read', 'src/pgcat.cho', "int_of(name[1]) == 'g' && int_of(name[2]) == '_';", "int_of(name[1]) == 'g' && int_of(name[2]) == '-';"),
    ('pgcat: a temporary table is held beside pg_catalog', 'src/pgcat.cho', '        } else if no > 0 && contents(w.tmi)[0] != 0 && vtab.kept(contents(w.vti)) > 0 {', '        } else if false {'),
    ("pgcat: a name of the room's is read", 'src/pgcat.cho', '        } else if no > 0 && sp {', '        } else if false {'),
    ('pgcat: a relation not built is read beside one that is', 'src/pgcat.cho', ' || rel == i && isch.in_pg_catalog(sql, toks, i, n)) {', ' || false) {'),
    # psql's \d TABLE, its first three statements (docs/m3-engine.md 6ef): the oids, the lookup, the row of pg_class, the columns
    ('pgcat: an oid of PostgreSQL\'s own is the engine\'s', 'src/pgdesc.cho', 'pub fn first_oid() -> [] int {\n    return 16384;', 'pub fn first_oid() -> [] int {\n    return 0;'),
    ('pgcat: a literal oid is read wrong', 'src/pgdesc.cho', "        v = v * 10 + c - '0';", "        v = v * 10 + c - '1';"),
    ('pgcat: an oid compared with a literal is refused', 'src/pgcat.cho', '    if eq(sql, toks, j + 3, n) && pgdesc.lit_oid(sql, toks, j + 4, n) >= 0 {', '    if false {'),
    ('pgcat: an oid is no item', 'src/pgcat.cho', '    if kw(sql, toks, j - 1, n, "select") {\n        return true;\n    }\n    if !is(sql, toks, j - 1, n, \',\') {', '    if false {\n        return true;\n    }\n    if !is(sql, toks, j - 1, n, \',\') {'),
    ('pgcat: an oid in a sum is an item', 'src/pgcat.cho', '    if !(a >= n || is(sql, toks, a, n, \',\') || kw(sql, toks, a, n, "from")', '    if !(true || is(sql, toks, a, n, \',\') || kw(sql, toks, a, n, "from")'),
    ('pgcat: the probe takes a name beginning pg_', 'src/pgdesc.cho', "int_of(sql[s + 1]) == 'g' && int_of(sql[s + 2]) == '_' {", "int_of(sql[s + 1]) == 'g' && int_of(sql[s + 2]) == '-' {"),
    ('pgcat: the probe takes an oid of PostgreSQL\'s own', 'src/pgdesc.cho', '    if name(sql, toks, a + 2, n, "oid") && lit_oid(sql, toks, a + 4, n) >= first_oid() {', '    if name(sql, toks, a + 2, n, "oid") && lit_oid(sql, toks, a + 4, n) >= 0 {'),
    ('pgcat: an index is probed with no name', 'src/pgcat.cho', '            o = isch.text_v(one, o, inames[at + 1..at + 1 + l]);', '            o = isch.null_v(one, o);'),
    ("pgcat: information_schema's rows have no name", 'src/pgcat.cho', 'named_rows(w, one, "r", 13256, false, "information_schema", jdbcrows.info_names(false))', 'pr(w, one, "r", 13256, false, "information_schema", false)'),
    ('pgcat: a name is probed as any', 'src/pgcat.cho', '                p = isch.put_s(text, p, "\')");', '                p = isch.put_s(text, p, "\' or true)");'),
    ('pgcat: a key is named otherwise', 'src/pgdesc.cho', '    let s = "_pkey";', '    let s = "_pkex";'),
    ('pgcat: a key\'s name is not cut', 'src/pgdesc.cho', '    if n1 > 63 - 5 {', '    if n1 > 63 {'),
    ('pgcat: the head of the log ends the reading of the catalog', 'src/pgdesc.cho', 'if nk < 5 || nk > 255 || commit.be(contents(w.key2), 0, 4) != 0 || t < 1', 'if nk < 6 || nk > 255 || commit.be(contents(w.key2), 0, 4) != 0 || t < 1'),
    ('pgcat: the index entries are not read', 'src/pgdesc.cho', '                if t == 1 && nk >= 6 {', '                if t == 99 && nk >= 6 {'),
    ('pgcat: an index named as a relation is read', 'src/pgcat.cho', '            } else if t > 0 || ident_named(seqs, sl, name)', '            } else if ident_named(seqs, sl, name)'),
    ('pgcat: an index named as a sequence is read', 'src/pgdesc.cho', '            contents(w.key)[4] = byte_of(3);\n            kl = 5;', '            contents(w.key)[4] = byte_of(4);\n            kl = 5;'),
    ('pgcat: an index named as an identity\'s sequence is read', 'src/pgcat.cho', '|| ident_named(seqs, sl, name) ||', '||'),
    ('pgcat: two indexes of one name are read', 'src/pgcat.cho', ' || named_after(inames, il, at, name) {', ' {'),
    ('pgcat: a check is not counted', 'src/pgdesc.cho', '                        fs[3 * at + 1] = fs[3 * at + 1] + 1;', '                        fs[3 * at + 1] = fs[3 * at + 1];'),
    ('pgcat: a range is no check', 'src/pgdesc.cho', '        if tables.range_at(e, i) >= 0 {\n            c = c + 1;', '        if tables.range_at(e, i) >= 0 {\n            c = c;'),
    ('pgcat: a reference has no triggers', 'src/pgdesc.cho', '                    } else {\n                        fs[3 * at + 2] = 1;', '                    } else {\n                        fs[3 * at + 2] = 0;'),
    ('pgcat: a sequence has an identity of its own', 'src/pgcat.cho', '        o = isch.text_s(one, o, "n");\n    }', '        o = isch.text_s(one, o, "d");\n    }'),
    ('pgcat: reloftype is another', 'src/pgcat.cho', '    return isch.text_s(one, o, "-");', '    return isch.text_s(one, o, "x");'),
    ('pgcat: OPERATOR() is kept', 'src/pgdesc.cho', '        } else if kw(sql, toks, i, n, "operator") && is(sql, toks, i + 1, n, \'(\')', '        } else if kw(sql, toks, i, n, "operatorx") && is(sql, toks, i + 1, n, \'(\')'),
    ('pgcat: COLLATE is kept', 'src/pgdesc.cho', '        } else if kw(sql, toks, i, n, "collate") && name(sql, toks, i + 1, n, "pg_catalog")', '        } else if kw(sql, toks, i, n, "collatex") && name(sql, toks, i + 1, n, "pg_catalog")'),
    ('pgcat: a whole match is kept a pattern', 'src/pgdesc.cho', '            if a >= 0 {\n                skip = 7;', '            if false {\n                skip = 7;'),
    ('pgcat: a pattern of any byte is a name', 'src/pgpat.cho', '        } else if special(c) {\n            return (codes.cat_pattern(), 0);', '        } else if false {\n            return (codes.cat_pattern(), 0);'),
    ('pgcat: psql\'s CASE of reloftype is named as its column', 'src/pgdesc.cho', '                    o = isch.put_s(out, o, " AS reloftype");', '                    o = isch.put_s(out, o, "");'),
    ('pgcat: the join of the TOAST table is kept', 'src/pgdesc.cho', '            skip = dropped_join(sql, toks, i, n);', '            skip = 0;'),
    ('pgcat: a TOAST table read is left out', 'src/pgdesc.cho', '    if u != 2 {\n        return 0;', '    if u < 2 {\n        return 0;'),
    ('pgcat: all a statement read is left out', 'src/pgcat.cho', '        } else if no == 0 && first != 0 {', '        } else if false {'),
    ('pgcat: the subquery of a default is kept', 'src/pgdesc.cho', '        } else if is(sql, toks, i, n, \'(\') && seq(sql, toks, i, n, attrdef_form(), al) > 0 {', '        } else if false {'),
    ('pgcat: the subquery of a default is named as its column', 'src/pgdesc.cho', '                        o = isch.put_s(out, o, " AS pg_get_expr");', '                        o = isch.put_s(out, o, "");'),
    ('pgcat: the subquery of a collation is a text', 'src/pgdesc.cho', '                    o = isch.put_s(out, o, ".\\"#l\\"");', '                    o = isch.put_s(out, o, ".\\"#f\\"");'),
    ('pgcat: a form\'s alias is any name', 'src/pgdesc.cho', '            } else if !isch.names_same(sql, toks, al[slot], j, n) {\n                return 0 - 1;', '            } else if false {\n                return 0 - 1;'),
    ('pgcat: pg_attribute is read untied', 'src/pgdesc.cho', '            if !tied {\n                return codes.cat_system();', '            if false {\n                return codes.cat_system();'),
    ('pgcat: an oid of PostgreSQL\'s own ties', 'src/pgdesc.cho', 'eq_at(sql, toks, j + 3, n) && lit_oid(sql, toks, j + 4, n) >= first_oid() && ends(', 'eq_at(sql, toks, j + 3, n) && lit_oid(sql, toks, j + 4, n) >= 0 && ends('),
    ('pgcat: a tie under an OR ties', 'src/pgdesc.cho', '            if or_beside(sql, toks, n, wh + 1) {\n                return codes.cat_system();', '            if false {\n                return codes.cat_system();'),
    ('pgcat: a tie in an ON ties', 'src/pgdesc.cho', '            let wh = isch.first_at(sql, toks, fr + 1, f1, n, 1);', '            let wh = fr;'),
    ('pgcat: an undeclared identity\'s attidentity is read', 'src/pgdesc.cho', '(name(sql, toks, j, n, "attidentity") ||', '(name(sql, toks, j, n, "attidentityx") ||'),
    ('pgcat: an undeclared identity\'s atthasdef is read', 'src/pgdesc.cho', '|| name(sql, toks, j, n, "atthasdef") ||', '|| name(sql, toks, j, n, "atthasdefx") ||'),
    ('pgcat: an unknown default is read', 'src/pgdesc.cho', '        if flags % 2 == 1 && name(sql, toks, j, n, "#x") {', '        if false {'),
    ('pgcat: a generated column is known', 'src/pgdesc.cho', '    } else if gen {\n        o = isch.null_v(one, o);\n        f = 1;', '    } else if gen {\n        o = isch.null_v(one, o);\n        f = 0;'),
    ('pgcat: a system column is another', 'src/pgdesc.cho', 'fixed(w, one, rel, "ctid", 27, 0 - 1)', 'fixed(w, one, rel, "ctid", 28, 0 - 1)'),
    ('pgcat: a sequence\'s value is an integer', 'src/pgdesc.cho', 'fixed(w, one, rel, "last_value", 20, 1)', 'fixed(w, one, rel, "last_value", 23, 1)'),
    ('pgcat: a key may be null', 'src/pgdesc.cho', '    let notnull = tables.not_null(e, c) || row.col_pk(def, c) > 0 || ident;', '    let notnull = tables.not_null(e, c) || ident;'),
    ('pgcat: now() is written otherwise', 'src/pgdesc.cho', '        o = isch.text_s(one, o, "now()");', '        o = isch.text_s(one, o, "now");'),
    ('pgcat: json is a text', 'src/pgdesc.cho', '    if ty == row.t_json() {\n        return 114;', '    if ty == row.t_json() {\n        return 25;'),
    ('pgcat: a text has no collation', 'src/pgdesc.cho', '    if ty == 25 {\n        o = isch.int_v(one, o, 100);', '    if ty == 25 {\n        o = isch.int_v(one, o, 0);'),
    ('pgcat: format_type writes timestamptz', 'src/pgdesc.cho', '        return "timestamp with time zone";', '        return "timestamptz";'),
    ('pgcat: format_type of a sum is read', 'src/pgcat.cho', '            if fk == 5 && !is(sql, toks, i + 5, n, \',\') {', '            if false {'),
    ('pgcat: the test program lists no database', 'src/drive.cho', '        subq.main_only(b);', '        subq.main_only(b);\n        contents(b.dbs)[0] = byte_of(0);'),
    ('pgcat: catalog-function is engine-unsupported', 'src/codes.cho', '        return "catalog-function";', '        return "engine-unsupported";'),
    ('pgcat: catalog-oid is engine-unsupported', 'src/codes.cho', '        return "catalog-oid";', '        return "engine-unsupported";'),
    # the rest of psql's \d TABLE (docs/m3-engine.md 6eg), judged by the same part of the differential
    ("pgcat: psql's white space is kept", 'src/pgfoot.cho', '        if space(c) {\n            gap = o > 0;', '        if space(c) {\n            gap = false;'),
    ('pgcat: two oids of a statement may differ', 'src/pgfoot.cho', '            } else if k - i != dl || !exec.same(s, i, dl, s, da, dl) {', '            } else if false {'),
    ("pgcat: a statement may go on after psql's", 'src/pgfoot.cho', '    if i != len(s) {\n        return 0 - 1;\n    }\n    return oid;', '    return oid;'),
    ("pgcat: the indexes of PostgreSQL's own relations are the room's", 'src/pgfoot.cho', '    if oid < pgdesc.first_oid() {', '    if oid < 0 {'),
    ('pgcat: the footer is not read', 'src/front.cho', '        fl = pgfoot.rewrite(pg, w, sql, root, ft);', '        fl = 0 - 1;'),
    ("pgcat: a policy's expressions keep the room's names", 'src/pgfoot.cho', 'A.e2 AS pg_get_expr, A.e3 AS pg_get_expr', 'A.e2, A.e3'),
    ('pgcat: the indexes in the order of their names', 'src/pgfoot.cho', '        return " A ORDER BY A.indisprimary DESC, A.relname";', '        return " A ORDER BY A.relname";'),
    ('pgcat: the checks in the order kept', 'src/pgfoot.cho', '    if k == 1 || k == 2 || k == 3 {', '    if k == 2 || k == 3 {'),
    ('pgcat: the references in the order of their columns', 'src/pgfoot.cho', '    if k == 1 || k == 2 || k == 3 {', '    if k == 1 || k == 3 {'),
    ('pgcat: the references to a table in the order kept', 'src/pgfoot.cho', '    if k == 1 || k == 2 || k == 3 {', '    if k == 1 || k == 2 {'),
    ("pgcat: a reference's table is a text", 'src/pgfoot.cho', 'sametable:b conname:n condef:t ontable:r', 'sametable:b conname:n condef:t ontable:t'),
    ('pgcat: contype is a text', 'src/pgfoot.cho', 'pg_get_constraintdef:t contype:c condeferrable:b', 'pg_get_constraintdef:t contype:t condeferrable:b'),
    ('pgcat: regclass is sent as oid', 'src/answer.cho', "    if ty == row.t_regclass() {\n        // (`pg_catalog`'s `regclass`: docs/m3-engine.md 6eg 1)\n        return 2205;", "    if ty == row.t_regclass() {\n        // (`pg_catalog`'s `regclass`: docs/m3-engine.md 6eg 1)\n        return 26;"),
    ('pgcat: the references to a table are not read', 'src/pgfoot.cho', '    if kind <= 3 && oid < pgdesc.seq_oid(0) {', '    if kind <= 2 && oid < pgdesc.seq_oid(0) {'),
    ("pgcat: another table's rows", 'src/pgfoot.cho', '            if commit.be(contents(w.ent), 0, 4) == num && nk - 4 <= len(name)', '            if commit.be(contents(w.ent), 0, 4) >= num && nk - 4 <= len(name)'),
    ('pgcat: a key is a unique constraint', 'src/pgfoot.cho', "            rc = index_row(w, pk, true, true, idef[0..dl], cdef[0..cl], 'p');", "            rc = index_row(w, pk, true, true, idef[0..dl], cdef[0..cl], 'u');"),
    ('pgcat: an index is not valid', 'src/pgfoot.cho', '        o = bool_v(one, o, false);\n        o = bool_v(one, o, true);\n        o = isch.text_v(one, o, idef);', '        o = bool_v(one, o, false);\n        o = bool_v(one, o, false);\n        o = isch.text_v(one, o, idef);'),
    ("pgcat: a plain index has a constraint's columns", 'src/pgfoot.cho', '            o = isch.nulls(one, o, 4);', '            o = isch.nulls(one, o, 3);\n            o = isch.text_s(one, o, "x");'),
    ('pgcat: a unique index is not', 'src/pgfoot.cho', '    let unique = flags / 2 % 2 == 1;', '    let unique = false;'),
    ('pgcat: a unique constraint is an index', 'src/pgfoot.cho', '    let constraint = flags / 4 % 2 == 1;', '    let constraint = false;'),
    ('pgcat: a partial index is whole', 'src/pgfoot.cho', '    if flags % 2 == 1 {\n        c = cond;', '    if false {\n        c = cond;'),
    ("pgcat: an index's columns run together", 'src/pgfoot.cho', '            p = pgexpr.put_s(out, p, ", ");', '            p = pgexpr.put_s(out, p, ",");'),
    ('pgcat: an index of a table of the same length', 'src/pgfoot.cho', '                    if tl == len(name) && exec.same(vb, 0, tl, name, 0, tl) {', '                    if tl == len(name) {'),
    ('pgcat: an index is not USING btree', 'src/pgfoot.cho', '    p = pgexpr.put_s(out, p, " USING btree ");', '    p = pgexpr.put_s(out, p, " ");'),
    ("pgcat: a range is no check of the footer's", 'src/pgfoot.cho', '            if ra >= 0 {\n                let cn = row.col_name(def, c);', '            if false {\n                let cn = row.col_name(def, c);'),
    ('pgcat: a range beside a check of its column', 'src/pgfoot.cho', '    if nk >= kl && exec.same(next, 0, kl, key, 0, kl) {\n        return 1;', '    if false {\n        return 1;'),
    ('pgcat: a check the engine does not print is left out', 'src/pgfoot.cho', '                        rc = codes.cat_function();\n                        going = false;\n                    } else {\n                        var o = isch.text_v(one, 0, next[9..nk]);', '                        going = false;\n                    } else {\n                        var o = isch.text_v(one, 0, next[9..nk]);'),
    ("pgcat: a range's bounds are not both", 'src/pgexpr.cho', '    p = put_s(out, p, " <= ");\n    p = int_const(out, p, hi);', '    p = put_s(out, p, " < ");\n    p = int_const(out, p, hi);'),
    ('pgcat: a reference is not on its table', 'src/pgfoot.cho', '            o = bool_v(one, o, true);\n            o = isch.text_v(one, o, cname);', '            o = bool_v(one, o, false);\n            o = isch.text_v(one, o, cname);'),
    ('pgcat: a reference is named otherwise', 'src/pgfoot.cho', '    return exec.copy("_fkey", 0, 5, out, o);', '    return exec.copy("_fke", 0, 4, out, o);'),
    ("pgcat: a reference's name is not cut", 'src/pgfoot.cho', '    if l > 63 || l > len(out) {', '    if l > len(out) {'),
    ('pgcat: a reference cascades', 'src/pgfoot.cho', '    if action == 1 {\n        p = pgexpr.put_s(out, p, " ON DELETE CASCADE");', '    if action == 2 {\n        p = pgexpr.put_s(out, p, " ON DELETE CASCADE");'),
    ('pgcat: a reference sets nothing null', 'src/pgfoot.cho', '    } else if action == 2 {', '    } else if action == 3 {'),
    ('pgcat: the reference to a table forgets its action', 'src/pgfoot.cho', '                            let dl = fkey_def(col[0..cl], name, mycol[0..mc], int_of(rval[0]), cdef);', '                            let dl = fkey_def(col[0..cl], name, mycol[0..mc], 0, cdef);'),
    ('pgcat: two constraints may have one name', 'src/pgfoot.cho', '                if m == l && exec.same(names, at + 1, l, names, p + 1, m) {\n                    rc = codes.cat_system();', '                if false {\n                    rc = codes.cat_system();'),
    ("pgcat: a key's name is no constraint's", 'src/pgfoot.cho', '                nl = pgdesc.key_name(names, nl, tn);', '                nl = nl;'),
    ("pgcat: a range's name is no constraint's", 'src/pgfoot.cho', '                        nl = part3(names, nl, tn, row.col_name(def, c), "_check");', '                        nl = nl;'),
    ("pgcat: a unique constraint's name is no constraint's", 'src/pgfoot.cho', '                        if tl + 6 < nv && int_of(vb[tl + 5]) / 4 % 2 == 1 {', '                        if false {'),
    ("pgcat: a check's name is no constraint's", 'src/pgfoot.cho', '                    } else if t == 9 && nk > 9 {', '                    } else if t == 99 && nk > 9 {'),
    ("pgcat: a reference's name is no constraint's", 'src/pgfoot.cho', '                    } else if t == 10 && nk == 11 && nv > 5 {', '                    } else if t == 99 && nk == 11 && nv > 5 {'),
    ('pgcat: an index named as a key', 'src/pgfoot.cho', '        let nr = pgcat.named_so(pg, w, root);\n        if nr < 0 {\n            return nr;', '        let nr = pgcat.named_so(pg, w, root);\n        if false {\n            return nr;'),
    ('pgcat: a keyword is a plain name', 'src/pgexpr.cho', '    return !keyword(name);', '    return true;'),
    ('pgcat: a capital is a plain name', 'src/pgexpr.cho', "        let ok = c >= 'a' && c <= 'z' || c == '_' || i > 0 && c >= '0' && c <= '9';", "        let ok = c >= 'a' && c <= 'z' || c >= 'A' && c <= 'Z' || c == '_' || i > 0 && c >= '0' && c <= '9';"),
    ('pgcat: a negative integer is plain', 'src/pgexpr.cho', '    if small && v >= 0 {\n        return decimal(out, at, v);', '    if small {\n        return decimal(out, at, v);'),
    ('pgcat: a bigint is an integer', 'src/pgexpr.cho', '    if small {\n        return put_s(out, o, "\'::integer");', '    if true {\n        return put_s(out, o, "\'::integer");'),
    ('pgcat: an OR in an AND has no parentheses', 'src/pgexpr.cho', '        let paren = op == 7 && parent == 6 || parent == 1;', '        let paren = parent == 1;'),
    ('pgcat: an AND in an OR has parentheses', 'src/pgexpr.cho', '        let paren = op == 7 && parent == 6 || parent == 1;', '        let paren = op == 7 && parent == 6 || parent == 1 || op == 6 && parent == 7;'),
    ('pgcat: an AND in a NOT has no parentheses', 'src/pgexpr.cho', '        let paren = op == 7 && parent == 6 || parent == 1;', '        let paren = op == 7 && parent == 6;'),
    ('pgcat: a NOT in a NOT has no parentheses', 'src/pgexpr.cho', '        if parent == 1 {\n            p = put_s(out, p, "(");\n        }\n        p = put_s(out, p, "NOT ");', '        if false {\n            p = put_s(out, p, "(");\n        }\n        p = put_s(out, p, "NOT ");'),
    ('pgcat: IS NOT NULL is IS NULL', 'src/pgexpr.cho', '        if int_of(e[at + 1]) == 2 {\n            p = put_s(out, p, " IS NULL");', '        if int_of(e[at + 1]) >= 2 {\n            p = put_s(out, p, " IS NULL");'),
    ('pgcat: <> is !=', 'src/pgexpr.cho', '        return " <> ";', '        return " != ";'),
    ('pgcat: LIKE is written LIKE', 'src/pgexpr.cho', '        return " ~~ ";', '        return " LIKE ";'),
    ('pgcat: NOT ILIKE is NOT LIKE', 'src/pgexpr.cho', '    return " !~~* ";', '    return " !~~ ";'),
    ('pgcat: % is /', 'src/pgexpr.cho', '    return " % ";', '    return " / ";'),
    ('pgcat: arithmetic has no parentheses', 'src/pgexpr.cho', '        var p = put_s(out, o, "(");\n        p = operand(e, notes, def, l, 1, out, p);', '        var p = o;\n        p = operand(e, notes, def, l, 1, out, p);'),
    ("pgcat: a text's quote is not doubled", 'src/pgexpr.cho', "        if int_of(e[at + 6 + i]) == '\\'' {\n            out[p] = byte_of('\\'');", "        if false {\n            out[p] = byte_of('\\'');"),
    ('pgcat: a text has no type', 'src/pgexpr.cho', '    return put_s(out, p, "\'::text");', '    return put_s(out, p, "\'");'),
    ('pgcat: true is false', 'src/pgexpr.cho', '    if cls == 3 && kind == 4 {\n        return put_s(out, o, "true");', '    if cls == 3 && kind == 4 {\n        return put_s(out, o, "false");'),
    ('pgcat: ~* is ~', 'src/pgexpr.cho', '            opt = " ~* ";', '            opt = " ~ ";'),
    ('pgcat: NOT IN is IN', 'src/pgexpr.cho', '        let neg = int_of(e[at + 1]) == 1;', '        let neg = false;'),
    ('pgcat: an IN of a bigint is printed', 'src/pgexpr.cho', '        if cls != 1 && cls != 2 || ty == row.t_int() {', '        if cls != 1 && cls != 2 {'),
    ("pgcat: length is not known as a comparison's", 'src/pgexpr.cho', '    if tag == 4 && called(e, at, "length") {', '    if tag == 4 && called(e, at, "lengthx") {'),
    ('pgcat: length is not printed', 'src/pgexpr.cho', '        if !called(e, at, "length") || commit.be(e, at + 9, 4) != 1', '        if !called(e, at, "lengthx") || commit.be(e, at + 9, 4) != 1'),
    ('pgcat: a negated constant is its value', 'src/pgexpr.cho', '        return int_const(out, o, 0 - row.int_at(e, at + 4));', '        return int_const(out, o, row.int_at(e, at + 4));'),
    # psql's \\di, \\du and \\df (docs/m3-engine.md 6ek), judged by the same part of the differential
    ("pgcat: psql's lists are not read", 'src/front.cho', '        let pl = pglists.rewrite(pg, w, sql, root, px);', '        let pl = 0 - 1;'),
    ("pgcat: a list may go on after psql's text", 'src/pglists.cho', '    if p + len(no) + len(t) == l && pgpat.starts(sq[0..l], p, no)', '    if pgpat.starts(sq[0..l], p, no)'),
    ('pgcat: \\df is not one of them', 'src/pglists.cho', 'fn kinds() -> [] int {\n    return 11;', 'fn kinds() -> [] int {\n    return 2;'),
    ('pgcat: the indexes in the order found', 'src/pglists.cho', '        return " A ORDER BY A.e0, A.e1";', '        return " A";'),
    ("pgcat: an index's name keeps the room's", 'src/pglists.cho', 'A.e1 AS \\"Name\\", A.e2 AS \\"Type\\"', 'A.e1, A.e2 AS \\"Type\\"'),
    ("pgcat: \\di's schema is a text", 'src/pglists.cho', '"e0:n e1:n e2:t e3:n e4:n"', '"e0:t e1:n e2:t e3:n e4:n"'),
    ("pgcat: \\df's type is a name", 'src/pglists.cho', '    return "e0:n e1:n e2:t e3:t e4:t";', '    return "e0:n e1:n e2:t e3:t e4:n";'),
    ('pgcat: rolvaliduntil is a text', 'src/pglists.cho', 'rolconnlimit:i rolvaliduntil:z rolreplication:b', 'rolconnlimit:i rolvaliduntil:t rolreplication:b'),
    ('pgcat: rolvaliduntil is a timestamp', 'src/isch.cho', '            ty = row.t_tstz();\n        }', '            ty = row.t_ts();\n        }'),
    ("pgcat: postgres has a connection limit", 'src/pglists.cho', '        o = isch.int_v(one, o, 0 - 1);', '        o = isch.int_v(one, o, 0);'),
    ('pgcat: postgres does not bypass row security', 'src/pglists.cho', '                    o = bool_v(one, o, sup);\n                    o = bool_v(one, o, sup);\n                    rc = add(w, one, o);', '                    o = bool_v(one, o, sup);\n                    o = bool_v(one, o, false);\n                    rc = add(w, one, o);'),
    ('pgcat: postgres is no superuser', 'src/pglists.cho', '            let sup = z - a == 8;', '            let sup = false;'),
    ('pgcat: no role', 'src/pglists.cho', '    } else if kind == 1 || kind == 3 {\n        rc = role_rows(', '    } else if kind == 9 || kind == 3 {\n        rc = role_rows('),
    ('pgcat: an index pg_ is listed', 'src/pglists.cho', "    if len(name) >= 3 && int_of(name[0]) == 'p' && int_of(name[1]) == 'g' && int_of(name[2]) == '_' {", '    if false {'),
    ('pgcat: a temporary table hides no index', 'src/pglists.cho', '    if (f[7] == 0 || f[6] == 1) && temp.find(w, name) > 0 {', '    if false {'),
    ("pgcat: \\di takes any name PostgreSQL gave", 'src/pglists.cho', '        var nr = pgcat.named_so(pg, w, root);', '        var nr = 0;'),
    ("pgcat: \\di takes constraints of one name", 'src/pglists.cho', '            nr = pgfoot.names_once(pg, w, root);', '            nr = 0;'),
    ('pgcat: no key is an index', 'src/pglists.cho', '                    rc = index_row(w, kn[1..kk], tn[0..tl], pb, f);', '                    rc = 0;'),
    ('pgcat: an index is its own table', 'src/pglists.cho', '            rc = index_row(w, idx[at + 1..at + 1 + l], idx[at + 2 + l..at + 2 + l + tl], pb, f);', '            rc = index_row(w, idx[at + 1..at + 1 + l], idx[at + 1..at + 1 + l], pb, f);'),
    ('pgcat: an index is a table', 'src/pglists.cho', '        o = isch.text_s(one, o, "index");', '        o = isch.text_s(one, o, "table");'),
    ("pgcat: an index's owner is another", 'src/pglists.cho', '        o = isch.text_s(one, o, "postgres");\n        o = isch.text_v(one, o, table);', '        o = isch.text_s(one, o, "Postgres");\n        o = isch.text_v(one, o, table);'),
    ("pgcat: an index's schema is another", 'src/pglists.cho', '        var o = isch.text_s(one, 0, "public");', '        var o = isch.text_s(one, 0, "main");'),
    # psql's + forms and name patterns (docs/m3-engine.md 6en), judged by the same part of the differential
    ('pgcat: a size is answered', 'src/pgcat.cho', '        if sz {\n            rc = codes.cat_size();', '        if false {\n            rc = codes.cat_size();'),
    ('pgcat: pg_table_size is no size', 'src/pgcat.cho', 'isch.name_is(sql, toks, j, n, "pg_table_size")', 'isch.name_is(sql, toks, j, n, "pg_table_sizex")'),
    ('pgcat: pg_database_size is no size', 'src/pgcat.cho', 'isch.name_is(sql, toks, j, n, "pg_database_size")', 'isch.name_is(sql, toks, j, n, "pg_database_sizex")'),
    ('pgcat: a pattern prepass refuses is too big', 'src/pgcat.cho', '            if l2 < 0 - 1 {\n                // (a pattern psql does not write: 6en 1)\n                no = l2;', '            if false {\n                // (a pattern psql does not write: 6en 1)\n                no = l2;'),
    ('pgcat: a pattern is probed as its negation', 'src/pgcat.cho', '                p = isch.put_s(text, p, ".relname ~ \'");', '                p = isch.put_s(text, p, ".relname !~ \'");'),
    ('pgcat: a pattern reaches no TOAST table', 'src/pgcat.cho', '                if pgpat.may_begin(2, sql[fa..fz], "pg_toast_") {', '                if false {'),
    ("pgcat: pg_catalog's tables have no name", 'src/pgcat.cho', 'named_rows(w, one, "r", 11, true, "pg_catalog", pgsys.rel_names(\'r\'))', 'pr(w, one, "r", 11, true, "pg_catalog", false)'),
    ("pgcat: a schema's privileges are another's", 'src/pgcat.cho', '        o = isch.text_s(one, o, "pg_database_owner=UC/pg_database_owner\\n=U/pg_database_owner");', '        o = isch.text_s(one, o, "postgres=UC/postgres\\n=U/postgres");'),
    ('pgcat: public has no comment', 'src/pgcat.cho', '        return isch.text_s(one, o, "standard public schema");', '        return isch.null_v(one, o);'),
    ('pgcat: obj_description is not read', 'src/pgcat.cho', '    if isch.name_is(sql, toks, f, n, "obj_description") {', '    if isch.name_is(sql, toks, f, n, "obj_descriptionx") {'),
    ('pgcat: obj_description of any catalog', 'src/pgcat.cho', "            if fk == 6 && !(is(sql, toks, i + 5, n, ',')", "            if false && !(is(sql, toks, i + 5, n, ',')"),
    ("pgcat: a schema's privileges are its oid", 'src/pgcat.cho', '    if fk == 4 && kind == 6 && isch.name_is(sql, toks, c, n, "nspacl") {\n        return "#a";', '    if fk == 4 && kind == 6 && isch.name_is(sql, toks, c, n, "nspacl") {\n        return "#o";'),
    ('pgcat: a pattern is probed as no condition', 'src/pgdesc.cho', '        if pgpat.psql_regex(sql[s..e]) {\n            return (3, s, e);', '        if false {\n            return (3, s, e);'),
    ("pgcat: a name of psql's pattern is matched as a pattern", 'src/pgdesc.cho', '                    if kind == 1 {\n                        o = isch.put_s(out, o, " = ");', '                    if kind == 9 {\n                        o = isch.put_s(out, o, " = ");'),
    ("pgcat: \\d+'s options are read", 'src/pgdesc.cho', '        if rel > 0 {\n            // psql', '        if false {\n            // psql'),
    ("pgcat: \\d+'s options are not named", 'src/pgdesc.cho', '                    o = isch.put_s(out, o, " AS array_to_string");', '                    o = isch.put_s(out, o, "");'),
    ("pgcat: \\d+'s comment of a column is read", 'src/pgdesc.cho', '        } else if cdesc > 0 {', '        } else if false {'),
    ("pgcat: \\d+'s comment of a column is not named", 'src/pgdesc.cho', '                    o = isch.put_s(out, o, " AS col_description");', '                    o = isch.put_s(out, o, "");'),
    ("pgcat: \\d+'s TOAST join is kept", 'src/pgdesc.cho', '        u = u - 1;', '        u = u;'),
    ('pgcat: a text is stored plain', 'src/pgdesc.cho', '    if ty == 25 || ty == 114 || ty == 17 {\n        at = isch.text_s(one, at, "x");', '    if ty == 114 || ty == 17 {\n        at = isch.text_s(one, at, "x");'),
    ("pgcat: a statistics target is an integer", 'src/pgdesc.cho', 'attstattarget:s #c:t', 'attstattarget:i #c:t'),
    ("pgcat: a pattern's . is a name's", 'src/pgpat.cho', "        if c == '.' {\n            name = false;", "        if c == '.' {\n            name = true;"),
    ("pgcat: a backslash before any character is psql's", 'src/pgpat.cho', '            if i + 1 >= n - 2 || !special(int_of(v[i + 1])) {', '            if false {'),
    ('pgcat: a name passes another of its length', 'src/pgpat.cho', '            if int_of(p[i]) != int_of(s[i]) {\n                return 0;', '            if false {\n                return 0;'),
    ('pgcat: a pattern passes nothing', 'src/pgpat.cho', '    if m > 0 {\n        return 1;', '    if m > 5 {\n        return 1;'),
    ('pgcat: blanks are not squashed', 'src/pgpat.cho', '            gap = o > 0;', '            gap = false;'),
    ("pgcat: a pattern's . may not begin a name", 'src/pgpat.cho', "        if kind == 2 && c == '.' {\n            return true;", "        if kind == 2 && c == '.' {\n            return false;"),
    ('pgcat: a pattern may begin any name', 'src/pgpat.cho', '        if c != int_of(pre[j]) {\n            return false;', '        if false {\n            return false;'),
    ("pgcat: a list's name pattern is not read", 'src/pglists.cho', '    if f[0] > 0 {\n        let r = pgpat.passes(f[0], pb[f[1]..f[2]], name);', '    if false {\n        let r = pgpat.passes(f[0], pb[f[1]..f[2]], name);'),
    ("pgcat: a list's schema pattern is not read", 'src/pglists.cho', '    if f[3] > 0 {\n        let r = pgpat.passes(f[3], pb[f[4]..f[5]], schema);', '    if false {\n        let r = pgpat.passes(f[3], pb[f[4]..f[5]], schema);'),
    ('pgcat: a list keeps what is not visible', 'src/pglists.cho', '    if f[6] == 1 && !visible {', '    if false {'),
    ("pgcat: a list's visibility is not read", 'src/pglists.cho', '            f[6] = 1;\n            p = p + 5 + len(vis);', '            f[6] = 0;\n            p = p + 5 + len(vis);'),
    ("pgcat: \\di's pattern reaches no index of pg_catalog's", 'src/pglists.cho', '        r = keeps_any(pb, f, "pg_catalog", pgsys.rel_names(\'i\'), true);', '        r = 0;'),
    ("pgcat: \\di's pattern reaches no TOAST index", 'src/pglists.cho', '            } else if sch == 1 && (f[0] == 0 || pgpat.may_begin(f[0], pb[f[1]..f[2]], "pg_toast_")) {', '            } else if false {'),
    ('pgcat: a visible TOAST index', 'src/pglists.cho', '        if r == 0 && f[6] == 0 {', '        if r == 0 {'),
    ('pgcat: the TOAST indexes are in any schema', 'src/pglists.cho', '            if f[3] > 0 {\n                sch = pgpat.passes(f[3], pb[f[4]..f[5]], "pg_toast");', '            if false {\n                sch = pgpat.passes(f[3], pb[f[4]..f[5]], "pg_toast");'),
    ("pgcat: \\df's pattern reaches no function of pg_catalog's", 'src/pglists.cho', '            r = keeps_any(pb, f, "pg_catalog", pgsys.proc_names(part), true);', '            r = 0;'),
    ("pgcat: \\df's pattern reaches no function of information_schema's", 'src/pglists.cho', '            r = keeps_any(pb, f, "information_schema", pgsys.info_procs(), false);', '            r = 0;'),
    ("pgcat: what a pattern reaches of PostgreSQL's is listed", 'src/pglists.cho', '    if r > 0 {\n        return codes.cat_system();', '    if false {\n        return codes.cat_system();'),
    ("pgcat: \\du lists PostgreSQL's roles", 'src/pglists.cho', '            if f[7] == 0 && !sup {', '            if false {'),
    ("pgcat: \\du+'s description is a name", 'src/pglists.cho', 'rolvaliduntil:z description:t', 'rolvaliduntil:z description:n'),
    ("pgcat: \\dn's publications are not read", 'src/pglists.cho', '        if z > 0 && z + len(tail(k)) == l && pgpat.starts(sq[0..l], z, tail(k)) {', '        if false {'),
    ('pgcat: \\di keeps every index', 'src/pglists.cho', '    let keep = keeps(pb, f, "public", name, true);', '    let keep = 1;'),
    ("pgcat: a pattern's string is any string", 'src/pglists.cho', '    if z < 0 || !pgpat.starts(sq[0..l], z, " COLLATE pg_catalog.default") {', '    if z < 0 {'),
    # psql's \dv, \ds, \dT and \dx (docs/m3-engine.md 6ep), judged by `pgcat` (tests/engine_pgmore.py)
    ("pgcat: \\dx+'s objects are not one of them", 'src/pglists.cho', 'fn kinds() -> [] int {\n    return 11;', 'fn kinds() -> [] int {\n    return 10;'),
    ("pgcat: \\dT is not psql's", 'src/pglists.cho', '    if k == 6 {\n        return "SELECT n.nspname as \\"Schema\\", pg_catalog.format_type', '    if k == 66 {\n        return "SELECT n.nspname as \\"Schema\\", pg_catalog.format_type'),
    ("pgcat: \\dT+ is not psql's", 'src/pglists.cho', '    if k == 7 {\n        return "SELECT n.nspname as \\"Schema\\", pg_catalog.format_type', '    if k == 77 {\n        return "SELECT n.nspname as \\"Schema\\", pg_catalog.format_type'),
    ("pgcat: \\dx is not psql's", 'src/pglists.cho', 'e.extversion AS \\"Version\\"', 'e.extversion AS \\"version\\"'),
    ("pgcat: \\dx+'s extensions are not psql's", 'src/pglists.cho', '        return "SELECT e.extname, e.oid FROM pg_catalog.pg_extension e";', '        return "SELECT e.extname, e.oid FROM pg_catalog.pg_extension x";'),
    ("pgcat: \\dx+'s objects are not psql's", 'src/pglists.cho', 'FROM pg_catalog.pg_depend WHERE', 'FROM pg_catalog.pg_depends WHERE'),
    ('pgcat: \\dT has no conditions of its own', 'src/pglists.cho', '    if k == 6 || k == 7 {\n        return " AND n.nspname <> \'pg_catalog\'', '    if k == 66 || k == 7 {\n        return " AND n.nspname <> \'pg_catalog\''),
    ("pgcat: \\dT's name is not read", 'src/pglists.cho', '        return "(t.typname";', '        return "(t.typnam";'),
    ("pgcat: \\dx's name is not read", 'src/pglists.cho', '        return "e.extname";', '        return "e.extnam";'),
    ('pgcat: \\dx has a schema', 'src/pglists.cho', 'fn schema_var(k: int) -> [] &static [byte] {\n    if k == 1 || k == 3 || k == 8 || k == 9 {', 'fn schema_var(k: int) -> [] &static [byte] {\n    if k == 1 || k == 3 {'),
    ('pgcat: \\dx has a visibility', 'src/pglists.cho', '    if k == 1 || k == 3 || k == 8 || k == 9 {\n        return "";\n    }\n    if k == 6 || k == 7 {', '    if k == 1 || k == 3 {\n        return "";\n    }\n    if k == 6 || k == 7 {'),
    ("pgcat: \\dT's visibility is not read", 'src/pglists.cho', '        return "pg_catalog.pg_type_is_visible(t.oid)";', '        return "pg_catalog.pg_type_is_visibl(t.oid)";'),
    ('pgcat: \\dT is ordered otherwise', 'src/pglists.cho', '        return " ORDER BY 1, 2";', '        return " ORDER BY 1,2";'),
    ("pgcat: \\dx+'s objects are ordered otherwise", 'src/pglists.cho', '        return " AND deptype = \'e\' ORDER BY 1";', '        return " AND deptype = \'e\' ORDER BY 2";'),
    ("pgcat: \\dT's name is a name", 'src/pglists.cho', '        return "e0:n e1:t e2:t";', '        return "e0:n e1:n e2:t";'),
    ("pgcat: \\dT+'s internal name is a text", 'src/pglists.cho', '        return "e0:n e1:t e2:n e3:t e4:t e5:n e6:t e7:t";', '        return "e0:n e1:t e2:t e3:t e4:t e5:n e6:t e7:t";'),
    ("pgcat: \\dx's schema is a text", 'src/pglists.cho', '        return "e0:n e1:t e2:n e3:t";', '        return "e0:n e1:t e2:t e3:t";'),
    ("pgcat: an extension's oid is an integer", 'src/pglists.cho', '        return "extname:n oid:o";', '        return "extname:n oid:i";'),
    ("pgcat: an object's description is a name", 'src/pglists.cho', '        return "e0:t";', '        return "e0:n";'),
    ("pgcat: \\dT's description is named otherwise", 'src/pglists.cho', 'A.e1 AS \\"Name\\", A.e2 AS \\"Description\\" FROM ', 'A.e1 AS \\"Name\\", A.e2 AS \\"Comment\\" FROM '),
    ("pgcat: \\dT+'s internal name is named otherwise", 'src/pglists.cho', 'A.e2 AS \\"Internal name\\"', 'A.e2 AS \\"Internal\\"'),
    ("pgcat: \\dx's version is named otherwise", 'src/pglists.cho', 'A.e1 AS \\"Version\\"', 'A.e1 AS \\"version\\"'),
    ("pgcat: an extension's oid is named otherwise", 'src/pglists.cho', '        return "SELECT A.extname, A.oid FROM ";', '        return "SELECT A.extname, A.oid AS id FROM ";'),
    ("pgcat: an object's description is named otherwise", 'src/pglists.cho', 'A.e0 AS \\"Object description\\"', 'A.e0 AS \\"Object\\"'),
    ("pgcat: \\dx+'s objects are no statement of psql's", 'src/pglists.cho', '    if k == 5 || k == 10 {', '    if k == 5 {'),
    ("pgcat: \\dx+'s oid is not read", 'src/pglists.cho', '            if k == 10 {\n                return oid_of(sq[0..l], p, z, f);', '            if false {\n                return oid_of(sq[0..l], p, z, f);'),
    ("pgcat: \\dT's conditions begin with WHERE", 'src/pglists.cho', '    var first = k != 0 && k != 6 && k != 7;', '    var first = k != 0;'),
    ("pgcat: \\dT's name is compared once", 'src/pglists.cho', '        if k == 6 || k == 7 {\n            q1 = type_twice(', '        if false {\n            q1 = type_twice('),
    ("pgcat: \\dT's second comparison is of any function", 'src/pglists.cho', '    if n <= 0 || !pgpat.starts(sq, e, w) || e + len(w) + n > len(sq) {', '    if n <= 0 || e + len(w) + n > len(sq) {'),
    ("pgcat: \\dT's two patterns may differ", 'src/pglists.cho', '    if !isch.same2(sq[a..a + n], sq[b..b + n]) || !pgpat.starts(sq, b + n, " COLLATE pg_catalog.default)") {', '    if !pgpat.starts(sq, b + n, " COLLATE pg_catalog.default)") {'),
    ("pgcat: \\dT's second comparison is in any collation", 'src/pglists.cho', '    if !isch.same2(sq[a..a + n], sq[b..b + n]) || !pgpat.starts(sq, b + n, " COLLATE pg_catalog.default)") {', '    if !isch.same2(sq[a..a + n], sq[b..b + n]) {'),
    ('pgcat: an empty oid is 0', 'src/pglists.cho', "    if n < 1 || n > 10 || n > 1 && int_of(sq[a + 1]) == '0' {", "    if n > 10 || n > 1 && int_of(sq[a + 1]) == '0' {"),
    ('pgcat: an oid may have any number of digits', 'src/pglists.cho', "    if n < 1 || n > 10 || n > 1 && int_of(sq[a + 1]) == '0' {", "    if n < 1 || n > 1 && int_of(sq[a + 1]) == '0' {"),
    ("pgcat: an oid's leading 0 is decimal", 'src/pglists.cho', "    if n < 1 || n > 10 || n > 1 && int_of(sq[a + 1]) == '0' {", '    if n < 1 || n > 10 {'),
    ('pgcat: an oid may be other than digits', 'src/pglists.cho', "        if c < '0' || c > '9' {\n            return codes.cat_oid();", '        if false {\n            return codes.cat_oid();'),
    ('pgcat: an oid may be 2^32 or more', 'src/pglists.cho', '    if v > 4294967295 {', '    if false {'),
    ("pgcat: \\dx+'s oid is not kept", 'src/pglists.cho', '    f[0] = v;\n    return 1;', '    f[0] = 0;\n    return 1;'),
    ("pgcat: a type's names are cut at their blanks", 'src/pglists.cho', '        if int_of(names[z]) == sep {', "        if int_of(names[z]) == ' ' {"),
    ("pgcat: \\dT's pattern reaches no type of pg_catalog's", 'src/pglists.cho', '        r = keeps_sep(pb, f, "pg_catalog", pgsys.type_names(0), true, \',\');', '        r = 0;'),
    ("pgcat: pg_catalog's types are not visible", 'src/pglists.cho', '        r = keeps_sep(pb, f, "pg_catalog", pgsys.type_names(0), true, \',\');', '        r = keeps_sep(pb, f, "pg_catalog", pgsys.type_names(0), false, \',\');'),
    ("pgcat: \\dT's pattern reaches no domain of information_schema's", 'src/pglists.cho', '            r = keeps_sep(pb, f, "information_schema", pgsys.type_names(1), false, \',\');', '            r = 0;'),
    ("pgcat: information_schema's domains are visible", 'src/pglists.cho', '            r = keeps_sep(pb, f, "information_schema", pgsys.type_names(1), false, \',\');', '            r = keeps_sep(pb, f, "information_schema", pgsys.type_names(1), true, \',\');'),
    ('pgcat: no extension', 'src/pglists.cho', '    } else if kind >= 8 {\n        rc = ext_rows(', '    } else if kind >= 80 {\n        rc = ext_rows('),
    ('pgcat: plpgsql is made of nothing', 'src/pglists.cho', '        if f[0] != 13608 {', '        if f[0] != 1 {'),
    ('pgcat: plpgsql is made of another function', 'src/pglists.cho', 'function plpgsql_inline_handler(internal),', 'function plpgsql_inline_handler(),'),
    ('pgcat: \\dx keeps every extension', 'src/pglists.cho', '    let keep = keeps(pb, f, "pg_catalog", "plpgsql", true);', '    let keep = 1;'),
    ("pgcat: plpgsql's oid is another", 'src/pglists.cho', '            o = isch.int_v(one, o, 13608);', '            o = isch.int_v(one, o, 13609);'),
    ("pgcat: \\dx+ lists \\dx's columns", 'src/pglists.cho', '        if kind == 9 {\n            o = isch.int_v(', '        if kind == 99 {\n            o = isch.int_v('),
    ("pgcat: plpgsql's version is another", 'src/pglists.cho', '            o = isch.text_s(one, o, "1.0");', '            o = isch.text_s(one, o, "1.1");'),
    ('pgcat: plpgsql is in public', 'src/pglists.cho', '            o = isch.text_s(one, o, "pg_catalog");', '            o = isch.text_s(one, o, "public");'),
    ('pgcat: plpgsql has no description', 'src/pglists.cho', '            o = isch.text_s(one, o, "PL/pgSQL procedural language");', '            o = isch.text_s(one, o, "");'),
    ("pgcat: a type's name as format_type prints it is not held", 'src/pgsys.cho', ',timestamp with time zone,', ',timestamp with time zonX,'),
    ("pgcat: a domain's name as format_type prints it is not held", 'src/pgsys.cho', 'information_schema.yes_or_no,', 'information_schema.yes_or_nX,'),
    # (not a mutant: `type_twice`'s -1 left unread goes on as a position of -1, which no condition begins at, and the statement is no statement of psql's
    # all the same: refused `catalog-relation` either way; and `\dx`'s conditions of no pattern, "", are the pattern's with none written)
    # 7: a pattern of branches (src/regex.cho)
    ('regex: a pattern of branches is its first', 'src/regex.cho', '                if found == 0 {\n                    let m = matches(p[a..z], prog, s);', '                if a == 0 {\n                    let m = matches(p[a..z], prog, s);'),
    ("regex: `|` in a bracket expression cuts the pattern", 'src/regex.cho', "        } else if c == '[' {\n            var k = i + 1;\n            if k < n && int_of(p[k]) == '^' {\n                k = k + 1;\n            }\n            if k < n && int_of(p[k]) == ']' {\n                k = k + 1;\n            }\n            var open = true;\n            while open && k < n {\n                if int_of(p[k]) == '[' && k + 1 < n && int_of(p[k + 1]) == ':' {\n                    k = k + 2;\n                    while k + 1 < n && !(int_of(p[k]) == ':' && int_of(p[k + 1]) == ']') {\n                        k = k + 1;\n                    }\n                    k = k + 2;\n                } else if int_of(p[k]) == '\\\\' {\n                    k = k + 2;\n                } else if int_of(p[k]) == ']' {\n                    open = false;\n                } else {\n                    k = k + 1;\n                }\n            }\n            i = k + 1;", "        } else if c == '#' {\n            i = i + 1;"),
    ("regex: `|` after a backslash cuts the pattern", 'src/regex.cho', "        if c == '\\\\' {\n            i = i + 2;\n        } else if c == '[' {\n            var k = i + 1;", "        if c == '#' {\n            i = i + 2;\n        } else if c == '[' {\n            var k = i + 1;"),
    ('regex: an empty branch is read', 'src/regex.cho', '            if z == a && (z < len(p) || a > 0) || compile(p[a..z], prog) < 0 {\n                found = unsupported();', '            if compile(p[a..z], prog) < 0 {\n                found = unsupported();'),
    ("regex: a branch's case is not ignored", 'src/regex.cho', '                if fold_case {\n                    fold(prog);', '                if false {\n                    fold(prog);'),
    ('regex: a branch outside the subset is quiet', 'src/regex.cho', '            if z == a && (z < len(p) || a > 0) || compile(p[a..z], prog) < 0 {\n                rc = unsupported();', '            if false {\n                rc = unsupported();'),
    # an `in` subquery of more than a few dozen rows (docs/m3-engine.md 6dw), judged by its part of the differential (ENGINE_CHECK_ONLY=insub)
    # 3: past the bounds, engine-too-big (src/subq.cho, src/pass.cho)
    ('insub: a part too big to run is a part of another form', 'src/subq.cho', '            if r == exec.too_big() {\n                // a part too big to run', '            if false {\n                // a part too big to run'),
    ("insub: past the list's bytes is a part of another form", 'src/subq.cho', '                        if f2 == 0 - 1 {\n                            // past the list', '                        if false {\n                            // past the list'),
    ("insub: a write's list of 64 values goes on", 'src/pass.cho', 'values > subq.text_values(sql, contents(b.t2), n, 63) {', 'values > subq.text_values(sql, contents(b.t2), n, 640) {'),
    ('insub: too many values are refused subquery', 'src/pass.cho', "                // past the text's values, the list's bytes, or a part too big to run (docs/m3-engine.md 6dw 3): a SELECT's goes to the room (6do 4) first\n                return derived.refuse(b, exec.too_big());", '                return 0 - 2;'),
    ('insub: a list too big is not refused', 'src/pass.cho', '            if lf == 0 - 2 || lf >= 0 && values >', '            if lf >= 0 && values >'),
    # 1: an `in` of a UNION, two rooms (src/corr.cho)
    ("insub: an `in`'s UNION is left as before", 'src/corr.cho', '        if kind == k_in() && derived.union_at(sql, toks, i + 1, c) < c {', '        if false && derived.union_at(sql, toks, i + 1, c) < c {'),
    ("insub: the UNION's parts are run again as parts", 'src/corr.cho', '            rooms[0] = rk;\n            nr = 1;\n            pa = c;', '            rooms[0] = rk;\n            nr = 1;'),
    ("insub: a GROUP BY or a HAVING is a part's WHERE", 'src/corr.cho', '            if pcl[2] >= 0 || pcl[3] >= 0 || pcl[4] >= 0 || pcl[5] >= 0 || pcl[6] >= 0 {\n                return 0 - 1;', '            if pcl[4] >= 0 || pcl[5] >= 0 || pcl[6] >= 0 {\n                return 0 - 1;'),
    ("insub: a UNION's ORDER BY and LIMIT are dropped", 'src/corr.cho', '            if pcl[2] >= 0 || pcl[3] >= 0 || pcl[4] >= 0 || pcl[5] >= 0 || pcl[6] >= 0 {\n                return 0 - 1;', '            if pcl[2] >= 0 || pcl[3] >= 0 {\n                return 0 - 1;'),
    ('insub: the first room is not met by equality', 'src/corr.cho', '        put(et, st, ".\\"#k\\" = (");\n        put_raw(et, st, sql, toks, n, x0, x1);\n        put(et, st, ") ");', '        put(et, st, ".\\"#k\\" >= (");\n        put_raw(et, st, sql, toks, n, x0, x1);\n        put(et, st, ") ");'),
    ('insub: the parts are joined by UNION ALL', 'src/corr.cho', '            if p > 0 {\n                put(et, st, " union ");', '            if p > 0 {\n                put(et, st, " union all ");'),
    ("insub: a part's WHERE is dropped", 'src/corr.cho', '                put(et, st, " where (");\n                put_raw(et, st, sql, toks, n, pt[7 * p + 4] + 1, pt[7 * p + 5]);\n                put(et, st, ")");', '                put(et, st, " where (true");\n                put(et, st, ")");'),
    ('insub: the first room is never keyed', 'src/corr.cho', '        let ck = check(w, num, true, false, false);\n        if ck < 0 {\n            return ck;\n        }\n        var fl', '        let ck = check(w, num, false, false, false);\n        if ck < 0 {\n            return ck;\n        }\n        var fl'),
    # 4: a CASE is quiet (src/execs.cho quiet), so a frame joined to the rooms beside a LEFT JOIN is taken
    ("insub: a CASE is not quiet", 'src/execs.cho', '|| to_text || co || tag == 9 || tag == 4 && quiet_call(e, at);', '|| to_text || co || tag == 4 && quiet_call(e, at);'),
    ("insub: a CASE is quiet whatever its parts", 'src/execs.cho', '        if end > at {\n            at = end;\n        } else if !ok || n < 1 {', '        if tag == 9 {\n            return true;\n        } else if end > at {\n            at = end;\n        } else if !ok || n < 1 {'),
    # (equivalent, measured and retired, each run with every statement of 6dw agreeing:
    # - 'an aggregate is a part's item' and 'a correlated part is taken' (`in_union`'s guards): such a part is written into the room's SELECT alone, where
    #   the aggregate stands in a WHERE and the outer name is no table's, so `derived.compute` refuses it and the subquery is left as before, refused by the
    #   pass; the guards say so before the room is computed;
    # - 'the room past its rows is the pass's refusal' (`rc == exec.too_big()`) and 'a refusal of the union's rooms is the pass's' (`rk < 0 - 1`): a room
    #   past its bounds is a part past the pass's 48 values, which the pass already refuses `engine-too-big` (6dw 3), so passing the room's refusal on and
    #   leaving the pass's give the same tag;
    # - 'an error of a part's row is a part of another form' (`rc > 0`): the pass's `in_list` runs every part first, and a part that raises is refused
    #   `subquery` before the room is tried (docs/m3-engine.md 6dw, corrected when built), so no error reaches the room;
    # - 'six conditions of the first table are kept' (`< 6`): the sixth is written over the second table's number in `pos`, read again only by a room's
    #   probe, which then reads the room whole by its ON; a room's rows are distinct, so the rows are the same and only the cost differs (measured: three
    #   frames of 7 first-table conjuncts beside an EXISTS, an IN and a NOT IN of rooms, and the 7-conjunct self-join, as the 5-slot build).)
    # the left side cast to a type (src/corr.cho left_side)
    ('insub: a cast parameter is no left side', 'src/corr.cho', '        if toks[4 * (nt - 3)] == lex.t_param() {\n            return nt - 3;', '        if false {\n            return nt - 3;'),
    ('insub: a cast column of a table is no left side', 'src/corr.cho', '        if nt >= 5 && subq.is_column(sql, toks, nt - 5, nt - 2, n) {', '        if false {'),
    ('insub: a cast bare column is no left side', 'src/corr.cho', "        if subq.is_column(sql, toks, nt - 3, nt - 2, n) && !is(sql, toks, nt - 4, n, '.') {\n            return nt - 3;", '        if false {\n            return nt - 3;'),
    ("insub: a cast's type is the left side", 'src/corr.cho', '    if nt >= 3 && toks[4 * (nt - 2)] == lex.t_cast() {\n        // a parameter or a column cast', '    if false {\n        // a parameter or a column cast'),
    # 2: a join's first table filtered by its own conditions first (src/execs.cho, src/via.cho)
    ('insub: a WHERE that can raise is filtered first', 'src/execs.cho', '    via.lead_calm(w, calm);', '    via.lead_calm(w, true);'),
    ('insub: no WHERE is filtered first', 'src/via.cho', '    if r == 0 && w.ntab > 1 {\n        lead_list(w, e);', '    if r == 0 && w.ntab > 8 {\n        lead_list(w, e);'),
    ("insub: a condition of a later table is the first's", 'src/via.cho', '            if j != 0 {\n                return false;\n            }\n            cols = cols + 1;', '            if j > 1 {\n                return false;\n            }\n            cols = cols + 1;'),
    ('insub: a true condition drops the row', 'src/via.cho', 'contents(w.ws)[b + 1] == 0 && contents(w.ws)[b + 2] != 1) {\n            return false;', 'contents(w.ws)[b + 1] == 0 && contents(w.ws)[b + 2] != 0) {\n            return false;'),
    ("insub: the first table's conditions are not looked at", 'src/execs.cho', '            if via.lead_pass(w, e, kinds) {\n                level = 1;', '            if true {\n                level = 1;'),
    ("insub: a calm WHERE's conditions are listed whatever it is", 'src/via.cho', '    if contents(w.pos)[t + 2] != 0 - 1 {\n        return 0;\n    }\n    contents(w.pos)[t + 2] = 0;', '    if false {\n        return 0;\n    }\n    contents(w.pos)[t + 2] = 0;'),
    # 6dx: a joined table searched by its key (src/keyjoin.cho, src/probe.cho enter, src/via.cho where_static), each judged by ENGINE_CHECK_ONLY=keyjoin
    ("keyjoin: a stored table is read whole", 'src/probe.cho', '        return keyjoin.enter(w, e, kinds, level);', '        return 0;'),
    ("keyjoin: no plan is made", 'src/via.cho', '        keyjoin.plan(w, e, calm);', '        keyjoin.reset(w);'),
    ("keyjoin: an ON gives no key", 'src/keyjoin.cho', '                take_all(w, e, contents(w.pos)[t + 5], j);', '                end_of(e, 0);'),
    ("keyjoin: the WHERE gives no key", 'src/keyjoin.cho', '            if calm && contents(w.pos)[t + 4] != 2 {', '            if false {'),
    ("keyjoin: the column on the right is no key", 'src/keyjoin.cho', '        if t != j || !before(w, e, x, xe, j) {', '        if true {'),
    ("keyjoin: a column of the table itself is a value", 'src/keyjoin.cho', '            if t < 0 || t >= j {', '            if t < 0 || t > j {'),
    ("keyjoin: a key of one column", 'src/keyjoin.cho', '    return 4;', '    return 1;'),
    ("keyjoin: the rows are not sorted", 'src/keyjoin.cho', '    if sorted {', '    if true {'),
    ("keyjoin: a large value is searched", 'src/keyjoin.cho', '            if at < 0 || row.is_ref(int_of(contents(w.jbuf)[at])) {', '            if at < 0 {'),
    ("keyjoin: halving finds the last below", 'src/keyjoin.cho', ' key, koff) < 0 {\n                    a = m + 1;', ' key, koff) <= 0 {\n                    a = m + 1;'),
    ("keyjoin: halving stops at the first", 'src/keyjoin.cho', ' key, koff) <= 0 {\n                    a = m + 1;', ' key, koff) < 0 {\n                    a = m + 1;'),
    ("keyjoin: an untyped value keeps no type", 'src/keyjoin.cho', '            if r >= 0 && contents(w.ws)[b] == 0 {', '            if false {'),
    ("keyjoin: a text key is cut at the column's longest", 'src/keyjoin.cho', '            } else if bytes && contents(w.ws)[b + 3] > contents(w.pos)[base + 12 + i] {', '            } else if bytes && contents(w.ws)[b + 3] >= contents(w.pos)[base + 12 + i] {'),
    # (equivalent, measured and retired, each run with every statement of 6dx agreeing:
    # - 'a left join's WHERE gives a key' (`!= 2` dropped): a WHERE's conjunct `c = x` of a left-joined table is null for its row of nulls, so a row of
    #   nulls made because the key's rows matched no ON is dropped by the WHERE as the rows the key left out would have been: the answer is the same;
    # - 'a null key is looked for' (the `b + 1` test dropped): the halving then finds the rows whose column is null, which the ON (`null = null`) binds
    #   none of, so only the cost differs;
    # - 'the sort is not stable' (`<= 0` to `< 0` in `merge_pass`): rows of one key then come in another order, which changes only the order of rows
    #   that tie under the statement's ORDER BY, or of a statement with none; PostgreSQL's order of those is its plan's, which the differential does not
    #   compare (the rows of each statement were the same);
    # - 'a search costs no work' (`2 + 2 * steps` to 0): a search counts at most 74 against 2^28 (two halvings of 18 steps); no statement of the gate is within that of the
    #   bound, and a statement past it is refused when its next row is bound.)
    # 6dz: a correlated EXISTS, NOT EXISTS or `in` whose WHERE is an OR, a room for each branch (src/corr.cho `or_split`, `branch`, `branches`, `inside`,
    # `has_key`, `later`, the place of an `in`), each judged by ENGINE_CHECK_ONLY=orkey, then correlated
    ('anti: no OR is cut into rooms', 'src/corr.cho', 'let oj = or_split(sql, toks, n, kind, cj, nj, inner, onm, br, cj2, vtab.count(contents(w.vti)) + onm[0] + later(sql, toks, n, c));', 'let oj = 0 - 1;'),
    ('anti: only the first branch has a room', 'src/corr.cho', '            while bi == 0 || oj >= 0 && bi < br[0] {', '            while bi == 0 {'),
    ('anti: a conjunct beside the OR is dropped', 'src/corr.cho', '            cj2[2 * m + 1] = cj[2 * k + 1];\n            m = m + 1;', '            cj2[2 * m + 1] = cj[2 * k + 1];'),
    ('anti: a branch is not cut at its ANDs', 'src/corr.cho', '                } else {\n                    cut = true;\n                }', '                } else {\n                    cut = false;\n                }'),
    ("anti: a BETWEEN's AND cuts its branch", 'src/corr.cho', '                btw = true;', '                btw = false;'),
    ('anti: a CASE is no depth', 'src/corr.cho', '    return is(sql, toks, j, n, \'(\') || kw(sql, toks, j, n, "case");', "    return is(sql, toks, j, n, '(');"),
    ('anti: the parentheses around an OR are kept', 'src/corr.cho', "    while y - x >= 3 && is(sql, toks, x, n, '(')", "    while false && is(sql, toks, x, n, '(')"),
    ('anti: no branch need have a key', 'src/corr.cho', '                if keyed {\n                    return k;', '                if true {\n                    return k;'),
    ('anti: five branches are cut', 'src/corr.cho', '            if j <= s0 || nb >= 4 {', '            if j <= s0 || nb >= 5 {'),
    ("anti: the join's tables are not counted", 'src/corr.cho', '                if nv + per * nb > exec.max_tables() {', '                if false {'),
    ("anti: an `in`'s branch takes one room", 'src/corr.cho', '                    per = 2;', '                    per = 1;'),
    ('anti: the subqueries after it are not counted', 'src/corr.cho', ' + onm[0] + later(sql, toks, n, c));', ' + onm[0]);'),
    ('anti: an `in` after it is not counted', 'src/corr.cho', ' || kw(sql, toks, j, n, "in") && is(sql, toks, j + 1, n, \'(\') && kw(sql, toks, j + 2, n, "select") {', ' {'),
    ('anti: a UNION after it is not counted', 'src/corr.cho', '        } else if kw(sql, toks, j, n, "union") {\n            m = m + 1;', '        } else if kw(sql, toks, j, n, "union") {\n            m = m + 0;'),
    ('anti: the branches of an `in` are and-ed', 'src/corr.cho', 'put(et, st, " or ");\n                }\n                put(et, st, "(case when ");', 'put(et, st, " and ");\n                }\n                put(et, st, "(case when ");'),
    ("anti: an `in`'s null room is its first branch's", 'src/corr.cho', '                let db = rooms[p] / 64 % 64;', '                let db = rooms[0] / 64 % 64;'),
    ("anti: a branch's first conjunct is not looked at", 'src/corr.cho', '                    if has_key(sql, toks, n, cj2, nj - 1, m, inner, onm) {', '                    if has_key(sql, toks, n, cj2, nj, m, inner, onm) {'),
    ('anti: a key the other way round is none', 'src/corr.cho', ' || ro == 0 && rown && lo > 0 && !lown {\n                return true;', ' {\n                return true;'),
    ('anti: four parts of a UNION count its rooms', 'src/corr.cho', '            if pz < c && kind != k_exists() || np >= 4 {', '            if pz < c && kind != k_exists() || nr >= 4 {'),
    # 6eb: a joined table read along its leaves (src/execs.cho join_load), and an `in`'s UNION in one room, its nulls taken out (src/corr.cho in_union,
    # src/vtab.cho drop_nulls), the place's second WHEN a constant (corr.shape). Retired with the code they changed, gone: 'insub: a null among the values
    # is met only by a null' (`DB`'s ON), 'insub: the first room keeps the nulls' (`DA`'s `is not null`: `left: the nulls stay in the room` is its
    # successor), 'insub: the second room says whether a value is there' (`DB`'s SELECT).
    ('left: the walk takes again the key it answered', 'src/execs.cho', 'contents(w.key)[0..kl], false, contents(w.key2), contents(w.cur), contents(w.leaf), contents(w.lst));', 'contents(w.key)[0..kl], true, contents(w.key2), contents(w.cur), contents(w.leaf), contents(w.lst));'),
    ("left: a joined table's walk begins on the leaf left before", 'src/execs.cho', '        // (docs/m3-engine.md 6eb 1)\n        contents(w.lst)[0] = 0;', '        // (docs/m3-engine.md 6eb 1)\n        contents(w.lst)[0] = contents(w.lst)[0];'),
    ('left: the nulls stay in the room', 'src/vtab.cho', '        if int_of(vt[a]) != 0 {\n            vi[head() + f + kept] = to;', '        if true {\n            vi[head() + f + kept] = to;'),
    ('left: a row kept is found where it was', 'src/vtab.cho', '            vi[head() + f + kept] = to;', '            vi[head() + f + kept] = a;'),
    ('left: no null is said to have been taken', 'src/vtab.cho', '    vi[8 + 8 * k + 1] = kept;\n    return nr - kept;', '    vi[8 + 8 * k + 1] = kept;\n    return 0;'),
    ('left: the room keeps its count', 'src/vtab.cho', '    vi[2] = f + kept;\n    vi[1] = to;\n    vi[8 + 8 * k + 1] = kept;', '    vi[2] = f + kept;\n    vi[1] = to;\n    vi[8 + 8 * k + 1] = nr;'),
    ('left: the nulls are not taken out', 'src/corr.cho', '        let nulls = vtab.drop_nulls(contents(w.vti), contents(w.vt));', '        let nulls = 0;'),
    ('left: a value is always there', 'src/corr.cho', '        let all = vtab.rows(contents(w.vti), num);', '        let all = 1;'),
    ('left: a null among the values is a null left side', 'src/corr.cho', '            out = num + 64 * 63;', '            out = num + 64 * 62;'),
    ('left: no value is a value', 'src/corr.cho', '        } else if all > 0 {\n            out = num + 64 * 62;', '        } else if all >= 0 {\n            out = num + 64 * 62;'),
    ('left: a null among the values is not said', 'src/corr.cho', '                if db == 63 {\n                    put(et, st, "true");', '                if db == 63 {\n                    put(et, st, "false");'),
    ('left: a null left side is not said', 'src/corr.cho', '                    put(et, st, ") is null");\n                } else if db == 61 {', '                    put(et, st, ") is not null");\n                } else if db == 61 {'),
    ('left: no value says null', 'src/corr.cho', '                } else if db == 61 {\n                    put(et, st, "false");', '                } else if db == 61 {\n                    put(et, st, "true");'),
    ('left: the constants are read as rooms', 'src/corr.cho', '                if db == 63 {\n                    put(et, st, "true");\n                } else if db == 62 {', '                if db == 99 {\n                    put(et, st, "true");\n                } else if db == 99 {'),
    # (equivalent, measured and retired, every statement of 6dz and of 6do agreeing:
    # - 'a key beside the OR does not stop it' (`|| has_key(... cj, 0, nj ...)` dropped): the OR is then cut although a conjunct beside it is a key; every
    #   branch's room is keyed by that same conjunct (`room` takes the first key, and the conjuncts beside the OR come first), so each row still costs a
    #   search a room, and the join's tables are counted as for any split (`exec.max_tables()`, the later subqueries reserved): only the number of rooms
    #   and their cost change, never an answer (rooms that together pass the room's 262,144 rows or 16 MiB could be refused where one is not; no statement
    #   of the gate comes near).)
]

# The engine's server (docs/m3-engine.md 6al): the messages and one connection. Judged by tests/engine_wire.py, which holds the server against the test program.
WIRE = [
    # a server whose DELETEs and UPDATEs erase (docs/m3-engine.md 6du): held to tests/engine_wipe.py
    ('erase2: the mode is never on', 'src/wipe.cho', '        contents(w.lin)[2] = 1;\n    }', '        contents(w.lin)[2] = 0;\n    }'),
    ('erase2: a tree whose history is not findable by key is not refused', 'src/wipe.cho', '        if ig == btree.not_found() {\n            out = codes.erase_unindexed();', '        if false {\n            out = codes.erase_unindexed();'),
    ('erase2: the index entries of the row as the statement found it stay in the internal pages', 'src/wipe.cho', 'let s = btree.scrub(p, contents(w.sc), nroot, ents[at + 2..at + 2 + l]);', 'let s = nroot;'),
    ('erase2: the history entries of the key stay', 'src/wipe.cho', 'out = entry_out(p, w, out, k, hk[0..hl], hv, ix);', 'out = out + 0;'),
    ('erase2: the by-key entries stay', 'src/wipe.cho', '                            out = gone(p, w, out, nk2[0..nk]);', '                            out = out + 0;'),
    ('erase2: the key of a row gone stays in the internal pages', 'src/wipe.cho', 'let s = btree.scrub(p, contents(w.sc), out, k);', 'let s = out;'),
    ('erase2: the index entries of the past versions stay in the internal pages', 'src/wipe.cho', 'let s = btree.scrub(p, contents(w.sc), nroot, ix[0..l]);', 'let s = nroot;'),
    ('erase2: the large values of the past versions are not noted', 'src/wipe.cho', 'let lr = exec.lose_row(w, k, len(k), hv[0..hg], 33);', 'let lr = 0;'),
    ('erase2: a history entry is not removed', 'src/wipe.cho', '    return gone(p, w, nroot, hk);', '    return nroot;'),
    ('erase2: a key is not deleted, only scrubbed', 'src/wipe.cho', 'let d = btree.del(p, contents(w.sc), nroot, key);', 'let d = btree.not_found();'),
    ('erase2: a key deleted is not scrubbed', 'src/wipe.cho', 'let s = btree.scrub(p, contents(w.sc), nroot, key);', 'let s = nroot;'),
    ('erase2: the history of an index lost after the first table', 'src/wipe.cho', '        while i < w.nix {', '        while i < 1 {'),
    ('erase2: a row written over is not noted', 'src/exec.cho', 'if how == 1 && !wipe_note(w, k, kn, old) {', 'if false {'),
    ('erase2: a row removed is not noted', 'src/exec.cho', '    if !wipe_note(w, k, kn, old) {', '    if false {'),
    ('erase2: no index entry is noted', 'src/index.cho', '        if l > 0 {\n            build.put_be(notes, at, l, 2);', '        if false {\n            build.put_be(notes, at, l, 2);'),
    ('erase2: the past of what a statement noted is not erased', 'src/drive.cho', 'let wr = wipe.past(pg, w, root, exec.root_of(w));', 'let wr = exec.root_of(w);'),
    ('erase2: an erasing commit is not purged', 'src/serve.cho', 'let erasing = (el >= 0 && o == drive.o_ok() || st[30] == 1) && pre == 0;', 'let erasing = el >= 0 && o == drive.o_ok() && pre == 0;'),
    ('erase2: a fork does not bar an erasure', 'src/serve.cho', '    if branches.count(gs, layout.g_names()) > 1 {\n        return 11;', '    if false {\n        return 11;'),
    ('erase2: a transaction beside the others does not bar an erasure', 'src/serve.cho', '    if gs[layout.g_sides()] > 0 {\n        return 6;', '    if false {\n        return 6;'),
    ('erase2: a COMMIT barred is answered', 'src/serve.cho', '                } else if wp != 0 {', '                } else if false {'),
    ('erase2: a statement of its own barred is answered', 'src/serve.cho', '                    if session.state(st[8..16]) == session.idle() {\n                        pre = wipe_bar(gs, st);', '                    if false {\n                        pre = wipe_bar(gs, st);'),
    ('erase2: a transaction is not marked as erasing', 'src/serve.cho', '                    st[30] = 1;', '                    st[30] = 0;'),
    ('erase2: the mark outlives its transaction', 'src/serve.cho', '                    st[30] = 0;\n', '\n'),
    # ('erase2: an erase notes its own rows' is retired as equivalent: it differs only for a merge that writes over more rows than the notes' room
    # holds, some 20,000, and a merge of more than 4,000 to 6,000 rows is refused commit-too-large first (measured, docs/m3-engine.md 6du, as built;
    # tests/engine_wipe.py `bigmerge`, a merge of 4,000 under the mode, is answered); an erase is by key, one row a call)
    ('erase2: the file is served as found', 'src/serve.cho', '    return pstore.commit(pg, exec.scratch(w), roots, seq);', '    if false {\n        return pstore.commit(pg, exec.scratch(w), roots, seq);\n    }\n    return seq;'),
    # a table joined with itself under one name, as a statement over tables read as of a commit is run (docs/m3-engine.md 6dl 1: refused, tests/engine_wire.py `functions`)
    ('join: a table joined to itself is taken', 'src/exec.cho', '    if tid == w.tid && !again {\n        return unsupported();\n    }', '    if false {\n        return unsupported();\n    }'),
    # an interval's size, as the server describes it (docs/m3-engine.md 6di)
    # a name's size, as the server describes it (docs/m3-engine.md 6dt 3), judged by tests/engine_corr.py
    ('catw: a name is described as of no fixed size', 'src/wire.cho', '    if oid == 19 {\n        // `name`, sixty-four bytes', '    if false {\n        // `name`, sixty-four bytes'),
    ('interval: an interval is described as of no fixed size', 'src/wire.cho', '    if oid == 1186 {\n        // an interval, sixteen', '    if false {\n        // an interval, sixteen'),
    # advisory locks by key, and their waits (docs/m3-engine.md 6cw): held to tests/engine_sidebyside.py
    ('side: a key another holds is not waited for', 'src/serve.cho', '                } else if h != 0 && h != slot + 1 {\n                    if deadlock(gs, slot, h) {', '                } else if false {\n                    if deadlock(gs, slot, h) {'),
    ('side: a deadlock is waited for', 'src/serve.cho', '                    if deadlock(gs, slot, h) {', '                    if false {'),
    ('side: a lock in a Query of several waits', 'src/serve.cho', '                    } else if st[27] != 0 {', '                    } else if false {'),
    ('side: a key is not recorded', 'src/serve.cho', '                } else if key[3] == 1 && h == 0 && session.state(st[8..16]) != session.idle() && !lock_take(gs, key, slot, false) {', '                } else if false {'),
    ('side: keys are not given up at the end', 'src/serve.cho', '                    // its transaction has ended, or it had none: what it held is given up (6cw); the session\'s keys are kept (6cx)\n                    locks_free(gs, slot, false, false);', '                    // its transaction has ended, or it had none: what it held is given up (6cw); the session\'s keys are kept (6cx)'),
    ('side: keys are given up after every statement', 'src/serve.cho', '                if session.state(st[8..16]) == session.idle() {\n                    // its transaction has ended, or it had none', '                if true {\n                    // its transaction has ended, or it had none'),
    ('side: a waiting message is read past', 'src/serve.cho', '                if st[26] != 0 {\n                    // its statement waits for a key', '                if false {\n                    // its statement waits for a key'),
    ("side: a waiting Execute's portal is lost", 'src/serve.cho', '        xi[3] = was;\n', ''),
    ("side: a closed connection's keys are kept", 'src/serve.cho', '    // what it held is given up, the session\'s keys too (6cx), and it waits for nothing (6cw); its temporary tables go (6dr 1)\n    locks_free(gs, slot, true, true);', '    // what it held is given up, the session\'s keys too (6cx), and it waits for nothing (6cw); its temporary tables go (6dr 1)'),
    ('side: a holder that idles while another waits is left alone', 'src/serve.cho', "                                if hs[0] == 2 && session.state(hs[8..16]) != session.idle() && gs[layout.g_now()] - hs[5] > gs[layout.g_idle_ms()] {", "                                if false {"),
    # the session's advisory locks (docs/m3-engine.md 6cx): held to tests/engine_sidebyside.py
    ("side: a session's key is not taken", 'src/serve.cho', '                } else if key[3] == 2 && !lock_take(gs, key, slot, true) {', '                } else if key[3] == 2 && false {'),
    ("side: a session's key is not counted", 'src/serve.cho', '        gs[e + 4] = gs[e + 4] + 1;\n        return true;', '        return true;'),
    ("side: an unlock gives up every count", 'src/serve.cho', '    gs[e + 4] = gs[e + 4] - 1;\n    if gs[e + 4] == 0 {', '    gs[e + 4] = 0;\n    if gs[e + 4] == 0 {'),
    ("side: an unlock answers true", 'src/serve.cho', '    let e = session_entry(gs, key, slot);\n    if e < 0 {\n        return false;', '    let e = session_entry(gs, key, slot);\n    if e < 0 {\n        return true;'),
    ("side: a transaction's key is a session's to unlock", 'src/serve.cho', 'if gs[e] == slot + 1 && gs[e + 4] > 0 && gs[e + 1] == key[0]', 'if gs[e] == slot + 1 && gs[e + 1] == key[0]'),
    ("side: a session's key is given up with its transaction", 'src/serve.cho', 'if gs[e] == slot + 1 && (all || session == gs[e + 4] > 0) {', 'if gs[e] == slot + 1 {'),
    ("side: unlock_all gives up nothing", 'src/serve.cho', '                } else if key[3] == 4 {\n                    locks_free(gs, slot, true, false);', '                } else if key[3] == 4 {'),
    ("side: an idle session's holder is ended", 'src/serve.cho', "if hs[0] == 2 && session.state(hs[8..16]) != session.idle() && gs[layout.g_now()]", "if hs[0] == 2 && gs[layout.g_now()]"),
    ("side: an unlock waits for a plain transaction", 'src/drive.cho', '        if parse.kw(sql, toks, i, n, "pg_advisory_xact_lock") {\n            return false;\n        }\n        if parse.tkind(toks, i) == lex.t_ident()', '        if lock_word(sql, toks, i, n) {\n            return false;\n        }\n        if parse.tkind(toks, i) == lex.t_ident()'),
    ("side: unlock answers a void", 'src/drive.cho', 'advisory_op(e) == 3);', 'false);'),
    # UNION (docs/m3-engine.md 6ct): each SELECT held to the token and recorded, by tests/engine_wire.py's login
    ('union: a SELECT is not held to the token', 'src/drive.cho', '                } else if !permitted_read(heap, tk, contents(m.ir)[0..ln]) {', '                } else if false {'),
    ('union: a SELECT is not recorded', 'src/drive.cho', '                } else if !keep_stmt(w, contents(m.ir)[0..ln]) {', '                } else if false {'),
    # an advisory lock (docs/m3-engine.md 6cp): held to tests/engine_beside.py and tests/engine_sidebyside.py
    ('beside: an advisory lock reads', 'src/drive.cho', 'if parse.kw(sql, toks, i, n, "pg_advisory_xact_lock") {\n            return false;', 'if false {\n            return false;'),
    # what a subquery the driver computes first reads, the statement reads (docs/m3-engine.md 6co): held to tests/engine_wire.py's login
    ("subtoken: a subquery's reads are not asked of the token", 'src/drive.cho', '            let rl = commit.be(reads, ra, 4);\n            if !permitted(heap, tk, reads[ra + 4..ra + 4 + rl]) {', '            let rl = commit.be(reads, ra, 4);\n            if false {'),
    ("subtoken: a subquery's reads are not recorded", 'src/drive.cho', 'kept = exec.stmt_add(w, reads[rb + 4..rb + 4 + rl]);', 'kept = true;'),
    ('subtoken: a subquery run is not kept', 'src/subq.cho', '    if !keep_read(b, ln) {', '    if false && !keep_read(b, ln) {'),
    ("subtoken: the reads of the statement before are this one's", 'src/pass.cho', 'sql: &s [byte], root: int) -> [file_read] int {\n    subq.reads_clear(b);\n    vtab.clear(contents(w.vti));\n    derived.reset(b);\n    if 4 * (len(sql) + 4) > 32768 || len(sql) + 256 > 16384 {\n        return 0 - 1;', 'sql: &s [byte], root: int) -> [file_read] int {\n    vtab.clear(contents(w.vti));\n    derived.reset(b);\n    if 4 * (len(sql) + 4) > 32768 || len(sql) + 256 > 16384 {\n        return 0 - 1;'),
    ("shape: the reads of the statement before are a UNION's", 'src/pass.cho', 'ordered or cut as a whole, as `union_order` wrote it (6dp 1): its parameters were tested whole, and the derived table is the driver\'s own.\npub fn prepare_union[&z, &q, &b, &s](pg: &!z pager.Pager, w: &!q exec.Work, b: &!b subq.Sub, sql: &s [byte], root: int) -> [file_read] int {\n    subq.reads_clear(b);\n', 'ordered or cut as a whole, as `union_order` wrote it (6dp 1): its parameters were tested whole, and the derived table is the driver\'s own.\npub fn prepare_union[&z, &q, &b, &s](pg: &!z pager.Pager, w: &!q exec.Work, b: &!b subq.Sub, sql: &s [byte], root: int) -> [file_read] int {\n'),
    ('subtoken: the server does not give the reads', 'src/serve.cho', 'tk, subq.reads(sub));', 'tk, sql[0..0]);'),
    # derived tables (docs/m3-engine.md 6dj): what a statement over them read is what the token is asked, and the server applies what `prepare` decided
    ('subtoken: a statement over derived tables is held to the token as itself', 'src/drive.cho', 'fn permitted_read[&h, &k, &e](heap: &!h Heap, tk: &k [byte], e: &e [byte]) -> [heap] bool {\n    if !vtab.reads_derived(e) {', 'fn permitted_read[&h, &k, &e](heap: &!h Heap, tk: &k [byte], e: &e [byte]) -> [heap] bool {\n    if true {'),
    ('subtoken: what a statement over derived tables read is not asked of the token', 'src/drive.cho', '        if sl == 0 {\n            yes = true;\n        } else if sl > 0 {\n            yes = permitted(heap, tk, sh[0..sl]);', '        if sl >= 0 {\n            yes = true;\n        } else if sl > 0 {\n            yes = permitted(heap, tk, sh[0..sl]);'),
    ('subtoken: the server refuses nothing prepare refused', 'src/serve.cho', '                } else if pl == 0 - 3 {', '                } else if false {'),
    ("subtoken: the server does not settle a statement's 21000", 'src/serve.cho', '                    drive.settle(w, m, sub);\n', ''),
    # a SELECT with no FROM (docs/m3-engine.md 6cn): the engine's own calls, which engine_wire.py makes, are no constants
    # declared parameter types and binary values (docs/m3-engine.md 6cz): held to tests/engine_drivers.py, against PostgreSQL
    # what a driver asks of the session when it connects (docs/m3-engine.md 6eh): held to tests/engine_session.py, PostgreSQL 16.15's answers recorded there
    ('sesq: the isolation level is read uncommitted', 'src/sessq.cho', '        return "read committed";', '        return "read uncommitted";'),
    ("sesq: the search path is public alone", 'src/sessq.cho', '        return "\\"$user\\", public";', '        return "public";'),
    ("sesq: TimeZone's column is in lower case", 'src/sessq.cho', '        return "TimeZone";', '        return "timezone";'),
    ('sesq: a name is 64 bytes long', 'src/sessq.cho', '        return "63";', '        return "64";'),
    ('sesq: SHOW datestyle is not read', 'src/sessq.cho', '        return "datestyle";', '        return "date_style";'),
    ('sesq: SHOW transaction isolation level is refused', 'src/sessq.cho', '            r = 1;\n', '            r = codes.session_setting();\n'),
    ('sesq: SET SESSION is not read', 'src/sessq.cho', '                i = 2;', '                i = 1;'),
    ('sesq: SET ... TO is not read', 'src/sessq.cho', '|| parse.kw(sql, toks, i + 1, n, "to")) &&', ') &&'),
    ('sesq: a value of 64 bytes is taken', 'src/sessq.cho', '        if c < 32 || c > 126 || o >= 63 || o >= len(out) {', '        if c < 32 || c > 126 || o >= 64 || o >= len(out) {'),
    ('sesq: a byte past ASCII is taken', 'src/sessq.cho', '        if c < 32 || c > 126 || o >= 63 || o >= len(out) {', '        if c < 32 || c > 255 || o >= 63 || o >= len(out) {'),
    ("sesq: a doubled quote is kept doubled", 'src/sessq.cho', '        if c == 39 && j + 1 < z {\n            j = j + 1;\n        }', ''),
    ('sesq: a long SET is left to the rest', 'src/sessq.cho', '        if first_word(sql, "set") || first_word(sql, "show") {\n            return codes.session_setting();', '        if false {\n            return codes.session_setting();'),
    ("sesq: a long statement's first word is read in its case", 'src/sessq.cho', ' || int_of(sql[i + j]) + 32 == int_of(word[j]))', ')'),
    ("sesq: a line comment ends nowhere", 'src/sessq.cho', '            line = c != 10;', '            line = true;'),
    ('sesq: a word is a prefix', 'src/sessq.cho', "            return !(e >= 'a' && e <= 'z'", "            return true || !(e >= 'a' && e <= 'z'"),
    ('sesq: a SET to the same value is reported again', 'src/sessq.cho', '    return same;\n}', '    return false;\n}'),
    ('sesq: the kept value is its length alone', 'src/sessq.cho', '        same = kv[1 + i / 7] / pow7(i % 7) % 256 == int_of(value[i]);', '        same = true;'),
    ('sesq: current_schema needs its parentheses', 'src/sessq.cho', '        return (2, 1);', '        return (0, 0);'),
    ("sesq: current_catalog is not a function", 'src/sessq.cho', '        return (4, 1);', '        return (0, 0);'),
    ('sesq: an alias keeps its case', 'src/sessq.cho', '            c = c + 32;\n', ''),
    ('sesq: an alias without AS is not read', 'src/sessq.cho', '                    al = i;\n                    i = i + 1;', '                    al = 0 - 1;'),
    ('sesq: one function a SELECT', 'src/sessq.cho', '            if kind == 0 || c >= 8 {', '            if kind == 0 || c >= 1 {'),
    ("sesq: version() is a name", 'src/sessq.cho', "                sp[sl + 3] = byte_of('t');", "                sp[sl + 3] = byte_of('n');"),
    ('sesq: the schema is main', 'src/sessq.cho', '                    o = isch.text_s(one, o, "public");', '                    o = isch.text_s(one, o, "main");'),
    ('sesq: the catalog is the user', 'src/sessq.cho', '                } else if kind == 3 || kind == 4 {', '                } else if kind == 3 {'),
    ('sesq: the user is not postgres', 'src/sessq.cho', '                    o = isch.text_s(one, o, "postgres");', '                    o = isch.text_s(one, o, "cancho");'),
    ('sesq: the session functions are not read', 'src/front.cho', '        let sl = sessq.rewrite(w, b, sql, sx);', '        let sl = 0 - 1;'),
    ('sesq: SET and SHOW are left to the rest', 'src/serve.cho', '    if sk != 0 {\n        return session_step(', '    if false {\n        return session_step('),
    ('sesq: a failed transaction answers a SHOW', 'src/serve.cho', '    if state == session.failed() {\n        p = wire.error(out, at, false, "25P02"', '    if false {\n        p = wire.error(out, at, false, "25P02"'),
    ('sesq: a SET is taken in a transaction', 'src/serve.cho', '(state != session.idle() || st[23] != 0)', '(st[23] != 0)'),
    ("sesq: a refused SET leaves its transaction open", 'src/serve.cho', '        // (as `session.close` fails a transaction for a refusal or an error)\n        st[8] = session.failed();', '        // (as `session.close` fails a transaction for a refusal or an error)'),
    ('sesq: a SET by Execute has no NoData', 'src/serve.cho', "        if ext == 1 || ext == 4 {\n            p = wire.bare(out, p, 'n');", "        if ext == 4 {\n            p = wire.bare(out, p, 'n');"),
    ("sesq: a SET's value is not reported", 'src/serve.cho', '                    p = wire.parameter_v(out, p, "application_name", vb[0..vl]);\n', ''),
    ('sesq: a SHOW described is answered', 'src/serve.cho', '    } else if ext == 4 {\n        p = wire.text_column(', '    } else if false {\n        p = wire.text_column('),
    ('sesq: a SHOW by Execute is described again', 'src/serve.cho', 'sessq.show_value(sk), ext != 2, "SHOW");', 'sessq.show_value(sk), true, "SHOW");'),
    ('sesq: a SHOW is not described', 'src/serve.cho', '    let shown = sk >= 1 && sk <= sessq.shows();', '    let shown = false;'),
    ("sesq: a SHOW's column is of a fixed size", 'src/wire.cho', '    q = be(out, q, 25, 4);\n    q = be(out, q, 65535, 2);', '    q = be(out, q, 25, 4);\n    q = be(out, q, 64, 2);'),
    ("sesq: a SHOW's tag is SELECT's", 'src/wire.cho', '    return complete_as(out, p, tag);', '    return complete_as(out, p, "SELECT 1");'),
    # a client's setup (docs/m3-engine.md 6fh): client_min_messages and DROP ROLE, held to tests/engine_session.py (PostgreSQL 16.15's answers recorded there)
    ("sesq: the level log is notice", 'src/sessq.cho', '        return "log";', '        return "notice";'),
    ("sesq: the level info is notice", 'src/sessq.cho', '        return "info";', '        return "notice";'),
    ("sesq: the level warning is notice", 'src/sessq.cho', '        return "warning";', '        return "notice";'),
    ("sesq: the level error is warning", 'src/sessq.cho', '        return "error";', '        return "warning";'),
    ("sesq: a NOTICE is sent at warning", 'src/sessq.cho', '    return k < 3;', '    return k < 4;'),
    ("sesq: a NOTICE is not sent at info", 'src/sessq.cho', '    return k < 3;', '    return k < 2;'),
    ("sesq: a level in quotes is not read", 'src/sessq.cho', ' && k != lex.t_quoted() && k != lex.t_string() {', ' && k != lex.t_quoted() {'),
    ("sesq: RESET client_min_messages is left to the rest", 'src/sessq.cho', '    } else if n == 2 && parse.kw(sql, toks, 0, n, "reset") && level_at(sql, toks, n) >= 0 {', '    } else if false {'),
    ("sesq: the default level is warning", 'src/sessq.cho', '    if parse.kw(sql, toks, i + 2, n, "default") {\n        return 0;', '    if parse.kw(sql, toks, i + 2, n, "default") {\n        return 3;'),
    ("sesq: SET SESSION client_min_messages is not read", 'src/sessq.cho', '    if parse.kw(sql, toks, 1, n, "session") {\n        i = 2;\n    }\n    if n != i + 3', '    if parse.kw(sql, toks, 1, n, "session") {\n        i = 1;\n    }\n    if n != i + 3'),
    ("sesq: SET client_min_messages TO is not read", 'src/sessq.cho', ' || parse.kw(sql, toks, i + 1, n, "to")) {\n        return 0 - 1;', ') {\n        return 0 - 1;'),
    ("sesq: SET client_min_messages is refused", 'src/sessq.cho', '            if level_at(sql, toks, n) >= 0 {\n                r = set_level();', '            if false {\n                r = set_level();'),
    ("sesq: DROP ROLE IF EXISTS is left to the rest", 'src/sessq.cho', '    if parse.kw(sql, toks, 2, n, "if") && parse.kw(sql, toks, 3, n, "exists") {\n        i = 4;\n    }\n    if i >= n', '    if false {\n        i = 4;\n    }\n    if i >= n'),
    ("sesq: a role the engine holds is dropped", 'src/sessq.cho', '                r = codes.role_held();\n', ''),
    ("sesq: a special role is dropped", 'src/sessq.cho', ' || special(name[0..l]) {', ' {'),
    ("sesq: names need no comma", 'src/sessq.cho', " || i + 1 < n && !parse.punct(sql, toks, i + 1, n, ',')", ''),
    ("sesq: a role's name keeps its case", 'src/sessq.cho', "            c = c - 'A' + 'a';\n", ''),
    ("sesq: a role's doubled quote is kept doubled", 'src/sessq.cho', "        if k == lex.t_quoted() && c == '\"' && j + 1 < z {\n            j = j + 1;\n        }\n", ''),
    ("sesq: no role is held", 'src/sessq.cho', '            if eq {\n                return true;', '            if false {\n                return true;'),
    ("sesq: every DROP ROLE says IF EXISTS", 'src/sessq.cho', '        r = n >= 4 && parse.kw(sql, toks, 2, n, "if") && parse.kw(sql, toks, 3, n, "exists");', '        r = true;'),
    ("sesq: a DROP ROLE's names are every token", 'src/sessq.cho', '            l = role_name(sql, toks, i + 2 * k, out);', '            l = role_name(sql, toks, i + k, out);'),
    ("sesq: a NOTICE is sent at every level", 'src/serve.cho', '            if sessq.notices(st[42]) {', '            if true {'),
    ("sesq: the level is not kept", 'src/serve.cho', '                st[42] = l;\n', ''),
    ("sesq: RESET's tag is SET", 'src/serve.cho', '            if sessq.is_reset(sql) {\n                p = wire.complete_as(out, p, "RESET");', '            if false {\n                p = wire.complete_as(out, p, "RESET");'),
    ("sesq: SHOW client_min_messages answers the default", 'src/serve.cho', 'sessq.level_name(st[42]), ext != 2, "SHOW");', 'sessq.level_name(0), ext != 2, "SHOW");'),
    ("sesq: DROP ROLE without IF EXISTS skips", 'src/serve.cho', '            if !skips {', '            if false {'),
    ("sesq: DROP ROLE's error leaves its transaction open", 'src/serve.cho', '            if !sessq.drop_if_exists(sql) {\n                // (its error, 42704)\n                code = 1;', '            if false {\n                // (its error, 42704)\n                code = 1;'),
    ("sesq: SET client_min_messages is taken in a transaction", 'src/serve.cho', '    } else if (sk == sessq.set_app() || sk == sessq.set_level()) && (state', '    } else if (sk == sessq.set_app()) && (state'),
    ("sesq: DROP ROLE is answered as a SHOW", 'src/serve.cho', ' || sk == sessq.set_level() || sk == sessq.drop_role() {', ' || sk == sessq.set_level() {'),
    ("sesq: DROP ROLE's error is another", 'src/serve.cho', '                m = build.put_bytes(msg, m, "\\" does not exist");', '                m = build.put_bytes(msg, m, "\\" is not there");'),
    ("sesq: DROP ROLE's notice does not say skipping", 'src/serve.cho', '            m = build.put_bytes(msg, m, "\\" does not exist, skipping");', '            m = build.put_bytes(msg, m, "\\" does not exist");'),
    ("sesq: a NOTICE's code is a warning's", 'src/wire.cho', '"00000"', '"01000"'),
    ("sesq: role-held is unnamed", 'src/codes.cho', '        return "role-held";', '        return "engine-unsupported";'),
    # pgJDBC's metadata (docs/m3-engine.md 6ei): held to tests/engine_jdbcmeta.py, PostgreSQL 16.15's answers recorded there
    ("jdbc: getSchemas' filter is not read", 'src/jdbcmeta.cho', '        let j = take(s, i, " AND nspname OPERATOR(pg_catalog.~~) ", ps, 1);', '        let j = i;'),
    ("jdbc: getTables' types are not read", 'src/jdbcmeta.cho', '            ps[5] = 1;', '            ps[5] = 0;'),
    ('jdbc: every type asked is the first', 'src/jdbcmeta.cho', '                ps[6] = bit_set(ps[6], k);', '                ps[6] = bit_set(ps[6], 0);'),
    ('jdbc: a bit is set once more', 'src/jdbcmeta.cho', '    return m + v;\n}', '    return m + 1;\n}'),
    ("jdbc: getIndexInfo's unique is not read", 'src/jdbcmeta.cho', '        if u >= 0 {\n            ps[4] = 1;', '        if u >= 0 {\n            ps[4] = 0;'),
    ('jdbc: exported keys are imported ones', 'src/jdbcmeta.cho', '            return 6;', '            return 5;'),
    ('jdbc: max_index_keys is not recognized', 'src/jdbcmeta.cho', '        ps[0] = 9;\n        return 9;', '        ps[0] = 9;\n        return 0 - 1;'),
    ('jdbc: a filter not given is a null one', 'src/jdbcmeta.cho', '    if k == 0 {\n        return 0 - 2;', '    if k == 0 {\n        return 0 - 1;'),
    ('jdbc: getSchemas with a temporary table is answered', 'src/jdbcmeta.cho', '    if f == 0 {\n        if held {', '    if f == 0 {\n        if false {'),
    ("jdbc: information_schema's relations are not system ones for getTables", 'src/jdbcmeta.cho', '            if cat || toast || info {', '            if cat || toast {'),
    ("jdbc: SYSTEM TABLE is pg_catalog's alone", 'src/jdbcmeta.cho', 'jdbcrows.has(m, 9) && (cat || info_t)', 'jdbcrows.has(m, 9) && cat'),
    ("jdbc: SYSTEM VIEW is pg_catalog's alone", 'src/jdbcmeta.cho', 'jdbcrows.has(m, 12) && (cat || info_v)', 'jdbcrows.has(m, 12) && cat'),
    ('jdbc: the toast tables are not asked', 'src/jdbcmeta.cho', ' || (jdbcrows.has(m, 10) || jdbcrows.has(m, 11)) && toast {', ' {'),
    ('jdbc: TEMPORARY TABLE is answered with a temporary table', 'src/jdbcmeta.cho', '        if temp && (jdbcrows.has(m, 7) ||', '        if false && (jdbcrows.has(m, 7) ||'),
    ('jdbc: getColumns over information_schema is answered', 'src/jdbcmeta.cho', '        if cat || info_t || info_v && f != 13 {', '        if cat {'),
    ('jdbc: getColumns with a temporary table is answered', 'src/jdbcmeta.cho', '        if cat || info_t || info_v && f != 13 {\n            return codes.cat_system();\n        }\n        if temp {', '        if cat || info_t || info_v && f != 13 {\n            return codes.cat_system();\n        }\n        if false {'),
    ('jdbc: the keys of pg_catalog are answered', 'src/jdbcmeta.cho', '    if f == 3 || f == 4 || f == 14 {\n        // (14, `getBestRowIdentifier`: `pg_catalog`\'s tables and `pg_toast`\'s have keys, measured: 6em 4)\n        if cat || toast {', '    if f == 3 || f == 4 || f == 14 {\n        if false {'),
    ("jdbc: pg_catalog's procedures are answered", 'src/jdbcmeta.cho', '        if jdbcrows.passes_s(ns, nl, "pg_catalog", false) || jdbcrows.passes_s(ns, nl, "information_schema", false) {', '        if false {'),
    ('jdbc: a pattern ending in its escape is answered', 'src/jdbcmeta.cho', '            } else if !eq && (nl >= 0 &&', '            } else if false && (nl >= 0 &&'),
    # DBeaver's connect (docs/m3-engine.md 6fa): held to tests/engine_dbeaver.py, PostgreSQL 16.15's answers recorded there
    ("dbeaver: 1.3's text is not recognized", 'src/dbeaver.cho', 'WHERE name = \'search_path\'";', 'WHERE name = \'search_pat\'";'),
    ('dbeaver: white space is not made one space', 'src/dbeaver.cho', '            k = matched(sq[0..l]);', '            k = matched(sql);'),
    ('dbeaver: reset_val is named otherwise', 'src/dbeaver.cho', '        return "reset_val";', '        return "reset_value";'),
    ("dbeaver: a schema's nspacl is a text", 'src/dbeaver.cho', '        return "onoat";', '        return "onott";'),
    ("dbeaver: pg_database's oid is not named twice", 'src/dbeaver.cho', '    return k == 1 || k == 2 || k == 6;', '    return k == 1 || k == 6;'),
    ("dbeaver: public's owner is another", 'src/dbeaver.cho', '"2200|public|6171|', '"2200|public|6172|'),
    ('dbeaver: a schema fewer', 'src/dbeaver.cho', '            while i < 4 && rc == 0 {', '            while i < 3 && rc == 0 {'),
    ('dbeaver: a type fewer', 'src/dbeaver.cho', '            while i < 8 && rc == 0 {', '            while i < 7 && rc == 0 {'),
    ("dbeaver: bool's namespace is another", 'src/dbeaver.cho', '"16|bool|11|', '"16|bool|12|'),
    ('dbeaver: every setting is standard_conforming_strings', 'src/dbeaver.cho', '            if isch.same2(v[0..vl], setting_name()) {', '            if true {'),
    ("dbeaver: 1.7's parameter is not read", 'src/dbeaver.cho', '        if k == 2 || k == 3 {', '        if k == 2 {'),
    ("dbeaver: every name is the branch's", 'src/dbeaver.cho', '        if isch.same2(d[at + 1..at + 1 + l], name) {', '        if true {'),
    ("dbeaver: a branch's oid is the next one's", 'src/dbeaver.cho', '            var o = isch.int_v(one, 0, pgcat.db_oid(s));', '            var o = isch.int_v(one, 0, pgcat.db_oid(s + 1));'),
    ('dbeaver: datfrozenxid is 721', 'src/dbeaver.cho', '"10|6|c|f|t|-1|722|', '"10|6|c|f|t|-1|721|'),
    ('dbeaver: the schemas with a temporary table are answered', 'src/dbeaver.cho', '        } else if k == 1 && temp.owned(w) > 0 {', '        } else if false {'),
    ('dbeaver: the statement is over the table before', 'src/dbeaver.cho', '    o = isch.digits(out, o, t + 1);', '    o = isch.digits(out, o, t);'),
    ('dbeaver: a varchar parameter of 1.6 is cast', 'src/jdbcmeta.cho', '    if dbeaver.recognized(sql) {\n        return true;', '    if false {\n        return true;'),
    ('dbeaver: an xid is not a column of the room', 'src/row.cho', '    return ty >= 31 && ty <= 33;', '    return ty >= 31 && ty <= 32;'),
    ('dbeaver: a regproc is sent as text', 'src/answer.cho', "        // (DBeaver's `pg_type` and `pg_database`: docs/m3-engine.md 6fa)\n        return 24;", '        return 25;'),
    ('dbeaver: an xid is a regproc', 'src/isch.cho', '            ty = row.t_xid();', '            ty = row.t_regproc();'),
    ("dbeaver: a regproc's size is not known", 'src/wire.cho', '|| oid == 700 || oid == 24 || oid == 28 {', '|| oid == 700 {'),
    ('dbeaver: an aclitem is sent in binary', 'src/wire.cho', 'answer.oid(exec.type_of(w, c)) == 1034 && !nulls_only(w, c) {', 'false {'),
    ('dbeaver: an aclitem not null is null', 'src/wire.cho', '        if exec.row_byte(w, ra) != 0 {\n            return false;', '        if false {\n            return false;'),
    # DBeaver's lists of databases and of a schema's relations (docs/m3-engine.md 6fb): held to tests/engine_dbeaver.py
    ('dbeaver: 4.1\'s text is not recognized', 'src/dbeaver.cho', "('i','I','c')\";\n    }\n    if k == 12 {", "('i','I','C')\";\n    }\n    if k == 12 {"),
    ('dbeaver: 4.1 by a name is not recognized', 'src/dbeaver.cho', ' AND relname=$2";', ' AND relname= $2";'),
    ("dbeaver: 1.14's text is not recognized", 'src/dbeaver.cho', 'OR db.datname =$1 ORDER BY db.datname";', 'OR db.datname = $1 ORDER BY db.datname";'),
    ('dbeaver: 1.14 with no database named is not recognized', 'src/dbeaver.cho', 'AND NOT datistemplate ORDER BY db.datname";', 'AND NOT datistemplate ORDER BY datname";'),
    ("dbeaver: 2.1's text is not recognized", 'src/dbeaver.cho', 'where datname = $1";', 'where datname=$1";'),
    ("dbeaver: 4.1's int8 cast is not taken away", 'src/dbeaver.cho', '            if ul > 0 && relations(matched(un[0..ul])) {', '            if false {'),
    ('dbeaver: the cast taken away leaves a byte', 'src/dbeaver.cho', '            return len(s) - (len(c) - 2);', '            return len(s) - (len(c) - 3);'),
    ("dbeaver: 1.14's rows are not ordered", 'src/dbeaver.cho', '        o = pgexpr.put_s(out, o, " ORDER BY A.c1");', '        o = pgexpr.put_s(out, o, "");'),
    ('dbeaver: 1.14 has no row', 'src/dbeaver.cho', '            rc = databases(w, b, one);', '            rc = 0;'),
    ("dbeaver: 1.14's oid is the next branch's", 'src/dbeaver.cho', '        var o = isch.int_v(one, 0, pgcat.db_oid(s));\n        o = isch.text_v(one, o, d[at + 1..at + 1 + l]);', '        var o = isch.int_v(one, 0, pgcat.db_oid(s + 1));\n        o = isch.text_v(one, o, d[at + 1..at + 1 + l]);'),
    ("dbeaver: 4.1's reltuples is a text", 'src/dbeaver.cho', '"onoooooooifiobbccssbbbbbbcboxxaTettt"', '"onoooooooitiobbccssbbbbbbcboxxaTettt"'),
    ("dbeaver: 4.1's oid is not named twice", 'src/dbeaver.cho', '        return k != 10;', '        return k != 10 && k < 11;'),
    ("dbeaver: 4.1's name is its schema's value", 'src/dbeaver.cho', '                rl = nth(w, 2, rn);', '                rl = nth(w, 1, rn);'),
    ("dbeaver: a parameter's value is read where $1's is", 'src/dbeaver.cho', '    let a = contents(w.cx)[eval.params_at() + 2 * i - 1];', '    let a = contents(w.cx)[eval.params_at() + 1];'),
    ('dbeaver: the schema asked is not judged', 'src/dbeaver.cho', '                some = dbvlist.ready(pg, w, root, ns);', '                some = 1;'),
    ("dbeaver: 4.1's schema is always public", 'src/dbeaver.cho', '                ns = dbvlist.number_of(v[0..vl]);', '                ns = 2200;'),
    ("dbeaver: pg_catalog's relations are none", 'src/dbvlist.cho', '    return ns == 11 || ns == 99 || ns == 13256;', '    return ns == 99 || ns == 13256;'),
    ('dbeaver: an oid no schema has is answered beside a temporary table', 'src/dbvlist.cho', '    if temp.owned(w) > 0 {\n        return codes.cat_temporary();', '    if false {\n        return codes.cat_temporary();'),
    ("dbeaver: the relations are not named as PostgreSQL's", 'src/dbvlist.cho', '        if r < 0 {\n            return r;\n        }\n        return 1;', '        if false {\n            return r;\n        }\n        return 1;'),
    ('dbeaver: a sequence is a table', 'src/dbvlist.cho', '        o = isch.text_s(one, o, "S");\n        o = isch.int_v(one, o, 3);', '        o = isch.text_s(one, o, "r");\n        o = isch.int_v(one, o, 3);'),
    ("dbeaver: a table's reltuples is 0", 'src/dbvlist.cho', '        o = isch.text_s(one, o, "-1");', '        o = isch.text_s(one, o, "0");'),
    ('dbeaver: relnatts is a column short', 'src/dbvlist.cho', 'row.columns(def), pgdesc.checks_of', 'row.columns(def) - 1, pgdesc.checks_of'),
    ('dbeaver: relhastriggers is false', 'src/dbvlist.cho', 'pgdesc.referenced(fs, nf, num));\n                    rc = add(w, one, o);', 'false);\n                    rc = add(w, one, o);'),
    ("dbeaver: a table's relminmxid is 0", 'src/dbvlist.cho', '    if table {\n        o = isch.text_s(one, o, "1");', '    if table {\n        o = isch.text_s(one, o, "0");'),
    ('dbeaver: relfilenode is not the oid', 'src/dbvlist.cho', '    o = isch.int_v(one, o, oid);\n    o = isch.int_v(one, o, 0);\n    if table {', '    o = isch.int_v(one, o, 0);\n    o = isch.int_v(one, o, 0);\n    if table {'),
    ("dbeaver: the identity columns' sequences are not listed", 'src/dbvlist.cho', '        while rc == 0 && at < sl {', '        while false {'),
    ('dbeaver: the sequences are not listed', 'src/dbvlist.cho', '                    if kept(name, by, want, wl) {\n                        let o = class_row(one, pgdesc.seq_oid', '                    if false {\n                        let o = class_row(one, pgdesc.seq_oid'),
    ('dbeaver: a relation by its name is any', 'src/dbvlist.cho', '    return wl >= 0 && isch.same2(name, want[0..wl]);', '    return true;'),
    ('dbeaver: a null name names every relation', 'src/dbvlist.cho', '    return wl >= 0 && isch.same2', '    return wl < 0 || isch.same2'),
    ("dbeaver: a real's -1 is 1 in binary", 'src/wire.cho', '        return 3212836864;', '        return 1065353216;'),
    ("dbeaver: a real's 1 has no binary form", 'src/wire.cho', "    if len(t) == 1 && int_of(t[0]) == '1' {", '    if false {'),
    # DBeaver's table opened: its columns, constraints and DDL (docs/m3-engine.md 6fc): held to tests/engine_dbeaver.py
    ("dbeaver: 5.1's text is not recognized", 'src/dbeaver.cho', 'AND c.oid=$1 ORDER BY a.attnum";', 'AND c.oid= $1 ORDER BY a.attnum";'),
    ("dbeaver: 5.2's text is not recognized", 'src/dbeaver.cho', 'WHERE c.conrelid=$1 ORDER BY c.oid";', 'WHERE c.conrelid= $1 ORDER BY c.oid";'),
    ("dbeaver: 5.9's text is not recognized", 'src/dbeaver.cho', 'WHERE t.relnamespace=$1 ORDER BY c.oid";', 'WHERE t.relnamespace= $1 ORDER BY c.oid";'),
    ("dbeaver: 5.8's text is not recognized", 'src/dbeaver.cho', 'WHERE confrelid=$1";', 'WHERE confrelid= $1";'),
    ("dbeaver: 10.1's text is not recognized", 'src/dbeaver.cho', '"SELECT pg_catalog.pg_get_constraintdef($1)";', '"SELECT pg_catalog.pg_get_constraintdef( $1)";'),
    ("dbeaver: 10.4's text is not recognized", 'src/dbeaver.cho', 'FROM pg_rewrite r WHERE r.ev_class=";', 'FROM pg_rewrite r WHERE r.ev_class =";'),
    ("dbeaver: 10.5's text is not recognized", 'src/dbeaver.cho', 'where schemaname=$1 and tablename=$2";', 'where schemaname=$1 and tablename= $2";'),
    ("dbeaver: 10.1's int8 cast is not taken away", 'src/dbeaver.cho', '    return k >= 13 && k <= 20;', '    return k >= 13 && k <= 19;'),
    ("dbeaver: 5.9's rows are not ordered", 'src/dbeaver.cho', '        o = pgexpr.put_s(out, o, " ORDER BY A.c0");', '        o = pgexpr.put_s(out, o, "");'),
    ("dbeaver: 5.2's oid is not named twice", 'src/dbeaver.cho', '        return k == 14 || k == 15 || k == 19 || k == rule();', '        return k == 15 || k == 19 || k == rule();'),
    ('dbeaver: attmissingval is a text', 'src/dbeaver.cho', '"nonossiisbcccbbbccbbssoaTTYtto"', '"nonossiisbcccbbbccbbssoaTTttto"'),
    ('dbeaver: conkey is a text[]', 'src/dbeaver.cho', '"onocbbbooooocccbsbSSOOOSOenott"', '"onocbbbooooocccbsbTSOOOSOenott"'),
    ('dbeaver: tgargs is a text', 'src/dbeaver.cho', '"ooonoscbooobbsWBennot"', '"ooonoscbooobbsWtennot"'),
    ("dbeaver: PostgreSQL's own rules are none", 'src/dbeaver.cho', '        } else if k == rule() && id >= 0 && id < 16384 {', '        } else if false {'),
    ("dbeaver: 10.1's refusal is a null", 'src/dbeaver.cho', '            if dl < 0 && dl != 0 - 1 {', '            if false {'),
    ("dbeaver: 5.9's schema is judged as a table", 'src/dbeaver.cho', '            rc = dbvcons.ready(pg, w, root, id, true);', '            rc = dbvcons.ready(pg, w, root, id, false);'),
    ('dbeaver: 5.8 has no row', 'src/dbeaver.cho', '                    rc = dbvcons.referencing(pg, w, root, id);', '                    rc = 0;'),
    ("dbeaver: PostgreSQL's own relations' columns are none", 'src/dbvcols.cho', '    if oid < pgdesc.first_oid() {\n        return codes.cat_system();', '    if oid < pgdesc.first_oid() {\n        return 0;'),
    ("dbeaver: the columns' relations are not named as PostgreSQL's", 'src/dbvcols.cho', '    let ns = pgcat.named_so(pg, w, root);\n    if ns < 0 {', '    let ns = pgcat.named_so(pg, w, root) * 0;\n    if ns < 0 {'),
    ("dbeaver: an identity's sequence is no column's", 'src/dbvcols.cho', '        if decl == 2 {\n            ia = "a";\n            objid = pgdesc.ident_oid(num);', '        if decl == 2 {\n            ia = "a";\n            objid = 0 - 1;'),
    ('dbeaver: an int2 is aligned as an int4', 'src/dbvcols.cho', '    if oid == 21 || oid == 27 {\n        return "s";', '    if oid == 27 {\n        return "s";'),
    ('dbeaver: a text is stored plain', 'src/dbvcols.cho', '        return isch.text_s(one, o, "x");', '        return isch.text_s(one, o, "p");'),
    ('dbeaver: a text has no collation', 'src/dbvcols.cho', '        o = isch.int_v(one, o, 100);', '        o = isch.int_v(one, o, 0);'),
    ('dbeaver: a ctid is passed by value', 'src/dbvcols.cho', 'type_len(ty) > 0 && ty != 27);', 'type_len(ty) > 0);'),
    ('dbeaver: a boolean is two bytes', 'src/dbvcols.cho', '    if oid == 16 {\n        return 1;', '    if oid == 16 {\n        return 2;'),
    ("dbeaver: a sequence's last_value is an int4", 'src/dbvcols.cho', '"last_value", 20, 1, 0 - 1);', '"last_value", 23, 1, 0 - 1);'),
    ("dbeaver: the columns of an oid not the branch's are none beside a temporary table", 'src/dbvcols.cho', '            if temp.owned(w) > 0 {\n                rc = codes.cat_temporary();', '            if false {\n                rc = codes.cat_temporary();'),
    ("dbeaver: a default's text loses its last byte", 'src/dbvcols.cho', '                    dl = commit.be(dv, 1, 2);', '                    dl = commit.be(dv, 1, 2) - 1;'),
    ("dbeaver: a serial's default is not printed", 'src/dbvcols.cho', '            } else if decl == 1 {\n                dl = pgdesc.nextval_of', '            } else if decl == 9 {\n                dl = pgdesc.nextval_of'),
    ('dbeaver: now() is not printed', 'src/dbvcols.cho', '                dl = pgdesc_now(dv);', '                dl = 0 - 1;'),
    ('dbeaver: a generated column is answered', 'src/dbvcols.cho', '        let gen = tables.generated(e, c);', '        let gen = false;'),
    ('dbeaver: an unknown default is answered', 'src/dbvcols.cho', '                if !known || o < 3 {', '                if false {'),
    ("dbeaver: an identity sequence's columns are none", 'src/dbvcols.cho', '            } else if nl > 0 && tables.identity_col(ent[0..el]) >= 0 {', '            } else if false {'),
    ('dbeaver: a NOT is not in parentheses', 'src/dbvcons.cho', '        var p = pgexpr.put_s(out, o, "(NOT ");', '        var p = pgexpr.put_s(out, o, "NOT ");'),
    ("dbeaver: an AND's left chain is not flattened", 'src/dbvcons.cho', '    if chain_op(e, l, op) {', '    if false {'),
    ('dbeaver: a comparison is not in parentheses', 'src/dbvcons.cho', '    var p = pgexpr.put_s(out, o, "(");\n    let (p1, e1) = pgexpr.boolean(e, notes, def, at, 0, out, p, depth + 1);', '    var p = pgexpr.put_s(out, o, "");\n    let (p1, e1) = pgexpr.boolean(e, notes, def, at, 0, out, p, depth + 1);'),
    ('dbeaver: a boolean column is in parentheses', 'src/dbvcons.cho', '    if tag == 0 {\n        return pgexpr.boolean(e, notes, def, at, 0, out, o, depth + 1);', '    if false {\n        return pgexpr.boolean(e, notes, def, at, 0, out, o, depth + 1);'),
    ("dbeaver: a check's columns are its first", 'src/dbvcons.cho', '            while i < n && cols[i] != c {', '            while i < n {'),
    ('dbeaver: int4 = int4 is int4 = int8', 'src/dbvcons.cho', '    if a == 23 && b == 23 {\n        return 96;', '    if a == 23 && b == 23 {\n        return 15;'),
    ('dbeaver: int8 = int8 is another', 'src/dbvcons.cho', '    if a == 20 && b == 20 {\n        return 410;', '    if a == 20 && b == 20 {\n        return 411;'),
    ('dbeaver: on delete cascade is no action', 'src/dbvcons.cho', '            del = "c";', '            del = "a";'),
    ('dbeaver: on delete set null is no action', 'src/dbvcons.cho', '            del = "n";', '            del = "a";'),
    ('dbeaver: a check is not inherited', 'src/dbvcons.cho', "jdbcrows.bool_v(one, o, int_of(ty[0]) != 'c');", 'jdbcrows.bool_v(one, o, true);'),
    ('dbeaver: consrc_copy is a byte short', 'src/dbvcons.cho', '            o = isch.text_v(one, o, text[6..len(text)]);', '            o = isch.text_v(one, o, text[7..len(text)]);'),
    ('dbeaver: a unique index is a constraint', 'src/dbvcons.cho', '} else if int_of(vb[at + 4]) / 4 % 2 == 1 {', '} else if int_of(vb[at + 4]) / 2 % 2 == 1 {'),
    ('dbeaver: a range is printed pretty', 'src/dbvcons.cho', '    var p = pgexpr.put_s(out, 0, "CHECK (((");', '    var p = pgexpr.put_s(out, 0, "CHECK ((");'),
    ("dbeaver: pg_toast's constraints are refused", 'src/dbvcons.cho', 'oid != 2200 && oid != 99 && oid != 13256', 'oid != 2200 && oid != 13256'),
    ("dbeaver: a schema's constraints are none beside a temporary table", 'src/dbvcons.cho', '        if ns >= pgdesc.first_oid() && temp.owned(w) > 0 {', '        if false {'),
    ('dbeaver: a definition is null beside a temporary table', 'src/dbvcons.cho', '    if rc == 0 - 1 && temp.owned(w) > 0 {', '    if false {'),
    ("dbeaver: a constraint's definition is the next one's", 'src/dbvcons.cho', '                c[0] = (oid - first()) % 1000;', '                c[0] = (oid - first()) % 1000 + 1;'),
    ("dbeaver: a constraint's oid is its table's", 'src/dbvcons.cho', '    return 3000000000 + num * 1000 + k;', '    return 3000000000 + num * 1000;'),
    ('dbeaver: the referencing schema is another', 'src/dbvcons.cho', '                let o = isch.int_v(one, 0, 2200);', '                let o = isch.int_v(one, 0, 2201);'),
    ("dbeaver: a table's constraints are none beside a temporary table", 'src/dbvcons.cho', '        } else if temp.owned(w) > 0 {\n            rc = codes.cat_temporary();\n        }\n    }\n    return rc;\n}\n\n// 5.9', '        } else if false {\n            rc = codes.cat_temporary();\n        }\n    }\n    return rc;\n}\n\n// 5.9'),
    ('dbeaver: the references beside a temporary table are none', 'src/dbvcons.cho', '        if temp.owned(w) > 0 {\n            return codes.cat_temporary();\n        }\n        return 0;', '        if false {\n            return codes.cat_temporary();\n        }\n        return 0;'),
    ("dbeaver: a reference's table is the next", 'src/dbvcons.cho', '            o = isch.int_v(one, o, pgdesc.rel_oid(to));', '            o = isch.int_v(one, o, pgdesc.rel_oid(to + 1));'),
    ('dbeaver: a reference matches partially', 'src/dbvcons.cho', '            o = isch.text_s(one, o, "s");', '            o = isch.text_s(one, o, "p");'),
    ('dbeaver: an oid[] holds int4s', 'src/wire.cho', '        elem = 26;', '        elem = 23;'),
    ("dbeaver: an array's lower bound is 0", 'src/wire.cho', '        build.put_be(out, oat + 16, 1, 4);', '        build.put_be(out, oat + 16, 0, 4);'),
    ('dbeaver: an int2[] is not sent in binary', 'src/wire.cho', ' || oid == 17 || oid == 1005 || oid == 25', ' || oid == 17 || oid == 25'),
    ('dbeaver: an int2[] is sent as its text', 'src/wire.cho', '    if oid == 1005 || oid == 1028 {\n        return int_array(', '    if false {\n        return int_array('),
    ('dbeaver: an int2[] is sent as a text[]', 'src/answer.cho', '        return 1005;', '        return 1009;'),
    ('dbeaver: an anyarray is sent as a text', 'src/answer.cho', '        return 2277;', '        return 25;'),
    ('dbeaver: a name[] is sent as a text[]', 'src/answer.cho', '        return 1003;', '        return 1009;'),
    ('dbeaver: an int2vector is sent as an int2[]', 'src/answer.cho', '        return 22;', '        return 1005;'),
    ('dbeaver: a bytea column of the room is a text', 'src/isch.cho', '            ty = row.t_bytea();', '            ty = row.t_text();'),
    ('dbeaver: a name[] is not a column of the room', 'src/row.cho', '    if ty >= 34 && ty <= 37 {', '    if ty >= 34 && ty <= 36 {'),
    ("dbeaver: 5.6 is ordered by the method's name", 'src/dbvidx.cho', 'FROM pg_catalog.pg_am am ORDER BY am.oid"', 'FROM pg_catalog.pg_am am ORDER BY am.amname"'),
    ("dbeaver: 5.5 by a schema's oid is not an int8's", 'src/dbvidx.cho', '    return k == 23 || k == 24 || k == 26;', '    return k == 23 || k == 26;'),
    ('dbeaver: indcollation is an int2vector', 'src/dbvidx.cho', '"oossbbbbbbbbbbbWVVWeeWnooontttll"', '"oossbbbbbbbbbbbWWVWeeWnooontttll"'),
    ("dbeaver: a sequence's data_type is a text", 'src/dbvidx.cho', '    return "nnnRllllbll";', '    return "nnntllllbll";'),
    ('dbeaver: 5.5 is ordered by the table alone', 'src/dbvidx.cho', '" ORDER BY A.c26, A.c22"', '" ORDER BY A.c26"'),
    ('dbeaver: spgist is no access method', 'src/dbvidx.cho', '        while i < 7 && rc == 0 {', '        while i < 6 && rc == 0 {'),
    ("dbeaver: btree's handler is misnamed", 'src/dbvidx.cho', '        return "bthandler";', '        return "btreehandler";'),
    ("dbeaver: heap is an index's method", 'src/dbvidx.cho', '                o = isch.text_s(one, o, "t");', '                o = isch.text_s(one, o, "i");'),
    ("dbeaver: a timestamptz's operator class is a timestamp's", 'src/dbvidx.cho', '    if ty == 1184 {\n        return 3127;', '    if ty == 1184 {\n        return 3128;'),
    ("dbeaver: a text's operator class is another", 'src/dbvidx.cho', '        return 3126;', '        return 3125;'),
    ('dbeaver: every column of an index is collated', 'src/dbvidx.cho', '        } else if what == 1 && ty == 25 {', '        } else if what == 1 {'),
    ('dbeaver: indkey counts from 0', 'src/dbvidx.cho', '            v = cols[i] + 1;', '            v = cols[i];'),
    ('dbeaver: a vector is separated by commas', 'src/dbvidx.cho', '            p = pgexpr.put_s(out, p, " ");', '            p = pgexpr.put_s(out, p, ",");'),
    ("dbeaver: an index's definition names no schema", 'src/dbvidx.cho', '" ON public."', '" ON "'),
    ("dbeaver: a partial index's definition has no condition", 'src/dbvidx.cho', '        p = pgexpr.put_s(out, p, " WHERE ");\n        p = pgexpr.ident(out, p, row.col_name(def, cond));', '        p = pgexpr.put_s(out, p, "");'),
    ('dbeaver: a unique index is primary', 'src/dbvidx.cho', '            o = jdbcrows.bool_v(r, o, primary);', '            o = jdbcrows.bool_v(r, o, unique);'),
    ("dbeaver: an index's method is hash", 'src/dbvidx.cho', '            o = isch.int_v(r, o, 403);', '            o = isch.int_v(r, o, 405);'),
    ('dbeaver: a partial index has no pred_expr', 'src/dbvidx.cho', '            if cond >= 0 {\n                let pl', '            if false {\n                let pl'),
    ('dbeaver: a partial index is unique', 'src/dbvidx.cho', 'flags / 2 % 2 == 1, false, cond, out);', 'flags % 2 == 1, false, cond, out);'),
    ('dbeaver: no index is partial', 'src/dbvidx.cho', '                            if flags % 2 == 1 {', '                            if false {'),
    ("dbeaver: a key's index is not primary", 'src/dbvidx.cho', 'tname, cols, n, true, true, 0 - 1, out);', 'tname, cols, n, true, false, 0 - 1, out);'),
    ('dbeaver: an index of a table of a name as long is its', 'src/dbvidx.cho', '                    if tl == len(tname) && exec.same(vb, 0, tl, tname, 0, tl) {', '                    if tl == len(tname) {'),
    ("dbeaver: pg_toast's indexes are none", 'src/dbvidx.cho', '    if schema && (oid == 11 || oid == 99) ||', '    if schema && oid == 11 ||'),
    ("dbeaver: a relation of PostgreSQL's has no index", 'src/dbvidx.cho', ' || !schema && oid < pgdesc.first_oid() {', ' {'),
    ("dbeaver: a table's indexes are none beside a temporary table", 'src/dbvidx.cho', '        } else if temp.owned(w) > 0 {\n            rc = codes.cat_temporary();', '        } else if false {\n            rc = codes.cat_temporary();'),
    ("dbeaver: a schema's indexes are none beside a temporary table", 'src/dbvidx.cho', '        if ns >= pgdesc.first_oid() && temp.owned(w) > 0 {', '        if false {'),
    ('dbeaver: public has no index', 'src/dbvidx.cho', '    if ns != 2200 {', '    if ns != 2201 {'),
    ("dbeaver: an index's definition is null beside a temporary table", 'src/dbvidx.cho', '    if rc == 0 - 1 && temp.owned(w) > 0 {', '    if false {'),
    ("dbeaver: the last table's indexes have no definition", 'src/dbvidx.cho', '            while rc == 0 - 1 && i < n {', '            while rc == 0 - 1 && i < n - 1 {'),
    ('dbeaver: a sequence that has given none gave its start', 'src/dbvseq.cho', '        if next <= low {', '        if next < low {'),
    ("dbeaver: a sequence's last value is its next", 'src/dbvseq.cho', '            o = isch.int_v(one, o, next - 1);', '            o = isch.int_v(one, o, next);'),
    ("dbeaver: an integer's sequence ends a value short", 'src/dbvseq.cho', '        return 2147483647;', '        return 2147483646;'),
    ("dbeaver: a smallint's sequence is an integer's", 'src/dbvseq.cho', '        return "smallint";', '        return "integer";'),
    ('dbeaver: a made sequence that has given one is answered', 'src/dbvseq.cho', '            } else if next != low {', '            } else if false {'),
    ("dbeaver: a made sequence's greatest is its least", 'src/dbvseq.cho', '                high = row.int_at(v, 12);', '                high = row.int_at(v, 4);'),
    ("dbeaver: a made sequence is an integer's", 'src/dbvseq.cho', '                rc = seq_row(w, name, "bigint", low, high, next);', '                rc = seq_row(w, name, "integer", low, high, next);'),
    ("dbeaver: every identity's sequence is the first's", 'src/dbvseq.cho', '                    } else if isch.same2(nm[1..l], name) {', '                    } else if true {'),
    ('dbeaver: a temporary sequence is none', 'src/dbvseq.cho', '        if temp.owned(w) > 0 {\n            return codes.cat_temporary();', '        if false {\n            return codes.cat_temporary();'),
    ("dbeaver: an identity's sequence has no row", 'src/dbvseq.cho', '    let r2 = identity(pg, w, root, name[0..nl]);', '    let r2 = 1;'),
    ("dbeaver: a sequence's owner is another", 'src/dbvseq.cho', '        o = isch.text_s(one, o, "postgres");', '        o = isch.text_s(one, o, "owner");'),
    ('dbeaver: 7.2 is not recognised', 'src/dbeaver.cho', '    return dbvidx.last_k() + 1;', '    return dbvidx.last_k();'),
    ("dbeaver: 5.6's oid is not twice", 'src/dbeaver.cho', '        return k == 25;', '        return false;'),
    ('dbeaver: 5.5 is not ordered', 'src/dbeaver.cho', '    o = pgexpr.put_s(out, o, dbvidx.order(k));', ''),
    ('dbeaver: 5.5 by a schema is by a table', 'src/dbeaver.cho', '            rc = dbvidx.ready(pg, w, root, id, true);', '            rc = dbvidx.ready(pg, w, root, id, false);'),
    ("dbeaver: 10.3's refusal is a null", 'src/dbeaver.cho', '            if dl < 0 - 1 {', '            if false {'),
    ("dbeaver: 7.2's name is its schema", 'src/dbeaver.cho', '            vl2 = nth(w, 2, v2);', '            vl2 = nth(w, 1, v2);'),
    ("dbeaver: a key's conindid is 0", 'src/dbvcons.cho', 'text[0..tl], dbvidx.oid_of(num), out);', 'text[0..tl], 0, out);'),
    ("dbeaver: a unique constraint's conindid is its table's key's", 'src/dbvcons.cho', 'text[0..dl], dbvidx.oid_of(commit.be(vb, at, 4)), out);', 'text[0..dl], dbvidx.oid_of(num), out);'),
    ("dbeaver: a reference's conindid is 0", 'src/dbvcons.cho', 'text[0..dl], dbvidx.oid_of(commit.be(vb, 1, 4)), out);', 'text[0..dl], 0, out);'),
    ('dbeaver: a regtype is sent as a text', 'src/answer.cho', '        return 2206;', '        return 25;'),
    ('dbeaver: a regtype is not a column of the room', 'src/row.cho', '    if ty == t_regtype() {\n        return true;', '    if false {\n        return true;'),
    ('dbeaver: a regtype column of the room is a text', 'src/isch.cho', '            ty = row.t_regtype();', '            ty = row.t_text();'),
    ('dbeaver: a regtype is 8 bytes', 'src/wire.cho', '        // (`regtype`, docs/m3-engine.md 6fd)\n        return 4;', '        // (`regtype`, docs/m3-engine.md 6fd)\n        return 8;'),
    ('dbeaver: an oidvector is sent in binary', 'src/wire.cho', ' == 30 && !nulls_only(w, c) {', ' == 31 && !nulls_only(w, c) {'),
    # DBeaver's run (docs/m3-engine.md 6fe): 5.1 by a schema, a schema's types, functions and aggregates, the collations, event triggers, publications and
    # subscriptions, a row limit, `public.t`: held to tests/engine_dbeaver.py, PostgreSQL 16.15's answers recorded there
    ('dbeaver: 5.1 by a schema is ordered by name', 'src/dbvfold.cho', 'c.relnamespace=$1 ORDER BY a.attnum";', 'c.relnamespace=$1 ORDER BY a.attname";'),
    ("dbeaver: a schema's types' oid is not an int8's", 'src/dbvfold.cho', '    return k == 28 || k == 29 || k == 30 || k == 31 || k == 35;', '    return k == 28 || k == 30 || k == 31 || k == 35;'),
    ("dbeaver: the subscriptions' oid is not an int8's", 'src/dbvfold.cho', '    return k == 28 || k == 29 || k == 30 || k == 31 || k == 35;', '    return k == 28 || k == 29 || k == 30 || k == 31;'),
    ("dbeaver: a schema's types are 5.1's columns", 'src/dbvfold.cho', '    if k == 29 {\n        return 6;', '    if k == 29 {\n        return 13;'),
    ('dbeaver: procost is an int8', 'src/dbvfold.cho', '"onoooffopcbbbbccssoVOCTeOtteTatt"', '"onooollopcbbbbccssoVOCTeOtteTatt"'),
    ("dbeaver: an aggregate's transition space is a text", 'src/dbvfold.cho', '"onpcsppppppppbbccooioitt"', '"onpcsppppppppbbccootoitt"'),
    ('dbeaver: collencoding is a text', 'src/dbvfold.cho', '"onoocbittttt"', '"onoocbtttttt"'),
    ('dbeaver: evttags is misnamed', 'src/dbvfold.cho', 'evtenabled evttags description', 'evtenabled evttag description'),
    ('dbeaver: subslotname is a text', 'src/dbvfold.cho', '    return "onobbcntTct";', '    return "onobbcttTct";'),
    ("dbeaver: a collation's oid is not twice", 'src/dbvfold.cho', '    return k == 30 || k == 32;', '    return k == 30;'),
    ('dbeaver: 5.1 by a schema is not ordered', 'src/dbvfold.cho', '        return " ORDER BY A.c5";', '        return "";'),
    ('dbeaver: the collations are ordered by name', 'src/dbvfold.cho', '    if k == 32 {\n        return " ORDER BY A.c0";', '    if k == 32 {\n        return " ORDER BY A.c1";'),
    ('dbeaver: pg_catalog has no type', 'src/dbvfold.cho', '        if ns == catalog() {\n            return 1;', '        if false {\n            return 1;'),
    ('dbeaver: information_schema has no type', 'src/dbvfold.cho', '        if ns == information() {\n            return codes.cat_system();', '        if false {\n            return codes.cat_system();'),
    ('dbeaver: information_schema has no function', 'src/dbvfold.cho', '    if k == 30 && (ns == catalog() || ns == information()) {', '    if k == 30 && ns == catalog() {'),
    ('dbeaver: pg_catalog has no aggregate', 'src/dbvfold.cho', '    if k == 31 && ns == catalog() {', '    if false {'),
    ('dbeaver: the collations are none', 'src/dbvfold.cho', '    if k == 32 {\n        return 1;', '    if k == 32 {\n        return 0;'),
    ("dbeaver: the last relation's columns are left out", 'src/dbvfold.cho', '        while rc == 0 && i < n {', '        while rc == 0 && i < n - 1 {'),
    ("dbeaver: an identity's sequence has no columns", 'src/dbvfold.cho', '            if tables.identity_col(e) >= 0 {\n                ids[n] = pgdesc.ident_oid(num);', '            if false {\n                ids[n] = pgdesc.ident_oid(num);'),
    ('dbeaver: a made sequence has no columns', 'src/dbvfold.cho', '                ids[n] = pgdesc.seq_oid(commit.be(contents(w.ent), 0, 4));', '                ids[n] = pgdesc.rel_oid(commit.be(contents(w.ent), 0, 4));'),
    ('dbeaver: ucs_basic is no collation', 'src/dbvfold.cho', '        while i < 4 && rc == 0 {\n            var o = isch.int_v(one, 0, collation_oid(i));', '        while i < 3 && rc == 0 {\n            var o = isch.int_v(one, 0, collation_oid(i));'),
    ("dbeaver: ucs_basic is unicode's oid", 'src/dbvfold.cho', '    return 962;', '    return 963;'),
    ('dbeaver: ucs_basic is of any encoding', 'src/dbvfold.cho', '                o = isch.int_v(one, o, 6);', '                o = isch.int_v(one, o, 0 - 1);'),
    ("dbeaver: C's locale is POSIX", 'src/dbvfold.cho', '    if i == 2 {\n        return "POSIX";\n    }\n    return "C";', '    if i == 1 {\n        return "POSIX";\n    }\n    return "C";'),
    ('dbeaver: a collation is not deterministic', 'src/dbvfold.cho', '            o = jdbcrows.bool_v(one, o, true);', '            o = jdbcrows.bool_v(one, o, false);'),
    ("dbeaver: 6fe's texts are not read with their int8 cast", 'src/dbeaver.cho', '            if ul > 0 && dbvfold.by_oid(matched(un[0..ul])) {', '            if false {'),
    ('dbeaver: the subscriptions are not recognised', 'src/dbeaver.cho', '    while k <= dbvfold.last_k() {', '    while k < dbvfold.last_k() {'),
    ("dbeaver: pg_catalog's types are none", 'src/dbeaver.cho', '                    rc = rows(w, b, 6, v, 0 - 1);', '                    rc = 0;'),
    ('dbeaver: the collations have no row', 'src/dbeaver.cho', '                    rc = dbvfold.collations(w);', '                    rc = 0;'),
    ("dbeaver: 6fe's statements are not ordered", 'src/dbeaver.cho', '    o = pgexpr.put_s(out, o, dbvfold.order(k));', ''),
    ("dbeaver: 5.1 by a schema's columns are its own", 'src/dbeaver.cho', '            return letters(dbvfold.like(k));', '            return dbvfold.letters(k);'),
    ('dbeaver: a row limit sends every row', 'src/serve.cho', '                                if st[41] > 0 && k >= st[41] {', '                                if false {'),
    ('dbeaver: as many rows as the limit complete the portal', 'src/serve.cho', '                        } else if st[41] > 0 && exec.count_of(w) >= st[41] {', '                        } else if st[41] > 0 && exec.count_of(w) > st[41] {'),
    ('dbeaver: a suspended portal is run again', 'src/serve.cho', '    if pe == 0 && xi[3] == 0 - 3 {', '    if false {'),
    ('dbeaver: a suspended portal is gone', 'src/serve.cho', '    } else if st[41] < 0 {\n        // (suspended: a later Execute of it is refused)\n        xi[3] = 0 - 3;', '    } else if st[41] < 0 {\n        // (suspended: a later Execute of it is refused)\n        xi[3] = 0 - 2;'),
    ('dbeaver: a with ... insert runs under a row limit', 'src/serve.cho', '        if wire.rows_kind(ar[sa..sa + sl]) == 1 && !drive.reads_only(sub, ar[sa..sa + sl]) {', '        if false {'),
    ('dbeaver: the row limit is not kept', 'src/serve.cho', '    st[41] = limit;', '    st[41] = 0;'),
    ('dbeaver: public.t is not read', 'src/front.cho', '        } else if kw(sql, toks, i, n, "public") && is(sql, toks, i + 1, n, \'.\') && i + 2 < n', '        } else if kw(sql, toks, i, n, "publick") && is(sql, toks, i + 1, n, \'.\') && i + 2 < n'),
    ('dbeaver: public.t is written twice', 'src/front.cho', '            last = te(toks, i + 2);\n            any = true;\n            i = i + 3;', '            last = tb(toks, i + 2);\n            any = true;\n            i = i + 3;'),
    ('dbeaver: public.t is the temporary table', 'src/front.cho', '            last = te(toks, i + 2);\n            any = true;\n            i = i + 3;', '            last = te(toks, i + 2);\n            any = true;\n            i = i + 2;'),
    # 6ff: the roles, tablespaces and extensions (src/dbvfold.cho), and public.t written and as a column's qualifier (src/front.cho)
    ('dbeaver: the roles are not recognised', 'src/dbvfold.cho', 'pd on a.oid = pd.objoid ORDER BY a.rolname";', 'pd on a.oid = pd.objoid ORDER BY a.oid";'),
    ('dbeaver: the tablespaces are not recognised', 'src/dbvfold.cho', 'pg_tablespace_location(t.oid) loc FROM', 'pg_tablespace_location(t.oid) AS loc FROM'),
    ('dbeaver: the extensions are not recognised', 'src/dbvfold.cho', 'group by oid_ext ) cfg on cfg.oid_ext = e.oid ORDER BY e.oid";', 'group by oid_ext ) cfg on cfg.oid_ext = e.oid";'),
    ('dbeaver: the roles, tablespaces and extensions are none', 'src/dbvfold.cho', '    if k >= 36 {\n        // (6ff: the roles, tablespaces and extensions)\n        return 1;', '    if k >= 99 {\n        // (6ff: the roles, tablespaces and extensions)\n        return 1;'),
    ('dbeaver: rolconnlimit is a text', 'src/dbvfold.cho', '        return "onbbbbbbitzbTot";', '        return "onbbbbbbttzbTot";'),
    ('dbeaver: rolconfig is misnamed', 'src/dbvfold.cho', 'rolbypassrls rolconfig oid description";', 'rolbypassrls rolconf oid description";'),
    ("dbeaver: a tablespace's oid is not twice", 'src/dbvfold.cho', '    if k == 37 {\n        return true;', '    if k == 37 {\n        return false;'),
    ('dbeaver: the roles are ordered by oid', 'src/dbvfold.cho', '        // (`ORDER BY a.rolname`)\n        return " ORDER BY A.c1";', '        // (`ORDER BY a.rolname`)\n        return " ORDER BY A.c0";'),
    ('dbeaver: every role is a superuser', 'src/dbvfold.cho', '                    let sup = oid == 10;', '                    let sup = oid > 0;'),
    ('dbeaver: no role inherits', 'src/dbvfold.cho', '                    let inherits = true;', '                    let inherits = false;'),
    ("dbeaver: a role's password is shown", 'src/dbvfold.cho', '                    o = isch.text_s(one, o, "********");', '                    o = isch.text_s(one, o, "");'),
    ('dbeaver: a predefined role is oid 10', 'src/dbvfold.cho', '                return dbvlist.number_of(all[e + 1..z]);', '                return 10;'),
    ("dbeaver: pg_roles' last oid is null", 'src/dbvfold.cho', '                    o = isch.int_v(one, o, oid);\n                    o = isch.null_v(one, o);', '                    o = isch.null_v(one, o);\n                    o = isch.null_v(one, o);'),
    ('dbeaver: pg_global is pg_default', 'src/dbvfold.cho', '                    o = isch.text_s(one, o, "pg_global");', '                    o = isch.text_s(one, o, "pg_default");'),
    ('dbeaver: a tablespace has no location', 'src/dbvfold.cho', '                o = isch.text_s(one, o, "");', '                o = isch.null_v(one, o);'),
    ('dbeaver: plpgsql is relocatable', 'src/dbvfold.cho', '            o = jdbcrows.bool_v(one, o, false);\n            o = isch.text_s(one, o, "1.0");', '            o = jdbcrows.bool_v(one, o, true);\n            o = isch.text_s(one, o, "1.0");'),
    ('dbeaver: plpgsql is in public', 'src/dbvfold.cho', '            o = isch.int_v(one, o, catalog());\n            o = jdbcrows.bool_v(one, o, false);', '            o = isch.int_v(one, o, 2200);\n            o = jdbcrows.bool_v(one, o, false);'),
    ('dbeaver: the roles have no row', 'src/dbeaver.cho', '                } else if some > 0 && k >= 36 {', '                } else if some > 0 && k >= 99 {'),
    ('dbeaver: public.t.c is not read', 'src/front.cho', '        return !held(w, sql, toks, i + 2);\n    }\n    if kw(sql, toks, i - 1, n, "into")', '        return false;\n    }\n    if kw(sql, toks, i - 1, n, "into")'),
    ('dbeaver: insert into public.t is not read', 'src/front.cho', '    if kw(sql, toks, i - 1, n, "into") && kw(sql, toks, i - 2, n, "insert") {', '    if false {'),
    ('dbeaver: update public.t is not read', 'src/front.cho', '    return kw(sql, toks, i - 1, n, "update") && !held(w, sql, toks, i + 2);', '    return false;'),
    ('jdbc: _ is not one character', 'src/jdbcrows.cho', "        } else if c == '_' {\n            i = i + 1;\n            j = j + 1;", "        } else if c == '_' {\n            i = i + 1;\n            j = j + 2;"),
    ('jdbc: % does not look further', 'src/jdbcrows.cho', '        } else if si >= 0 {', '        } else if false {'),
    ('jdbc: an escaped character is any', 'src/jdbcrows.cho', ' && int_of(p[i + 1]) == int_of(s[j]) {', ' {'),
    ('jdbc: a trailing % is not taken', 'src/jdbcrows.cho', "    while i < len(p) && int_of(p[i]) == '%' {", '    while false {'),
    ('jdbc: a pattern ending in its escape is good', 'src/jdbcrows.cho', '            if i + 1 >= len(p) {\n                return true;', '            if i + 1 >= len(p) {\n                return false;'),
    ("jdbc: a % in a prefix's pattern stops it", 'src/jdbcrows.cho', "        if c == '%' {\n            return true;\n        }\n        if c == '\\\\' {", "        if c == '%' {\n            return false;\n        }\n        if c == '\\\\' {"),
    ("jdbc: a _ in a prefix's pattern is itself", 'src/jdbcrows.cho', "            if c != '_' && c != int_of(pre[j]) {", '            if c != int_of(pre[j]) {'),
    ('jdbc: an equal name is one as long', 'src/jdbcrows.cho', '        return ln == len(name) && exec.same(vs, 0, ln, name, 0, ln);', '        return ln == len(name);'),
    ('jdbc: an equal prefix is one as long', 'src/jdbcrows.cho', '        return ln >= len(pre) && exec.same(vs, 0, len(pre), pre, 0, len(pre));', '        return ln >= len(pre);'),
    ('jdbc: no relation of information_schema passes', 'src/jdbcrows.cho', '            if passes(vs, ln, all[a..z], eq) {', '            if false {'),
    ('jdbc: a bit is the one above', 'src/jdbcrows.cho', '    return v % 2 == 1;\n}', '    return v % 2 == 0;\n}'),
    ("jdbc: every schema holds the branch's relations", 'src/jdbcrows.cho', '    if f >= 7 || !passes_s(ns, nl, "public", eq) {', '    if f >= 7 {'),
    ('jdbc: max_index_keys is 33', 'src/jdbcrows.cho', '"32"', '"33"'),
    ('jdbc: getSchemas lists pg_catalog whatever the filter', 'src/jdbcrows.cho', '        if rc == 0 && passes_s(ns, nl, "pg_catalog", false) {', '        if rc == 0 {'),
    ('jdbc: a table is listed whatever the types', 'src/jdbcrows.cho', "            if kind == 'r' && (all || has(ps[6], 0)) {", "            if kind == 'r' {"),
    ('jdbc: a sequence is listed whatever the types', 'src/jdbcrows.cho', "            } else if kind == 'S' && (all || has(ps[6], 7)) {", "            } else if kind == 'S' {"),
    ("jdbc: getTables' names are not filtered", 'src/jdbcrows.cho', '            if len(ty) > 0 && passes(rel, rl, name, false) {', '            if len(ty) > 0 {'),
    ('jdbc: an integer is 8 bytes long', 'src/jdbcrows.cho', '    if oid == 23 {\n        return 4;', '    if oid == 23 {\n        return 8;'),
    ("jdbc: a key's column may be null", 'src/jdbcrows.cho', '                o = bool_v(one, o, tables.not_null(e, c) || row.col_pk(def, c) > 0);', '                o = bool_v(one, o, tables.not_null(e, c));'),
    ('jdbc: a generated column is answered', 'src/jdbcrows.cho', '                var known = decl != 0 && !tables.generated(e, c);', '                var known = decl != 0;'),
    ('jdbc: generated always has no attidentity', 'src/jdbcrows.cho', '                if decl == 2 {\n                    o = isch.text_s(one, o, "a");', '                if false {\n                    o = isch.text_s(one, o, "a");'),
    ("jdbc: a serial's default is not known", 'src/jdbcrows.cho', '                if decl == 1 {\n                    let nl', '                if false {\n                    let nl'),
    ('jdbc: generated by default has no attidentity', 'src/jdbcrows.cho', '                } else if decl == 3 {\n                    o = isch.text_s(one, o, "d");', '                } else if false {\n                    o = isch.text_s(one, o, "d");'),
    ("jdbc: getTypeInfo's names are not recognized", 'src/jdbcmeta.cho', '        ps[0] = 10;\n        return 10;', '        ps[0] = 10;\n        return 0 - 1;'),
    ("jdbc: getTypeInfo's types are not recognized", 'src/jdbcmeta.cho', '        ps[0] = 11;\n        return 11;', '        ps[0] = 11;\n        return 0 - 1;'),
    ('jdbc: getTypeInfo with a temporary table is answered', 'src/jdbcmeta.cho', '    if f == 10 || f == 11 || f == 18 || f == 19 {\n        // (a temporary table\'s row type and array are in its temporary schema)\n        if held {', '    if f == 10 || f == 11 || f == 18 || f == 19 {\n        if false {'),
    ("jdbc: getTypeInfo's types are in the order of their oids", 'src/jdbcrows.cho', '        return " A ORDER BY A.c4 DESC, A.c3 DESC";', '        return " A ORDER BY A.c4 DESC, A.c3";'),
    ("jdbc: getTypeInfo's tables' types are ordered backwards", 'src/jdbcrows.cho', '    return 3000000000 + 2 * num;', '    return 3000000000 - 2 * num;'),
    ("jdbc: getTypeInfo's tables are in their names' order", 'src/jdbcrows.cho', '                    while i > 0 && nums[i - 1] > num {', '                    while false {'),
    ("jdbc: a table's array named as pg_catalog's is visible", 'src/jdbcrows.cho', '                rc = add(w, one, bool_v(one, o, !catalog_has(arr[0..al])));', '                rc = add(w, one, bool_v(one, o, true));'),
    ("jdbc: a table's row type named as pg_catalog's is visible", 'src/jdbcrows.cho', '                    rc = add(w, one, bool_v(one, o, !catalog_has(name)));', '                    rc = add(w, one, bool_v(one, o, true));'),
    ("jdbc: a type of information_schema hides a table's", 'src/jdbcrows.cho', ' && number_in(p, te + 1, fe) / 8 % 2 == 1 && exec.same(p, at, len(a), a, 0, len(a)) {', ' && exec.same(p, at, len(a), a, 0, len(a)) {'),
    ("jdbc: a table's row type is an array", 'src/jdbcrows.cho', '                    o = isch.text_s(one, bool_v(one, 0, false), "c");', '                    o = isch.text_s(one, bool_v(one, 0, true), "c");'),
    ("jdbc: a table's row type is a base type", 'src/jdbcrows.cho', '                    o = isch.text_s(one, bool_v(one, 0, false), "c");', '                    o = isch.text_s(one, bool_v(one, 0, false), "b");'),
    ("jdbc: statement 31 lists every built-in type", 'src/jdbcrows.cho', '                } else if flags / 2 % 2 == 1 {', '                } else if true {'),
    ("jdbc: no built-in type is an array", 'src/jdbcrows.cho', '                    var o = bool_v(one, 0, flags % 2 == 1);', '                    var o = bool_v(one, 0, false);'),
    ("jdbc: every built-in type is visible", 'src/jdbcrows.cho', '                    rc = add(w, one, bool_v(one, o, flags / 4 % 2 == 1));', '                    rc = add(w, one, bool_v(one, o, true));'),
    ("jdbc: statement 31 leaves the tables' arrays out", 'src/jdbcrows.cho', '                rc = add(w, one, isch.int_v(one, isch.text_v(one, 0, arr[0..al]), oid));', '                rc = 0;'),
    ("jdbc: a table named _ is answered in getTypeInfo", 'src/jdbcrows.cho', " || len(name) > 0 && int_of(name[0]) == '_' {", ' {'),
    ("jdbc: a table of 63 bytes is answered in getTypeInfo", 'src/jdbcrows.cho', '                if len(name) >= tables.max_name() ||', '                if len(name) > tables.max_name() ||'),
    ("jdbc: a built-in type's oid is read wrong", 'src/jdbcrows.cho', "        v = v * 10 + int_of(p[i]) - '0';", "        v = v * 10 + int_of(p[i]) - '1';"),
    ('jdbc: now() is written now', 'src/jdbcrows.cho', '            o = isch.text_s(one, o, "now()");', '            o = isch.text_s(one, o, "now");'),
    ("jdbc: a key's columns are in the table's order", 'src/jdbcrows.cho', '            if row.col_pk(def, c) == place {', '            if row.col_pk(def, c) > 0 && place == 1 {'),
    ('jdbc: KEY_SEQ counts from 0', 'src/jdbcrows.cho', '            o = isch.int_v(one, o, i + 1);\n            o = isch.text_v(one, o, pk[1..kl]);', '            o = isch.int_v(one, o, i);\n            o = isch.text_v(one, o, pk[1..kl]);'),
    ('jdbc: NON_UNIQUE is unique', 'src/jdbcrows.cho', '        o = bool_v(one, o, !unique);', '        o = bool_v(one, o, unique);'),
    ('jdbc: an index is of type 1', 'src/jdbcrows.cho', '        o = isch.int_v(one, o, 3);\n        o = isch.int_v(one, o, pos);', '        o = isch.int_v(one, o, 1);\n        o = isch.int_v(one, o, pos);'),
    ('jdbc: a quoted column keeps its quotes', 'src/jdbcrows.cho', '        while a < z && int_of(qn[a]) == \'"\' {', '        while false {'),
    ('jdbc: an index has no pages', 'src/jdbcrows.cho', '        o = isch.text_s(one, o, "0");\n        o = isch.int_v(one, o, 1);', '        o = isch.text_s(one, o, "0");\n        o = isch.int_v(one, o, 0);'),
    ('jdbc: a partial index has no condition', 'src/jdbcrows.cho', '        if cond >= 0 {', '        if false {'),
    ('jdbc: unique indexes alone are not asked', 'src/jdbcrows.cho', '    if uniq && !unique {\n        return 0;', '    if false {\n        return 0;'),
    ("jdbc: a condition is every index's", 'src/jdbcrows.cho', '    if flags % 2 == 1 {\n        cond = int_of(v[at + 5]);', '    if true {\n        cond = int_of(v[at + 5]);'),
    ("jdbc: an index's columns are its first", 'src/jdbcrows.cho', 'rc = index_row(w, cur, name, def, iname, unique, i + 1, int_of(v[at + 7 + i]), cond);', 'rc = index_row(w, cur, name, def, iname, unique, i + 1, int_of(v[at + 7]), cond);'),
    ("jdbc: another table's index is listed", 'src/jdbcrows.cho', '                    if tl == len(name) && exec.same(vb, 0, tl, name, 0, tl) {', '                    if tl == len(name) {'),
    ('jdbc: cascade is no action', 'src/jdbcrows.cho', '    if action == 1 {\n        return 0;', '    if action == 1 {\n        return 3;'),
    ('jdbc: set null is no action', 'src/jdbcrows.cho', '    if action == 2 {\n        return 2;', '    if action == 2 {\n        return 3;'),
    ('jdbc: a key may be deferred', 'src/jdbcrows.cho', '            o = isch.int_v(one, o, 7);', '            o = isch.int_v(one, o, 5);'),
    # getCrossReference and the references' four filters (docs/m3-engine.md 6el)
    ("jdbc: the referenced table's schema is not read", 'src/jdbcmeta.cho', '        var j = take(s, i, " AND pkn.nspname OPERATOR(pg_catalog.=) ", ps, 1);', '        var j = take(s, i, " AND pkn.nspname OPERATOR(pg_catalog.=) ", ps, 3);'),
    ("jdbc: the referencing table's schema is not read", 'src/jdbcmeta.cho', '        j = take(s, j, " AND fkn.nspname OPERATOR(pg_catalog.=) ", ps, 8);', '        j = take(s, j, " AND fkn.nspname OPERATOR(pg_catalog.=) ", ps, 3);'),
    ("jdbc: the referenced table's name is not read", 'src/jdbcmeta.cho', '        j = take(s, j, " AND pkc.relname OPERATOR(pg_catalog.=) ", ps, 2);', '        j = take(s, j, " AND pkc.relname OPERATOR(pg_catalog.=) ", ps, 3);'),
    ("jdbc: the referencing table's name is not read", 'src/jdbcmeta.cho', '        j = take(s, j, " AND fkc.relname OPERATOR(pg_catalog.=) ", ps, 9);', '        j = take(s, j, " AND fkc.relname OPERATOR(pg_catalog.=) ", ps, 3);'),
    ('jdbc: imported keys are exported ones', 'src/jdbcmeta.cho', '            return 5;', '            return 6;'),
    ('jdbc: the references with a temporary table are refused whatever the referencing schema', 'src/jdbcmeta.cho', '        if temp && (jdbcrows.may_s(fs, fl, "pg_temp_", true) || jdbcrows.may_s(fs, fl, "pg_toast_temp_", true)) {', '        if temp {'),
    ('jdbc: the references with a temporary table are answered', 'src/jdbcmeta.cho', '        if temp && (jdbcrows.may_s(fs, fl, "pg_temp_", true) || jdbcrows.may_s(fs, fl, "pg_toast_temp_", true)) {', '        if false {'),
    ("jdbc: a referencing schema pg_toast_temp_ is no temporary one", 'src/jdbcmeta.cho', ' || jdbcrows.may_s(fs, fl, "pg_toast_temp_", true)) {', ') {'),
    ("jdbc: a referencing schema's filter too long is no filter", 'src/jdbcmeta.cho', ' || fl < 0 - 2 || frl < 0 - 2 {', ' || frl < 0 - 2 {'),
    ("jdbc: a referencing table's filter too long is no filter", 'src/jdbcmeta.cho', ' || fl < 0 - 2 || frl < 0 - 2 {', ' || fl < 0 - 2 {'),
    ('jdbc: the exported keys are the rows of another call', 'src/jdbcrows.cho', '                if f == 5 || f == 6 {\n                    rc = references(', '                if f == 5 {\n                    rc = references('),
    ("jdbc: the referenced table's schema is any", 'src/jdbcrows.cho', '    if !passes_s(ns, nl, "public", true) || !passes_s(fs, fl, "public", true) {', '    if !passes_s(fs, fl, "public", true) {'),
    ("jdbc: the referencing table's schema is any", 'src/jdbcrows.cho', '    if !passes_s(ns, nl, "public", true) || !passes_s(fs, fl, "public", true) {', '    if !passes_s(ns, nl, "public", true) {'),
    ("jdbc: every table's references are listed", 'src/jdbcrows.cho', "            if kind == 'r' && passes(frel, frl, name, true) {", "            if kind == 'r' {"),
    ('jdbc: a reference to any table is listed', 'src/jdbcrows.cho', '                    if passes(rel, rl, to, true) {', '                    if true {'),
    ('jdbc: the schema is Public', 'src/jdbcrows.cho', '    return isch.text_s(one, isch.text_v(one, at, cur), "public");', '    return isch.text_s(one, isch.text_v(one, at, cur), "Public");'),
    ('jdbc: one format code is not for every column', 'src/wire.cho', '    if fm[0] == 1 {\n        return fm[1];', '    if fm[0] == 1 {\n        return 0;'),
    ("jdbc: a column's code is the first's", 'src/wire.cho', '        return fm[1 + c];', '        return fm[1];'),
    ('jdbc: no code is binary', 'src/wire.cho', '        if fm[1 + i] == 1 {\n            return true;', '        if fm[1 + i] == 2 {\n            return true;'),
    ('jdbc: an interval is written in binary', 'src/wire.cho', '        if format_of(fm, c) == 1 && !binary_type(answer.oid(exec.type_of(w, c))) {', '        if false {'),
    ('jdbc: a bigint is four bytes', 'src/wire.cho', '        if oid == 23 || oid == 26 {\n            size = 4;', '        if oid == 23 || oid == 26 || oid == 20 {\n            size = 4;'),
    ('jdbc: a smallint is four bytes', 'src/wire.cho', '        } else if oid == 21 {\n            size = 2;', '        } else if oid == 21 {\n            size = 4;'),
    ("jdbc: a negative bigint's sign is lost", 'src/wire.cho', '                build.put_be(out, oat, lo / 4294967296 + 2147483648, 4);', '                build.put_be(out, oat, lo / 4294967296, 4);'),
    ('jdbc: a negative integer is not complemented', 'src/wire.cho', '            u = u + pow2(8 * size);', '            u = 0 - u;'),
    ("jdbc: a real's zero is not zero", 'src/wire.cho', "    if len(t) == 1 && int_of(t[0]) == '0' {\n        return 0;", "    if len(t) == 1 && int_of(t[0]) == '0' {\n        return 1;"),
    ('jdbc: a binary column is said to be text', 'src/wire.cho', '        p = be(out, be(out, p, 4294967295, 4), format_of(fm, c), 2);', '        p = be(out, be(out, p, 4294967295, 4), 0, 2);'),
    ('jdbc: a binary value is sent as text', 'src/wire.cho', '        if format_of(fm, c) == 1 {\n            n = binary_value(', '        if false {\n            n = binary_value('),
    ('jdbc: varchar parameters are not the metadata\'s', 'src/messages.cho', '    let meta = wire.some_varchar(body, se + 3, nt) && jdbcmeta.recognized(body[ne + 1..se]);', '    let meta = false;'),
    ('jdbc: a write asked in binary runs', 'src/serve.cho', '    if wire.any_binary(xi[fa..fa + 65]) && !drive.reads_only(sub, ar[sa..sa + sl]) && wire.rows_kind(ar[sa..sa + sl]) != 0 {', '    if false {'),
    ('drivers: (6ey) a statement answering no rows is refused binary result formats', 'src/serve.cho', '    if wire.any_binary(xi[fa..fa + 65]) && !drive.reads_only(sub, ar[sa..sa + sl]) && wire.rows_kind(ar[sa..sa + sl]) != 0 {', '    if wire.any_binary(xi[fa..fa + 65]) && !drive.reads_only(sub, ar[sa..sa + sl]) {'),
    ('jdbc: the formats are not kept for the Execute', 'src/serve.cho', '        contents(sub.fm)[fi] = xi[fa + fi];', '        contents(sub.fm)[fi] = 0;'),
    ('jdbc: a column of no binary form is answered', 'src/serve.cho', '                    } else if said == 0 && drive.has_rows(m) && !wire.formats_fit(contents(sub.fm), w) {', '                    } else if false {'),
    # (6em) the rest of pgJDBC's metadata: privileges, a best row identifier, the whole texts, a type looked up, getUDTs, aclitem[]
    ('jdbc: getTablePrivileges is not recognised', 'src/jdbcmeta.cho', '        if ends(s, j, " ORDER BY nspname, relname") {\n            return 12;', '        if ends(s, j, " ORDER BY nspname, relnamex") {\n            return 12;'),
    ("jdbc: getTablePrivileges' table filter is not read", 'src/jdbcmeta.cho', '        j = take(s, j, " AND c.relname OPERATOR(pg_catalog.~~) ", ps, 2);\n        if ends(s, j, " ORDER BY nspname, relname")', '        if ends(s, j, " ORDER BY nspname, relname")'),
    ("jdbc: getColumnPrivileges' column filter is not read", 'src/jdbcmeta.cho', '        j = take(s, j, " AND a.attname OPERATOR(pg_catalog.~~) ", ps, 3);', '        j = j;'),
    ('jdbc: getBestRowIdentifier is not recognised', 'src/jdbcmeta.cho', '        if ends(s, j, " AND i.indisprimary ORDER BY a.attnum") {\n            return 14;', '        if ends(s, j, " AND i.indisprimary ORDER BY a.attnumx") {\n            return 14;'),
    ('jdbc: a type by its name is not recognised', 'src/jdbcmeta.cho', '        if ps[2] > 0 && ends(s, j, " AND NOT pg_catalog.pg_is_other_temp_schema(typnamespace)', '        if ps[2] > 9 && ends(s, j, " AND NOT pg_catalog.pg_is_other_temp_schema(typnamespace)'),
    ('jdbc: a type by its oid cast to bigint is not recognised', 'src/jdbcmeta.cho', '    if c >= 0 {\n        j = c;\n    }', '    if c >= 9999 {\n        j = c;\n    }'),
    ('jdbc: the whole texts are not recognised', 'src/jdbcmeta.cho', '    if wf >= 0 {\n        ps[0] = wf;', '    if wf >= 99 {\n        ps[0] = wf;'),
    ('jdbc: a text of 4096 bytes is the longest', 'src/jdbcmeta.cho', '    return 8192;', '    return 4096;'),
    ("jdbc: getColumnPrivileges' filters are LIKE", 'src/jdbcmeta.cho', '    return f >= 3 && f <= 6 || f == 13 || f == 14 || f == 18;', '    return f >= 3 && f <= 6 || f == 14 || f == 18;'),
    ("jdbc: getBestRowIdentifier's filters are LIKE", 'src/jdbcmeta.cho', '    return f >= 3 && f <= 6 || f == 13 || f == 14 || f == 18;', '    return f >= 3 && f <= 6 || f == 13 || f == 18;'),
    ("jdbc: a type's name is a LIKE", 'src/jdbcmeta.cho', '    return f >= 3 && f <= 6 || f == 13 || f == 14 || f == 18;', '    return f >= 3 && f <= 6 || f == 13 || f == 14;'),
    ("jdbc: getTablePrivileges over information_schema's views is answered", 'src/jdbcmeta.cho', '        if cat || info_t || info_v && f != 13 {', '        if cat || info_t || info_v && f == 2 {'),
    ('jdbc: getTablePrivileges with a temporary table is answered', 'src/jdbcmeta.cho', '    if f == 2 || f == 12 || f == 13 {', '    if f == 2 || f == 13 {'),
    ('jdbc: getBestRowIdentifier of pg_catalog is answered', 'src/jdbcmeta.cho', '    if f == 3 || f == 4 || f == 14 {', '    if f == 3 || f == 4 {'),
    ('jdbc: a type looked up with a temporary table is answered', 'src/jdbcmeta.cho', '    if f == 10 || f == 11 || f == 18 || f == 19 {', '    if f == 10 || f == 11 || f == 19 {'),
    ("jdbc: a column's pattern of getColumnPrivileges ending in its escape is taken", 'src/jdbcmeta.cho', ' || rl >= 0 && jdbcrows.bad_pattern(rel[0..rl])) || cl >= 0 && jdbcrows.bad_pattern(col[0..cl]) {', ' || rl >= 0 && jdbcrows.bad_pattern(rel[0..rl]) || cl >= 0 && jdbcrows.bad_pattern(col[0..cl])) {'),
    ("jdbc: 6em's families are not answered", 'src/jdbcmeta.cho', '                } else if f >= 12 {', '                } else if f >= 99 {'),
    ('jdbc: getSQLKeywords is another text', 'src/jdbcmore.cho', '    if equals(s, keywords()) {\n        return 15;', '    if equals(s, isolation()) {\n        return 15;'),
    ("jdbc: getSQLKeywords' answer is another", 'src/jdbcmore.cho', '                rc = jdbcrows.add(w, one, isch.text_s(one, 0, keywords_answer()));', '                rc = jdbcrows.add(w, one, isch.text_s(one, 0, "abort"));'),
    ('jdbc: the default isolation is serializable', 'src/jdbcmore.cho', '                rc = jdbcrows.add(w, one, isch.text_s(one, 0, "read committed"));', '                rc = jdbcrows.add(w, one, isch.text_s(one, 0, "serializable"));'),
    ("jdbc: a name's length is 63", 'src/jdbcmore.cho', '                rc = jdbcrows.add(w, one, isch.int_v(one, 0, 64));', '                rc = jdbcrows.add(w, one, isch.int_v(one, 0, 63));'),
    ("jdbc: a name's length is an int4", 'src/jdbcmore.cho', '        return "c0:s";', '        return "c0:i";'),
    ('jdbc: relacl is a text', 'src/jdbcmore.cho', '        return "c0:n c1:n c2:n c3:n c4:a";', '        return "c0:n c1:n c2:n c3:n c4:t";'),
    ('jdbc: attacl is a text', 'src/jdbcmore.cho', '        return "c0:n c1:n c2:n c3:n c4:a c5:a c6:n";', '        return "c0:n c1:n c2:n c3:n c4:a c5:t c6:n";'),
    ('jdbc: atttypid is an int4', 'src/jdbcmore.cho', '        return "c0:n c1:o c2:i c3:i";', '        return "c0:n c1:i c2:i c3:i";'),
    ('jdbc: getTablePrivileges is ordered by name descending', 'src/jdbcmore.cho', '        return " A ORDER BY A.c1, A.c2";', '        return " A ORDER BY A.c1, A.c2 DESC";'),
    ('jdbc: getBestRowIdentifier is ordered by name', 'src/jdbcmore.cho', '        return " A ORDER BY A.c3";', '        return " A ORDER BY A.c0";'),
    ('jdbc: getUDTs is ordered by name first', 'src/jdbcmore.cho', '        return " A ORDER BY A.c4, A.c1, A.c2";', '        return " A ORDER BY A.c2, A.c1, A.c4";'),
    ("jdbc: the relations are read after the room's table is begun", 'src/jdbcmore.cho', '        if !none && f >= 12 && f <= 14 {\n            nn = pgcat.relations(pg, w, root, names);\n        }', '        if !none && f >= 12 && f <= 14 && false {\n            nn = pgcat.relations(pg, w, root, names);\n        }'),
    ('jdbc: a null value is a row', 'src/jdbcmore.cho', '            } else if !none {\n                rc = rows(', '            } else {\n                rc = rows('),
    ('jdbc: a type by name is not filtered', 'src/jdbcmore.cho', '        return jdbcrows.type_rows(pg, w, root, true, rel, rl, 0 - 1);', '        return jdbcrows.type_rows(pg, w, root, true, rel, 0 - 2, 0 - 1);'),
    ('jdbc: a type by oid is not filtered', 'src/jdbcmore.cho', '        return jdbcrows.type_rows(pg, w, root, true, rel, 0 - 2, oid);', '        return jdbcrows.type_rows(pg, w, root, true, rel, 0 - 2, 0 - 1);'),
    ('jdbc: a schema other than public is answered', 'src/jdbcmore.cho', '    if !jdbcrows.passes_s(ns, nl, "public", f != 12) {', '    if false {'),
    ("jdbc: getTablePrivileges' schema filter is =", 'src/jdbcmore.cho', '    if !jdbcrows.passes_s(ns, nl, "public", f != 12) {', '    if !jdbcrows.passes_s(ns, nl, "public", true) {'),
    ("jdbc: an oid's white space is not skipped", 'src/jdbcmore.cho', '    while i < l && space(int_of(v[i])) {\n        i = i + 1;\n    }\n    var neg', '    var neg'),
    ("jdbc: an oid's sign is not read", 'src/jdbcmore.cho', "    if i < l && (int_of(v[i]) == '-' || int_of(v[i]) == '+') {", '    if false {'),
    ('jdbc: a negative oid is answered', 'src/jdbcmore.cho', '    if digits == 0 || i < l || neg && n > 0 || n > 4294967295 {', '    if digits == 0 || i < l || n > 4294967295 {'),
    ('jdbc: -0 is refused', 'src/jdbcmore.cho', '    if digits == 0 || i < l || neg && n > 0 || n > 4294967295 {', '    if digits == 0 || i < l || neg || n > 4294967295 {'),
    ('jdbc: an oid past 32 bits is answered', 'src/jdbcmore.cho', '    if digits == 0 || i < l || neg && n > 0 || n > 4294967295 {', '    if digits == 0 || i < l || neg && n > 0 {'),
    ('jdbc: an oid with text after it is answered', 'src/jdbcmore.cho', '    if digits == 0 || i < l || neg && n > 0 || n > 4294967295 {', '    if digits == 0 || neg && n > 0 || n > 4294967295 {'),
    ("jdbc: an index's privileges are listed", 'src/jdbcmore.cho', "            if kind == 'r' && jdbcrows.passes(rel, rl, name, false) {", "            if (kind == 'r' || kind == 'i') && jdbcrows.passes(rel, rl, name, false) {"),
    ("jdbc: getTablePrivileges' table filter is not applied", 'src/jdbcmore.cho', "            if kind == 'r' && jdbcrows.passes(rel, rl, name, false) {", "            if kind == 'r' {"),
    ("jdbc: getTablePrivileges' owner is another", 'src/jdbcmore.cho', '                o = isch.text_s(one, isch.text_v(one, o, name), "postgres");\n                rc = jdbcrows.add(w, one, isch.null_v(one, o));', '                o = isch.text_s(one, isch.text_v(one, o, name), "public");\n                rc = jdbcrows.add(w, one, isch.null_v(one, o));'),
    ('jdbc: the per-column table filter is a LIKE', 'src/jdbcmore.cho', "            if kind == 'r' && jdbcrows.passes(rel, rl, name, true) {", "            if kind == 'r' && jdbcrows.passes(rel, rl, name, false) {"),
    ("jdbc: getColumnPrivileges' column filter is not applied", 'src/jdbcmore.cho', '                        if f == 13 && jdbcrows.passes(col, cl, cn, false) {', '                        if f == 13 {'),
    ('jdbc: a column name in two tables is answered', 'src/jdbcmore.cho', '                            if named_in(seen[0..before], cn) {', '                            if false {'),
    ("jdbc: every column is a key's", 'src/jdbcmore.cho', '                        } else if f == 14 && row.col_pk(def, c) > 0 {', '                        } else if f == 14 {'),
    ("jdbc: a key's number in two tables is answered", 'src/jdbcmore.cho', '                            } else if nums[c] != 0 && nums[c] != t {', '                            } else if false {'),
    ('jdbc: atttypmod is 0', 'src/jdbcmore.cho', '                                o = isch.int_v(one, isch.int_v(one, o, 0 - 1), c + 1);', '                                o = isch.int_v(one, isch.int_v(one, o, 0), c + 1);'),
    ("jdbc: a key's column is numbered from 0", 'src/jdbcmore.cho', '                                o = isch.int_v(one, isch.int_v(one, o, 0 - 1), c + 1);', '                                o = isch.int_v(one, isch.int_v(one, o, 0 - 1), 0 - c);'),
    ('jdbc: getUDTs is not recognised', 'src/front.cho', '    if ul != 0 - 1 {\n        return ul;\n    }', '    if ul >= 9999 {\n        return ul;\n    }'),
    ("jdbc: getUDTs' long text is refused binary results", 'src/drive.cho', '        return jdbcmore.is_udts(sql);', '        return false;'),
    ("jdbc: getUDTs' white space is one byte", 'src/jdbcmore.cho', '            if !white(int_of(s[j])) {', '            if int_of(s[j]) != 32 {'),
    ("jdbc: a domain's base is not read from the CASE", 'src/jdbcmore.cho', '                    if base[k] == 0 - 1 && domain_base(k) == oid {', '                    if false {'),
    ('jdbc: a negative TYPE is read positive', 'src/jdbcmore.cho', '                        if neg {\n                            base[k] = 0 - v[0];', '                        if false {\n                            base[k] = 0 - v[0];'),
    ("jdbc: a domain's base is the first when", 'src/jdbcmore.cho', '                    if base[k] == 0 - 1 && domain_base(k) == oid {', '                    if domain_base(k) == oid {'),
    ("jdbc: cardinal_number's base is int8", 'src/jdbcmore.cho', '    if k == 0 {\n        return 23;', '    if k == 0 {\n        return 20;'),
    ('jdbc: a domain with no base named is null', 'src/jdbcmore.cho', '                if bt == 0 - 1 {\n                    bt = 1111;', '                if bt == 0 - 2 {\n                    bt = 1111;'),
    ("jdbc: getUDTs' both kinds are composites", 'src/jdbcmore.cho', '        if both >= 0 {\n            kinds = 3;', '        if both >= 0 {\n            kinds = 1;'),
    ('jdbc: STRUCT is not read', 'src/jdbcmore.cho', '                    kinds = kinds / 2 * 2 + 1;', '                    kinds = kinds / 2 * 2;'),
    ('jdbc: DISTINCT is not read', 'src/jdbcmore.cho', '                    kinds = kinds % 2 + 2;', '                    kinds = kinds % 2;'),
    ("jdbc: getUDTs' name filter is not read", 'src/jdbcmore.cho', '        if tn >= 0 {\n            i = literal(sql, tn, nm, v);', '        if tn >= 9999 {\n            i = literal(sql, tn, nm, v);'),
    ("jdbc: getUDTs' schema filter is not read", 'src/jdbcmore.cho', '        if sn >= 0 {\n            i = literal(sql, sn, ns, v);', '        if sn >= 9999 {\n            i = literal(sql, sn, ns, v);'),
    ('jdbc: a doubled quote ends the literal', 'src/jdbcmore.cho', "            if j + 1 < len(s) && int_of(s[j + 1]) == '\\'' {\n                j = j + 1;", '            if false {\n                j = j + 1;'),
    ("jdbc: getUDTs' long filter is taken", 'src/jdbcmore.cho', "        if i == 0 - 2 {\n            // (a filter past 256 bytes, as 6ei's)\n            rc = exec.too_big();", '        if i == 0 - 2 {\n            rc = 0 - 1;'),
    ('jdbc: getUDTs with text after it is recognised', 'src/jdbcmore.cho', '            if i == len(sql) {\n                v[0] = nml;', '            if i >= 0 {\n                v[0] = nml;'),
    ("jdbc: getUDTs' escape at the end is taken", 'src/jdbcmore.cho', '    if nml >= 0 && jdbcrows.bad_pattern(nm[0..nml]) || nsl >= 0 && jdbcrows.bad_pattern(ns[0..nsl]) {', '    if nsl >= 0 && jdbcrows.bad_pattern(ns[0..nsl]) {'),
    ("jdbc: getUDTs' schema's escape at the end is taken", 'src/jdbcmore.cho', '    if nml >= 0 && jdbcrows.bad_pattern(nm[0..nml]) || nsl >= 0 && jdbcrows.bad_pattern(ns[0..nsl]) {', '    if nml >= 0 && jdbcrows.bad_pattern(nm[0..nml]) {'),
    ('jdbc: getUDTs with a temporary table is answered', 'src/jdbcmore.cho', '    if kinds % 2 == 1 && temp.owned(w) > 0 && jdbcrows.may_s(ns, nsl, "pg_temp_", false) {', '    if false {'),
    ("jdbc: getUDTs' domains with a temporary table are refused", 'src/jdbcmore.cho', '    if kinds % 2 == 1 && temp.owned(w) > 0 && jdbcrows.may_s(ns, nsl, "pg_temp_", false) {', '    if temp.owned(w) > 0 && jdbcrows.may_s(ns, nsl, "pg_temp_", false) {'),
    ('jdbc: getUDTs lists no table', 'src/jdbcmore.cho', '        if kinds % 2 == 1 && jdbcrows.passes_s(ns, nsl, "public", false) {', '        if false {'),
    ('jdbc: getUDTs lists information_schema whatever its filter', 'src/jdbcmore.cho', '        if rc == 0 && jdbcrows.passes_s(ns, nsl, "information_schema", false) {', '        if rc == 0 {'),
    ("jdbc: getUDTs lists no view's type", 'src/jdbcmore.cho', '                while rc == 0 && e < 2 {', '                while rc == 0 && e < 1 {'),
    ("jdbc: getUDTs' domains are listed when not asked", 'src/jdbcmore.cho', '            while rc == 0 && kinds / 2 == 1 && d < 5 {', '            while rc == 0 && d < 5 {'),
    ("jdbc: getUDTs lists an index's type", 'src/jdbcmore.cho', "                if int_of(names[at]) == 'r' {\n                    rc = udt_row(", "                if int_of(names[at]) == 'r' || int_of(names[at]) == 'i' {\n                    rc = udt_row("),
    ("jdbc: getUDTs' name filter is not applied", 'src/jdbcmore.cho', '    if !jdbcrows.passes(nm, nml, name, false) {\n        return 0;', '    if false {\n        return 0;'),
    ("jdbc: a domain's DATA_TYPE is a composite's", 'src/jdbcmore.cho', '"information_schema", domain(d), 2001, bt, nm, nml);', '"information_schema", domain(d), 2002, bt, nm, nml);'),
    ('jdbc: aclitem[] is sent as text', 'src/answer.cho', '    if ty == row.t_aclitems() {\n        // (`relacl` and `attacl`, null, and PostgreSQL\'s schemas\' `nspacl`: docs/m3-engine.md 6em, 6fa)\n        return 1034;', '    if ty == row.t_aclitems() {\n        return 25;'),
    ('jdbc: aclitem[] has no binary form', 'src/wire.cho', ' || oid == 114 || oid == 1034 || oid == 30', ' || oid == 114 || oid == 30'),
    ('jdbc: aclitem[] is no type of the room', 'src/row.cho', ' && ty != 24 && ty != 25 && (ty < 26', ' && ty != 24 && (ty < 26'),
    ("jdbc: a is no letter of a column's type", 'src/isch.cho', "        } else if c == 'a' {", "        } else if c == 'A' {"),
    ('jdbc: a type is not looked up by its oid', 'src/jdbcrows.cho', '    if want >= 0 && oid != want {\n        return false;', '    if false {\n        return false;'),
    ("jdbc: a type is looked up by its name's length", 'src/jdbcrows.cho', '    return nml == 0 - 2 || nml == len(name) && exec.same(name, 0, nml, nm, 0, nml);', '    return nml == 0 - 2 || nml == len(name);'),
    ('jdbc: every built-in type is the one looked up', 'src/jdbcrows.cho', '                if !asked(p[at..ne], oid, nm, nml, want) {', '                if false {'),
    ("jdbc: every table's array is the type looked up", 'src/jdbcrows.cho', '                if asked(arr[0..al], oid, nm, nml, want) {', '                if true {'),
    ("jdbc: every table's row type is the type looked up", 'src/jdbcrows.cho', '                if rc == 0 && asked(name, oid + 1, nm, nml, want) {', '                if rc == 0 {'),
    # (6eq) a routine's columns: getProcedureColumns' and getFunctionColumns' one text, answered with no row, its four types of `pg_proc`
    ("jdbc: a routine's columns' text is none of pgJDBC's", 'src/jdbcmeta.cho', '    if f == 21 {\n        return "SELECT current_database() AS current_database,', '    if f == 99 {\n        return "SELECT current_database() AS current_database,'),
    ("jdbc: the last family's text is not looked for", 'src/jdbcmeta.cho', '    while f < 22 {', '    while f < 21 {'),
    ("jdbc: a routine's columns' schema filter is not read", 'src/jdbcmeta.cho', '    if f == 21 {\n        var j = take(s, i, " AND n.nspname OPERATOR(pg_catalog.~~) ", ps, 1);', '    if f == 21 {\n        var j = i;'),
    ("jdbc: a routine's columns' name filter is not read", 'src/jdbcmeta.cho', '        j = take(s, j, " AND p.proname OPERATOR(pg_catalog.~~) ", ps, 2);\n        if ends(s, j, " ORDER BY n.nspname, p.proname, p.oid::text") {', '        if ends(s, j, " ORDER BY n.nspname, p.proname, p.oid::text") {'),
    ("jdbc: a routine's columns are getFunctions'", 'src/jdbcmeta.cho', '            return 21;', '            return 8;'),
    ("jdbc: a routine's columns reach pg_catalog unrefused", 'src/jdbcmeta.cho', '    if f == 7 || f == 8 || f == 21 {', '    if f == 7 || f == 8 {'),
    ("jdbc: a routine's proargtypes is an oid", 'src/jdbcmore.cho', '"c0:n c1:n c2:n c3:o c4:V c5:c', '"c0:n c1:n c2:n c3:o c4:o c5:c'),
    ("jdbc: a routine's proargnames is misnamed", 'src/jdbcmore.cho', 'A.c7 AS \\"proargnames\\"', 'A.c7 AS \\"proargname\\"'),
    ("jdbc: V is no letter of a column's type", 'src/isch.cho', "        } else if c == 'V' {", "        } else if c == 'W' {"),
    ("jdbc: T is no letter of a column's type", 'src/isch.cho', "        } else if c == 'T' {", "        } else if c == 'U' {"),
    ("jdbc: C is no letter of a column's type", 'src/isch.cho', "        } else if c == 'C' {", "        } else if c == 'D' {"),
    ("jdbc: O is no letter of a column's type", 'src/isch.cho', "        } else if c == 'O' {", "        } else if c == 'P' {"),
    ("jdbc: an oidvector is sent as unknown", 'src/answer.cho', '    if ty == row.t_oidvector() {', '    if false {'),
    ("jdbc: a text[] is sent as unknown", 'src/answer.cho', '    if ty == row.t_texts() {', '    if false {'),
    ("jdbc: a \"char\"[] is sent as unknown", 'src/answer.cho', '    if ty == row.t_chars() {', '    if false {'),
    ("jdbc: an oid[] is sent as unknown", 'src/answer.cho', '    if ty == row.t_oids() {', '    if false {'),
    ("jdbc: pg_proc's types are no column's", 'src/row.cho', ' && ty != 25 && (ty < 26 || ty > 29) || nl < 1', ' && ty != 25 || nl < 1'),
    ("jdbc: an oidvector is no column's type", 'src/row.cho', ' && (ty < 26 || ty > 29) || nl < 1', ' && (ty < 27 || ty > 29) || nl < 1'),
    ("jdbc: an oid[] is no column's type", 'src/row.cho', ' && (ty < 26 || ty > 29) || nl < 1', ' && (ty < 26 || ty > 28) || nl < 1'),
    ("jdbc: an oidvector is not sent in binary", 'src/wire.cho', ' || oid == 30 || oid == 1009', ' || oid == 1009'),
    ("jdbc: a text[] is not sent in binary", 'src/wire.cho', ' || oid == 1009 || oid == 1002', ' || oid == 1002'),
    ("jdbc: a \"char\"[] is not sent in binary", 'src/wire.cho', ' || oid == 1002 || oid == 1028 || oid == 1700;', ' || oid == 1028 || oid == 1700;'),
    ("jdbc: an oid[] is not sent in binary", 'src/wire.cho', ' || oid == 1028 || oid == 1700;', ' || oid == 1700;'),
    # (6er) pgJDBC's simple-protocol mode: each value written into the text, `('...')`, `(E'...')` with a backslash, `('...'::int8)` for an oid; the text
    # squashed with its quoted bytes kept; PostgreSQL's names of the integers in a cast
    ("jdbc: a quoted value's blanks are squashed", 'src/pgfoot.cho', '            if c == \'\\\'\' {\n                quoted = !quoted;', '            if c == \'\\\'\' {\n                quoted = false;'),
    ("jdbc: a metadata text is squashed as any", 'src/jdbcmeta.cho', '        let l = pgfoot.squash_kept(sql, sq);', '        let l = pgfoot.squash(sql, sq);'),
    ("jdbc: a value written into the text is not read", 'src/jdbcmeta.cho', '        j = written(s, at, cast);', '        j = 0 - 1;'),
    ("jdbc: a value written into the text is read as a parameter", 'src/jdbcmeta.cho', '    ps[9 + ps[7]] = at + 1;', '    ps[9 + ps[7]] = 0;'),
    ("jdbc: a parameter is read as a value written into the text", 'src/jdbcmeta.cho', '    var at = 0 - 1;', '    var at = 0;'),
    ("jdbc: a value written is read a byte late", 'src/jdbcmeta.cho', '        l = written_value(s, ps[9 + k] - 1, out);', '        l = written_value(s, ps[9 + k], out);'),
    ("jdbc: a value written is read as none", 'src/jdbcmeta.cho', '    if ps[9 + k] > 0 {', '    if false {'),
    ("jdbc: a value is not looked for before its start", 'src/jdbcmeta.cho', '    while j >= 0 && j < len(s) {', '    while j < len(s) {'),
    ("jdbc: a doubled quote ends a value", 'src/jdbcmeta.cho', "        if c == '\\'' && lit(s, j, \"''\") < 0 {", "        if c == '\\'' {"),
    ("jdbc: a doubled quote is passed over as one", 'src/jdbcmeta.cho', "        if c == '\\'' {\n            j = j + 1;\n        }\n        j = j + 1;\n    }\n    return 0 - 1;", "        if false {\n            j = j + 1;\n        }\n        j = j + 1;\n    }\n    return 0 - 1;"),
    ("jdbc: a value written is read with its quotes doubled", 'src/jdbcmeta.cho', "        if int_of(s[j]) == '\\'' {\n            j = j + 1;", "        if false {\n            j = j + 1;"),
    ("jdbc: a value written is read past its room", 'src/jdbcmeta.cho', '        if o >= len(out) {\n            return 0 - 2;', '        if o > len(out) + 1000 {\n            return 0 - 2;'),
    ("jdbc: an oid written into the text has no cast", 'src/jdbcmeta.cho', '                return lit(s, j + 1, "::int8)");', '                return lit(s, j + 1, ")");'),
    ("jdbc: a type's oid is written as a text", 'src/jdbcmeta.cho', '    var j = take_as(s, i, " pg_type.oid OPERATOR(pg_catalog.=) ", ps, 2, true);', '    var j = take(s, i, " pg_type.oid OPERATOR(pg_catalog.=) ", ps, 2);'),
    ("jdbc: a filter written into the text needs a cast", 'src/jdbcmeta.cho', '    return take_as(s, i, t, ps, slot, false);', '    return take_as(s, i, t, ps, slot, true);'),
    ("jdbc: int4 is no type's name", 'src/lex.cho', ' || word_is(sql, start, length, "int4") {', ' {'),
    ("jdbc: int8 is no type's name", 'src/lex.cho', ' || word_is(sql, start, length, "int8") {', ' {'),
    ("jdbc: int2 is no type's name", 'src/lex.cho', ' || word_is(sql, start, length, "int2") {', ' {'),
    ('drivers: a declared type is not written as a cast', 'src/wire.cho', '                if len(name) > 1 && !(meta && oid == 1043) {', '                if false {'),
    ('drivers: a string, a quoted name or a comment is read for parameters', 'src/wire.cho', "        var j = cut.skip(src, i, len(src));", "        var j = i;"),
    ('drivers: a type the engine has not is taken', 'src/wire.cho', '        if len(declared(commit.be(body, at + 4 * i, 4))) == 0 {', '        if false {'),
    ('drivers: unknown is a type', 'src/wire.cho', '    if oid == 0 || oid == 705 {\n        return "-";', '    if oid == 0 {\n        return "-";'),
    ('drivers: a negative integer is read as positive', 'src/wire.cho', '        v = 0 - v - 1;', '        v = v;'),
    ('drivers: a binary value of the wrong length is read', 'src/wire.cho', '    if size == 0 || l != size {', '    if size == 0 || l < size {'),
    ('drivers: a boolean byte over 1 is true', 'src/wire.cho', '        if l != 1 || int_of(body[at]) > 1 {', '        if l != 1 {'),
    ('drivers: format codes of any count are taken', 'src/wire.cho', '    if nf != 0 && nf != 1 && nf != nv {', '    if false {'),
    ('drivers: a format code over 1 is text', 'src/wire.cho', '        if fm[i] > 1 {\n            return 0 - 1;', '        if fm[i] > 1 {\n            fm[i] = 0;'),
    ("drivers: a binary value's type is another parameter's", 'src/wire.cho', '            if e > i + 1 && k == num {', '            if e > i + 1 {'),
    ('drivers: DEALLOCATE ALL forgets nothing', 'src/serve.cho', '                            xi[1] = 0;\n                            xi[2] = messages.named_at();', '                            xi[2] = xi[2];'),
    ('drivers: DEALLOCATE ALL runs in a failed transaction', 'src/serve.cho', '                        if session.state(st[8..16]) == session.failed() {\n                            op = wire.error(out, op, false, "25P02"', '                        if false {\n                            op = wire.error(out, op, false, "25P02"'),
    ('drivers: a time is described as of no fixed size', 'src/wire.cho', '    if oid == 1114 || oid == 1184 {\n        // (a time is eight bytes', '    if false {\n        // (a time is eight bytes'),
    # commits the agent attests (docs/m3-engine.md 6de): held to tests/engine_attest.py
    ('attest: the record of a commit is not sent', 'src/attest.cho', '    out[p] = byte_of(0);\n    return p + 1;\n}', '    out[p] = byte_of(0);\n    return at;\n}'),
    ('attest: a password session is sent the records', 'src/serve.cho', '                    if st[29] == 1 && kn > 0 && nr >= 0 && nr != roots[st[28]] {', '                    if kn > 0 && nr >= 0 && nr != roots[st[28]] {'),
    ('attest: the record of an implicit transaction is dropped', 'src/serve.cho', '    if p > at && st[2] == 0 && st[29] == 1 && int_of(out[at]) == \'S\' {', '    if false {'),
    ('attest: a password session may attest', 'src/serve.cho', '                    if st[29] == 1 {\n                        region ag {', '                    if true {\n                        region ag {'),
    ('attest: an attestation of no commit is taken', 'src/attest.cho', '    if !known {\n        return unknown_commit();', '    if false {\n        return unknown_commit();'),
    ('attest: the signature is not checked', 'src/attest.cho', '    if !good {\n        return bad_signature();', '    if false {\n        return bad_signature();'),
    ('attest: the attestations are never written', 'src/serve.cho', '&& session.state(st[8..16]) == session.idle() && free && !written(', '&& session.state(st[8..16]) == session.idle() && free && false && !written('),
    ('attest: written inside the session s transaction', 'src/serve.cho', '&& st[29] == 1 && session.state(st[8..16]) == session.idle() && free && !written(', '&& st[29] == 1 && free && !written('),
    ('attest: written while another transaction holds the database', 'src/serve.cho', '&& session.state(st[8..16]) == session.idle() && free && !written(', '&& session.state(st[8..16]) == session.idle() && !written('),
    ('attest: kept under another kind', 'src/attest.cho', '        let kk = tables.kept_key(9, ar[e..e + 32], 0, contents(w.key));', '        let kk = tables.kept_key(10, ar[e..e + 32], 0, contents(w.key));'),
    ('attest: the queue is not emptied', 'src/attest.cho', '    if out >= 0 {\n        build.put_be(ar, at, 0, 4);\n    }', '    if out >= 0 {\n        build.put_be(ar, at, n, 4);\n    }'),
    # a login by challenge (docs/m3-engine.md 6de): held to tests/engine_challenge.py
    ('challenge: the startup parameter is not looked for', 'src/challenge.cho', '            return true;\n        }\n        p = v + 1;', '            return false;\n        }\n        p = v + 1;'),
    ('challenge: any value of the parameter asks for it', 'src/challenge.cho', 'bytes.equal(body[p..k], "cancho.attest") && bytes.equal(body[k + 1..v], "1")', 'bytes.equal(body[p..k], "cancho.attest")'),
    ('challenge: a mechanism of another name is taken', 'src/challenge.cho', "int_of(msg[0]) != 'p' || !bytes.equal(msg[5..5 + n], mechanism()) ||", "int_of(msg[0]) != 'p' ||"),
    ('challenge: the database is not signed', 'src/challenge.cho', '    return exec.copy(database, 0, len(database), out, e);', '    return e;'),
    ('challenge: the token is not moved to its place', 'src/challenge.cho', '        ar[at + k] = ar[at + 64 + k];', '        ar[at + k] = ar[at + k];'),
    ('challenge: the signature is not checked', 'src/login.cho', '    if ed25519.verify(tk[at..at + 32], msg, sig) != 1 {', '    if false {'),
    ('challenge: the rules after the proof are skipped', 'src/login.cho', '        return login_bad_proof();\n    }\n    return after_proof(tk, database, branch, now_hi, now_lo);\n}\n\n// What a login', '        return login_bad_proof();\n    }\n    return login_ok();\n}\n\n// What a login'),
    ('challenge: the nonce is not fresh', 'src/servein.cho', ' || !exec.fresh(w, ar[ask..ask + 16]) || !exec.fresh(w, ar[ask + 16..ask + 32]) {', ' {'),
    ('challenge: the log key is not named', 'src/servein.cho', "                    ar[ask + 32 + k] = byte_of(gs[layout.g_pub() + k]);", "                    ar[ask + 32 + k] = byte_of(0);"),
    ('challenge: a server told challenge only takes the password', 'src/servein.cho', "&& gs[layout.g_challenge()] == 1 {", "&& false {"),
    ('challenge: a client that asks is given the password login', 'src/servein.cho', "} else if kind == login.kind_startup() && gs[layout.g_login()] == 1 && asks {", "} else if kind == login.kind_startup() && gs[layout.g_login()] == 1 && false {"),
    # a merge on the engine's server (docs/m3-engine.md 6dd): held to tests/engine_merge.py and its reference
    ('merge: a row the source did not change is taken', 'src/merge.cho', '                    let si = same_image(p, w, a, va, r % 1024, b, vb, nb);', '                    let si = 0;'),
    ('merge: what the source took out is not seen', 'src/merge.cho', '            if keys >= 0 {\n                keys = differ(p, w, base, src', '            if false {\n                keys = differ(p, w, base, src'),
    ('merge: a row both sides changed alike is a conflict', 'src/merge.cho', '                        } else if s2 == 0 {', '                        } else if pass == 0 {'),
    ('merge: a conflict is not refused', 'src/merge.cho', '            if pass == 0 && told[0] > 0 && out >= 0 {', '            if false {'),
    ('merge: a row the target changed is taken', 'src/merge.cho', '                        } else if s1 == 1 {\n                            // the target did not change it', '                        } else if s1 >= 0 {\n                            // the target did not change it'),
    ('merge: the salts are part of the image', 'src/merge.cho', '    return largex.same_rows(p, w, ra, a[32..na], rb, b[32..nb]);', '    return largex.same_rows(p, w, ra, a[0..na], rb, b[0..nb]);'),
    ('merge: a unique value taken is put', 'src/merge.cho', '        if taken == 1 {\n            return unique_taken();', '        if false {\n            return unique_taken();'),
    ('merge: a row taken has no fact', 'src/merge.cho', '                    let cr = exec.change(p, w, vt[32..max(nt, 32)], nt >= 0, d[0..dn], true);', '                    let cr = 0;'),
    ('merge: a row taken out has no fact', 'src/merge.cho', '    let cr = exec.change(p, w, vt[32..nt], true, vs[0..0], false);', '    let cr = 0;'),
    ('merge: a reference broken is let through', 'src/branches.cho', '        let h = merge.references_hold(p, w, out);', '        let h = 0;'),
    ('merge: a reference is not looked up', 'src/refs.cho', '                        out = finds(p, w, root, contents(w.cki)[k_count() + 2 + 3 * i]', '                        out = 1 + 0 * finds(p, w, root, contents(w.cki)[k_count() + 2 + 3 * i]'),
    ('merge: the schemas are not compared', 'src/branches.cho', '        if s1 == 0 || s2 == 0 {\n            return schema_differs();', '        if false {\n            return schema_differs();'),
    ('merge: the note of a merge is not left', 'src/branches.cho', '        out = btree.put(p, contents(w.sc), out, contents(w.key)[0..mk], note);', '        out = out + 0 * mk;'),
    ('merge: the later note is not the base', 'src/branches.cho', '        if na == 1 && (nb == 0 || commit.be(a, 40, 8) >= commit.be(b, 40, 8)) {', '        if na == 1 && nb == 0 {'),
    ('merge: a fork point the target has not is a base', 'src/branches.cho', '                let t = txn_of(p, w, troot, a, 0);', '                let t = txn_of(p, w, sroot, a, 0);'),
    ('merge: the earlier fork point is the base', 'src/branches.cho', '                if u >= 0 && t > best {', '                if u >= 0 {'),
    ('merge: a source with nothing new commits', 'src/branches.cho', '        if exec.same(head, 8, 32, id, 0, 32) {\n            // the source has no commit since the base', '        if false {\n            // the source has no commit since the base'),
    ('merge: a merge has one parent', 'src/facts.cho', '        if pr == 64 && np == 1 {', '        if false {'),
    ('merge: the second parent stays in the tree', 'src/facts.cho', '            mroot = btree.del(p, contents(w.sc), root, contents(w.key)[0..pk]);', '            mroot = root;'),
    ('merge: a merge in a transaction is run', 'src/branches.cho', '    if !idle {\n        return 2;', '    if false {\n        return 2;'),
    ('merge: the call need not be granted', 'src/branches.cho', '    if !drive.may_merge(tk) {', '    if false {'),
    ('merge: a branch merges into itself', 'src/branches.cho', '    if s == mine {\n        return 5;', '    if false {\n        return 5;'),
    ('merge: a table the token may not write is merged', 'src/branches.cho', '            if !drive.may_write(tk, name[0..nl]) {', '            if false {'),
    ('merge: the commit is not told the call', 'src/branches.cho', '        if !exec.stmt_add(w, ir) {', '        if false {'),
    # branches on the engine's server (docs/m3-engine.md 6dc, stage A): held to tests/engine_branches.py
    ('branches: pg_database lists main alone', 'src/serve.cho', '        ok = subq.set_databases(sub, names[0..nl], c);', '        ok = subq.set_databases(sub, names[0..nl], 1);'),
    ('branches: pg_database is told no branch', 'src/serve.cho', '                databases(gs, sub);\n', ''),
    ('branches: the first commit of a branch follows the numbers of main', 'src/facts.cho', '                seq = 0;\n', ''),
    ('branches: the records of a branch are under their seq', 'src/facts.cho', 'place = commit.be(contents(w.cur), 1 + bl + 40, 8) + 1 + seq;', 'place = seq;'),
    ('branches: the commits of a branch are named main', 'src/facts.cho', '            exec.copy(contents(w.cur), 1, bl, bname, 0);\n', '            bl = exec.copy("main", 0, 4, bname, 0);\n'),
    ('branches: a branch with no commit of its own is forked after its fork point', 'src/branches.cho', '                place = base;\n', ''),
    ('branches: an empty or too long name is taken', 'src/branches.cho', '    if i < 0 || n < 1 || n > max_name() {', '    if i < 0 {'),
    ('branches: a fork in a transaction is made', 'src/branches.cho', '        } else if session.state(st[8..16]) != session.idle() {\n            code = 2;', '        } else if false {\n            code = 2;'),
    ('branches: a fork needs no call in the token', 'src/branches.cho', '        } else if !drive.may_fork(tk) {', '        } else if false {'),
    ('branches: a name taken is taken again', 'src/branches.cho', '        } else if find(gs, names, sql[start..start + ln[0]]) >= 0 {', '        } else if false {'),
    ('branches: a fork with no slot left is made', 'src/branches.cho', '        } else if s < 0 {\n            code = 5;', '        } else if false {\n            code = 5;'),
    ('branches: a fork is not made durable before its answer', 'src/branches.cho', '                let seq = pstore.commit(pg, exec.scratch(w), roots, gs[seq_at]);\n                if seq < 0 {\n                    roots[s] = 0;', '                let seq = gs[seq_at];\n                if seq < 0 {\n                    roots[s] = 0;'),
    ('branches: a name no branch has is main, with a login', 'src/servein.cho', "            if st[28] < 0 && gs[layout.g_login()] == 0 {", "            if st[28] < 0 {"),
    ('branches: a login to no branch is let in', 'src/servein.cho', '    if rule == login.login_ok() && st[28] < 0 {', '    if false {'),
    ('branches: an erase with branches is made', 'src/serve.cho', "        } else if el >= 0 && branches.count(gs, layout.g_names()) > 1 {", "        } else if false {"),
    ('branches: the names are not read when the server starts', 'src/serve.cho', '        if roots[s] != 0 {\n            var n = 0;', '        if false {\n            var n = 0;'),
    ('branches: a statement runs on main whatever the branch', 'src/serve.cho', '    var on = session.open(pg, w, st[8..16], roots[st[28]]);', '    var on = session.open(pg, w, st[8..16], roots[0]);'),
    # the signing key's public half, derived once (docs/m3-engine.md 6db): held to the verifiers over tests/engine_wire.py's logs
    ("keypub: the log's key is taken from the seed's bytes", 'src/facts.cho', '            exec.copy(seed, 32, 32, sig, 0);', '            exec.copy(seed, 0, 32, sig, 0);'),
    ("keypub: the seed is given as the public key", 'src/facts.cho', 'build.sign_with_public(seed[0..32], seed[32..64], head[8..40], sig);', 'build.sign_with_public(seed[0..32], seed[0..32], head[8..40], sig);'),
    # the description of a statement (docs/m3-engine.md 6da): held to tests/engine_drivers.py, against PostgreSQL
    ('drivers: a description sends the rows', 'src/serve.cho', '                            if ext == 4 {\n                                k = exec.count_of(w);', '                            if false {\n                                k = exec.count_of(w);'),
    ('drivers: a description sends a tag', 'src/serve.cho', '                        if ext == 4 {\n                            // (described', '                        if false {\n                            // (described'),
    ('drivers: a statement that answers no rows is run to be described', 'src/serve.cho', "    if kind == 0 {\n        return wire.bare(out, p, 'n');", "    if false {\n        return wire.bare(out, p, 'n');"),
    ('drivers: a returning is described as NoData', 'src/wire.cho', '                return 2;', '                return 0;'),
    # a SELECT that draws is described as one that reads, drawing nothing (docs/m3-engine.md 6dn 7): held to tests/engine_drivers.py
    ('drivers: nextval: a SELECT that draws is not described', 'src/serve.cho', '    let quiet = kind == 1 && drive.draws_only(sub, ar[sa..sa + sl]);', '    let quiet = false;'),
    ('drivers: nextval: a Describe draws', 'src/serve.cho', '        draw.set_quiet(w, quiet);', '        draw.set_quiet(w, false);'),
    ('drivers: nextval: what is run after a Describe draws nothing', 'src/serve.cho', '        draw.set_quiet(w, false);\n    }\n    return q;', '    }\n    return q;'),
    ('drivers: nextval: a setval is described', 'src/drive.cho', 'if parse.tkind(toks, i) == lex.t_semicolon() || parse.kw(sql, toks, i, n, "setval") || ', 'if parse.tkind(toks, i) == lex.t_semicolon() || '),
    ('drivers: nextval: a quiet run draws', 'src/pass.cho', '            if v >= 0 && !draw.quiet(w) && (', '            if v >= 0 && ('),
    ('drivers: nextval: a Describe raises 2200H', 'src/pass.cho', '(id < 0 || past && !draw.quiet(w))', '(id < 0 || past)'),
    ('drivers: a select that writes is run to be described', 'src/serve.cho', 'kind == 1 && !shown && (!drive.reads_only(sub, ar[sa..sa + sl]) && !quiet || drive.locks(', 'kind == 1 && !shown && (drive.locks('),
    ("drivers: an advisory lock's select is run to be described", 'src/serve.cho', ' || drive.locks(sub, ar[sa..sa + sl])) {', ') {'),
    ('jdbc: a parameter with no cast is described as unknown', 'src/wire.cho', '            oid = 25;', '            oid = 0;'),
    ('drivers: a statement by name is described as the unnamed one', 'src/serve.cho', '    if len(body) > 2 {\n        let k = messages.named(', '    if false {\n        let k = messages.named('),
    ('drivers: a parameter over 64 is described', 'src/wire.cho', '            if k > 64 {', '            if false {'),
    ('drivers: only a select may answer rows', 'src/wire.cho', ' || word_after(text, s, "with") >= 0 || word_after(text, s, "values") >= 0 || word_after(text, s, "table") >= 0 || word_after(text, s, "show") >= 0 {', ' {'),
    # (6et) a parameter declared `varchar` in any statement: read as a text, an item that is it alone a `varchar`, one whose type follows it refused; a cast
    # the text writes set apart from the declared one; a row limit for a statement that answers no rows
    ('drivers: varchar is no type of the engine\'s', 'src/wire.cho', '    if oid == 1043 {\n        return "varchar";', '    if oid == 1043 {\n        return "";'),
    ('drivers: a varchar value in binary is not read', 'src/wire.cho', '    if oid == 25 || oid == 1043 {\n        return put_span(', '    if oid == 25 {\n        return put_span('),
    ('drivers: a cast after a blank is not the parameter\'s type', 'src/wire.cho', '                while apart && c < len(text) && cut.blank(int_of(text[c])) {', '                while false {'),
    ('drivers: a row limit refuses a statement that answers no rows', 'src/serve.cho', '    if commit.be(body, pe + 1, 4) != 0 && wire.rows_kind(ar[sa..sa + sl]) != 0 {', '    if commit.be(body, pe + 1, 4) != 0 {'),
    ('drivers: a row limit is taken where rows are answered', 'src/serve.cho', '    if commit.be(body, pe + 1, 4) != 0 && wire.rows_kind(ar[sa..sa + sl]) != 0 {', '    if commit.be(body, pe + 1, 4) != 0 && wire.rows_kind(ar[sa..sa + sl]) == 1 {'),
    ('drivers: a declared cast names its item', 'src/colname.cho', '            if weak == 0 && !parse.declared_cast(sql, toks, nodes, kids, x) {', '            if weak == 0 {'),
    ('drivers: every cast of a parameter is the declared one', 'src/parse.cho', "    return e + 1 < len(sql) && int_of(sql[e]) == ':' && int_of(sql[e + 1]) == ':';", '    return true;'),
    ('drivers: a cast of what is no parameter is a declared one', 'src/parse.cho', '    if nodes[6 * y] != n_param() {\n        return false;', '    if false {\n        return false;'),
    ('drivers: a cast the text writes next to its parameter is the declared one', 'src/wire.cho', "            if j + 1 < len(src) && int_of(src[j]) == ':' && int_of(src[j + 1]) == ':' {", '            if false {'),
    ('jdbc: the metadata\'s varchar is written as a cast', 'src/wire.cho', '                if len(name) > 1 && !(meta && oid == 1043) {', '                if len(name) > 1 {'),
    ('jdbc: no varchar is declared', 'src/wire.cho', '        if commit.be(body, at + 4 * i, 4) == 1043 {\n            return true;', '        if false {\n            return true;'),
    ('jdbc: every statement declaring varchar is metadata', 'src/messages.cho', ' && jdbcmeta.recognized(body[ne + 1..se]);', ';'),
    ('jdbc: a varchar parameter is not read', 'src/eval.cho', '        if to < 0 && row.varchar_param(e, p) {', '        if false {'),
    ('drivers: any cast of seven letters of a parameter is varchar', 'src/row.cho', '        if i < len(w) {\n            return false;', '        if false {\n            return false;'),
    ('jdbc: a varchar cast of anything is a parameter\'s', 'src/row.cho', '        if int_of(e[q]) == 2 {\n            return true;', '        if true {\n            return true;'),
    ('jdbc: a varchar cast of a varchar parameter is not read', 'src/row.cho', '    while q + 3 + len(w) < len(e) && int_of(e[q]) == 10 && commit.be(e, q + 1, 2) == len(w) {',
     '    if q + 3 + len(w) < len(e) && int_of(e[q]) == 10 && commit.be(e, q + 1, 2) == len(w) {'),
    ('jdbc: an item of no table that is a varchar parameter is a text', 'src/execd.cho', '            if vc > 0 {\n                contents(w.pos)[exec.p_itype() + i] = vc;', '            if false {\n                contents(w.pos)[exec.p_itype() + i] = vc;'),
    # a Query message of several statements (docs/m3-engine.md 6cm): held to tests/engine_multi.py, against PostgreSQL
    ('multi: several statements are run as the first alone', 'src/serve.cho', '    if count == 1 {\n        return answer(', '    if count >= 1 {\n        return answer('),
    ('multi: what follows a failure is run', 'src/serve.cho', '    while a <= e && p >= 0 && st[2] == 0 {', '    while a <= e && p >= 0 {'),
    ('multi: no implicit transaction', 'src/serve.cho', '            if !begins && session.state(st[8..16]) == session.idle() {', '            if false {'),
    ('multi: a failed implicit transaction is left open', 'src/serve.cho', '    if p >= 0 && implicit {', '    if p >= 0 && implicit && st[2] == 0 {'),
    ('multi: an implicit transaction is rolled back at the end', 'src/serve.cho', 'sub, "commit", tk', 'sub, "rollback", tk'),
    ("multi: a BEGIN does not make it the client's", 'src/serve.cho', '                if begins {\n                    implicit = false;\n                }\n', ''),
    ('multi: a level after a statement is taken', 'src/serve.cho', ' && drive.side_begin(sub, one) > 0 {', ' && false {'),
    ('multi: a level after a COMMIT is refused', 'src/serve.cho', 'implicit && session.state(st[8..16]) != session.idle() && drive', 'implicit && drive'),
    ('multi: what an error was skipping is no longer', 'src/serve.cho', '    st[2] = skipping;\n', ''),
    ('multi: the implicit BEGIN is answered', 'src/serve.cho', '    if p >= 0 && st[2] == 0 {\n        return at;\n    }', '    if p >= 0 && st[2] == 0 {\n        return p;\n    }'),
    ('multi: empty statements are counted', 'src/serve.cho', "        if !cut.no_statement(sql, a, b) {\n            if count == 0 {", "        if true {\n            if count == 0 {"),
    ('multi: a semicolon in a string cuts', 'src/cut.cho', "    if c == '\\'' || c == '\"' {", "    if c == '\"' {"),
    ('multi: a semicolon in a quoted name cuts', 'src/cut.cho', "    if c == '\\'' || c == '\"' {", "    if c == '\\'' {"),
    ('multi: a semicolon in a line comment cuts', 'src/cut.cho', "    if c == '-' && i < end", "    if false && i < end"),
    ('multi: a line comment runs to the end', 'src/cut.cho', '        while i < end && int_of(body[i]) != 10 {', '        while i < end {'),
    ('multi: a semicolon in a block comment cuts', 'src/cut.cho', "    if c == '/' && i < end", "    if false && i < end"),
    ('multi: comments are not nested', 'src/cut.cho', '                depth = depth + 1;', '                depth = depth + 0;'),
    ('multi: a comment alone is a statement', 'src/cut.cho', "        } else if (c == '-' || c == '/') && skip(body, i, b) != i {", '        } else if false {'),
    ('multi: START TRANSACTION is no BEGIN', 'src/drive.cho', ' || parse.kw(sql, toks, 0, n, "start") && parse.kw(sql, toks, 1, n, "transaction");', ';'),
    ('multi: BEGIN is no BEGIN', 'src/drive.cho', '    return parse.kw(sql, toks, 0, n, "begin") || parse.kw(sql, toks, 0, n, "start")', '    return false || parse.kw(sql, toks, 0, n, "start")'),
    # (6eu) escape strings, E'...' (src/estr.cho, docs/m3-engine.md 6eu) and text that is not UTF-8: held to tests/engine_multi.py, against PostgreSQL
    ("multi: a byte that is not UTF-8 is a string's error", 'src/estr.cho', 'if k == k_encoding() || k == k_bytes() {\n        return "22021";', 'if k == k_encoding() {\n        return "22021";'),
    ('multi: a Unicode escape cut short is a syntax error', 'src/estr.cho', '        return "22025";', '        return "42601";'),
    ('multi: a hexadecimal f is no digit', 'src/estr.cho', "    if c >= 'a' && c <= 'f' {", "    if c >= 'a' && c <= 'e' {"),
    ('multi: a hexadecimal capital is another digit', 'src/estr.cho', "        return c - 'A' + 10;", "        return c - 'A' + 11;"),
    ('multi: a position counts bytes', 'src/estr.cho', '        if at(t, i) < 128 || at(t, i) >= 192 {', '        if at(t, i) < 256 {'),
    ('multi: a carriage return ends no piece', 'src/estr.cho', "    if i >= z || at(t, i) != '\\n' && at(t, i) != '\\r' {", "    if i >= z || at(t, i) != '\\n' {"),
    ('multi: a comment before the newline ends the string', 'src/estr.cho', '        } else if dashes(t, i, z) {\n            i = line_end(t, i, z);\n        } else {', '        } else if false {\n            i = line_end(t, i, z);\n        } else {'),
    ("multi: a string's next piece is not read", 'src/estr.cho', "    if i < z && at(t, i) == '\\'' {\n        return i;", '    if false {\n        return i;'),
    ("multi: a backslash's quote ends the string past an error", 'src/estr.cho', "        if c == '\\\\' {\n            i = i + 2;", "        if c == '\\\\' {\n            i = i + 1;"),
    ('multi: a position is one more', 'src/estr.cho', '            er[2] = chars(t, a, pos) + 1;', '            er[2] = chars(t, a, pos) + 2;'),
    ('multi: a character of two bytes is of three', 'src/estr.cho', '    if c >= 192 && c < 224 {\n        return 2;', '    if c >= 192 && c < 224 {\n        return 3;'),
    ('multi: an overlong C0 is UTF-8', 'src/estr.cho', '    if first >= 128 && first < 194 || first > 244 {', '    if first >= 128 && first < 192 || first > 244 {'),
    ('multi: an overlong E0 is UTF-8', 'src/estr.cho', '            lo = 160;', '            lo = 128;'),
    ("multi: a surrogate's ED is UTF-8", 'src/estr.cho', '            hi = 159;', '            hi = 191;'),
    ('multi: an overlong F0 is UTF-8', 'src/estr.cho', '            lo = 144;', '            lo = 128;'),
    ('multi: past U+10FFFF is UTF-8', 'src/estr.cho', '            hi = 143;', '            hi = 191;'),
    ('multi: an invalid sequence is said in one byte', 'src/estr.cho', '        er[5] = u[1];', '        er[5] = 1;'),
    ('multi: a zero byte is UTF-8', 'src/estr.cho', '        if c == 0 {\n            u[2] = 0;', '        if false {\n            u[2] = 0;'),
    ('multi: a quote of a value is not doubled', 'src/estr.cho', "    if c == '\\'' {\n        t[w + 1] = byte_of(c);\n        return w + 2;\n    }", '    if false {\n        t[w + 1] = byte_of(c);\n        return w + 2;\n    }'),
    ('multi: U+0400 is of three bytes', 'src/estr.cho', '    if v < 2048 {\n        let w1 = emit(', '    if v < 1024 {\n        let w1 = emit('),
    ('multi: a character of four bytes is another', 'src/estr.cho', '    let w1 = emit(t, w, write, u, er, 240 + v / 262144);', '    let w1 = emit(t, w, write, u, er, 241 + v / 262144);'),
    ('multi: U+DC00 is a first surrogate', 'src/estr.cho', '    return v >= 55296 && v <= 56319;', '    return v >= 55296 && v <= 56320;'),
    ('multi: U+DC00 is no second surrogate', 'src/estr.cho', '    return v >= 56320 && v <= 57343;', '    return v >= 56321 && v <= 57343;'),
    ('multi: a first surrogate at the end is a string not closed', 'src/estr.cho', '                    fail(t, a, er, k_surrogate(), s, z, z, 0 - 1);', '                    fail(t, a, er, k_unterminated(), s, s, s, z);'),
    ('multi: a second surrogate by \\\\U is not read', 'src/estr.cho', "                } else if c == '\\\\' && p + 1 < z && at(t, p + 1) == 'U' {\n                    k = 8;", '                } else if false {\n                    k = 8;'),
    ('multi: U+110000 is a character', 'src/estr.cho', '                    } else if v == 0 || v > 1114111 {', '                    } else if v == 0 || v > 1114112 {'),
    ('multi: an octal escape is of two digits', 'src/estr.cho', "                    while q < p + 4 && q < z && at(t, q) >= '0'", "                    while q < p + 3 && q < z && at(t, q) >= '0'"),
    ('multi: an octal escape is modulo 128', 'src/estr.cho', '                    o = emit(t, o, write, u, er, v % 256);', '                    o = emit(t, o, write, u, er, v % 128);'),
    ('multi: \\\\x with no digit is a zero', 'src/estr.cho', "                } else if d == 'x' && p + 2 < z && hex(at(t, p + 2)) >= 0 {", "                } else if d == 'x' && p + 2 < z {"),
    ('multi: \\\\r is a newline', 'src/estr.cho', '                        v = 13;', '                        v = 10;'),
    ('multi: a doubled quote in an escape string is not read', 'src/estr.cho', "            } else if at(t, p) == '\\'' && p + 1 < z && at(t, p + 1) == '\\'' {\n                o = emit(t, o, write, u, er, '\\'');", "            } else if false {\n                o = emit(t, o, write, u, er, '\\'');"),
    ("multi: a string's pieces are written apart", 'src/estr.cho', '                } else {\n                    p = q + 1;\n                }\n            } else {\n                // a byte as it is', "                } else {\n                    p = q + 1;\n                    if write {\n                        t[o] = byte_of('\\'');\n                        t[o + 1] = byte_of('\\'');\n                        o = o + 2;\n                    }\n                }\n            } else {\n                // a byte as it is"),
    ("multi: a value that ends in a character's middle is UTF-8", 'src/estr.cho', '        if !err && u[0] != 0 {', '        if false && u[0] != 0 {'),
    ("multi: a line comment's escape string is read", 'src/estr.cho', '        if dashes(t, r, z) {\n            e = line_end(t, r, z);', '        if false {\n            e = line_end(t, r, z);'),
    ("multi: a block comment's escape string is read", 'src/estr.cho', "        } else if c == '/' && r + 1 < z && at(t, r + 1) == '*' {", '        } else if false {'),
    ('multi: comments are not nested for escape strings', 'src/estr.cho', "                    e = e + 2;\n                } else if at(t, e) == '/' && e + 1 < z && at(t, e + 1) == '*' {\n                    depth = depth + 1;", "                    e = e + 2;\n                } else if at(t, e) == '/' && e + 1 < z && at(t, e + 1) == '*' {\n                    depth = depth + 0;"),
    ("multi: a plain string's escape string is read", 'src/estr.cho', "    if c == '\\'' {\n        return c_plain();", "    if c == '\\'' {\n        return 0;"),
    ("multi: a quoted name's escape string is read", 'src/estr.cho', '        } else if c == \'"\' {\n            // a quoted name', '        } else if false {\n            // a quoted name'),
    ("multi: a dollar quote's escape string is read", 'src/estr.cho', '            // a dollar quote, which src/lex.cho refuses: the rest as it is\n            e = z;', '            // a dollar quote, which src/lex.cho refuses: the rest as it is\n            e = r + 1;'),
    ('multi: a parameter is a dollar quote', 'src/estr.cho', "!(r + 1 < z && at(t, r + 1) >= '0' && at(t, r + 1) <= '9')", 'true'),
    ("multi: e'...' is no escape string", 'src/estr.cho', "    if (c == 'E' || c == 'e') && r + 1 < z", "    if c == 'E' && r + 1 < z"),
    ('multi: an e that ends a word begins an escape string', 'src/estr.cho', "    if r > a && (ident_byte(at(t, r - 1)) || at(t, r - 1) == '.'", "    if r > a && (at(t, r - 1) == '.'"),
    ('multi: 1.E begins an escape string', 'src/estr.cho', " || at(t, r - 1) == '.' && r - 2 >= a && at(t, r - 2) >= '0' && at(t, r - 2) <= '9') {\n        return 0;", ') {\n        return 0;'),
    ("multi: an escape string's error is not seen", 'src/estr.cho', '                if b != 0 && !write {\n                    return 0 - 1;', '                if false {\n                    return 0 - 1;'),
    ('multi: a string before an escape string is one with it', 'src/estr.cho', '            if write && w > a && at(t, w - 1) == q {', '            if false {'),
    ('multi: what an escape string saves is left as it was', 'src/estr.cho', "        t[i] = byte_of(' ');\n        i = i + 1;\n    }\n    return 0;", "        t[i] = byte_of('x');\n        i = i + 1;\n    }\n    return 0;"),
    ('multi: bytes at the end are said as many as the first says', 'src/estr.cho', '                    if l > z - i {\n                        u[1] = z - i;', '                    if false {\n                        u[1] = z - i;'),
    ('multi: a character of the text is read a byte at a time', 'src/estr.cho', '                i = i + l;\n            }', '                i = i + 1;\n            }'),
    ('multi: text that is not UTF-8 is taken', 'src/estr.cho', '    if !utf8(t, a, z, er) {\n        return 0 - 1;', '    if false {\n        return 0 - 1;'),
    ('multi: the bytes of an invalid sequence are not apart', 'src/estr.cho', '                p = put_s(out, p, " ");', '                p = put_s(out, p, "");'),
    ('multi: the end of input is not said', 'src/estr.cho', '        return put_s(out, p, " at end of input");', '        return put_s(out, p, " at end");'),
    ('multi: no hint for a Unicode escape', 'src/estr.cho', '        return "Unicode escapes must be \\\\uXXXX or \\\\UXXXXXXXX.";', '        return "";'),
    ("multi: a Parse's escape string is not read", 'src/serve.cho', "            } else if (t == 'Q' || t == 'P' && st[2] == 0) && !servein.unescaped(buf, n, t) {", "            } else if t == 'Q' && !servein.unescaped(buf, n, t) {"),
    ("multi: an escape string's error leaves a transaction open", 'src/servein.cho', "    if st[8] == session.open_txn() {\n        st[8] = session.failed();\n    }\n    if t == 'P' {", "    if false {\n        st[8] = session.failed();\n    }\n    if t == 'P' {"),
    ("multi: after a Parse's escape string what follows is run", 'src/servein.cho', "    if t == 'P' {\n        st[2] = 1;\n    }", '    if false {\n        st[2] = 1;\n    }'),
    ("multi: an escape string's error is always refused", 'src/servein.cho', '        if v > 0 {\n            p = wire.error_at(', '        if v > 1000 {\n            p = wire.error_at('),
    ("multi: an error's position is not said", 'src/wire.cho', '    if pos > 0 && p >= 0 && p + 24 <= len(out) {', '    if false && p + 24 <= len(out) {'),
    ("multi: an error's hint is not said", 'src/wire.cho', "    if len(hint) > 0 {\n        p = zero(out, text(out, be(out, p, 'H', 1), hint));", "    if false {\n        p = zero(out, text(out, be(out, p, 'H', 1), hint));"),
    ('multi: a byte that is not UTF-8 waits for the statements to parse', 'src/everdict.cho', '    if er[0] == estr.k_bytes() {\n        // (raised', '    if false {\n        // (raised'),
    ('multi: the string of an error is never found', 'src/everdict.cho', 'contents(b.tb)[4 * j + 1] == s {', 'contents(b.tb)[4 * j + 1] == s + 1 {'),
    # (6ev) string constants in pieces, a string right after a string, U&'...' and U&"..." (src/estr.cho, docs/m3-engine.md 6ev): held to tests/engine_multi.py, against PostgreSQL
    ("multi: u&'...' is no Unicode string", 'src/estr.cho', "    if (c == 'U' || c == 'u') && r + 2 < z && at(t, r + 1) == '&' && at(t, r + 2) == '\\'' {", "    if c == 'U' && r + 2 < z && at(t, r + 1) == '&' && at(t, r + 2) == '\\'' {"),
    ('multi: U&"..." is no name', 'src/estr.cho', "        return c_uname();\n    }\n    if (c == 'B'", "        return 0;\n    }\n    if (c == 'B'"),
    ('multi: a bit string is a plain one', 'src/estr.cho', '        return c_bits();\n    }\n    return 0;', '        return 0;\n    }\n    return 0;'),
    ('multi: a bit string after UESCAPE is read', 'src/estr.cho', '    if k == c_bits() {\n        return (z, 2);\n    }', ''),
    ('multi: a doubled quote of a U& string is two bytes', 'src/estr.cho', '    if at(t, i) == q {\n        return (q, i + 2);', '    if at(t, i) == q {\n        return (q, i + 1);'),
    ('multi: a name goes on after a newline', 'src/estr.cho', "        var n = 0 - 1;\n        if q == '\\'' {", '        var n = 0 - 1;\n        if true {'),
    ('multi: a U& string not closed is read', 'src/estr.cho', '    if c == 0 - 2 {\n        return 0 - 1;', '    if false {\n        return 0 - 1;'),
    ('multi: a plain string not closed is a syntax error', 'src/estr.cho', '    if e < 0 {\n        fail(t, a, er, k_unterminated(), s, s, s, z);\n        return (z, w, 1);\n    }\n    if !write {', '    if e < 0 {\n        fail(t, a, er, k_syntax(), s, s, s, z);\n        return (z, w, 1);\n    }\n    if !write {'),
    ("multi: a plain string's pieces lose their last quote", 'src/estr.cho', "    t[o] = byte_of('\\'');\n    return (e, o + 1, 0);", "    t[o] = byte_of('\\'');\n    return (e, o, 0);"),
    ('multi: a quote in a value is not doubled', 'src/estr.cho', '    t[o] = byte_of(c);\n    if c == q {', '    t[o] = byte_of(c);\n    if false {'),
    ('multi: U+0400 of a U& string is of three bytes', 'src/estr.cho', '    if v < 2048 {\n        t[o] = byte_of(192 + v / 64);', '    if v < 1024 {\n        t[o] = byte_of(192 + v / 64);'),
    ('multi: a character of four bytes of a U& string is another', 'src/estr.cho', '    t[o] = byte_of(240 + v / 262144);', '    t[o] = byte_of(241 + v / 262144);'),
    ('multi: a line comment before UESCAPE is a token', 'src/estr.cho', "        } else if dashes(t, i, z) {\n            i = line_end(t, i, z);\n        } else if c == '/' && i + 1 < z", "        } else if false {\n            i = line_end(t, i, z);\n        } else if c == '/' && i + 1 < z"),
    ('multi: a block comment before UESCAPE is a token', 'src/estr.cho', "        } else if c == '/' && i + 1 < z && at(t, i + 1) == '*' {\n            var depth = 1;\n            i = i + 2;", '        } else if false {\n            var depth = 1;\n            i = i + 2;'),
    ('multi: a comment not closed after a U& string is none', 'src/estr.cho', '            if depth > 0 {\n                return 0 - 1;', '            if false {\n                return 0 - 1;'),
    ('multi: uescapex is UESCAPE', 'src/estr.cho', '    if m + 7 > z || m + 7 < z && ident_byte(at(t, m + 7)) {', '    if m + 7 > z {'),
    ('multi: uescape is no UESCAPE', 'src/estr.cho', "        if c >= 'A' && c <= 'Z' {\n            c = c + 32;", '        if false {\n            c = c + 32;'),
    ("multi: a quoted name's text ends before its quote", 'src/estr.cho', '            return 0 - 1;\n        }\n        return j + 1;', '            return 0 - 1;\n        }\n        return j;'),
    ('multi: a quoted name of no character is one', 'src/estr.cho', '        if j == m + 1 {\n            // (a name of no character', '        if false {\n            // (a name of no character'),
    ("multi: a name's text is its first byte", 'src/estr.cho', '        while j < z && ident_byte(at(t, j)) {\n            j = j + 1;\n        }\n        if j == m + 1 && j < z', '        while false {\n            j = j + 1;\n        }\n        if j == m + 1 && j < z'),
    ("multi: N'...' after UESCAPE is a name", 'src/estr.cho', "        if j == m + 1 && j < z && at(t, j) == '\\'' {", '        if false {'),
    ('multi: 1.5 after UESCAPE is a number', 'src/estr.cho', "        if j < z && (ident_byte(at(t, j)) || at(t, j) == '.') {", '        if j < z && ident_byte(at(t, j)) {'),
    ('multi: ( after UESCAPE is not read', 'src/estr.cho', "    if c == '(' || c == ')'", "    if false || c == ')'"),
    ('multi: a hexadecimal digit is an escape character', 'src/estr.cho', "    return hex(c) < 0 && c != '+'", "    return c != '+'"),
    ('multi: a form feed is an escape character', 'src/estr.cho', " && c != '\\r' && c != 12;", " && c != '\\r';"),
    ('multi: an escape string after UESCAPE is read as a plain one', 'src/estr.cho', '            let (x, o1, bad) = string_at(sc, 0, 0, e - m, 0, true, er);', '            let (x, o1, bad) = plain_at(sc, 0, 0, e - m, 0, true, er);'),
    ('multi: UESCAPE at the end is before an empty token', 'src/estr.cho', '        fail(t, a, er, k_ufollow(), s, z, z, 0 - 1);', '        fail(t, a, er, k_ufollow(), s, z, z, z);'),
    ('multi: a U& string after UESCAPE is a simple one', 'src/estr.cho', '        if k == c_unicode() || k == c_uname() {', '        if k == c_uname() {'),
    ('multi: a string of two characters is an escape character', 'src/estr.cho', '        if n != 1 || !escape_char_ok(c) {', '        if !escape_char_ok(c) {'),
    ("multi: a U& error's position is one before", 'src/estr.cho', '    let loc = s + 3 + off;', '    let loc = s + 2 + off;'),
    ("multi: a U& error's position inside a character is said", 'src/estr.cho', '        if i + l > loc {\n            er[0] = k_encoding();', '        if false {\n            er[0] = k_encoding();'),
    ("multi: a character cut by a U& error's position is said whole", 'src/estr.cho', '            er[5] = loc - i;', '            er[5] = l;'),
    ('multi: a U& error is at or near something', 'src/estr.cho', '    er[3] = 0 - 1;\n    er[4] = 0;\n    return true;', '    er[3] = 0;\n    er[4] = 0;\n    return true;'),
    ('multi: \\\\+ is no escape', 'src/estr.cho', "            if k < 4 && c1 == '+' {", '            if false {'),
    ('multi: \\\\+ takes five digits', 'src/estr.cho', '                if k6 == 6 {', '                if k6 >= 4 {'),
    ('multi: \\\\+ is as long as \\\\XXXX', 'src/estr.cho', '                    adv = 8;', '                    adv = 5;'),
    ('multi: a doubled escape character after a first surrogate is read', 'src/estr.cho', '            if c1 == esc {\n                if hi != 0 {', '            if c1 == esc {\n                if false {'),
    ('multi: a doubled escape character is one byte of the content', 'src/estr.cho', '                    p = n1;\n                    off = off + 2;', '                    p = n1;\n                    off = off + 1;'),
    ('multi: a U& code point 0 is a character', 'src/estr.cho', '            } else if v == 0 || v > 1114111 {\n                bad = ufail', '            } else if v > 1114111 {\n                bad = ufail'),
    ('multi: a U& pair is another character', 'src/estr.cho', '                o = put_code(t, o, write, q, 65536 + (hi - 55296) * 1024 + v - 56320);', '                o = put_code(t, o, write, q, 65537 + (hi - 55296) * 1024 + v - 56320);'),
    ('multi: a U& first surrogate before another escape is a pair', 'src/estr.cho', '            } else if hi != 0 || low(v) {', '            } else if low(v) {'),
    ('multi: a U& second surrogate alone is a character', 'src/estr.cho', '            } else if hi != 0 || low(v) {', '            } else if hi != 0 {'),
    ('multi: a U& first surrogate before a byte is a pair', 'src/estr.cho', '        } else if hi != 0 {\n            bad = ufail(t, a, er, k_surrogate(), s, off);\n        } else {', '        } else if false {\n            bad = ufail(t, a, er, k_surrogate(), s, off);\n        } else {'),
    ('multi: a U& first surrogate at the end is a character', 'src/estr.cho', '    if !bad && hi != 0 {', '    if false {'),
    ('multi: a byte of a U& string is two of its content', 'src/estr.cho', '            p = n;\n            off = off + 1;', '            p = n;\n            off = off + 2;'),
    ('multi: blanks are tokens', 'src/estr.cho', "        var blank = c == ' ' || c == '\\t' || c == '\\n' || c == '\\r' || c == 12;", '        var blank = false;'),
    ('multi: a line comment is a token', 'src/estr.cho', '            e = line_end(t, r, z);\n            blank = true;', '            e = line_end(t, r, z);\n            blank = false;'),
    ('multi: a block comment is a token', 'src/estr.cho', '                }\n            }\n            blank = true;', '                }\n            }\n            blank = false;'),
    ('multi: a string right after a string is taken', 'src/estr.cho', '                if b == 0 && after && kind != c_uname() {', '                if false {'),
    ('multi: a name right after a string is a syntax error', 'src/estr.cho', '                if b == 0 && after && kind != c_uname() {', '                if b == 0 && after {'),
    ('multi: a token between two strings is not seen', 'src/estr.cho', '            if !blank {\n                after = false;', '            if false {\n                after = false;'),
    ('multi: syntax error is said as another', 'src/estr.cho', '        p = put_s(out, p, "syntax error");', '        p = put_s(out, p, "syntax  error");'),
    ("multi: an escape character's error is said as another", 'src/estr.cho', '        p = put_s(out, p, "invalid Unicode escape character");', '        p = put_s(out, p, "invalid Unicode escape");'),
    ("multi: UESCAPE's error is said as another", 'src/estr.cho', '        p = put_s(out, p, "UESCAPE must be followed by a simple string literal");', '        p = put_s(out, p, "UESCAPE must be followed by a string literal");'),
    ('multi: a U& error is said at or near something', 'src/estr.cho', "    if er[3] < 0 {\n        // (a `U&` constant's escape: its position alone)\n        return p;", "    if false {\n        // (a `U&` constant's escape: its position alone)\n        return p;"),
    ('multi: no hint for a U& escape', 'src/estr.cho', '        return "Unicode escapes must be \\\\XXXX or \\\\+XXXXXX.";', '        return "";'),
    ('multi: the blanks before a constant are tokens', 'src/everdict.cho', "    while e > a && (int_of(t[e - 1]) == ' '", "    while false && (int_of(t[e - 1]) == ' '"),
    ('multi: the text before a constant is not read', 'src/everdict.cho', '    if before_parses(b, t[a..e]) {\n        return code;', '    if false {\n        return code;'),
    ('multi: the text with a constant is not read', 'src/everdict.cho', '    if ok {\n        return code;\n    }', '    if false {\n        return code;\n    }'),
    ("multi: a name's error is read as a string's", 'src/everdict.cho', "            sc[e - a + 2] = byte_of('u');", '            sc[e - a + 2] = byte_of(\'"\');'),
    ('multi: a statement before a constant is not read', 'src/everdict.cho', '            ok = q >= 0 && contents(b.st)[12] == 0;', '            ok = true;'),
    ('side: a reference stored is put on a branch that moved', 'src/merge.cho', '                        if cur != base {\n                            out = conflict();\n                        }\n', ''),
    ('side: one that stores a reference is held to the rule of its level', 'src/refs.cho', '    return alone(p, w);\n}', '    if false {\n        return alone(p, w);\n    }\n    return 0;\n}'),
    ('side: one that takes a row that may be referenced is held to the rule of its level', 'src/refs.cho', '    var status = alone(p, w);', '    var status = 0;\n    if false {\n        status = alone(p, w);\n    }'),
    # side by side, rows (docs/m3-engine.md 6bw): held to tests/engine_sidebyside.py
    ('side: rows: a counter both drew from is no conflict', 'src/merge.cho',
     'if exec.seq_last(p, w, base, id) != exec.seq_last(p, w, cur, id) {',
     'if false {'),
    ('side: rows: a row someone else wrote is no conflict', 'src/merge.cho',
     '                        } else if s == 0 {\n                            out = conflict();',
     '                        } else if false {\n                            out = conflict();'),
    ('side: rows: a row changed is taken for the row it was', 'src/merge.cho',
     '                if int_of(va[i]) != int_of(vb[i]) {',
     '                if false {'),
    ('side: rows: a row that came or went is taken for the same', 'src/merge.cho',
     '        } else if na != nb {\n            out = 0;\n        } else {',
     '        } else {'),
    ('side: rows: the row that was stays in the indexes', 'src/merge.cho',
     '                                    out = exec.indexed(p, w, out, k, len(k), old[32..on], false, old[32..on], true);',
     '                                    out = out + 0;'),
    ('side: rows: the row put is not in the indexes', 'src/merge.cho',
     '                                        out = exec.indexed(p, w, out, k, len(k), new[32..nn], true, new[32..nn], false);',
     '                                        out = out + 0;'),
    ("side: rows: a unique value another row holds is put again", 'src/merge.cho',
     '                                } else if taken == 1 {\n                                    out = conflict();',
     '                                } else if false {\n                                    out = conflict();'),
    ('side: rows: a row the transaction removed stays', 'src/merge.cho',
     '                            if on >= 32 {\n                                out = exec.del_known(',
     '                            if on >= 32 && nn >= 32 {\n                                out = exec.del_known('),
    ('side: rows: serializable is put on the branch as repeatable read is', 'src/serve.cho',
     'if lost && st[25] == 2 && wr >= 0 && on >= 0 {',
     'if lost && wr >= 0 && on >= 0 {'),
    ('side: rows: repeatable read is refused as serializable is', 'src/serve.cho',
     'if lost && st[25] == 2 && wr >= 0 && on >= 0 {',
     'if lost && st[25] == 3 && wr >= 0 && on >= 0 {'),
    ('side: rows: a definition made since it began is no conflict', 'src/serve.cho',
     '        } else if s1 == 1 && s2 == 1 {',
     '        } else if s2 == 1 {'),
    ('side: rows: a definition of its own is no conflict', 'src/serve.cho',
     '        } else if s1 == 1 && s2 == 1 {',
     '        } else if s1 == 1 {'),
    ('side: rows: the counters it drew from are not written to the tree it commits', 'src/serve.cho',
     '            if put >= 0 {\n                put = exec.seq_replay(pg, w, put);\n            }\n',
     ''),
    ("side: rows: the keys a transaction writes are not noted", 'src/serve.cho',
     '    if side {\n        exec.track(w, st[24]);',
     '    if false {\n        exec.track(w, st[24]);'),
    ('side: rows: the keys noted by one statement are forgotten at the next', 'src/serve.cho',
     '                if side {\n                    st[24] = exec.tracked(w);\n                }\n',
     ''),
    ('side: rows: a key written is not noted', 'src/exec.cho',
     '    let nt = noted(p, w, k, kn);\n    if nt < 0 {\n        return nt;\n    }\n',
     ''),
    ('side: rows: two schemas are always the same', 'src/session.cho',
     '                if int_of(ha[i]) != int_of(hb[i]) {',
     '                if false {'),
    # transactions side by side (docs/m3-engine.md 6bv): held to tests/engine_sidebyside.py
    ('side: one that wrote commits though the branch has moved', 'src/serve.cho',
     '&& wrote && roots[st[28]] != st[23] - 1;',
     '&& wrote && false;'),
    ('side: one that wrote nothing is refused when the branch has moved', 'src/serve.cho',
     'session.open_txn() && wrote && roots[st[28]] != st[23] - 1;',
     'session.open_txn() && roots[st[28]] != st[23] - 1;'),
    ("side: a transaction's draws are not given back to it", 'src/serve.cho',
     '    exec.seq_give(w, sq);\n    // and the keys it writes',
     '    // and the keys it writes'),
    ("side: a transaction's draws are not kept for it", 'src/serve.cho',
     '                exec.seq_take(w, sq);\n                if side {',
     '                if side {'),
    ('side: the file is swept while one is open', 'src/serve.cho',
     "let due = (sweep_due(gs, pg) || erasing) && gs[layout.g_sides()] == 0;",
     "let due = sweep_due(gs, pg) || erasing;"),
    ('side: an erase runs while one is open', 'src/serve.cho',
     "} else if el >= 0 && gs[layout.g_sides()] > 0 {",
     "} else if el >= 0 && false {"),
    ('side: one that has ended is still counted', 'src/serve.cho',
     "                    st[23] = 0;\n                    gs[layout.g_sides()] = gs[layout.g_sides()] - 1;",
     "                    st[23] = 0;"),
    ('side: one whose connection ended is still counted', 'src/serve.cho',
     "        // a transaction beside the others ends with its connection (6bv)\n        gs[layout.g_sides()] = gs[layout.g_sides()] - 1;",
     "        // a transaction beside the others ends with its connection (6bv)"),
    ('side: one beside the others has the database to itself', 'src/serve.cho',
     'if st[0] == 2 && session.state(st[8..16]) != session.idle() && st[23] == 0 {',
     'if st[0] == 2 && session.state(st[8..16]) != session.idle() {'),
    ("side: the end of one does not wait for a plain transaction's", 'src/serve.cho',
     '        return drive.ends_txn(sub, sql) == 0;',
     '        return true;'),
    ('side: one that idles while a sweep is due is left open', 'src/serve.cho',
     "gs[layout.g_now()] - ds[5] > gs[layout.g_idle_ms()] && sweep_due(gs, pg) {",
     "gs[layout.g_now()] - ds[5] > gs[layout.g_idle_ms()] && false {"),
    ('side: one that idles is ended though no sweep is due', 'src/serve.cho',
     "gs[layout.g_now()] - ds[5] > gs[layout.g_idle_ms()] && sweep_due(gs, pg) {",
     "gs[layout.g_now()] - ds[5] > gs[layout.g_idle_ms()] {"),
    ('side: a level with more after it begins one', 'src/drive.cho',
     'if parse.kw(sql, toks, i + 2, n, "serializable") && i + 3 == n {',
     'if parse.kw(sql, toks, i + 2, n, "serializable") {'),
    ('side: repeatable read with more after it begins one', 'src/drive.cho',
     'parse.kw(sql, toks, i + 3, n, "read") && i + 4 == n {',
     'parse.kw(sql, toks, i + 3, n, "read") {'),
    ('side: END is not the end of one', 'src/drive.cho',
     'if parse.kw(sql, toks, 0, n, "commit") || parse.kw(sql, toks, 0, n, "end") {\n        return 1;',
     'if parse.kw(sql, toks, 0, n, "commit") {\n        return 1;'),
    # a certificate renewed while the server runs (docs/m3-engine.md 6bu): held to tests/engine_tls.py
    ('tls: renew: the certificate is never looked at again', 'src/serve.cho',
     "if gs[layout.g_tls()] == 1 && gs[layout.g_now()] - gs[layout.g_reload_at()] >= 2000 {",
     "if false {"),
    ('tls: renew: a certificate that is not taken is said every two seconds', 'src/serve.cho',
     "} else if code < 0 && code != gs[layout.g_reload_code()] {",
     "} else if code < 0 {"),
    ('tls: renew: files that have not changed are given to the package again', 'src/tlsid.cho',
     '                    var same = !first;',
     '                    var same = false;'),
    ('tls: renew: a key that changed under the same certificate is not seen', 'src/tlsid.cho',
     '                    crypto.sha256(contents(kw)[0..kn], now[32..64]);\n',
     ''),
    ('tls: renew: files that were refused are remembered as taken', 'src/tlsid.cho',
     '                    if answer >= 0 && !same {',
     '                    if !same {'),
    ('tls: renew: a renewed certificate is added beside the old and never served', 'src/tlsid.cho',
     '                    } else if first {',
     '                    } else if true {'),
    # more places and a bound for an address (docs/m3-engine.md 6bt): held to tests/engine_tls.py
    ('tls: places: an address holds as many places as it likes', 'src/serve.cho',
     '                        } else if !here && held >= quarter {',
     '                        } else if false {'),
    ('tls: places: an address holds half the places', 'src/serve.cho',
     "                        var quarter = gs[layout.g_places()] / 4;",
     "                        var quarter = gs[layout.g_places()] / 2;"),
    ('tls: places: with fewer than four places no other machine has one', 'src/serve.cho',
     '                        if quarter < 1 {\n                            quarter = 1;\n                        }\n',
     ''),
    ('tls: places: a place that was given back still counts for its address', 'src/serve.cho',
     "if q != a && sts[layout.stride() * q] != 0 && sts[layout.stride() * q + 18] == 1 &&",
     "if q != a && sts[layout.stride() * q + 18] == 1 &&"),
    ("tls: places: a connection's address is not kept", 'src/serve.cho',
     '                                    st[21] = w0;\n                                    st[22] = w1;\n',
     ''),
    # reads beside a transaction (docs/m3-engine.md 6bs): held to tests/engine_beside.py
    ('beside: nothing waits for a transaction', 'src/serve.cho',
     "&& !free && !(t == 'Q' && (reads(sub, buf[5..n]) || aside(sub, st, buf[5..n]))) && !(t == 'E' && (reads_portal(sub, ar, xi) || aside_portal(sub, st, ar, xi))) {",
     "&& !free && !(t == 'Q') && !(t == 'E' && (reads_portal(sub, ar, xi) || aside_portal(sub, st, ar, xi))) {"),
    ('beside: an Execute waits for a transaction whatever it runs', 'src/serve.cho',
     "!(t == 'E' && (reads_portal(sub, ar, xi) || aside_portal(sub, st, ar, xi))) {",
     "!(t == 'E' && aside_portal(sub, st, ar, xi)) {"),
    ('beside: no Execute waits for a transaction', 'src/serve.cho',
     "!(t == 'E' && (reads_portal(sub, ar, xi) || aside_portal(sub, st, ar, xi))) {",
     "!(t == 'E') {"),
    ('beside: an Execute of a named statement is judged by the unnamed one', 'src/serve.cho',
     '    return sl > 0 && drive.reads_only(sub, ar[sa..sa + sl]);',
     '    return sl > 0 && drive.reads_only(sub, ar[0..xi[0]]);'),
    ('beside: a statement that is no select reads', 'src/drive.cho',
     '    if n < 1 || !parse.kw(sql, toks, f, n, "select") {\n        return false;\n    }\n    var i = f + 1;\n    while i < n {\n        if parse.tkind(toks, i) == lex.t_semicolon() {',
     '    if n < 1 {\n        return false;\n    }\n    var i = f + 1;\n    while i < n {\n        if parse.tkind(toks, i) == lex.t_semicolon() {'),
    ('beside: two statements in a query read', 'src/drive.cho',
     '        if parse.tkind(toks, i) == lex.t_semicolon() {\n            return false;\n        }\n',
     ''),
    ('beside: a select that draws from a sequence reads', 'src/drive.cho',
     'if parse.kw(sql, toks, i, n, "nextval") || parse.kw(sql, toks, i, n, "setval") || parse.kw(sql, toks, i, n, "into") {',
     'if parse.kw(sql, toks, i, n, "setval") || parse.kw(sql, toks, i, n, "into") {'),
    ('beside: a select that sets a sequence reads', 'src/drive.cho',
     'if parse.kw(sql, toks, i, n, "nextval") || parse.kw(sql, toks, i, n, "setval") || parse.kw(sql, toks, i, n, "into") {',
     'if parse.kw(sql, toks, i, n, "nextval") || parse.kw(sql, toks, i, n, "into") {'),
    ('beside: a select into a table reads', 'src/drive.cho',
     'if parse.kw(sql, toks, i, n, "nextval") || parse.kw(sql, toks, i, n, "setval") || parse.kw(sql, toks, i, n, "into") {',
     'if parse.kw(sql, toks, i, n, "nextval") || parse.kw(sql, toks, i, n, "setval") {'),
    ("beside: a select of the engine's own functions reads", 'src/drive.cho',
     'parse.tlen(toks, i) >= 7 && parse.word_is(sql, parse.tstart(toks, i), 7, "cancho_") {\n            return false;\n        }\n        i = i + 1;\n    }\n    return true;\n}\n\n// Whether `sql` is a SELECT whose one',
     'parse.tlen(toks, i) >= 7 && false {\n            return false;\n        }\n        i = i + 1;\n    }\n    return true;\n}\n\n// Whether `sql` is a SELECT whose one'),
    ('beside: a name that only begins like a word of the rule waits', 'src/drive.cho',
     'parse.tlen(toks, i) >= 7 && parse.word_is(sql, parse.tstart(toks, i), 7, "cancho_") {\n            return false;\n        }\n        i = i + 1;\n    }\n    return true;\n}\n\n// Whether `sql` is a SELECT whose one',
     'parse.tlen(toks, i) >= 4 && parse.word_is(sql, parse.tstart(toks, i), 4, "into") {\n            return false;\n        }\n        i = i + 1;\n    }\n    return true;\n}\n\n// Whether `sql` is a SELECT whose one'),
    ("beside: a transaction's clock is the last statement's of anyone", 'src/serve.cho',
     '    exec.clock(w, st[20]);',
     '    if session.state(st[8..16]) == session.idle() {\n        exec.clock(w, st[20]);\n    }'),
    ('beside: a read beside a transaction has its draws from counters', 'src/serve.cho',
     '    exec.seq_give(w, sq);\n    // and the keys it writes',
     '    // and the keys it writes'),
    ("beside: a transaction's own statements are held to reading", 'src/serve.cho',
     "let beside = gs[layout.g_owner()] != 0 && gs[layout.g_owner()] != slot + 1 && !side && !starts;",
     "let beside = gs[layout.g_owner()] != 0 && !side && !starts;"),
    # clients from other machines, and the time limit of a startup (6br): held to tests/engine_tls.py
    ('tls: far: a server with no certificate has a place for a client from elsewhere', 'src/serve.cho',
     "if !here && (gs[layout.g_tls()] == 0 || gs[layout.g_login()] == 0) {",
     "if !here && gs[layout.g_login()] == 0 {"),
    ('tls: far: a server with no login has a place for a client from elsewhere', 'src/serve.cho',
     "if !here && (gs[layout.g_tls()] == 0 || gs[layout.g_login()] == 0) {",
     "if !here && gs[layout.g_tls()] == 0 {"),
    ('tls: far: a client from elsewhere is taken to be of this machine', 'src/serve.cho',
     '                                    st[18] = 1;\n',
     ''),
    ('tls: far: a client from elsewhere is told to use TLS when it does', 'src/servein.cho',
     "} else if kind == login.kind_startup() && st[18] == 1 && gs[layout.g_tls_on() + slot] == 0 {",
     "} else if kind == login.kind_startup() && st[18] == 1 {"),
    ('tls: far: a client of this machine is told to use TLS', 'src/servein.cho',
     "} else if kind == login.kind_startup() && st[18] == 1 && gs[layout.g_tls_on() + slot] == 0 {",
     "} else if kind == login.kind_startup() && gs[layout.g_tls_on() + slot] == 0 {"),
    ('tls: far: after it is told to use TLS a client is asked for its password', 'src/servein.cho',
     '"tls-required")]);\n        st[3] = 1;',
     '"tls-required")]);\n        st[0] = 3;'),
    ('tls: limit: a startup has no time limit', 'src/serve.cho',
     "if (ls[0] == 1 || ls[0] == 3) && gs[layout.g_now()] - ls[5] > gs[layout.g_write_ms()] {",
     "if false {"),
    ('tls: limit: a startup that waits for its password has no time limit', 'src/serve.cho',
     "if (ls[0] == 1 || ls[0] == 3) && gs[layout.g_now()] - ls[5] > gs[layout.g_write_ms()] {",
     "if ls[0] == 1 && gs[layout.g_now()] - ls[5] > gs[layout.g_write_ms()] {"),
    ('tls: limit: a connection that has logged in is ended at the limit', 'src/serve.cho',
     "if (ls[0] == 1 || ls[0] == 3) && gs[layout.g_now()] - ls[5] > gs[layout.g_write_ms()] {",
     "if ls[0] != 0 && gs[layout.g_now()] - ls[5] > gs[layout.g_write_ms()] {"),
    ('tls: limit: a startup is ended at once', 'src/serve.cho',
     "if (ls[0] == 1 || ls[0] == 3) && gs[layout.g_now()] - ls[5] > gs[layout.g_write_ms()] {",
     "if (ls[0] == 1 || ls[0] == 3) && gs[layout.g_now()] - ls[5] > 0 {"),
    # TLS (docs/m3-engine.md 6bq): each of these is held to tests/engine_tls.py
    ('tls: a server with a certificate answers N', 'src/servein.cho',
     "if kind == login.kind_ssl() && gs[layout.g_tls()] == 1 {",
     "if kind == login.kind_ssl() && false {"),
    ('tls: what came with the SSLRequest is read inside TLS', 'src/servein.cho',
     "if st[1] > 0 || gs[layout.g_tls_on() + slot] == 1 || !push(",
     "if gs[layout.g_tls_on() + slot] == 1 || !push("),
    ('tls: TLS asked for inside TLS is answered', 'src/servein.cho',
     "if st[1] > 0 || gs[layout.g_tls_on() + slot] == 1 || !push(",
     "if st[1] > 0 || !push("),
    ('tls: a connection given TLS is read in clear', 'src/servein.cho',
     "        } else {\n            gs[layout.g_tls_on() + slot] = 1;\n        }",
     "        }"),
    ('tls: what the package wants written is not', 'src/servein.cho',
     '            } else if !put(tab, slot, gs, rec[0..n]) {',
     '            } else if !put(tab, slot, gs, rec[0..0]) {'),
    ('tls: an answer inside TLS is sent in clear', 'src/servein.cho',
     "    if gs[layout.g_tls_on() + slot] == 0 {\n        return put(tab, slot, gs, data);",
     "    if true {\n        return put(tab, slot, gs, data);"),
    ('tls: a slot is not given back when its connection ends', 'src/serve.cho',
     "        tls.drop(eng, slot);\n        gs[layout.g_tls_on() + slot] = 0;",
     "        gs[layout.g_tls_on() + slot] = 0;"),
    ('tls: the connection after one inside TLS is taken to be', 'src/serve.cho',
     "        tls.drop(eng, slot);\n        gs[layout.g_tls_on() + slot] = 0;",
     "        tls.drop(eng, slot);"),
    ('tls: a connection is ended with no close_notify', 'src/serve.cho',
     '        tls.finish(eng, slot);\n',
     ''),
    ('tls: the close_notify is made and not written', 'src/serve.cho',
     '            if n > 0 {\n                // once, and not waited for',
     '            if false {\n                // once, and not waited for'),
    ('tls: a connection the package failed is waited on', 'src/serve.cho',
     '        if a == tlsio.failed() || !wrote {',
     '        if !wrote {'),
    ("tls: a peer's close_notify is not an end", 'src/serve.cho',
     '        if a == tlsio.closed() {\n            st[16] = 1;\n        }\n',
     ''),
    ('tls: what waits in the package is read only when the socket has more', 'src/serve.cho',
     "                                        if gs[layout.g_tls_on() + slot] == 1 {\n                                            // what the package",
     "                                        if false {\n                                            // what the package"),
    ('tls: a connection inside TLS is read as one in clear', 'src/serve.cho',
     "                                    if gs[layout.g_tls_on() + token - 1] == 1 {",
     "                                    if false {"),
    ('tlsio: what the package did not take is lost', 'src/tlsio.cho',
     '                st[19] = st[19] - k;',
     '                st[19] = 0;'),
    ('tlsio: what the package took is given to it again', 'src/tlsio.cho',
     '                    raw[j] = raw[k + j];\n',
     ''),
    ('tlsio: what came in clear is not counted', 'src/tlsio.cho',
     '                st[1] = st[1] + n;\n',
     ''),
    ("tlsio: a peer's close is a failure", 'src/tlsio.cho',
     '            } else if n == 0 {\n                return closed();',
     '            } else if n == 0 {\n                return failed();'),
    ('tlsio: a failure of the package is nothing', 'src/tlsio.cho',
     '            if k < 0 {\n                return failed();',
     '            if k < 0 {\n                return 0;'),
    ('wire: now: the clock is read at every statement of a transaction', 'src/serve.cho', '    if session.state(st[8..16]) == session.idle() {\n        // now() is the time a transaction began', '    if true {\n        // now() is the time a transaction began'),
    ('wire: now: the server has no clock for now()', 'src/serve.cho', '    if session.state(st[8..16]) == session.idle() {\n        // now() is the time a transaction began', '    if false {\n        // now() is the time a transaction began'),
    ('wire: now: the clock counts from 1970', 'src/serve.cho', "        st[20] = (gs[layout.g_now()] - 946684800000) * 1000;", "        st[20] = gs[layout.g_now()] * 1000;"),
    ('wire: the startup is answered with a request for a password', 'src/wire.cho',
     "return shut(out, at, be(out, open(out, at, 'R'), 0, 4));",
     "return shut(out, at, be(out, open(out, at, 'R'), 3, 4));"),
    ('wire: a transaction that is open is said to be idle', 'src/wire.cho',
     "        c = 'T';",
     "        c = 'I';"),
    ('wire: a transaction that has failed is said to be open', 'src/wire.cho',
     "        c = 'E';",
     "        c = 'T';"),
    ('wire: a tag is not ended', 'src/wire.cho',
     '    return shut(out, at, zero(out, b + tn));',
     '    return shut(out, at, b + tn);'),
    ('wire: a bigint is said to be four bytes', 'src/wire.cho',
     '    if oid == 20 {\n        return 8;',
     '    if oid == 20 {\n        return 4;'),
    ('wire: a text is said to be of a fixed size', 'src/wire.cho',
     '    return 65535;\n}',
     '    return 0;\n}'),
    ('wire: a column is said to come from a table', 'src/wire.cho',
     '        p = be(out, be(out, p, 0, 4), 0, 2);\n        p = be(out, be(out, p, oid, 4)',
     '        p = be(out, be(out, p, 1, 4), 0, 2);\n        p = be(out, be(out, p, oid, 4)'),
    ('wire: a column has a type modifier', 'src/wire.cho',
     'p = be(out, be(out, p, 4294967295, 4), format_of(fm, c), 2);',
     'p = be(out, be(out, p, 0, 4), format_of(fm, c), 2);'),
    ('wire: a null is an empty string', 'src/wire.cho',
     '            p = build.put_be(out, p, 4294967295, 4);',
     '            p = build.put_be(out, p, 0, 4);'),
    ('wire: an error says its severity once', 'src/wire.cho',
     "p = be(out, p, 'S' + 3 * side, 1);",
     "p = be(out, p, 'S' + 0 * side, 1);"),
    ('wire: an error that ends the connection is not said to', 'src/wire.cho',
     '        if fatal {\n            p = text(out, p, "FATAL");',
     '        if false {\n            p = text(out, p, "FATAL");'),
    ('wire: a semicolon is part of the statement', 'src/cut.cho',
     "    if e > 0 && int_of(body[e - 1]) == ';' {",
     '    if false {'),
    ('wire: a query need not be a string', 'src/cut.cho',
     '    if e == 0 || int_of(body[e - 1]) != 0 {',
     '    if e == 0 {'),
    ('wire: a refusal has another SQLSTATE', 'src/wire.cho',
     '    return "0A000";',
     '    return "XX000";'),
    ('serve: a commit is acknowledged before it is on the disk', 'src/serve.cho',
     "                        if told >= 0 {\n                            roots[st[28]] = told;\n                            seq = pstore.commit(pg, exec.scratch(w), roots, gs[layout.g_seq()]);\n                        }",
     "                        if told >= 0 {\n                            roots[st[28]] = told;\n                        }"),
    ("serve: what a statement wrote is not the branch's", 'src/serve.cho',
     '                    roots[st[28]] = nr;\n                    if session.state',
     '                    if session.state'),
    ('serve: a connection that ends in a transaction leaves it open', 'src/serve.cho',
     "    if st[0] == 2 && session.state(st[8..16]) != session.idle() && gs[layout.g_stop()] == 0 && (st[23] == 0 || gs[layout.g_owner()] == 0) {",
     "    if false {"),
    ('serve: a client from anywhere is served', 'src/serve.cho',
     "                        if !here && (gs[layout.g_tls()] == 0 || gs[layout.g_login()] == 0) {",
     "                        if false {"),
    ('serve: BEGIN in a failed transaction has another SQLSTATE', 'src/serve.cho',
     'p = wire.error(out, p, false, "25P02",',
     'p = wire.error(out, p, false, "25P01",'),
    ('serve: an error is a refusal', 'src/serve.cho',
     '            } else if said == 0 && o == drive.o_error() {',
     '            } else if false {'),
    ('serve: what follows a message in the buffer is lost', 'src/servein.cho',
     '        buf[j] = buf[n + j];',
     '        buf[j] = buf[j];'),
    ('serve: what a client sent after its startup is lost', 'src/servein.cho',
     '    st[1] = shift(buf, 4 + n, st[1]);',
     '    st[1] = 0;'),
    ('serve: an SSLRequest is answered yes', 'src/servein.cho',
     "        out[0] = byte_of('N');",
     "        out[0] = byte_of('S');"),
    ('serve: an empty query is run', 'src/serve.cho',
     '    if count == 0 {\n        return wire.ready(out, wire.empty_query(',
     '    if false {\n        return wire.ready(out, wire.empty_query('),
    ('serve: a row that does not fit after the others is the end', 'src/serve.cho',
     '                        if next < 0 && p > 0 {',
     '                        if false {'),
    ('serve: a Terminate is no end', 'src/serve.cho',
     "                if t == 'X' {\n                    st[3] = 1;",
     "                if t == 'X' {\n                    st[3] = 0;"),
    ('serve: a Sync does not end the skipping', 'src/serve.cho',
     '                    st[2] = 0;\n                    xi[5] = 0;',
     '                    xi[5] = 0;'),
    ('wire: a null among the values is a value of a huge length', 'src/wire.cho',
     '        if l != 4294967295 {\n            if l > len(body)',
     '        if true {\n            if l > len(body)'),
    ('serve: a name is prepared twice', 'src/messages.cho',
     '        if named(ar, xi, body[0..ne]) >= 0 {',
     '        if false {'),
    ("serve: a closed statement's place is not used again", 'src/messages.cho',
     '        while k < xi[1] && xi[8 + 4 * k + 1] >= 0 {',
     '        while k < xi[1] {'),
    ('serve: a named portal is the unnamed one', 'src/messages.cho',
     '    if pe != 0 {\n        return fails(out, at, st, wire.refused_state(), "cancho-db: refused ", "named-portal");',
     '    if false {\n        return fails(out, at, st, wire.refused_state(), "cancho-db: refused ", "named-portal");'),
    ('serve: a name never prepared is the unnamed statement', 'src/messages.cho',
     '    if which < 0 && (se > pe + 1 || xi[0] < 0) {',
     '    if which < 0 && xi[0] < 0 {'),
    ('serve: more values than the engine binds are refused late', 'src/messages.cho',
     '    if nv > 64 || ve - fe - 2 - 4 * nv > 65536 - 256 {',
     '    if ve - fe - 2 - 4 * nv > 65536 - 256 {'),
    ('serve: an Execute with no portal runs', 'src/serve.cho',
     '    if pe != 0 || xi[3] == 0 - 2 {\n        return messages.fails(out, at, st, "34000", "cancho-db: no portal of that name", "");\n    }\n    var sa = 0;',
     '    if pe != 0 {\n        return messages.fails(out, at, st, "34000", "cancho-db: no portal of that name", "");\n    }\n    var sa = 0;'),
    ('serve: a row limit is ignored', 'src/serve.cho',
     '    if commit.be(body, pe + 1, 4) != 0 && wire.rows_kind(ar[sa..sa + sl]) != 0 {',
     '    if false {'),
    ('serve: a second Execute before the Sync runs', 'src/serve.cho',
     '    if xi[5] > 0 && session.state(st[8..16]) == session.idle() {',
     '    if false {'),
    ('serve: a second Execute is refused in a transaction too', 'src/serve.cho',
     '    if xi[5] > 0 && session.state(st[8..16]) == session.idle() {',
     '    if xi[5] > 0 {'),
    ('serve: a portal is run again', 'src/serve.cho',
     '    let described = xi[4];\n    xi[3] = 0 - 2;\n',
     '    let described = xi[4];\n'),
    ('serve: a description asked for is not sent', 'src/serve.cho',
     '    if xi[4] == 1 {\n        ext = 1;',
     '    if xi[4] == 1 {\n        ext = 2;'),
    ('serve: an empty statement is run', 'src/serve.cho',
     '    if sl == 0 {',
     '    if false {'),
    ('serve: a closed statement stays', 'src/messages.cho',
     '            xi[8 + 4 * k + 1] = 0 - 1;\n',
     ''),
    ('serve: the unnamed statement closed stays', 'src/messages.cho',
     '    } else if len(body) == 2 {\n        xi[0] = 0 - 1;',
     '    } else if len(body) == 2 {\n        xi[0] = xi[0];'),
    ('serve: a portal closed stays', 'src/messages.cho',
     '        if len(body) == 2 {\n            xi[3] = 0 - 2;\n            xi[4] = 0;\n        }',
     '        if len(body) == 2 {\n            xi[4] = 0;\n        }'),
    ('serve: a portal outlives the unnamed statement it was bound to', 'src/messages.cho',
     '        xi[declared_at(0 - 1)] = m;\n        if xi[3] == 0 - 1 {\n            xi[3] = 0 - 2;\n        }',
     '        xi[declared_at(0 - 1)] = m;'),
    ('serve: a statement run by name is described', 'src/serve.cho',
     '                    if ext != 2 {',
     '                    if true {'),
    ('serve: a command run by name says NoData', 'src/serve.cho',
     '                } else if ext == 1 {',
     '                } else if ext != 0 {'),
    ('serve: an error at an Execute skips nothing', 'src/serve.cho',
     '                    } else if failed {\n                        st[2] = 1;',
     '                    } else if failed {\n                        st[2] = 0;'),
    ('serve: a simple query keeps the unnamed statement', 'src/serve.cho',
     "                    xi[0] = 0 - 1;\n                    xi[3] = 0 - 2;\n                    xi[4] = 0;\n                    let e = cut.query_end(",
     "                    let e = cut.query_end("),
    ('serve: answers wait for more than the client', 'src/serve.cho',
     "    } else if op > 0 {\n        // the connection gets what was answered before anyone else's statement runs\n        if !servein.push(tab, eng, slot, gs, out[0..op]) {",
     "    } else if false {\n        // the connection gets what was answered before anyone else's statement runs\n        if !servein.push(tab, eng, slot, gs, out[0..op]) {"),
    ('serve: a Flush after a Describe is waited on', 'src/serve.cho',
     '                        if xi[4] == 1 {',
     '                        if false {'),
    ('serve: a connection has the statements of the last', 'src/serve.cho',
     "                            servein.forget(xis[layout.index_size() * a..layout.index_size() * a + layout.index_size()]);\n",
     ""),
    ('serve: a null bound is an empty string', 'src/serve.cho',
     '        if l == 4294967295 {\n            bound = exec.param_add(w, vals[0..0], true);',
     '        if l == 4294967295 {\n            bound = exec.param_add(w, vals[0..0], false);'),
    ('serve: a function call is not refused', 'src/serve.cho',
     '                        op = messages.fails(out, op, st, wire.refused_state(), "cancho-db: refused ", "function-call");',
     '                        op = op;'),
    ('serve: a buffer that is full is not sent before it is written again', 'src/serve.cho',
     '                                    if !servein.push(tab, eng, slot, gs, out[0..p]) {\n                                        next = 0 - 1;',
     '                                    if false {\n                                        next = 0 - 1;'),
    ('serve: types given for parameters are ignored', 'src/messages.cho',
     '    if !wire.types_known(body, se + 3, nt) {',
     '    if false {'),
    ('serve: a connection in a transaction does not have the database to itself', 'src/serve.cho',
     "                                            // (one beside the others has only its own tree, 6bv)\n                                            gs[layout.g_owner()] = slot + 1;",
     "                                            // (one beside the others has only its own tree, 6bv)\n                                            gs[layout.g_owner()] = 0;"),
    ('serve: a transaction that ended still has the database', 'src/serve.cho',
     "                                        } else if gs[layout.g_owner()] == slot + 1 {\n                                            gs[layout.g_owner()] = 0;",
     "                                        } else if gs[layout.g_owner()] == slot + 1 {\n                                            gs[layout.g_owner()] = slot + 1;"),
    ("serve: an Execute does not wait for another's transaction", 'src/serve.cho',
     "            } else if (t == 'Q' || t == 'E' && st[2] == 0) && !free && !(t == 'Q' &&",
     "            } else if t == 'Q' && !free && !(t == 'Q' &&"),
    ('serve: a connection that ends keeps the database', 'src/serve.cho',
     "    if gs[layout.g_owner()] == slot + 1 {\n        gs[layout.g_owner()] = 0;\n    }\n    if gs[layout.g_tls_on() + slot] == 1 {",
     "    if gs[layout.g_tls_on() + slot] == 1 {"),
    ('serve: a transaction may idle for ever while another waits', 'src/serve.cho',
     "                            if waiting && gs[layout.g_now()] - sts[layout.stride() * owner + 5] > gs[layout.g_idle_ms()] {",
     "                            if false {"),
    ('serve: a transaction that idles is ended with nobody waiting', 'src/serve.cho',
     "                            if waiting && gs[layout.g_now()] - sts[layout.stride() * owner + 5] > gs[layout.g_idle_ms()] {",
     "                            if gs[layout.g_now()] - sts[layout.stride() * owner + 5] > gs[layout.g_idle_ms()] {"),
    ('serve: a connection beyond the places is served', 'src/serve.cho',
     "                        } else if a >= gs[layout.g_places()] {",
     "                        } else if false {"),
    ('serve: a message too long to hold is waited for', 'src/serve.cho',
     '            } else if n > len(buf) {',
     '            } else if false {'),
    ('serve: the rest of a message too long is read as messages', 'src/serve.cho',
     '                st[4] = n - st[1];\n',
     ''),
    ('serve: a client that takes none of its answer is waited on for ever', 'src/servein.cho',
     "                if !writable(tab, slot, gs[layout.g_write_ms()]) {\n                    return false;\n                }",
     "                writable(tab, slot, gs[layout.g_write_ms()]);"),
    ('serve: a client that closed is not noticed', 'src/serve.cho',
     '            Received::End => {\n                st[16] = 1;',
     '            Received::End => {\n                st[16] = 0;'),
    ('serve: a statement that waits is not counted as waiting', 'src/serve.cho',
     '                st[7] = 1;\n',
     ''),
    ('serve: a message of length under four is read', 'src/serve.cho',
     '            if n < 5 {',
     '            if false {'),
    ('serve: a message is whole one byte early', 'src/serve.cho',
     '            } else if st[1] < n {',
     '            } else if st[1] < n - 1 {'),
    ('serve: with a key no commit is recorded', 'src/serve.cho',
     "                    if gs[layout.g_logs()] == 1 {\n                        kn = 32;\n                    }",
     ""),
    ('login: with a root key a startup is served without a password', 'src/servein.cho',
     "    } else if kind == login.kind_startup() && gs[layout.g_login()] == 1 {\n        // a login",
     "    } else if false {\n        // a login"),
    ('login: any password is right', 'src/servein.cho',
     "    if rule != login.login_ok() {\n        xi[layout.token_len()] = 0;",
     "    if false {\n        xi[layout.token_len()] = 0;"),
    ('login: a message that is no password is taken for one', 'src/servein.cho',
     "    if int_of(buf[0]) != 'p' || n < 6 || n > len(buf) {\n        push(tab, eng, slot, gs, out[0..wire.error(out, 0, true, wire.violation_state(), \"cancho-db: a password was asked for\"",
     '    if n < 6 || n > len(buf) {\n        push(tab, eng, slot, gs, out[0..wire.error(out, 0, true, wire.violation_state(), "cancho-db: a password was asked for"'),
    ('challenge: a message that is no SASL response is taken for one', 'src/servein.cho',
     "    if int_of(buf[0]) != 'p' || n < 6 || n > len(buf) {\n        push(tab, eng, slot, gs, out[0..wire.error(out, 0, true, wire.violation_state(), \"cancho-db: a SASL response was asked for\"",
     '    if n < 6 || n > len(buf) {\n        push(tab, eng, slot, gs, out[0..wire.error(out, 0, true, wire.violation_state(), "cancho-db: a SASL response was asked for"'),
    ('challenge: a broken chain is let in', 'src/login.cho', '    if len(tk) < 4 || len(sig) != 64 || !token.decode(tk, 0, 4) {\n        return login_bad_token();\n    }\n    if !token.chain_ok(tk, root) {', '    if len(tk) < 4 || len(sig) != 64 || !token.decode(tk, 0, 4) {\n        return login_bad_token();\n    }\n    if false {'),
    ('branches: any database is the branch a token is held to', 'src/servein.cho',
     "                xi[layout.token_len()] = copy(buf, 4 + at[2], at[3], ar, layout.token_at()) - layout.token_at();",
     "                xi[layout.token_len()] = copy(\"main\", 0, 4, ar, layout.token_at()) - layout.token_at();"),
    ("login: the clock is at 0 when a token's expiry is checked", 'src/servein.cho',
     "            let now = gs[layout.g_now()];\n            // the branch is the database it named",
     "            let now = 0;\n            // the branch is the database it named"),
    ('login: the token does not stay with the connection', 'src/servein.cho',
     "    xi[layout.token_len()] = tl;\n",
     "    xi[layout.token_len()] = 0;\n"),
    ('login: a statement is held against no token', 'src/serve.cho',
     "buf[5..5 + e], ar[layout.token_at()..layout.token_at() + xi[layout.token_len()]], out, op, roots, st, sq);",
     "buf[5..5 + e], ar[layout.token_at()..layout.token_at()], out, op, roots, st, sq);"),
    ('login: an Execute is held against no token', 'src/serve.cho',
     "    let tl = xi[layout.token_len()];\n",
     "    let tl = 0;\n"),
    ("login: a denial is answered as a refusal of the engine's", 'src/serve.cho',
     '            } else if said == 0 && o == drive.o_denied() {',
     '            } else if false {'),
    ('login: a record does not name its token', 'src/serve.cho',
     '                token.prefix_id(tk, token.blocks(tk), who[0..32]);\n',
     ''),
    ('login: a record has no time', 'src/serve.cho',
     "                build.put_be(who, 64, gs[layout.g_now()], 8);\n",
     ""),
    ('login: the token is not kept with the log', 'src/serve.cho',
     '                wn = facts.who_fixed() + len(tk);',
     '                wn = facts.who_fixed();'),
    ('login: the effects of a statement are not held against the token', 'src/drive.cho', '        if !permitted_read(heap, tk, e) {\n            done(hw, o_denied(), kind);\n            return root;\n        }\n', ''),
    ('login: what a statement returns is not held against the token', 'src/drive.cho',
     '                if !permitted(heap, tk, ir2[0..l2]) {',
     '                if false {'),
    ('login: a sequence is made whatever the token', 'src/drive.cho',
     '        } else if !permitted_name(tk, sql, contents(m.tb), contents(m.nb)[6 * top + 1], 2) {\n            done(hw, o_denied(), 2);\n            return root;\n        } else {\n            rc = execc.create_sequence(',
     '        } else {\n            rc = execc.create_sequence('),
    ('login: a table is truncated whatever the token', 'src/drive.cho',
     '        } else if !permitted_name(tk, sql, contents(m.tb), contents(m.nb)[6 * top + 1], 1) {',
     '        } else if false {'),
    ('login: a truncate is a definition', 'src/drive.cho',
     'contents(m.nb)[6 * top + 1], 1) {',
     'contents(m.nb)[6 * top + 1], 2) {'),
    ('login: a table is renamed whatever the token', 'src/drive.cho',
     '        } else if !permitted_name(tk, sql, contents(m.tb), contents(m.nb)[6 * top + 1], 2) || !permitted_name(tk, sql, contents(m.tb), contents(m.nb)[6 * top + 4], 2) {',
     '        } else if false {'),
    ('login: one effect allowed is enough', 'src/drive.cho',
     '                yes = allows(tk, int_of(key[0]), key[1..len(key)]);',
     '                yes = allows(tk, int_of(key[0]), key[1..len(key)]) || i > 0;'),
    ("login: a record's time is 0", 'src/facts.cho',
     'zero[0..0], chg, st, 0, zero[0..0], commit.be(who, 64, 8));',
     'zero[0..0], chg, st, 0, zero[0..0], 0);'),
    ("login: a record's principal is its token's id", 'src/facts.cho',
     'effs[0..el], who[0..32], who[32..64],',
     'effs[0..el], who[0..32], who[0..32],'),
    ('serve: a place is not freed when its connection ends', 'src/serve.cho',
     '    conns.close(tab, slot);\n    st[0] = 0;',
     '    conns.close(tab, slot);'),
    ('reclaim: the pages left behind are never looked for', 'src/serve.cho',
     "                let due = (sweep_due(gs, pg) || erasing) && gs[layout.g_sides()] == 0;",
     "                let due = erasing && gs[layout.g_sides()] == 0;"),
    ('reclaim: after one sweep there is no other until the server starts again', 'src/serve.cho',
     "    gs[layout.g_sweep_at()] = next;",
     "    gs[layout.g_sweep_at()] = next + 100000000;"),
    ('disk: a commit the page file refused is acknowledged', 'src/serve.cho',
     "                        if seq < 0 {\n                            nr = seq;\n                        } else {\n                            gs[layout.g_seq()] = seq;",
     "                        if false {\n                            nr = seq;\n                        } else {\n                            gs[layout.g_seq()] = seq;"),
    ('disk: the server goes on after the page file refused a write', 'src/serve.cho',
     "                if nr < 0 {\n                    gs[layout.g_stop()] = 7;\n                    servein.push(",
     "                if nr < 0 {\n                    gs[layout.g_stop()] = 0;\n                    servein.push("),
    ('sweep: the commit before a sweep does not say one is coming', 'src/serve.cho',
     "    if !due && gs[layout.g_raised()] == 1 {\n        return root;\n    }",
     "    if !due {\n        return root;\n    }"),
    ('revoke: a token on the list is let in', 'src/servein.cho',
     "    if rule == login.login_ok() && !standing(gs, ar[layout.token_at()..layout.token_at() + tl]) {",
     "    if rule == login.login_ok() && false {"),
    ('revoke: a token revoked since its login goes on', 'src/serve.cho',
     "            } else if t != 'X' && !servein.standing(gs, ar[layout.token_at()..layout.token_at() + xi[layout.token_len()]]) {",
     "            } else if t != 'X' && false {"),
    ('expiry: a token expired since its login goes on', 'src/serve.cho',
     "            } else if t != 'X' && t != 'a' && servein.lapsed(",
     "            } else if false && servein.lapsed("),
    ('attest: a commit is not attested once its token has expired', 'src/serve.cho',
     "            } else if t != 'X' && t != 'a' && servein.lapsed(",
     "            } else if t != 'X' && servein.lapsed("),
    ('revoke: only the whole token is looked for, not what it was made from', 'src/revoke.cho',
     '        var k = 1;\n        while k <= blocks && !found {',
     '        var k = blocks;\n        while k <= blocks && !found {'),
    ('revoke: a revocation from a time not yet come counts', 'src/revoke.cho',
     '                if same && token.cmp64(gs[ea + 8], gs[ea + 9], now / 4294967296, now % 4294967296) <= 0 {',
     '                if same {'),
    ("revoke: an entry's signature is not checked", 'src/revoke.cho',
     '            if ed25519.verify(root, msg, text[ra + 40..ra + 104]) != 1 {',
     '            if false {'),
    ('revoke: a list that does not check is an empty one', 'src/serve.cho',
     "    if n < 0 {\n        n = 0 - 1;\n    }\n    gs[layout.g_revoked()] = n;",
     "    if n < 0 {\n        n = 0;\n    }\n    gs[layout.g_revoked()] = n;"),
    ('revoke: the list is read once and not again', 'src/serve.cho',
     "    if size == gs[layout.g_revoked_size()] && size >= 0 {\n        return 0;",
     "    if gs[layout.g_revoked_size()] > 0 && size >= 0 {\n        return 0;"),
    ('asof: the pages a read of the past was built of are kept', 'src/drive.cho',
     '    pager.recycle(pg);\n    return rc;',
     '    return rc;'),
    ('erasing: the row is deleted and its past kept', 'src/drive.cho',
     '                rc = execw.erase(pg, w, exec.root_of(w), e, contents(m.sc));',
     '                rc = 0;'),
    ('erasing: the file is not swept when a row is erased', 'src/serve.cho',
     "                let due = (sweep_due(gs, pg) || erasing) && gs[layout.g_sides()] == 0;",
     "                let due = sweep_due(gs, pg) && gs[layout.g_sides()] == 0;"),
    ('erasing: the commit of an erase is made once, and the state before it kept', 'src/serve.cho',
     '                if seq >= 0 && erasing {',
     '                if seq >= 0 && erasing && false {'),
    ('erasing: an erase runs inside a transaction', 'src/serve.cho',
     '        } else if el >= 0 && session.state(st[8..16]) != session.idle() {',
     '        } else if el >= 0 && false {'),
    ('erasing: any token may erase', 'src/serve.cho',
     '        } else if el >= 0 && !drive.may_erase(tk) {',
     '        } else if el >= 0 && false {'),
    ('erasing: the erase is not told to the log', 'src/serve.cho',
     '            if drive.outcome(m) == drive.o_ok() && !drive.keep_erase(w, sub) {',
     '            if false {'),
    ('erasing: a quote in a key is written once', 'src/drive.cho',
     '                            if ch == 39 {\n                                out[at] = byte_of(39);',
     '                            if ch == 0 {\n                                out[at] = byte_of(39);'),
    ('erasing: a key of the wrong kind for the table is erased by', 'src/drive.cho',
     '                if !(text && ty == row.t_text()) && !(!text && whole) {',
     '                if false {'),
    ('erasing: an erase of a past alone is no commit', 'src/exec.cho',
     '        if int_of(said[at + 4]) == 5 && commit.be(said, at, 4) > 15',
     '        if false && commit.be(said, at, 4) > 15'),
    ('erasing: a table of two key columns is erased by its first', 'src/drive.cho',
     '            if row.key_columns(def) == 1 {\n                var c = 0;',
     '            if row.key_columns(def) >= 1 {\n                var c = 0;'),
    ('disk: a sync that failed is taken for done', 'src/pager.cho', '    match file_sync(p.file) {\n        Done::Ok(n) => {\n            return 0;\n        }\n        Done::Failed(e) => {\n            return 0 - 1;', '    match file_sync(p.file) {\n        Done::Ok(n) => {\n            return 0;\n        }\n        Done::Failed(e) => {\n            return 0;'),
    ('erasing: a page a read of the past gave back is not zeroed by the next erase', 'src/pager.cho', '            if id < fresh_max() && int_of(contents(p.born)[id]) == 1 {\n                contents(p.born)[id] = byte_of(2);', '            if id < fresh_max() && int_of(contents(p.born)[id]) == 1 {\n                contents(p.born)[id] = byte_of(0);'),
    ('erasing: a page a read of the past gave back is made free a second time', 'src/pstore.cho', '                            if int_of(mk[gl[i]]) == 2 {\n                                pager.push_free(p, gl[i]);', '                            if int_of(mk[gl[i]]) >= 2 {\n                                pager.push_free(p, gl[i]);'),
    ("merge: large values: the source's references are taken as they are", 'src/merge.cho',
     '            let dn = largex.detach(p, w, src, vs[32..ns], d);',
     '            let dn = exec.copy(vs, 32, ns - 32, d, 0);'),
    ('merge: large values: rows are the same only in the same bytes', 'src/largex.cho',
     '    if !large.any_out(a) && !large.any_out(b) {\n        return 0;\n    }',
     '    if true {\n        return 0;\n    }'),
    ('side: large values: a row is put on the branch with its references as they are', 'src/merge.cho',
     '                                    let (t1, cn) = largex.carry(p, w, mine, out, new[0..nn], carried);',
     '                                    let (t1, cn) = (out, exec.copy(new, 0, nn, carried, 0));'),
    # Bind's count (docs/m3-engine.md 6dq 1), judged by tests/engine_corr.py, which holds the server to PostgreSQL's answers
    ('bind: any count is bound', 'src/messages.cho', '    if need >= 0 && nv != need {', '    if false {'),
    ('bind: the declared types are not counted', 'src/messages.cho', '    if pc < 0 || pc >= nt {', '    if true {'),
    ("bind: an error leaves the transaction open", 'src/messages.cho', '    if st[8] == session.open_txn() {\n        st[8] = session.failed();', '    if st[8] == session.open_txn() {\n        st[8] = session.open_txn();'),
    ("bind: a named statement's declared count is not kept", 'src/messages.cho', '        xi[declared_at(k)] = m;', '        xi[declared_at(k)] = 0;'),
    ("bind: the unnamed statement's declared count is not kept", 'src/messages.cho', '        xi[declared_at(0 - 1)] = m;\n        if xi[3]', '        xi[declared_at(0 - 1)] = 0;\n        if xi[3]'),
    ('bind: a declared type is not described', 'src/wire.cho', '            oid = described(commit.be(decl, 4 * (k - 1), 4));\n        }\n        if oid == 0 {\n            oid = 25;', '            oid = 0;\n        }\n        if oid == 0 {\n            oid = 25;'),
    ("bind: a Describe counts the text's parameters", 'src/serve.cho', '    let np = messages.required(xi, which, ar[sa..sa + sl]);', '    let np = wire.param_count(ar[sa..sa + sl]);'),
    ("bind: a parenthesis first answers no rows", 'src/wire.cho', "    while s < len(text) && (cut.blank(int_of(text[s])) || int_of(text[s]) == '(') {", '    while s < len(text) && cut.blank(int_of(text[s])) {'),
    ("bind: a parenthesis first does not only read", 'src/drive.cho', "    while f < n && subq.tok_is(sql, toks, f, n, '(') {", '    while false {'),
    # temporary tables through the server (docs/m3-engine.md 6dr 1), judged by tests/engine_corr.py, which holds the server to PostgreSQL's answers
    ("sibw: another connection's temporary tables are seen", 'src/temp.cho', '        if ti[a] == ti[0] && ti[0] != 0 {\n            place = place + 1;', '        if ti[0] != 0 {\n            place = place + 1;'),
    ('sibw: an erase beside a temporary table runs', 'src/serve.cho', '                } else if el >= 0 && temp.any(w) {', '                } else if false {'),
    ("sibw: a transaction's end keeps its temporary tables", 'src/serve.cho', '                    temp.ended(w, slot, sd == 3 || sd == 5 || lost);', '                    temp.ended(w, slot, false);'),
    ("sibw: a constraint's message is not sent", 'src/serve.cho', '                        if len(cmsg.text(w, drive.code(m))) > 0 {', '                        if false {'),
    # pgJDBC's numeric parameters, setBigDecimal (docs/m3-engine.md 6ew): held to tests/engine_drivers.py, beside PostgreSQL
    ("drivers: (6ew) a numeric's blanks before it are not trimmed", 'src/numeric.cho', '    while s < z && is_ws(int_of(ar[s])) {', '    while false && is_ws(int_of(ar[s])) {'),
    ("drivers: (6ew) a numeric's minus sign is dropped", 'src/numeric.cho', "        neg = int_of(ar[i]) == '-';", '        neg = false;'),
    ("drivers: (6ew) a numeric's exponent is never negative", 'src/numeric.cho', "            eneg = int_of(ar[i]) == '-';", '            eneg = false;'),
    ("drivers: (6ew) a numeric's scale ignores its exponent", 'src/numeric.cho', '    var scale = fl - ex;', '    var scale = fl;'),
    ("drivers: (6ew) a numeric's leading zeros are kept", 'src/numeric.cho', '        if !lead || d != 0 || j == point - 1 {', '        if true {'),
    ('drivers: (6ew) a numeric zero keeps its minus sign', 'src/numeric.cho', "    if neg && nz {\n        ar[start] = byte_of('-');", "    if neg {\n        ar[start] = byte_of('-');"),
    ('drivers: (6ew) two negative numerics compare as their magnitudes', 'src/numeric.cho', '    if xneg {\n        return 0 - m;', '    if false {\n        return 0 - m;'),
    ('drivers: (6ew) magnitudes compare the wrong way', 'src/numeric.cho', '            if c < d {', '            if c > d {'),
    ("drivers: (6ew) a numeric's half rounds down", 'src/numeric.cho', "    if fl > 0 && int_of(ar[fa]) >= '5' {", "    if fl > 0 && int_of(ar[fa]) > '5' {"),
    ("drivers: (6ew) a numeric past an integer's range is not 22003", 'src/numeric.cho', '    if !row.int_fits(t, v) {', '    if false {'),
    ('drivers: (6ew) a numeric is not cast to text', 'src/numeric.cho', '    let out = from == ty() && explicit && (is_int(to) || to == 3);', '    let out = from == ty() && explicit && is_int(to);'),
    ("drivers: (6ew) a sum's carry is lost", 'src/numeric.cho', '                    carry = 1;', '                    carry = 0;'),
    ("drivers: (6ew) a difference's borrow is lost", 'src/numeric.cho', '                    carry = 0 - 1;', '                    carry = 0;'),
    ("drivers: (6ew) a sum's scale is the first's", 'src/numeric.cho', '    if yfl > scale {\n        scale = yfl;', '    if false {\n        scale = yfl;'),
    ('drivers: (6ew) a numeric minus is a plus', 'src/numeric.cho', '    if op == 9 {\n        yneg = !yneg0;', '    if false {\n        yneg = !yneg0;'),
    ('drivers: (6ew) the smaller magnitude is taken from the larger blindly', 'src/numeric.cho', '    if mag_cmp(ar, xa, xn, ya, yn) >= 0 {', '    if true {'),
    ("drivers: (6ew) a product's scale is the first's", 'src/numeric.cho', '    let scale = xfl + yfl;', '    let scale = xfl;'),
    ("drivers: (6ew) a product's carry is lost", 'src/numeric.cho', '                        d[k + 1] = d[k + 1] + d[k] / 10;', '                        d[k + 1] = d[k + 1];'),
    ('drivers: (6ew) a result keeps its leading zeros', 'src/numeric.cho', '    while top > scale && d[top] == 0 {', '    while false && d[top] == 0 {'),
    ("drivers: (6ew) a null numeric's arithmetic is computed", 'src/numeric.cho', '    if ws[x + 1] == 1 || ws[y + 1] == 1 {', '    if false {'),
    ('drivers: (6ew) minus zero is -0', 'src/numeric.cho', '    } else if !zero {', '    } else {'),
    ("drivers: (6ew) a binary numeric's weight is never negative", 'src/numeric.cho', '        weight = weight - 65536;', '        weight = 0;'),
    ("drivers: (6ew) a binary numeric's digit of 10000 is taken", 'src/numeric.cho', '            if v > 9999 {', '            if v > 10000 {'),
    ("drivers: (6ew) a binary numeric's sign is dropped", 'src/numeric.cho', '            e = put_at(d, width, scale, sign == 16384, out, oat);', '            e = put_at(d, width, scale, false, out, oat);'),
    ('drivers: (6ew) a numeric sent keeps its trailing zero groups', 'src/numeric.cho', '    while lo <= hi && group(t, ia, il, fa, fl, lo) == 0 {', '    while false && group(t, ia, il, fa, fl, lo) == 0 {'),
    ('drivers: (6ew) a numeric is sent positive', 'src/numeric.cho', '        sg = 16384;', '        sg = 0;'),
    ("drivers: (6ew) a numeric's negative weight is sent as 0", 'src/numeric.cho', '        w = w + 65536;', '        w = 0;'),
    ('drivers: (6ew) a parameter declared 1700 is not numeric', 'src/wire.cho', '        return "numeric";', '        return "text";'),
    ('drivers: (6ew) a numeric is not sent in binary', 'src/wire.cho', ' || oid == 1028 || oid == 1700;', ' || oid == 1028;'),
    ('drivers: (6ew) a binary numeric result is its text', 'src/wire.cho', '    if oid == 1700 {\n        // a `numeric`, its text sent', '    if false {\n        // a `numeric`, its text sent'),
    ('drivers: (6ew) a binary numeric parameter is refused', 'src/wire.cho', '    if oid == 1700 {\n        // (its text is at most', '    if false {\n        // (its text is at most'),
    ('drivers: (6ew) a cast to numeric in the text declares nothing', 'src/wire.cho', '    while oid < 1800 {', '    while oid < 1200 {'),
    ('drivers: (6ew) a numeric column is described as a text', 'src/answer.cho', '        return 1700;', '        return 25;'),
    ("drivers: (6ew) a numeric limit is not made a bigint", 'src/bounds.cho', '    if contents(w.ws)[b] == row.t_numeric() {\n        // a `numeric` (docs/m3-engine.md 6ew)', '    if false {\n        // a `numeric` (docs/m3-engine.md 6ew)'),
    ('drivers: (6ew) the type named numeric is not read', 'src/eval.cho', '    if name_is(e, at, n, "numeric") {', '    if false {'),
    ('drivers: (6ew) a numeric is not assigned to an integer column', 'src/eval.cho', ' || from == 17 && to == 16 || from == 30 && is_int(to);', ' || from == 17 && to == 16;'),
    ('drivers: (6ew) numerics compare as equal', 'src/eval.cho', '        return numeric.cmp(ar, ws[x + 2], ws[x + 3], ws[y + 2], ws[y + 3]);', '        return 0;'),
    ('drivers: (6ew) an IN list of integers and numerics is not numeric', 'src/eval.cho', '                } else if t == 30 && is_int(mt) || is_int(t) && mt == 30 {\n                    // integers among `numeric`s are compared', '                } else if false {\n                    // integers among `numeric`s are compared'),
    ('drivers: (6ew) a CASE of integers and numerics is not numeric', 'src/eval.cho', '                } else if t == 30 && is_int(bt) || is_int(t) && bt == 30 {', '                } else if false {'),
    ("drivers: (6ew) a numeric's minus is not computed", 'src/eval.cho', '        } else if op == 1 && ws[x] == 30 {', '        } else if false {'),
    ('drivers: (6ew) a call of a numeric is computed', 'src/eval.cho', '            if ws[top - 6 * m0] == 30 && which > 3 {', '            if false {'),
    ('drivers: (6ex) a coalesce of a numeric is refused', 'src/eval.cho', '            if ws[top - 6 * m0] == 30 && which > 3 {', '            if ws[top - 6 * m0] == 30 {'),
    ('drivers: (6ex) a least of a numeric is refused', 'src/eval.cho', '            if ws[top - 6 * m0] == 30 && which > 3 {', '            if ws[top - 6 * m0] == 30 && which > 2 {'),
    ('drivers: (6ex) a coalesce of integers and numerics is a mismatch', 'src/eval.cho', '                } else if t == 30 && is_int(mt) || is_int(t) && mt == 30 {\n                    // integers among `numeric`s are `numeric`s, as in a CASE', '                } else if false {\n                    // integers among `numeric`s are `numeric`s, as in a CASE'),
    ('drivers: (6ex) a coalesce of a numeric then an integer is a mismatch', 'src/eval.cho', '                } else if t == 30 && is_int(mt) || is_int(t) && mt == 30 {\n                    // integers among `numeric`s are `numeric`s, as in a CASE', '                } else if is_int(t) && mt == 30 {\n                    // integers among `numeric`s are `numeric`s, as in a CASE'),
    ('drivers: (6ex) the type an = compares is not kept', 'src/eval.cho', '            ws[out + 3] = t;\n        } else if op == 6', '            ws[out + 3] = 0;\n        } else if op == 6'),
    ('drivers: (6ex) a NULLIF of an integer and a numeric is an integer', 'src/eval.cho', '        if (t == 0 || is_int(t) && ws[top + 3] == 30) && calls.nullif_at(e, p) {', '        if t == 0 && calls.nullif_at(e, p) {'),
    ('drivers: (6ex) a NULLIF of no type first is a text', 'src/eval.cho', '        if (t == 0 || is_int(t) && ws[top + 3] == 30) && calls.nullif_at(e, p) {', '        if is_int(t) && ws[top + 3] == 30 && calls.nullif_at(e, p) {'),
    ('drivers: (6ex) any CASE is a NULLIF', 'src/eval.cho', '        if (t == 0 || is_int(t) && ws[top + 3] == 30) && calls.nullif_at(e, p) {', '        if t == 0 || is_int(t) && ws[top + 3] == 30 {'),
    ("drivers: (6ex) NULLIF's null is a cast", 'src/eval.cho', '        if name_is(e, p + 3, nl, "nullif") {', '        if false {'),
    ('drivers: (6ex) a NULLIF is no CASE of its kind', 'src/calls.cho', '    if at + 6 > len(e) || int_of(e[at]) != 9 {', '    if true {'),
    ('drivers: (6ex) a CASE whose THEN is any cast is a NULLIF', 'src/calls.cho', '&& name_is(e, p + 3, commit.be(e, p + 1, 2), "nullif");', '&& true;'),
    ('drivers: (6ex) a CASE whose THEN is anything is a NULLIF', 'src/calls.cho', '    return p + 9 <= len(e) && int_of(e[p]) == 10 && name_is', '    return p + 9 <= len(e) && name_is'),
    ('drivers: (6ex) a parameter of no type is a text to the rule', 'src/otype.cho', '            } else if tag == 2 || tag == 1 && (int_of(e[q + 1]) == 0 || int_of(e[q + 1]) == 2) {', '            } else if tag == 1 && (int_of(e[q + 1]) == 0 || int_of(e[q + 1]) == 2) {'),
    ('drivers: (6ex) a null is a text to the rule', 'src/otype.cho', '            } else if tag == 2 || tag == 1 && (int_of(e[q + 1]) == 0 || int_of(e[q + 1]) == 2) {', '            } else if tag == 2 || tag == 1 && int_of(e[q + 1]) == 2 {'),
    ('drivers: (6ex) a string is a text to the rule', 'src/otype.cho', '            } else if tag == 2 || tag == 1 && (int_of(e[q + 1]) == 0 || int_of(e[q + 1]) == 2) {', '            } else if tag == 2 || tag == 1 && int_of(e[q + 1]) == 0 {'),
    ('drivers: (6ex) a varchar parameter is a text to the rule', 'src/otype.cho', '            } else if tag == 10 && row.varchar_param(e, q) {\n                k = 2;', '            } else if false {\n                k = 2;'),
    ('drivers: (6ex) a call of the three is a text to the rule', 'src/otype.cho', '                k = first_typed(st, sp, ops, 1, 0);', '                k = 1;'),
    ('drivers: (6ex) only the first argument of the three is read', 'src/otype.cho', '                k = first_typed(st, sp, ops, 1, 0);', '                k = first_typed(st, sp, 1, 1, 0);'),
    ("drivers: (6ex) a NULLIF is of its first argument's type", 'src/otype.cho', '            } else if tag == 9 && !calls.nullif_at(e, q) {', '            } else if tag == 9 {'),
    ('drivers: (6ex) the ELSE is not first', 'src/otype.cho', '                    k = st[sp - ops];', '                    k = 0;'),
    ('drivers: (6ex) the results come before the ELSE', 'src/otype.cho', '                if k == 0 {\n                    k = first_typed(st, sp, ops', '                if true {\n                    k = first_typed(st, sp, ops'),
    ('drivers: (6ex) the conditions of a CASE are read', 'src/otype.cho', 'k = first_typed(st, sp, ops, 2, 1);', 'k = first_typed(st, sp, ops, 1, 0);'),
    ('drivers: (6ex) arguments of no type make none', 'src/otype.cho', '            if k == 0 && (tag == 4 || tag == 9) {', '            if false {'),
    ('drivers: (6ex) the first argument with a type is the last', 'src/otype.cho', '        if k != 0 {\n            return k;', '        if false {\n            return k;'),
    ('drivers: (6ex) a varchar item is no varchar', 'src/otype.cho', '    if at >= 0 && at < len(e) && strings(e, at) == 2 {', '    if at >= 0 && at < len(e) && strings(e, at) == 3 {'),
    ('drivers: (6ex) a simple CASE of no type is not made a text', 'src/lower.cho', '                if r >= 0 && (xk == parse.n_str() || xk == parse.n_param() || xk == parse.n_null()) {', '                if false {'),
    ("drivers: (6ex) NULLIF's null is not marked", 'src/lower.cho', '            r = w8(out, sc, 10);\n            if r >= 0 {\n                r = wname_lit(out, sc, "nullif");\n            }\n            if r >= 0 {\n                r = w8(out, sc, 1);\n            }', '            r = w8(out, sc, 1);'),
    ('drivers: (6ey) no error at Parse for a parameter of no type', 'src/pparts.cho', '            if s[0] >= 2 {\n                out[0] = s[0];', '            if false {\n                out[0] = s[0];'),
    ('drivers: (6ey) a text in doubt is not written', 'src/pparts.cho', '                        if s[10 + k] == 3 {\n                            flag = 0;', '                        if false {\n                            flag = 0;'),
    ('drivers: (6ey) an inferred type is not written', 'src/pparts.cho', '                        build.put_be(tys, 4 * (k - 1), pinfer.oid_of(s[10 + k]) + flag, 4);', '                        build.put_be(tys, 4 * (k - 1), flag, 4);'),
    ('drivers: (6ey) a comparison types its parameter text', 'src/pinfer.cho', '    } else if comparable(t) {\n        coerce(s, k, t);\n    } else {\n        give_up(s);\n    }\n    return 0;\n}', '    } else if comparable(t) {\n        coerce(s, k, 3);\n    } else {\n        give_up(s);\n    }\n    return 0;\n}'),
    ('drivers: (6ey) a use left unknown is 42P18', 'src/pinfer.cho', '            s[0] = 4;', '            s[0] = 2;'),
    ('drivers: (6ey) a parameter no use types is typed', 'src/pinfer.cho', '        if s[10 + k] == 0 {\n            s[0] = 2;', '        if false {\n            s[0] = 2;'),
    ("drivers: (6ey) an error after one PostgreSQL's Parse may raise is said", 'src/pparts.cho', '    if s[6] != 0 && s[0] >= 2 {\n        s[0] = 1;', '    if false {\n        s[0] = 1;'),
    ('drivers: (6ey) a cast of more words is the type of its first', 'src/pparts.cho', 'parse.kw(sql, toks, i + 3, nt, "with") || ', ''),
    # parameters of no type in the parts of a statement and beside aggregates (docs/m3-engine.md 6ez): held to tests/engine_drivers.py, beside PostgreSQL
    ('drivers: (6ez) the left side of a UNION is not typed', 'src/pparts.cho', '    pinfer.coerce(s, lk, t);\n', ''),
    ('drivers: (6ez) the right side of a UNION is not typed', 'src/pparts.cho', '    pinfer.coerce(s, rk, t);\n', ''),
    ('drivers: (6ez) two sides of no type are an integer', 'src/pparts.cho', '    } else if lt <= 0 && rt <= 0 && lt != 0 - 1 && rt != 0 - 1 {\n        t = 3;', '    } else if lt <= 0 && rt <= 0 && lt != 0 - 1 && rt != 0 - 1 {\n        t = 5;'),
    ("drivers: (6ez) a UNION's LIMIT is an integer", 'src/pparts.cho', '                pinfer.coerce(s, v, 1);', '                pinfer.coerce(s, v, 5);'),
    ("drivers: (6ez) a UNION's SELECTs make their items text", 'src/pparts.cho', '            analyze(p, w, sub, root, sl, out[0..n], s, false);', '            analyze(p, w, sub, root, sl, out[0..n], s, true);'),
    ('drivers: (6ez) INTERSECT is read as a UNION', 'src/pparts.cho', '            if !parse.kw(sql, tk, j, nt, "union") {', '            if false {'),
    ('drivers: (6ez) an EXISTS is a scalar subquery', 'src/pparts.cho', '        return k_exists();', '        return k_scalar();'),
    ('drivers: (6ez) a correlated subquery is not followed beside its statement', 'src/pparts.cho', '                if s[0] == 1 && (kind == k_scalar() || kind == k_exists()) && unread(', '                if false && (kind == k_scalar() || kind == k_exists()) && unread('),
    ("drivers: (6ez) a correlated subquery's statement's tables are put after its FROM's as a FROM", 'src/pparts.cho', '    if had {\n        o = subq.put_text(out, o, " , ");', '    if false {\n        o = subq.put_text(out, o, " , ");'),
    ('drivers: (6ez) a parameter in two parts is followed', 'src/pparts.cho', '                if pof[v] >= 0 && pof[v] != cur {', '                if false {'),
    ("drivers: (6ez) a subquery's type is an integer", 'src/pparts.cho', '                if s[0] == 0 && s[399] >= 1 {\n                    pt[10 * i + 6] = s[700];', '                if s[0] == 0 && s[399] >= 1 {\n                    pt[10 * i + 6] = 5;'),
    ('drivers: (6ez) a count is an integer', 'src/pinfer.cho', '    if name_is(e, at, n, "count") && ops == 1 {\n        return 1;', '    if name_is(e, at, n, "count") && ops == 1 {\n        return 5;'),
    ("drivers: (6ez) a sum of integers is an integer", 'src/pinfer.cho', '        if a == 5 || a == 6 {\n            return 1;', '        if a == 5 || a == 6 {\n            return 5;'),
    ('drivers: (6ez) a max is a text', 'src/pinfer.cho', '&& followed(a) > 0 {\n        return a;', '&& followed(a) > 0 {\n        return 3;'),
    ("drivers: (6ez) an aggregate's DISTINCT is a type not followed", 'src/pinfer.cho', '        return 0 - 5;', '        return 0 - 1;'),
    ("drivers: (6ez) a UNION's LIMIT is written", 'src/pparts.cho', '            s[200 + v] = s[200 + v] + 1;\n            pinfer.doubt(s);', '            s[200 + v] = s[200 + v] + 1;'),
    ('drivers: (6ez) a grouping PostgreSQL refuses is not in doubt', 'src/pinfer.cho', '            if !ok {\n                doubt(s);', '            if false {\n                doubt(s);'),
    ('drivers: (6ez) a column outside an aggregate and the keys is grouped', 'src/pgroup.cho', '        } else if int_of(e[q]) == 0 {\n            return false;', '        } else if false {\n            return false;'),
    ('drivers: (6ez) a key that numbers an item is not the item', 'src/pgroup.cho', '        if k > 0 {\n            at = nth(e, items_at, ni, k, 0);', '        if false {\n            at = nth(e, items_at, ni, k, 0);'),
    ('drivers: (6ez) an aggregate beside a null is never answered', 'src/execs.cho', ' && has_call(e, at, end) && !aggd.quiet(e, at, end);', ' && has_call(e, at, end);'),
    ('drivers: (6ez) an aggregate of a column can raise', 'src/aggd.cho', '            if ops != 1 || arg >= to || int_of(e[arg]) != 6 && int_of(e[arg]) != 0 {', '            if ops != 1 || arg >= to || int_of(e[arg]) != 6 {'),
    ('drivers: (6ey) the Bind reads no value', 'src/messages.cho', '            let v = pgin.verdict(ar[va..va + l], oid);', '            let v = 0;'),
    ('drivers: (6ey) a value out of range is one of no syntax', 'src/messages.cho', '        if verdict == 1 {', '        if verdict != 0 {'),
    ('drivers: (6ey) the Bind reads past a type it does not follow', 'src/messages.cho', '            if !pgin.reads(oid) {\n                k = nv;', '            if false {\n                k = nv;'),
    ("drivers: (6ey) an integer's top is one more", 'src/pgin.cho', '        return 2147483647;', '        return 2147483648;'),
    ('drivers: (6ey) any text is a boolean', 'src/pgin.cho', '    if oid == 16 && !boolean(v) {', '    if false {'),
    ('drivers: (6ey) a parameter of no type is described text', 'src/serve.cho', ' && wire.untyped(ar[sa..sa + sl], np, decl) && ', ' && false && '),
    ('drivers: (6ey) two types deduced is no type', 'src/serve.cho', '            if got[0] == 3 {', '            if got[0] == 0 {'),
    ('drivers: (6ey) a type written in doubt is not described', 'src/wire.cho', '    if oid >= unread() {\n        oid = oid - unread();', '    if false {\n        oid = oid - unread();'),
    ('drivers: (6ew) a numeric is not concatenated', 'src/eval.cho', ' || ty == 16 || ty == 30;', ' || ty == 16;'),
    ('drivers: (6ew) an aggregate of a numeric is computed', 'src/execs.cho', '            } else if contents(w.ws)[b] == row.t_numeric() && (kind != 1 || apart) {', '            } else if false {'),
    ('drivers: (6ew) a numeric key of a select is taken', 'src/execs.cho', '    otype.keys(w, distinct, 0);\n    if otype.numeric_keys(w, distinct) < 0 {', '    otype.keys(w, distinct, 0);\n    if false {'),
    ('drivers: (6ew) a numeric key of a grouped select is taken', 'src/execs.cho', '    otype.keys(w, distinct, ng);\n    if otype.numeric_keys(w, distinct) < 0 {', '    otype.keys(w, distinct, ng);\n    if false {'),
    ('drivers: (6ew) a numeric item is not made text', 'src/execs.cho', '                        if contents(w.ws)[b] == row.t_numeric() && k < ni {', '                        if false {'),
    ('drivers: (6ew) a grouped numeric item is not made text', 'src/execs.cho', '            if contents(w.ws)[b] == row.t_numeric() && k < w.nitems {', '            if false {'),
    ('drivers: (6ew) a count of a numeric reads it', 'src/execs.cho', '                            if k >= ng && contents(w.pos)[exec.p_agg() + 8 * (k - ng) + 2] == 1 && contents(w.ws)[b] == row.t_numeric() {', '                            if false {'),
    ('drivers: (6ew) a distinct numeric is taken', 'src/otype.cho', '        if distinct && contents(w.pos)[exec.p_itype() + i] == row.t_numeric() {', '        if false {'),
    ('drivers: (6ew) an order by a numeric is taken', 'src/otype.cho', '        if slot < w.nitems && contents(w.pos)[exec.p_itype() + slot] == row.t_numeric() {', '        if false {'),
    ('drivers: (6ew) a distinct numeric with no table is taken', 'src/execd.cho', '                // a `numeric` answered as its text (docs/m3-engine.md 6ew)\n                if nodes[6 * top + 1] != 0 {', '                // a `numeric` answered as its text (docs/m3-engine.md 6ew)\n                if false {'),
    ('drivers: (6ew) a numeric with no table is not made text', 'src/execd.cho', '            if contents(w.ws)[b] == row.t_numeric() {\n                // a `numeric` answered as its text', '            if false {\n                // a `numeric` answered as its text'),
    ('drivers: (6ew) a numeric reaches a row', 'src/exec.cho', '    if ty == row.t_interval() || ty == row.t_numeric() {', '    if ty == row.t_interval() {'),
    ('drivers: (6ew) a union of a numeric is answered', 'src/drive.cho', '                                if types[c] == row.t_interval() || row.is_json(types[c]) || types[c] == row.t_numeric() {', '                                if types[c] == row.t_interval() || row.is_json(types[c]) {'),
    # (6fg) the server as `enginerun.run`, which a program's `main` gives its capabilities, seeds and two handles
    ('narrow: a REVOKEDFILE named is not read', 'src/enginerun.cho', '                                file_close(revoked);\n                                revoked = lf;', '                                file_close(lf);'),
    ('narrow: a REVOKEDFILE that cannot be opened is served without', 'src/enginerun.cho', '                            Opened::Failed(e) => {\n                                listed = false;', '                            Opened::Failed(e) => {\n                                listed = true;'),
    ("tls: (6fg) the certificate's directory is not the one given", 'src/enginerun.cho', '                                    dir_close(dir);\n                                    dir = dh;', '                                    dir_close(dh);'),
    ('narrow: a page file that is not a database is not status 5', 'src/enginerun.cho', '                                                                status = 5;\n', '                                                                status = 3;\n'),
]


# The export tool (docs/m3-engine.md 6av): judged by tests/engine_log.py with the mutant as the tool; those of the race, by tests/engine_wire.py.
EXPORT = [
    ('export: branches: only the commits of main are written', 'proxy/logexport.cho', '                status = own_records(pg, w, roots[s], lo, hi, s, rec);', '                status = 0;'),
    ('export: attest: the attestations are under another magic', 'proxy/logexport.cho', '        put_str(io, "CHODBAT1");', '        put_str(io, "CHODBAT0");'),
    ('export: merge: a record is written before its parents', 'proxy/logexport.cho', '                            ready = known(rec,', '                            ready = true || known(rec,'),
    ('export: merge: a parent is looked for only as the slot s last', 'proxy/logexport.cho', '    var i = n - 1;\n    while i >= 0 {\n        if exec.same(x, at, 32, ids, 32 * i, 32) {', '    var i = 0 - 1;\n    while i >= 0 {\n        if exec.same(x, at, 32, ids, 32 * i, 32) {'),
    ('export: branches: a branch with no commit of its own has those of its fork point', 'proxy/logexport.cho', '        if !(commit.be(contents(w.cur), 0, 8) == fseq && exec.same(contents(w.cur), 8, 32, fid, 0, 32)) {', '        if true {'),
    ('export: branches: only the tokens and statements of main are written', 'proxy/logexport.cho', '            status = put_kept_items(io, pg, w, roots[s], kind);', '            status = 0;'),
    ("export: the anchor's id is the first commit's", 'proxy/logexport.cho',
     '    exec.copy(contents(w.cur), 8, 32, ident, 0);\n    return commit.be(contents(w.cur), 0, 8) + 1;',
     '    exec.copy(contents(w.cur), 40, 32, ident, 0);\n    return commit.be(contents(w.cur), 0, 8) + 1;'),
    ('export: `log N` is the whole log', 'proxy/logexport.cho',
     'status = put_log(io, pg, w, root, from, stop, rec);',
     'status = put_log(io, pg, w, root, from, n, rec);'),
    ('export: `facts N` is every fact', 'proxy/logexport.cho',
     'status = put_facts(io, pg, w, root, from, stop, rec);',
     'status = put_facts(io, pg, w, root, from, n, rec);'),
    ('export: one commit more than there are is not behind', 'proxy/logexport.cho',
     'if status == 0 && upto > n {',
     'if status == 0 && upto > n + 1 {'),
    ('export: the rows now are given for an earlier head', 'proxy/logexport.cho',
     'if upto >= 0 && upto != n {',
     'if upto >= 0 && upto > n {'),
    ('export: beside: a copy has no superblocks of the moment it began', 'proxy/logexport.cho', '                put_raw(io, first, 4096 * (id - 1), 4096 * id);\n            } else if id == 1 || id == 2 {', '                put_raw(io, buf, 0, 4096);\n            } else if id == 1 || id == 2 {'),
    ('export: beside: a copy has the superblock of the state before too', 'proxy/logexport.cho', '            if id == 1 + seq % 2 {', '            if id == 1 || id == 2 {'),
    ('export: beside: a copy stops before the end of the file', 'proxy/logexport.cho', '                } else if n == 0 && id > 2 {', '                } else if n == 0 && id > 2 || id > 1000 {'),
    ('export: beside: a copy is given though a sweep was announced while it was read', 'proxy/logexport.cho', '                                    if sweeps_now(hh, fsr, arg(g, 1), contents(rw)) != swept {', '                                    if !paging && sweeps_now(hh, fsr, arg(g, 1), contents(rw)) != swept {'),
    ('export: beside: a commit made meanwhile is not noticed', 'proxy/logexport.cho',
     'if sweeps_now(hh, fsr, arg(g, 1), contents(rw)) != swept {',
     'if sweeps_now(hh, fsr, arg(g, 1), contents(rw)) < 0 {'),
    ("export: every fact is under the first commit's id", 'proxy/logexport.cho',
     '                if seq != of {',
     '                if of < 0 {'),
    ("export: a fact's hashes are left out", 'proxy/logexport.cho',
     'if int_of(fv[33 * side]) == 1 {',
     'if int_of(fv[33 * side]) == 2 {'),
    ('export: the statements are given for the tokens', 'proxy/logexport.cho',
     'status = put_kept_all(io, pg, w, roots, 7);',
     'status = put_kept_all(io, pg, w, roots, 8);'),
    ('export: tables late in the alphabet are not dumped', 'proxy/logexport.cho',
     'if int_of(at[4]) > 12 {',
     "if int_of(at[4]) > 12 && int_of(at[4]) < 'n' {"),
    ('export: a check of the catalog is dumped as a table', 'proxy/logexport.cho',
     'if int_of(at[4]) > 12 {',
     'if int_of(at[4]) > 4 {'),
    ('export: a file with no log exports an empty one', 'proxy/logexport.cho',
     'status = no_log();',
     'status = 0;'),
    ('export: a count that is not a number is no count', 'proxy/logexport.cho',
     'good = upto >= 0;',
     'good = true;'),
    ('export: a count of 13 digits is read', 'proxy/logexport.cho',
     'len(text) > 12',
     'len(text) > 13'),
    ("export: a row's two salts are the same one", 'proxy/logexport.cho',
     'put_hex(io, contents(w.cur), 16, 32);',
     'put_hex(io, contents(w.cur), 0, 16);'),
    ('export: a refusal ends with status 0', 'proxy/logexport.cho',
     '            } else if status != usage() {\n                status = 1;',
     '            } else if status != usage() {\n                status = 0;'),
    ('export: a damaged record ends the log quietly', 'proxy/logexport.cho',
     '                        status = damaged();\n                    } else {\n                        var k = 0;',
     '                        total = done;\n                        lo[s] = hi[s];\n                    } else {\n                        var k = 0;'),
    ('export: a page file that is not one is an empty database', 'proxy/logexport.cho',
     '} else if seq < 0 {\n                                            status = damaged();',
     '} else if seq < 0 {\n                                            status = 0;'),
    ('export: the anchor counts one commit too few', 'proxy/logexport.cho',
     '    return commit.be(contents(w.cur), 0, 8) + 1;\n}',
     '    return commit.be(contents(w.cur), 0, 8);\n}'),
    ('export: a part of the log begins at the first commit', 'proxy/logexport.cho',
     '    var seq = from;\n    while seq < upto {',
     '    var seq = 0;\n    while seq < upto {'),
    ('export: a part of the log has the header again', 'proxy/logexport.cho',
     '    if from == 0 {\n        put_raw(io, rec, 0, n);',
     '    if from >= 0 {\n        put_raw(io, rec, 0, n);'),
    ('export: a part of the facts begins at the first commit', 'proxy/logexport.cho',
     '        if from > 0 {\n            // the first fact of commit `from` or after',
     '        if false {\n            // the first fact of commit `from` or after'),
    ('export: a line of the store is numbered in its commit alone', 'proxy/logexport.cho',
     'put_int(io, seq * line_space() + line);',
     'put_int(io, line);'),
    ('export: a part may begin after its end', 'proxy/logexport.cho',
     '        if status == 0 && from > stop {',
     '        if status == 0 && from > stop + 1 {'),
    ('export: before the floor is written as if it were there', 'proxy/logexport.cho',
     '        if status == 0 && ranged && from < kept && from < stop {',
     '        if false {'),
    ('export: the floor is said to be none', 'proxy/logexport.cho',
     '            put_int(io, kept);',
     '            put_int(io, 0);'),
    ('export: the statements of a range are those from the first commit', 'proxy/logexport.cho',
     '        var seq = from;\n        while seq < upto && status == 0 {',
     '        var seq = 0;\n        while seq < upto && status == 0 {'),
    ('export: the statements of a range are the whole store', 'proxy/logexport.cho',
     '        } else if same(what, "stmts") && upto >= 0 {',
     '        } else if false {'),
]


# The sidecar (proxy/sidecar.cho, docs/m3-engine.md 6de): each mutant is a sidecar of its own, held to tests/engine_attest.py.
SIDECAR = [
    ('sidecar: the log key signature is not checked', 'proxy/sidecar.cho', '    if ed25519.verify(meta[64..96], id, rec[4 + n..4 + n + 64]) != 1 {', '    if false {'),
    ('sidecar: another token is attested', 'proxy/sidecar.cho', '            if !same(enc, out[commit.f_token_at()], mine, 0, 32) {', '            if false {'),
    ('sidecar: another branch is attested', 'proxy/sidecar.cho', '            } else if bl != ps[7] || !same(enc, bat + 2, meta, 0, bl) {', '            } else if false {'),
    ('sidecar: any time is attested', 'proxy/sidecar.cho', '            } else if when - now > 30000 || now - when > 30000 {', '            } else if false {'),
    ('sidecar: a seq not after the last is attested', 'proxy/sidecar.cho', '            } else if seq <= ps[6] {', '            } else if false {'),
    ('sidecar: more statements than were sent are attested', 'proxy/sidecar.cho', '            } else if out[commit.f_stmts_n()] > ps[5] {', '            } else if false {'),
    ('sidecar: an effect the token does not allow is attested', 'proxy/sidecar.cho', '            } else if token.effect_denied(tk, enc, out[commit.f_effects_at()], out[commit.f_effects_n()]) {', '            } else if false {'),
    ('sidecar: the statements are not counted again after an attestation', 'proxy/sidecar.cho', '                ps[6] = seq;\n                ps[5] = 0;', '                ps[6] = seq;'),
    ('sidecar: a Query counts no statement', 'proxy/sidecar.cho', '            ps[5] = ps[5] + statements(bb[db + 5..db + n]);', '            ps[5] = ps[5] + 0;'),
    ('sidecar: an Execute counts no statement', 'proxy/sidecar.cho', '        } else if t == \'E\' {\n            ps[5] = ps[5] + 1;', '        } else if t == \'E\' {\n            ps[5] = ps[5] + 0;'),
    ('sidecar: the attestation is sent to the driver, not the server', 'proxy/sidecar.cho', '            ok = send(tab, ps[2], a);', '            ok = send(tab, ps[1], a);'),
    ('sidecar: the login signs another database', 'proxy/sidecar.cho', '                e = copy(bb, mb, ps[7], msg, e);', '                e = e + 0;'),
]


def run_sidecar(cancho):
    """Each mutant is a sidecar of its own, held to tests/engine_attest.py (SIDECAR names it)."""
    only = os.environ.get("MUTANT_ONLY")
    table = [m for m in SIDECAR if not only or only in m[0]]
    survivors = []
    for label, rel, old, new in table:
        with tempfile.TemporaryDirectory() as tmp:
            work = Path(tmp)
            text = (ROOT / rel).read_text()
            if text.count(old) != 1:
                print("STALE  %-48s original text occurs %d times" % (label, text.count(old)), flush=True)
                survivors.append(label)
                continue
            (work / "sidecar.cho").write_text(text.replace(old, new))
            exe = work / "sidecar"
            b = subprocess.run([cancho, "build", "--std", str(work / "sidecar.cho")] + [str(ROOT / "src" / x) for x in ("commit.cho", "build.cho", "login.cho", "cut.cho")] + token_package() + ["-o", str(exe)],
                               capture_output=True, text=True)
            if b.returncode != 0:
                print("BROKEN %-48s does not build: %s" % (label, (b.stdout + b.stderr).strip()[:160]), flush=True)
                survivors.append(label)
                continue
            try:
                r = subprocess.run([sys.executable, str(ROOT / "tests/engine_attest.py"), str(ROOT / "build/engine"), str(ROOT / "build/enginecheck")], capture_output=True, text=True,
                                   timeout=900, env=dict(os.environ, SIDECAR=str(exe)))
                rc, out = r.returncode, r.stdout + r.stderr
            except subprocess.TimeoutExpired:
                rc, out = 1, "FAIL timed out"
            if rc != 0:
                first = [l for l in out.splitlines() if l.startswith("FAIL")] or [l for l in out.splitlines() if l.strip()][-1:]
                print("killed   %-46s %s" % (label, (first[0] if first else "a crash")[:90]), flush=True)
            else:
                print("SURVIVED %-46s the test accepts what it attested" % label, flush=True)
                survivors.append(label)
    print("%d mutants, %d not killed" % (len(table), len(survivors)))
    return 1 if survivors else 0


# The keys tool (proxy/keys.cho, docs/m3-engine.md 6dv): each mutant is a tool of its own, held to tests/engine_keys.py (KEYS names it).
# The narrowed server (docs/m3-engine.md 6fg): each mutant is proxy/enginenarrow.cho built with the engine's sources, held to tests/engine_narrow.py, one at a
# time (its port is fixed).
NARROW = [
    ('narrow: a port that is not 6079 is let through, to the trap', 'proxy/enginenarrow.cho', '        if arg_count(g) >= 3 && !is_port(arg(g, 2)) {', '        if false {'),
    ('narrow: a port of more digits that begins 6079 is 6079', 'proxy/enginenarrow.cho', '    if len(word) != len(want) {\n        return false;\n    }\n', ''),
    ('narrow: a port differs only in its last digit', 'proxy/enginenarrow.cho', '    while i < len(want) {', '    while i < len(want) - 1 {'),
    ('narrow: a missing directory is said without its tag', 'proxy/enginenarrow.cho', 'refused narrowed-directory: ', 'cannot start: '),
    ('narrow: a missing directory is status 0', 'proxy/enginenarrow.cho', '                status = 3;\n                borrow null as &nl in {', '                status = 0;\n                borrow null as &nl in {'),
    ('narrow: no seed is drawn', 'proxy/enginenarrow.cho', '                    if enginerun.random(rr, seeds) {\n                        got = 1;', '                    if enginerun.random(rr, seeds) {\n                        got = 0;'),
]


def run_narrow(cancho):
    """Each mutant is a narrowed server of its own, held to tests/engine_narrow.py; one at a time, since the server's port is fixed."""
    only = os.environ.get("MUTANT_ONLY")
    table = [m for m in NARROW if not only or only in m[0]]
    survivors = []
    for label, rel, old, new in table:
        with tempfile.TemporaryDirectory() as tmp:
            work = Path(tmp)
            text = (ROOT / rel).read_text()
            if text.count(old) != 1:
                print("STALE  %-48s original text occurs %d times" % (label, text.count(old)), flush=True)
                survivors.append(label)
                continue
            (work / "enginenarrow.cho").write_text(text.replace(old, new))
            exe = work / "enginenarrow"
            b = subprocess.run([cancho, "build", "--std", str(work / "enginenarrow.cho")] + [str(ROOT / s) for s in engine_sources()[1:]] + tls_package(cancho) + token_package() + ["-o", str(exe)],
                               capture_output=True, text=True)
            if b.returncode != 0:
                print("BROKEN %-48s does not build: %s" % (label, (b.stdout + b.stderr).strip()[:160]), flush=True)
                survivors.append(label)
                continue
            try:
                r = subprocess.run([sys.executable, str(ROOT / "tests/engine_narrow.py"), str(exe), str(ROOT / "build/enginecheck")], capture_output=True, text=True, timeout=600)
                rc, out = r.returncode, r.stdout + r.stderr
            except subprocess.TimeoutExpired:
                rc, out = 1, "FAIL timed out"
            if rc != 0:
                first = [l for l in out.splitlines() if l.startswith("FAIL")] or [l for l in out.splitlines() if l.strip()][-1:]
                print("killed   %-46s %s" % (label, (first[0] if first else "a crash")[:90]), flush=True)
            else:
                print("SURVIVED %-46s the test accepts it" % label, flush=True)
                survivors.append(label)
    print("%d mutants, %d not killed" % (len(table), len(survivors)))
    return 1 if survivors else 0


KEYS = [
    ('keys: the private key is made with the mode of any file', 'proxy/keys.cho',
     'let made = make_file(fs, private, 384, text);',
     'let made = make_file(fs, private, 420, text);'),
    ('keys: the public key file holds the seed', 'proxy/keys.cho',
     '                hex_into(pk, text, 0);',
     '                hex_into(seed, text, 0);'),
    ('keys: a root is made over files that are there', 'proxy/keys.cho',
     'if mode_of(fs, private) != 0 - 3 || mode_of(fs, public) != 0 - 3 {',
     'if false {'),
    ('keys: a root is made from no randomness', 'proxy/keys.cho',
     '        if !random(fs, seed) {\n            status = refuse(io, "keys-no-random", "/dev/urandom gave no 32 bytes");\n        } else {\n            ed25519.public_key_from_seed(seed, pk);\n            hex_into(seed, text, 0);',
     '        if false {\n            status = refuse(io, "keys-no-random", "/dev/urandom gave no 32 bytes");\n        } else {\n            ed25519.public_key_from_seed(seed, pk);\n            hex_into(seed, text, 0);'),
    ("keys: a token's last key is made from no randomness", 'proxy/keys.cho',
     '        if !random(fs, seed) {\n            status = refuse(io, "keys-no-random", "/dev/urandom gave no 32 bytes");\n        } else {\n            ed25519.public_key_from_seed(seed, pk);\n            var w = 4;',
     '        if false {\n            status = refuse(io, "keys-no-random", "/dev/urandom gave no 32 bytes");\n        } else {\n            ed25519.public_key_from_seed(seed, pk);\n            var w = 4;'),
    ('keys: the mode of a key is not read', 'proxy/keys.cho',
     '    if bits % 64 != 0 {',
     '    if false {'),
    ('keys: a key the group may read is taken', 'proxy/keys.cho',
     '    if bits % 64 != 0 {',
     '    if bits % 32 != 0 {'),
    ('keys: an errno is not kept for the mode', 'proxy/keys.cho',
     '                        bits = 0 - 1 - e;',
     '                        bits = 0 - 1;'),
    ('keys: a key file of 65 bytes need not end in a newline', 'proxy/keys.cho',
     '    if n == 65 && int_of(text[64]) == 10 {',
     '    if n == 65 {'),
    ('keys: a key need not be hexadecimal', 'proxy/keys.cho',
     '        if hi < 0 || lo < 0 {\n            return false;',
     '        if false {\n            return false;'),
    ('keys: a key is written in upper case', 'proxy/keys.cho',
     "    return 'a' + v - 10;",
     "    return 'A' + v - 10;"),
    ('keys: the block is signed without its domain', 'proxy/keys.cho',
     'var m = copy("cancho-db/token-block/v1", msg, 0);',
     'var m = copy("cancho-db/token-block/v2", msg, 0);'),
    ('keys: the block is signed without the zero byte', 'proxy/keys.cho',
     '        m = copy(out[at..w], msg, m + 1);',
     '        m = copy(out[at..w], msg, m);'),
    ('keys: the password carries the signer, not the last key', 'proxy/keys.cho',
     '            w = copy(seed, tk, w);',
     '            w = copy(signer, tk, w);'),
    ('keys: no expiry is written as another time', 'proxy/keys.cho',
     '            out[w + i] = byte_of(255);',
     '            out[w + i] = byte_of(254);'),
    ('keys: an expiry is four bytes', 'proxy/keys.cho',
     '        w = build.put_be(out, w, expiry, 8);',
     '        w = build.put_be(out, w, expiry, 4);'),
    ('keys: the principal is not written', 'proxy/keys.cho',
     '    var w = copy(principal, out, at);',
     '    var w = at + 32;'),
    ("keys: a target's length is one short", 'proxy/keys.cho',
     '        w = build.put_be(out, w + 1, g[3 * i + 2] - g[3 * i + 1], 2);',
     '        w = build.put_be(out, w + 1, g[3 * i + 2] - g[3 * i + 1] - 1, 2);'),
    ('keys: grants are not sorted by kind', 'proxy/keys.cho',
     'while at > 0 && (g[3 * (at - 1)] > kind || g[3 * (at - 1)] == kind',
     'while at > 0 && (false || g[3 * (at - 1)] == kind'),
    ('keys: targets are sorted backwards', 'proxy/keys.cho',
     'text[colon + 1..end]) > 0) {',
     'text[colon + 1..end]) < 0) {'),
    ('keys: a prefix sorts last', 'proxy/keys.cho',
     '    if len(x) < len(y) {\n        return 0 - 1;',
     '    if len(x) < len(y) {\n        return 1;'),
    ('keys: a grant given twice is taken', 'proxy/keys.cho',
     '        if at > 0 && g[3 * (at - 1)] == kind && order(',
     '        if false && g[3 * (at - 1)] == kind && order('),
    ('keys: more than 32 grants', 'proxy/keys.cho',
     '        if colon == end || n == max_grants() {',
     '        if colon == end {'),
    ('keys: a target of 128 bytes', 'proxy/keys.cho',
     'if kind < 0 || tl < 1 || tl > 127 {',
     'if kind < 0 || tl < 1 || tl > 128 {'),
    ('keys: an empty target', 'proxy/keys.cho',
     'if kind < 0 || tl < 1 || tl > 127 {',
     'if kind < 0 || tl < 0 || tl > 127 {'),
    ('keys: ddl is call', 'proxy/keys.cho',
     '    if same(word, "ddl") || same(word, "d") {\n        return 2;',
     '    if same(word, "ddl") || same(word, "d") {\n        return 3;'),
    ('keys: base64 of one byte left over', 'proxy/keys.cho',
     '        out[w + 1] = byte_of(b64_char(v % 4 * 16));',
     '        out[w + 1] = byte_of(b64_char(v % 4 * 8));'),
    ('keys: base64 of two bytes left over', 'proxy/keys.cho',
     '        out[w + 2] = byte_of(b64_char(v % 16 * 4));',
     '        out[w + 2] = byte_of(b64_char(v % 16 * 2));'),
    ('keys: base64 of a whole group', 'proxy/keys.cho',
     '        out[w + 1] = byte_of(b64_char(v / 4096 % 64));',
     '        out[w + 1] = byte_of(b64_char(v / 4096 % 32));'),
    ('keys: base64 with the standard alphabet', 'proxy/keys.cho',
     "    if v == 62 {\n        return '-';",
     "    if v == 62 {\n        return '+';"),
    ('keys: an expiry may be past', 'proxy/keys.cho',
     '    if when <= now {',
     '    if when < 0 {'),
    ('keys: an expiry in seconds is taken as ms', 'proxy/keys.cho',
     '        when = now + 1000 * s;',
     '        when = now + s;'),
    ('keys: no bound on seconds', 'proxy/keys.cho',
     '        if s < 0 || s > 3153600000 {',
     '        if s < 0 {'),
    ('keys: no expiry is a refusal', 'proxy/keys.cho',
     '    if at[5] >= 0 {\n        return 0 - 1;',
     '    if at[5] >= 0 {\n        return 0 - 4;'),
    ('keys: two expiries are taken', 'proxy/keys.cho',
     '    if said != 1 {',
     '    if said < 1 {'),
    ('keys: the database is any', 'proxy/keys.cho',
     '            var branch = "main";',
     '            var branch = "*";'),
    ('keys: --database is not read', 'proxy/keys.cho',
     '                branch = arg(args, at[6]);',
     '                branch = branch;'),
    ('keys: a database of 64 bytes', 'proxy/keys.cho',
     'len(branch) < 1 || len(branch) > 63 {',
     'len(branch) < 1 || len(branch) > 64 {'),
    ('keys: a principal that is none is taken', 'proxy/keys.cho',
     '} else if at[7] >= 0 && !unhex32(arg(args, at[7]), principal) {',
     '} else if false {'),
    ('keys: --from takes a seed that is not the last key', 'proxy/keys.cho',
     '                        good = same(pk, raw[lk..lk + 32]);',
     '                        good = true;'),
    ('keys: --from makes one block', 'proxy/keys.cho',
     '                nb = token.blocks(parent) + 1;',
     '                nb = 1;'),
    ('keys: --from keeps no block of its token', 'proxy/keys.cho',
     '                        parent = rn - 32;',
     '                        parent = 0;'),
    ('keys: the id printed is of one block fewer', 'proxy/keys.cho',
     '            token.prefix_id(tk[0..w - 32], nb, ident);',
     '            token.prefix_id(tk[0..w - 32], nb - 1, ident);'),
    ('keys: --out is made with the mode of any file', 'proxy/keys.cho',
     'let made = make_file(fs, arg(args, at[8]), 384, text[0..n]);',
     'let made = make_file(fs, arg(args, at[8]), 420, text[0..n]);'),
    ('keys: --out over a file is said to fail otherwise', 'proxy/keys.cho',
     '                if made == 17 {',
     '                if made == 0 - 17 {'),
    ('keys: the password goes to standard error', 'proxy/keys.cho',
     '                io.write_all(io, text[0..n]);',
     '                io.error_all(io, text[0..n]);'),
    ('keys: an option given twice is taken', 'proxy/keys.cho',
     "        if s < 0 || int_of(allowed[s]) != '1' || at[s] >= 0 {",
     "        if s < 0 || int_of(allowed[s]) != '1' {"),
    ('keys: an option of another command is taken', 'proxy/keys.cho',
     "        if s < 0 || int_of(allowed[s]) != '1' || at[s] >= 0 {",
     '        if s < 0 || at[s] >= 0 {'),
    ('keys: mint takes --list', 'proxy/keys.cho',
     'if !options(args, "1111111110000", at) {',
     'if !options(args, "1111111111000", at) {'),
    ('keys: mint takes --key and --from at once', 'proxy/keys.cho',
     '        } else if at[0] >= 0 == at[1] >= 0 {',
     '        } else if at[0] < 0 && at[1] < 0 {'),
    ('keys: revoke takes --id and --password-file at once', 'proxy/keys.cho',
     '|| at[10] >= 0 == at[11] >= 0 {',
     '|| at[10] < 0 && at[11] < 0 {'),
    ('keys: a refusal does not say its tag', 'proxy/keys.cho',
     '    io.error_all(io, tag);',
     '    io.error_all(io, "refused");'),
    ('keys: a command line not taken is status 1', 'proxy/keys.cho',
     '    io.error_all(io, usage_text());\n    return 2;',
     '    io.error_all(io, usage_text());\n    return 1;'),
    ('keys: the revocation is signed without the zero byte', 'proxy/keys.cho',
     '            copy(entry[8..48], msg, m + 1);',
     '            copy(entry[8..48], msg, m);'),
    ('keys: a revocation is from the epoch', 'proxy/keys.cho',
     '            build.put_be(entry, 40, since, 8);',
     '            build.put_be(entry, 40, 0, 8);'),
    ('keys: --since is not read', 'proxy/keys.cho',
     '                since = number_of(arg(args, at[12]));',
     '                since = since;'),
    ('keys: a list of another root is added to', 'proxy/keys.cho',
     '        } else if count < 0 && count != revoke.too_many() {',
     '        } else if false {'),
    ('keys: a 257th entry is added', 'proxy/keys.cho',
     '        } else if count < 0 || count >= revoke.max() {',
     '        } else if count < 0 || count > revoke.max() {'),
    ('keys: an empty list gets no magic', 'proxy/keys.cho',
     '            if n <= 0 {\n                from = 0;',
     '            if n < 0 {\n                from = 0;'),
    ('keys: the list is checked under no root', 'proxy/keys.cho',
     '                    ed25519.public_key_from_seed(seed, root);',
     '                    root[0] = seed[0];'),
    ('keys: the id of a password file is of one block fewer', 'proxy/keys.cho',
     'token.prefix_id(raw[0..rn - 32], token.blocks(raw[0..rn - 32]), entry[8..40]);',
     'token.prefix_id(raw[0..rn - 32], token.blocks(raw[0..rn - 32]) - 1, entry[8..40]);'),
    ('keys: an id that is none is taken', 'proxy/keys.cho',
     '} else if at[10] >= 0 && !unhex32(arg(args, at[10]), entry[8..40]) {',
     '} else if false {'),
    ('keys: the directory of a bare name is the root', 'proxy/keys.cho',
     '    if at == 0 {\n        return ".";',
     '    if at == 0 {\n        return "/";'),
]


def run_keys(cancho):
    """Each mutant is a keys tool of its own, held to tests/engine_keys.py; four at once, each test in its own directory."""
    import concurrent.futures
    only = os.environ.get("MUTANT_ONLY")
    table = [m for m in KEYS if not only or only in m[0]]

    def one(mutant):
        label, rel, old, new = mutant
        with tempfile.TemporaryDirectory() as tmp:
            work = Path(tmp)
            text = (ROOT / rel).read_text()
            if text.count(old) != 1:
                return label, "STALE  %-48s original text occurs %d times" % (label, text.count(old)), True
            (work / "keys.cho").write_text(text.replace(old, new))
            exe = work / "keys"
            b = subprocess.run([cancho, "build", "--std", str(work / "keys.cho")] + [str(ROOT / "src" / x) for x in ("commit.cho", "build.cho", "login.cho", "revoke.cho")] + token_package() + ["-o", str(exe)],
                               capture_output=True, text=True)
            if b.returncode != 0:
                return label, "BROKEN %-48s does not build: %s" % (label, (b.stdout + b.stderr).strip()[:160]), True
            try:
                r = subprocess.run([sys.executable, str(ROOT / "tests/engine_keys.py"), str(ROOT / "build/engine"), str(ROOT / "build/enginecheck")], capture_output=True, text=True,
                                   timeout=900, env=dict(os.environ, KEYS=str(exe)))
                rc, out = r.returncode, r.stdout + r.stderr
            except subprocess.TimeoutExpired:
                rc, out = 1, "FAIL timed out"
            if rc != 0:
                first = [l for l in out.splitlines() if l.startswith("FAIL")] or [l for l in out.splitlines() if l.strip()][-1:]
                return label, "killed   %-46s %s" % (label, (first[0] if first else "a crash")[:90]), False
            return label, "SURVIVED %-46s the test accepts what it made" % label, True

    survivors = []
    with concurrent.futures.ThreadPoolExecutor(max_workers=max(1, min(4, os.cpu_count() or 1))) as pool:
        for label, line, alive in pool.map(one, table):
            print(line, flush=True)
            if alive:
                survivors.append(label)
    print("%d mutants, %d not killed" % (len(table), len(survivors)))
    return 1 if survivors else 0


def run_export(cancho):
    """Each mutant is an export tool of its own, held against what the test assembles from the test program's output (build/enginecheck, not mutated here)."""
    only = os.environ.get("MUTANT_ONLY")
    table = [m for m in EXPORT if not only or only in m[0]]
    srcs = ("lex.cho", "estr.cho", "parse.cho", "stmt.cho", "lower.cho", "colname.cho", "state.cho", "commit.cho", "build.cho", "time.cho", "row.cho", "regex.cho", "bytefn.cho", "interval.cho", "tochar.cho", "jsonb.cho", "json.cho", "eval.cho", "calls.cho", "numeric.cho", "pager.cho", "btree.cho", "pstore.cho", "tables.cho", "index.cho", "large.cho", "vtab.cho", "exec.cho", "probe.cho", "keyjoin.cho", "largex.cho", "via.cho", "cmsg.cho", "uniq.cho", "execs.cho", "bounds.cho", "codes.cho", "otype.cho", "aggd.cho", "oagg.cho",
            "checks.cho", "refs.cho", "gencol.cho", "upsert.cho", "execw.cho", "execc.cho", "execd.cho", "answer.cho", "facts.cho", "ir.cho")
    survivors = []
    for label, rel, old, new in table:
        with tempfile.TemporaryDirectory() as tmp:
            work = Path(tmp)
            text = (ROOT / rel).read_text()
            if text.count(old) != 1:
                print("STALE  %-48s original text occurs %d times" % (label, text.count(old)), flush=True)
                survivors.append(label)
                continue
            (work / "logexport.cho").write_text(text.replace(old, new))
            exe = work / "logexport"
            b = subprocess.run([cancho, "build", "--std", str(work / "logexport.cho")] + [str(ROOT / "src" / x) for x in srcs] + token_package() + ["-o", str(exe)], capture_output=True, text=True)
            if b.returncode != 0:
                print("BROKEN %-48s does not build: %s" % (label, (b.stdout + b.stderr).strip()[:160]), flush=True)
                survivors.append(label)
                continue
            env = dict(os.environ, LOGEXPORT=str(exe))
            if label.startswith("export: beside"):
                cmd = [sys.executable, str(ROOT / "tests/engine_wire.py"), str(ROOT / "build/engine"), str(ROOT / "build/enginecheck"), "300", "1"]
            elif label.startswith("export: attest"):
                cmd = [sys.executable, str(ROOT / "tests/engine_attest.py"), str(ROOT / "build/engine"), str(ROOT / "build/enginecheck")]
            elif label.startswith("export: merge"):
                cmd = [sys.executable, str(ROOT / "tests/engine_merge.py"), str(ROOT / "build/engine"), str(ROOT / "build/enginecheck"), "20", "1"]
            elif label.startswith("export: branches"):
                cmd = [sys.executable, str(ROOT / "tests/engine_branches.py"), str(ROOT / "build/engine"), str(ROOT / "build/enginecheck")]
            else:
                cmd = [sys.executable, str(ROOT / "tests/engine_log.py"), str(ROOT / "build/enginecheck"), "300", "1"]
            r = subprocess.run(cmd, capture_output=True, text=True, timeout=900, env=env)
            if r.returncode != 0:
                first = [l for l in (r.stdout + r.stderr).splitlines() if l.startswith("FAIL")]
                print("killed   %-46s %s" % (label, (first[0] if first else "a crash")[:90]), flush=True)
            else:
                print("SURVIVED %-46s the test accepts what it wrote" % label, flush=True)
                survivors.append(label)
    print("%d mutants, %d not killed" % (len(table), len(survivors)))
    return 1 if survivors else 0


def run_wire(cancho):
    """Each mutant is a server of its own, built and held against the test program (build/enginecheck, which is not mutated here)."""
    import concurrent.futures
    import threading
    only = os.environ.get("MUTANT_ONLY")
    table = [m for m in WIRE if not only or only in m[0]]
    # MUTANT_FILES=src/a.cho,src/b.cho keeps the mutants of those files (to run again the older mutants of the files a change touched)
    files = os.environ.get("MUTANT_FILES")
    if files:
        table = [m for m in table if m[1] in files.split(",")]
    # the group is the gate's longest (each mutant is a server held to the whole of tests/engine_wire.py), so CI runs it in slices: MUTANT_SLICE=K/N keeps every
    # N-th mutant from the K-th. Every mutant is in exactly one slice; scripts/check.sh runs each slice in a shard of its own, and all of them when it runs all.
    part = os.environ.get("MUTANT_SLICE")
    if part:
        k, n = (int(x) for x in part.split("/"))
        if not 0 <= k < n:
            print("MUTANT_SLICE: %s is not K/N with 0 <= K < N" % part)
            return 1
        table = table[k::n]
    srcs = ("lex.cho", "estr.cho", "parse.cho", "stmt.cho", "lower.cho", "colname.cho", "outnames.cho", "apart.cho", "state.cho", "commit.cho", "build.cho", "time.cho", "row.cho", "regex.cho", "bytefn.cho", "interval.cho", "tochar.cho", "jsonb.cho", "json.cho", "eval.cho", "calls.cho", "numeric.cho", "pager.cho", "btree.cho", "pstore.cho", "tables.cho", "index.cho", "large.cho", "vtab.cho", "exec.cho", "probe.cho", "keyjoin.cho", "largex.cho", "via.cho", "cmsg.cho", "uniq.cho", "execs.cho", "bounds.cho", "aggd.cho", "oagg.cho",
            "checks.cho", "refs.cho", "gencol.cho", "upsert.cho", "execw.cho", "execc.cho", "execd.cho", "answer.cho", "ptype.cho", "subq.cho", "spell.cho", "codes.cho", "draw.cho", "pass.cho", "derived.cho", "corr.cho", "nofrom.cho", "insel.cho", "cte.cho", "pgnames.cho", "pgpat.cho", "pgsys.cho", "otype.cho", "isch.cho", "pgdesc.cho", "pgexpr.cho", "pgfoot.cho", "pglists.cho", "sessq.cho", "jdbcrows.cho", "pgtypes.cho", "jdbcmore.cho", "dbvlist.cho", "dbvcols.cho", "dbvcons.cho", "dbvidx.cho", "dbvfold.cho", "dbvseq.cho", "dbeaver.cho", "jdbcmeta.cho", "pgcat.cho", "front.cho", "temp.cho", "wipe.cho", "drive.cho", "everdict.cho", "facts.cho", "session.cho", "wire.cho", "cut.cho", "login.cho", "revoke.cho", "ir.cho")
    # the server and what only it needs: TLS (docs/m3-engine.md 6bq), which is a package of the compiler's repository
    served = ("pgroup.cho", "pinfer.cho", "pparts.cho", "pgin.cho", "messages.cho", "branches.cho", "challenge.cho", "attest.cho", "layout.cho", "serve.cho", "servein.cho", "shadowmode.cho", "merge.cho", "tlsio.cho", "tlsid.cho", "enginerun.cho")

    def one(mutant):
        label, rel, old, new = mutant
        db = "cdb_wiremut_" + "".join(c for c in threading.current_thread().name if c.isdigit())
        with tempfile.TemporaryDirectory() as tmp:
            work = Path(tmp)
            shutil.copytree(ROOT / "src", work / "src")
            f = work / rel
            text = f.read_text()
            if text.count(old) != 1:
                return label, "STALE  %-48s original text occurs %d times" % (label, text.count(old)), True
            f.write_text(text.replace(old, new))
            exe = work / "engine"
            b = subprocess.run([cancho, "build", "--std", str(ROOT / "proxy/engine.cho")] + [str(work / "src" / x) for x in srcs + served] + tls_package(cancho) + token_package() + ["-o", str(exe)], capture_output=True, text=True)
            if b.returncode != 0:
                return label, "BROKEN %-48s does not build: %s" % (label, (b.stdout + b.stderr).strip()[:160]), True
            try:
                test = "tests/engine_wipe.py" if label.startswith("erase2") else "tests/engine_attest.py" if label.startswith("attest") else "tests/engine_challenge.py" if label.startswith("challenge") else "tests/engine_merge.py" if label.startswith("merge") else "tests/engine_branches.py" if label.startswith("branches") else "tests/engine_session.py" if label.startswith("sesq") else "tests/engine_dbeaver.py" if label.startswith("dbeaver") else "tests/engine_jdbcmeta.py" if label.startswith("jdbc") else "tests/engine_drivers.py" if label.startswith("drivers") else "tests/engine_multi.py" if label.startswith("multi") else "tests/engine_tls.py" if label.startswith("tls") else "tests/engine_beside.py" if label.startswith("beside") else "tests/engine_sidebyside.py" if label.startswith("side") else "tests/engine_corr.py" if label.startswith(("bind", "sibw", "catw")) else "tests/engine_wire.py"
                r = subprocess.run([sys.executable, str(ROOT / test), str(exe), str(ROOT / "build/enginecheck"), "300", "1"], capture_output=True, text=True, timeout=600, env=dict(os.environ, E2E_DB=db))
                rc, out = r.returncode, r.stdout + r.stderr
            except subprocess.TimeoutExpired:
                rc, out = 1, "FAIL timed out"
            if rc != 0:
                first = [l for l in out.splitlines() if l.startswith("FAIL")] or [l for l in out.splitlines() if l.strip()][-1:]
                return label, "killed   %-46s %s" % (label, (first[0] if first else "a crash")[:90]), False
            return label, "SURVIVED %-46s the server answers as the test program" % label, True

    survivors = []
    with concurrent.futures.ThreadPoolExecutor(max_workers=max(1, min(4, os.cpu_count() or 1))) as pool:
        for label, line, alive in pool.map(one, table):
            print(line, flush=True)
            if alive:
                survivors.append(label)
    print("%d mutants, %d not killed" % (len(table), len(survivors)))
    return 1 if survivors else 0


# The adversarial engines of the shadow run's gate 2 (docs/m3-engine.md 6dy J5b): each is built into a server of its own by tests/shadow_e2e.py
# (`adversary`, and `bytes` with each), not judged here; the second field of the label is the reason the comparator must give
# (`engine-divergence reason=...`). Their original texts are checked once in their files by tests/shadow_e2e.py and by `shadow-engine` below.
SHADOW_ENGINE = [
    ("shadow-engine: rows: an integer's text is one more when it is 7", "src/answer.cho", "        let v = row.int_at(rows, at + 1);\n        if oat + 20 > len(out) {",
     "        var v = row.int_at(rows, at + 1);\n        if v == 7 {\n            v = 8;\n        }\n        if oat + 20 > len(out) {"),
    ("shadow-engine: sqlstate: 23505 is answered 23514", "src/codes.cho", '    if code == 8 {\n        return "23505";', '    if code == 8 {\n        return "23514";'),
    ("shadow-engine: tag: an UPDATE's tag is one row short when it changed more than one", "src/wire.cho", "    let tn = answer.tag(kind, n, out[b..b + 40]);",
     "    var nn = n;\n    if kind == answer.k_update() && n > 1 {\n        nn = n - 1;\n    }\n    let tn = answer.tag(kind, nn, out[b..b + 40]);"),
    ("shadow-engine: rows: the last row of an answer of more than ten is dropped", "src/serve.cho", "                            while k < exec.count_of(w) && p >= 0 {",
     "                            while (k < exec.count_of(w) - 1 || k < exec.count_of(w) && exec.count_of(w) <= 10) && p >= 0 {"),
    ("shadow-engine: columns: text's type oid is given as varchar's", "src/wire.cho", "        let oid = answer.oid(exec.type_of(w, c));\n        p = be(out, be(out, p, 0, 4), 0, 2);",
     "        var oid = answer.oid(exec.type_of(w, c));\n        if oid == 25 {\n            oid = 1043;\n        }\n        p = be(out, be(out, p, 0, 4), 0, 2);"),
    ("shadow-engine: status: the status after a failed statement is T", "src/wire.cho", "    } else if state == session.failed() {\n        c = 'E';", "    } else if state == session.failed() {\n        c = 'T';"),
    # (6dy J5c) the row stored is right, so no answer can differ: only the images can tell
    ("shadow-engine: images: an UPDATE's image after is its image before", "src/exec.cho",
     "            il = row.image(contents(w.ctx)[64..64 + dl], new, contents(w.chg)[at + 4..rows_size()]);",
     "            if has_old {\n                il = row.image(contents(w.ctx)[64..64 + dl], old, contents(w.chg)[at + 4..rows_size()]);\n            } else {\n                il = row.image(contents(w.ctx)[64..64 + dl], new, contents(w.chg)[at + 4..rows_size()]);\n            }"),
]

# (6dy J5g) The adversarial engines of the tee-only proxy's gate: shapes the normal proxy's guard refuses, so no run through it could catch them; built
# by tests/shadow_e2e.py (`teeonly`) as `engine_tadv%d`, each with the reason the comparator must give.
SHADOW_ENGINE_TEEONLY = [
    ("shadow-engine-teeonly: rows: an UPDATE's RETURNING reads the row before", "src/execw.cho", "                        let rr = exec.ret_row(w, contents(w.nrow)[0..ra]);",
     "                        let rr = exec.ret_row(w, contents(w.cur)[0..rl]);"),
]

# What the engine's server is built from (as scripts/check.sh builds build/engine), relative to the repository; the TLS package is `tls_package`'s.
ENGINE_SRCS = ("lex", "estr", "parse", "stmt", "lower", "colname", "outnames", "apart", "state", "commit", "build", "time", "row", "regex", "bytefn", "interval", "tochar", "jsonb", "json", "eval", "calls", "numeric", "pager",
               "btree", "pstore", "tables", "index", "large", "vtab", "exec", "probe", "keyjoin", "largex", "via", "cmsg", "uniq", "execs", "bounds", "aggd", "oagg", "checks", "refs", "gencol",
               "upsert", "execw", "execc", "execd", "answer", "ptype", "subq", "spell", "codes", "draw", "pass", "derived", "corr", "nofrom", "insel", "cte", "pgnames", "pgpat", "pgsys", "otype", "isch", "pgdesc", "pgexpr", "pgfoot", "pglists", "sessq", "jdbcrows", "pgtypes", "jdbcmore", "dbvlist", "dbvcols", "dbvcons", "dbvidx", "dbvfold", "dbvseq", "dbeaver", "jdbcmeta", "pgcat",
               "front", "temp", "wipe", "drive", "everdict", "facts", "session", "wire", "cut", "pgroup", "pinfer", "pparts", "pgin", "messages", "branches", "challenge", "attest", "layout", "serve", "servein", "shadowmode", "login", "revoke", "ir",
               "merge", "tlsio", "tlsid", "enginerun")


def engine_sources():
    return ["proxy/engine.cho"] + ["src/%s.cho" % n for n in ENGINE_SRCS]


# The shadow run's comparator (docs/m3-engine.md 6dy J5b), judged by tests/shadow_e2e.py.
SHADOW = [
    ("shadow: rows: the hashes of two answers' rows are not compared", "src/compare.cho", "                        if sa[q] != sb[q] {", "                        if sa[q] != sb[q] && false {"),
    ("shadow: an error with a routine field taken for the proxy's", "src/compare.cho", "        if int_of(ans[at]) == 'E' && field_at(ans, at + 5, e, 'R') < 0 {",
     "        if int_of(ans[at]) == 'E' && field_at(ans, at + 5, e, 'R') >= 0 {"),
    ("shadow: an engine is waited on for 300 s, not 30", "src/shadowmap.cho", "    return 30000;", "    return 300000;"),
    ("shadow: DataRows are never cut", "src/compare.cho", "                if t == 'D' && fs[8] + n - 4 > cut {", "                if t == 'D' && fs[8] + n - 4 > cut * 1024 {"),
    ("shadow: a tee that ends with a client paired does not end the run", "proxy/shadow.cho", "            if g[sm.g_paired()] > 0 {", "            if g[sm.g_paired()] > 1000 {"),
    ("shadow: a refusal in a unit that wrote does not end the run", "proxy/shadow.cho", "                                if st[p + sm.s_cwrote()] == 1 {", "                                if st[p + sm.s_cwrote()] == 2 {"),
    ("shadow: a log that is not empty starts a run", "proxy/shadow.cho", "                } else if compare.be(tb, a + 8, 8) == 0 {", "                } else if compare.be(tb, a + 8, 8) >= 0 {"),
    ("shadow: a different SQLSTATE is said as outcome", "src/compare.cho", '        return "sqlstate";', '        return "outcome";'),
    ("shadow: a stream's new chunk is not linked after its last", "src/held.cho", "                hi[nbase() + hi[b + 2]] = k;", "                hi[nbase() + hi[b + 2]] = 0 - 1;"),
    # (6dy J5c) the images and the clock: the comparator's, and the engine's shadow mode (built into the engine the test is given)
    ("shadow-mode: the engine's root is not held to PostgreSQL's", "proxy/shadow.cho", "            same = same && same32(pw, 128, 192);", "            same = same && same32(pw, 128, 128);"),
    ("shadow-mode: the C's now() is not given to the engine", "proxy/shadow.cho", "        if st[p + sm.s_cnow()] >= 0 {", "        if st[p + sm.s_cnow()] >= 0 && false {"),
    ("shadow-mode: a commit whose rows were erased is compared", "proxy/shadow.cho", "        if r == 2 {\n            g[c + sm.im_gone()]", "        if r == 3 {\n            g[c + sm.im_gone()]"),
    ("shadow-mode: a unit's root is the last unit's when it sent none", "proxy/shadow.cho", "        g[sm.g_eimg()] = im.i_none();\n", ""),
    ("shadow-mode: a fact already listed takes the new image before too", "src/shadowmode.cho", "                i = 129;\n                while i < 162 {", "                i = 96;\n                while i < 162 {"),
    ("shadow-mode: a fact that changed nothing is kept in the root", "src/shadowmode.cho", "            if !unchanged(sub, f) {", "            if true {"),
    ("shadow-mode: the facts are searched the wrong way", "src/shadowmode.cho", "                } else if d < 0 {\n                    lo = mid + 1;", "                } else if d > 0 {\n                    lo = mid + 1;"),
    ("shadow-mode: the clock given is kept for every transaction after", "src/shadowmode.cho", "    contents(sub.si)[i_clock() + 2 * slot] = 0;\n    return contents(sub.si)[i_clock() + 2 * slot + 1];", "    return contents(sub.si)[i_clock() + 2 * slot + 1];"),
    ("shadow-mode: an implicit commit's notice is dropped", "src/serve.cho", "    if p > at && st[2] == 0 && shadowmode.noticed(sub, out, at) {", "    if p > at && st[2] == 0 && shadowmode.noticed(sub, out, at) && false {"),
    ("shadow-mode: shadow with a key file is served", "src/enginerun.cho", "        if usable && !(shadow && words(args) >= 4) && (words(args) == 3", "        if usable && (words(args) == 3"),
    # (6dy J5d) several clients: crossed units counted beside the measure, a phantom ending the run, a commit the proxy failed, part of an exchange refused
    ("shadow-crowd: every unit is alone", "proxy/shadow.cho", "        if j != k && st[q + sm.s_act()] == 1 && st[q + sm.s_open()] == 1 {",
     "        if j != k && st[q + sm.s_act()] == 1 && st[q + sm.s_open()] == 1 && false {"),
    ("shadow-crowd: a crossed unit's agreement is counted in the measure", "proxy/shadow.cho", "                            if crossed {\n                                g[sm.g_cagreed()]",
     "                            if false {\n                                g[sm.g_cagreed()]"),
    ("shadow-crowd: a crossed unit's engine refusal is in the measure", "src/shadowrep.cho", " + g[sm.g_refused()] - g[sm.g_crefused()] + ", " + g[sm.g_refused()] + "),
    ("shadow-crowd: a difference in a crossed unit is a divergence", "proxy/shadow.cho", "                                if crossed {\n                                    g[sm.g_cdiff()]",
     "                                if false {\n                                    g[sm.g_cdiff()]"),
    ("shadow-crowd: a crossed unit's images that differ are a divergence", "proxy/shadow.cho", "        if st[p + sm.s_crossed()] == 1 {\n            end_run(con, tab, sh, child, pages, name, sm.e_crossed_images());",
     "        if st[p + sm.s_crossed()] == 2 {\n            end_run(con, tab, sh, child, pages, name, sm.e_crossed_images());"),
    ("shadow-crowd: a commit the proxy failed is not told", "src/compare.cho", "            return m >= 0 && (same(ans, m, \"commit-failed:\")", "            return m >= 0 && false && (same(ans, m, \"commit-failed:\")"),
    ("shadow-crowd: a failed commit's exchange is given with no begin", "proxy/shadow.cho", "            let b = sio.make_query(sh, \"begin\");\n            if give(",
     "            let b = sio.make_query(sh, \"select 1\");\n            if give("),
    ("shadow-crowd: what PostgreSQL ran of a refused exchange is not given", "proxy/shadow.cho", "        if r > mp && r + 5 <= me {", "        if r > me {"),
    ("shadow-crowd: the message refused is given with those before it", "src/compare.cho", "            if field_at(ans, q + 5, next(ans, q), 'R') < 0 {\n                return at;",
     "            if field_at(ans, q + 5, next(ans, q), 'R') < 0 {\n                return ne;"),
    ("shadow-crowd: a Describe of a statement is walked as one of a portal", "src/compare.cho", "            if at + 5 < ne && int_of(ms[at + 5]) == 'S' {", "            if at + 5 < ne && int_of(ms[at + 5]) == 'X' {"),
    ("shadow-crowd: an Execute's rows are not walked", "src/compare.cho", "            while q >= 0 && (int_of(ans[q]) == 'D' || int_of(ans[q]) == 'd') {", "            while q >= 0 && int_of(ans[q]) == 'X' {"),
    # (6dy J5e) the load, a new run after an end, shadow-unloadable: the comparator's, and the engine's load mode (built into the engine the test is given)
    ('shadow-load: a sequence that moved while the snapshot was taken is not tried again', 'src/shadowload.cho', '        if same {\n            return 0;\n        }', '        if true {\n            return 0;\n        }'),
    ('shadow-load: the engine is given no counter for a table', 'src/shadowload.cho', 'load_call(tab, sh, clk, es, number(defs, v[4], v[5]))', 'load_call(tab, sh, clk, es, 1)'),
    ('shadow-load: what the definitions say stops a table is not read', 'src/shadowload.cho', '                if v[1] > 0 {\n                    // what stops it', '                if v[1] > 64 {\n                    // what stops it'),
    ("shadow-load: a fetch's last rows are not given", 'src/shadowload.cho', '            if k > 0 && tl == 0 {\n                tl = give(', '            if false && tl == 0 {\n                tl = give('),
    ('shadow-load: the indexes are not made', 'src/shadowload.cho', '                    if b > a && query_b(tab, sh, clk, es, defs[a..b]) != 0 {', '                    if false && query_b(tab, sh, clk, es, defs[a..b]) != 0 {'),
    ('shadow-load: the fill insert is not given', 'src/shadowload.cho', '                if v[13] > 0 && query_b(', '                if false && query_b('),
    ("shadow-load: the snapshot's place in the log is not kept", 'src/shadowload.cho', '        g[sm.g_ord()] = number(contents(sh.en), x[0], x[1]);', '        g[sm.g_ord()] = 0 - 1;'),
    ('shadow-load: no new run after an end', 'proxy/shadow.cho', '(resync == 2 || resync == 1 && why != sm.e_divergence())', '(resync == 2 || resync == 1 && why != sm.e_divergence()) && false'),
    ('shadow-load: a divergence is followed by a new run with resync=ends', 'proxy/shadow.cho', 'resync == 1 && why != sm.e_divergence()', 'resync == 1'),
    ('shadow-load: a new run does not wait for every=', 'proxy/shadow.cho', '        g[sm.g_next()] = g[sm.g_lstart()] + 1000 * g[sm.g_every()];\n    }\n    return 0;', '        g[sm.g_next()] = 0;\n    }\n    return 0;'),
    ("shadow-load: a client inside a unit is held from the run's start", 'proxy/shadow.cho', '                if between(st, p) {', '                if true {'),
    ('shadow-load: a client that prepared by name is followed in the new engine', 'proxy/shadow.cho', 'st[p + sm.s_named()] == 1 && st[p + sm.s_unseen()] == 0 {', 'st[p + sm.s_named()] == 2 && st[p + sm.s_unseen()] == 0 {'),
    ("shadow-load: an unseen client's write does not end the run", 'proxy/shadow.cho', '                    if !ld.in_load(sh, p) {', '                    if false {'),
    ('shadow-load: an unloadable database is not counted', 'proxy/shadow.cho', '        } else {\n            g[sm.g_unloadable()] = g[sm.g_unloadable()] + 1;', '        } else {\n            g[sm.g_unloadable()] = g[sm.g_unloadable()] + 0;'),
    ('shadow-load: a unit that ended while the run was asked for is replayed', 'proxy/shadow.cho', '    if was == 1 && (g[sm.g_run()] == sm.r_asked() ||', '    if was == 1 && (false ||'),
    ('shadow-load: the engine keeps no counter of a load', 'src/execw.cho', '    if ic >= 0 && sr == 0 && ld > 0 {', '    if ic >= 0 && sr == 0 && ld > 0 && false {'),
    ("shadow-load: the engine's load call keeps no value", 'src/shadowmode.cho', '    contents(sub.si)[i_load() + slot] = v;', '    contents(sub.si)[i_load() + slot] = 0;'),
    # ---- a column whose default reads the clock (docs/m3-engine.md 6ea), judged by the part `default` ($SHADOW_PARTS)
    ("shadow-default: a C's time of a write is not given to the engine", 'proxy/shadow.cho', '                if int_of(tb[a + 41]) != 0 {', '                if int_of(tb[a + 41]) == 1 {'),
    ('shadow-default: a clock default is given to the engine as PostgreSQL writes it', 'src/shadowload.cho', " when b.ck then ' default now()'", " when false then ' default now()'"),
    ('shadow-default: a clock default the engine is given still stops its table', 'src/shadowload.cho', "c.gen = '' and not c.ck and c.dx", "c.gen = '' and c.dx"),
    ('shadow-default: LOCALTIMESTAMP is not loaded', 'src/shadowload.cho', "'transaction_timestamp()', 'LOCALTIMESTAMP')", "'transaction_timestamp()')"),
    ('shadow-default: a clock default of any type is loaded', 'src/shadowload.cho', " and a.ty in ('timestamp with time zone', 'timestamp without time zone') as ck", " as ck"),
    ('shadow-default: statement_timestamp() is loaded as now()', 'src/shadowload.cho', "a.dx in ('now()', 'CURRENT_TIMESTAMP',", "a.dx in ('now()', 'statement_timestamp()', 'CURRENT_TIMESTAMP',"),
    # 6dy J5f: what the suites showed (the proxy's own calls, a load that gives way, the snapshot's place, the unnamed statement across a run's start)
    ('shadow-suite: a fork is not known for one', 'src/compare.cho', '                f = f | 8;', '                f = f | 0;'),
    ('shadow-suite: a merge is not known for one', 'src/compare.cho', '                f = f | 16;', '                f = f | 0;'),
    ('shadow-suite: an erase is not known for one', 'src/compare.cho', '                f = f | 32;', '                f = f | 0;'),
    ('shadow-suite: an erase PostgreSQL committed is not given', 'proxy/shadow.cho', '} else if flags / 32 % 2 == 1 && st[p + sm.s_cidx()] >= 0 {', '} else if flags / 32 % 2 == 1 && false {'),
    ('shadow-suite: a merge that committed does not end the run', 'proxy/shadow.cho', '                    if flags / 16 % 2 == 1 && st[p + sm.s_cidx()] >= 0 {', '                    if false {'),
    ('shadow-suite: the calls are not said', 'src/shadowrep.cho', '    p = kv(t, p, " call", g[sm.g_calls()]);', '    p = kv(t, p, " call", 0);'),
    ("shadow-suite: a merge's end is said as a stop", 'src/shadowmap.cho', '    if t == 11 {\n        return "shadow-merge";', '    if t == 11 {\n        return "shadow-stopped";'),
    ('shadow-suite: a load does not give way to a session waiting on its lock', 'src/shadowload.cho', '                if has_row(sh) {\n                    return put_tag(tagb, "load-lock");', '                if false {\n                    return put_tag(tagb, "load-lock");'),
    ('shadow-suite: a load asks once whether a session waits on it', 'src/shadowload.cho', 'contents(sh.g)[sm.g_lchk()] = clock_ms(clk) + lock_every();', 'contents(sh.g)[sm.g_lchk()] = clock_ms(clk) + 1000000;'),
    ('shadow-suite: the waiters are read from pg_stat_activity, once a transaction', 'src/shadowload.cho', '"select 1 from pg_locks where not granted and pg_backend_pid() = any(pg_blocking_pids(pid)) limit 1"', '"select 1 from pg_stat_activity where pg_backend_pid() = any(pg_blocking_pids(pid)) limit 1"'),
    ("shadow-suite: the snapshot's commits past the log's place are not kept", 'src/shadowload.cho', '    g[sm.g_marks()] = m;', '    g[sm.g_marks()] = 0;'),
    ("shadow-suite: a commit past the log's place is in the load by its place alone", 'src/shadowload.cho', '    if c <= g[sm.g_lsnap()] {\n        return true;\n    }', '    if true {\n        return true;\n    }'),
    ('shadow-suite: a unit that binds an unnamed statement from before the run is given', 'proxy/shadow.cho', '                let skip = un == 2 && st[p + sm.s_fresh()] == 1;', '                let skip = false;'),
    ("shadow-suite: a run's start does not mark the clients fresh", 'proxy/shadow.cho', '        st[p + sm.s_fresh()] = 1;', '        st[p + sm.s_fresh()] = 0;'),
    ('shadow-suite: a unit that parses an unnamed statement does not clear fresh', 'proxy/shadow.cho', '                if un == 1 {\n                    st[p + sm.s_fresh()] = 0;', '                if false {\n                    st[p + sm.s_fresh()] = 0;'),
    ('shadow-suite: a Bind of the unnamed statement is not seen', 'proxy/shadow.cho', '            if i + 1 < n && int_of(ms[i + 1]) == 0 {\n                return 2;', '            if i + 1 < n && int_of(ms[i + 1]) == 0 {\n                return 0;'),
    ('shadow-suite: a write so bound does not end the run', 'proxy/shadow.cho', '                        if st[p + sm.s_cwrote()] == 1 {\n                            end_run(con, tw, sh, child, pages, name, sm.e_unseen_write());', '                        if false {\n                            end_run(con, tw, sh, child, pages, name, sm.e_unseen_write());'),
    # ---- the comparator of the tee-only proxy (docs/m3-engine.md 6dy J5g 8), judged by part `teeonly`
    ("tee-only: the tee-only proxy's H is not taken", "proxy/shadow.cho", '                if same8(tb, a, "CHODBTO1") {\n                    g[sm.g_tonly()] = 1;', '                if false {\n                    g[sm.g_tonly()] = 1;'),
    ("tee-only: a U leaves the client followed", "proxy/shadow.cho", "                    st[p + sm.s_unseen()] = 2;\n                    st[p + sm.s_open()] = 0;", "                    st[p + sm.s_open()] = 0;"),
    ("tee-only: an unfollowed client is not counted", "proxy/shadow.cho", "                    g[sm.g_unfollowed()] = g[sm.g_unfollowed()] + 1;\n", ""),
    ("tee-only: images asked by the commit's id", "proxy/shadow.cho", "        if g[sm.g_tonly()] == 1 {\n            q = im.root_query_x(", "        if false {\n            q = im.root_query_x("),
    ("tee-only: several transactions' images compared", "proxy/shadow.cho", "st[p + sm.s_cid()] / 16777216 != 1 {", "st[p + sm.s_cid()] / 16777216 > 9 {"),
    ("tee-only: an xid in progress at the snapshot is in the load", "src/shadowload.cho", "        if g[sm.g_xip() + i] == x {\n            return false;", "        if false {\n            return false;"),
    ("tee-only: an xid past the snapshot is in the load", "src/shadowload.cho", "    if x <= 0 || g[sm.g_xmax()] <= 0 || x >= g[sm.g_xmax()] {", "    if x <= 0 || g[sm.g_xmax()] <= 0 {"),
    ("tee-only: the snapshot's xids in progress are not read", "src/shadowload.cho", "                g[sm.g_xip() + g[sm.g_nxip()]] = v;\n                g[sm.g_nxip()] = g[sm.g_nxip()] + 1;\n", ""),
    # retired, not reached by the gate (6dy J5g, as built, open): without the snapshot's xids nothing is ever in the load, which is what every unit of the
    # gate needs; a unit is in the load only when its commit falls between a run being asked for and its snapshot, which no test makes at a chosen
    # moment (the open item of 6dy J5e). The xids in progress and past xmax are each killed by part `teeonly` (the two mutants above).
    # ("tee-only: the load's snapshot is the log's", "src/shadowload.cho", "        if g[sm.g_tonly()] == 1 {\n            // (6dy J5g 8)", "        if false {\n            // (6dy J5g 8)"),
    ("tee-only: the root asked is of the next xid", "src/shadowimg.cho", '    return shut(q, put(q, e, ")"));\n}\n\npub fn root_query[', '    return shut(q, put(q, e, " + 1)"));\n}\n\npub fn root_query['),
]

SHADOW_SRCS = ("proxy/shadow.cho", "src/compare.cho", "src/held.cho", "src/lex.cho", "src/shadowmap.cho", "src/shadowimg.cho", "src/shadowrep.cho", "src/shadowio.cho", "src/shadowload.cho")


def run_shadow(cancho):
    """Each mutant is a comparator of its own, held to the whole of tests/shadow_e2e.py; the adversarial engines it needs are built once, before the first.
    A mutant of a file of the engine's server (`shadow-mode:`, docs/m3-engine.md 6dy J5c) is built into the engine the test is given as well."""
    import concurrent.futures
    import queue
    only = os.environ.get("MUTANT_ONLY")
    table = [m for m in SHADOW if not only or only in m[0]]
    # the group is cut in slices as the server's is (run_wire), each mutant being a whole run of tests/shadow_e2e.py: MUTANT_SLICE=K/N keeps every N-th
    # mutant from the K-th (the adversarial engines are built in each slice)
    part = os.environ.get("MUTANT_SLICE")
    if part:
        k, n = (int(x) for x in part.split("/"))
        if not 0 <= k < n:
            print("MUTANT_SLICE: %s is not K/N with 0 <= K < N" % part)
            return 1
        table = table[k::n]
    port = os.environ.get("PG_E2E_PORT", "5532")
    workers = int(os.environ.get("MUTANT_JOBS", "3"))
    dbs = queue.Queue()
    for w in range(workers):
        dbs.put("cdb_shadowmut_%d" % w)
    # $SHADOW_ADVERSARIES, a directory where they were built before (as tests/shadow_e2e.py takes it), saves their builds
    have = os.environ.get("SHADOW_ADVERSARIES")
    adv = Path(have) if have else Path(tempfile.mkdtemp())
    for i, (label, rel, old, new), name in [(i, m, "engine_adv%d" % i) for i, m in enumerate(SHADOW_ENGINE)] + [(i, m, "engine_tadv%d" % i) for i, m in enumerate(SHADOW_ENGINE_TEEONLY)]:
        if have and (adv / name).exists() and (ROOT / rel).read_text().count(old) == 1:
            continue
        with tempfile.TemporaryDirectory() as tmp:
            work = Path(tmp)
            shutil.copytree(ROOT / "src", work / "src")
            shutil.copytree(ROOT / "proxy", work / "proxy")
            f = work / rel
            text = f.read_text()
            if text.count(old) != 1:
                print("STALE  %-48s original text occurs %d times" % (label, text.count(old)))
                return 1
            f.write_text(text.replace(old, new))
            b = subprocess.run([cancho, "build", "--std"] + [str(work / s) for s in engine_sources()] + tls_package(cancho) + token_package() + ["-o", str(adv / name)],
                               capture_output=True, text=True)
            if b.returncode != 0:
                print("BROKEN %-48s does not build: %s" % (label, b.stderr.strip()[:160]))
                return 1

    def one(mutant):
        label, rel, old, new = mutant
        db = dbs.get()
        try:
            with tempfile.TemporaryDirectory() as tmp:
                work = Path(tmp)
                for d in ("src", "proxy", "tools", "tests"):
                    shutil.copytree(ROOT / d, work / d, ignore=shutil.ignore_patterns("__pycache__"))
                f = work / rel
                text = f.read_text()
                if text.count(old) != 1:
                    return label, "STALE  %-48s original text occurs %d times" % (label, text.count(old)), True
                f.write_text(text.replace(old, new))
                exe = work / "shadow_mutant"
                b = subprocess.run([cancho, "build", "--std"] + [str(work / s) for s in SHADOW_SRCS] + ["-o", str(exe)], capture_output=True, text=True)
                if b.returncode != 0:
                    return label, "BROKEN %-48s does not build: %s" % (label, (b.stdout + b.stderr).strip()[:160]), True
                engine = ROOT / "build/engine"
                if rel in engine_sources():
                    engine = work / "engine_mutant"
                    b = subprocess.run([cancho, "build", "--std"] + [str(work / s) for s in engine_sources()] + tls_package(cancho) + token_package() + ["-o", str(engine)], capture_output=True, text=True)
                    if b.returncode != 0:
                        return label, "BROKEN %-48s does not build: %s" % (label, (b.stdout + b.stderr).strip()[:160]), True
                try:
                    r = subprocess.run([sys.executable, str(work / "tests/shadow_e2e.py"), str(ROOT / "build/proxy"), str(exe), str(engine), str(ROOT / "build/enginecheck")],
                                       capture_output=True, text=True, timeout=3600, env=dict(os.environ, E2E_DB=db, SHADOW_ADVERSARIES=str(adv), PG_E2E_PORT=port, SHADOW_FAIL_FAST=os.environ.get("SHADOW_FAIL_FAST", "1")))
                    rc, out = r.returncode, r.stdout + r.stderr
                except subprocess.TimeoutExpired:
                    rc, out = 1, "FAIL timed out"
                if rc != 0:
                    first = [l for l in out.splitlines() if l.startswith("FAIL")] or [l for l in out.splitlines() if l.strip()][-1:]
                    return label, "killed   %-46s %s" % (label, (first[0] if first else "a crash")[:90]), False
                return label, "SURVIVED %-46s every check of tests/shadow_e2e.py passes" % label, True
        finally:
            dbs.put(db)

    survivors = []
    with concurrent.futures.ThreadPoolExecutor(max_workers=workers) as pool:
        for label, line, alive in pool.map(one, table):
            print(line, flush=True)
            if alive:
                survivors.append(label)
    if not have:
        shutil.rmtree(adv, ignore_errors=True)
    print("%d mutants, %d not killed" % (len(table), len(survivors)))
    return 1 if survivors else 0


# Paths on the command lines (docs/m3-engine.md 6eo): each check that a path is one `Fs` takes, undone. Each mutant is its program built as
# scripts/check.sh builds it, judged by tests/paths_check.py on that program alone.
PATHS = [
    ('paths: enginecheck opens a PAGEFILE the language traps on', 'proxy/enginecheck.cho', '            if (arg_count(g) == 2 || arg_count(g) == 4) && !fs_covers(fsr, arg(g, 1)) {', '            if false {'),
    ('paths: btcheck opens a PAGEFILE the language traps on', 'proxy/btcheck.cho', '            if (arg_count(g) == 2 || arg_count(g) == 4) && !fs_covers(fsr, arg(g, 1)) {', '            if false {'),
    ('paths: erasecheck opens a DIR the language traps on', 'proxy/erasecheck.cho', '            if arg_count(g) == 3 && !fs_covers(fsr, arg(g, 1)) {', '            if false {'),
    ('paths: erasecheck reads an empty STOP at [0]', 'proxy/erasecheck.cho', '            } else if arg_count(g) == 3 && len(arg(g, 2)) == 1 {', '            } else if arg_count(g) == 3 {'),
    ('paths: storecheck opens a DIR the language traps on', 'proxy/storecheck.cho', '(!fs_covers(fsr, arg(g, 1)) || !fs_covers(fsr, arg(g, 2)))', '(!fs_covers(fsr, arg(g, 2)))'),
    ('paths: storecheck reads a KEYFILE the language traps on', 'proxy/storecheck.cho', '(!fs_covers(fsr, arg(g, 1)) || !fs_covers(fsr, arg(g, 2)))', '(!fs_covers(fsr, arg(g, 1)))'),
    ('paths: logexport opens a PAGEFILE the language traps on', 'proxy/logexport.cho', '            if good && !fs_covers(fsr, arg(g, 1)) {', '            if false {'),
    ("paths: logexport's refusal of a path is status 1", 'proxy/logexport.cho', '            if status == unusable() {\n                status = usage();', '            if status == unusable() {\n                status = 1;'),
    ("paths: logexport's refusal of a path has another tag", 'proxy/logexport.cho', '        return "path-unusable";', '        return "export-damaged";'),
    ('paths: keys reads or makes a path the language traps on', 'proxy/keys.cho', '                    } else if !paths_usable(fr, g) {', '                    } else if false {'),
    ('paths: keys has another tag for a path', 'proxy/keys.cho', 'refuse(o, "path-unusable", ', 'refuse(o, "keys-usage", '),
    ("paths: keys does not ask root's files", 'proxy/keys.cho', '(rooting || s == 0 || s == 1 || s == 8 || s == 9 || s == 11)', '(s == 0 || s == 1 || s == 8 || s == 9 || s == 11)'),
    ('paths: keys does not ask --key', 'proxy/keys.cho', '(rooting || s == 0 || s == 1 || s == 8 || s == 9 || s == 11)', '(rooting || s == 1 || s == 8 || s == 9 || s == 11)'),
    ('paths: keys does not ask --from', 'proxy/keys.cho', '(rooting || s == 0 || s == 1 || s == 8 || s == 9 || s == 11)', '(rooting || s == 0 || s == 8 || s == 9 || s == 11)'),
    ('paths: keys does not ask --out', 'proxy/keys.cho', '(rooting || s == 0 || s == 1 || s == 8 || s == 9 || s == 11)', '(rooting || s == 0 || s == 1 || s == 9 || s == 11)'),
    ('paths: keys does not ask --list', 'proxy/keys.cho', '(rooting || s == 0 || s == 1 || s == 8 || s == 9 || s == 11)', '(rooting || s == 0 || s == 1 || s == 8 || s == 11)'),
    ('paths: keys does not ask --password-file', 'proxy/keys.cho', '(rooting || s == 0 || s == 1 || s == 8 || s == 9 || s == 11)', '(rooting || s == 0 || s == 1 || s == 8 || s == 9)'),
    ('paths: sidecar reads a PASSWORD_FILE the language traps on', 'proxy/sidecar.cho', '                        usable = fs_covers(fr, arg(g, 4));', '                        usable = true;'),
    ('paths: sidecar says nothing of a path it did not read', 'proxy/sidecar.cho', '                    if !usable {\n', '                    if false {\n'),
    ("paths: sidecar's refusal of a path is status 3", 'proxy/sidecar.cho', '                        status = 2;\n                    } else if rn < 36', '                    } else if rn < 36'),
    ('paths: engine opens the words the language traps on', 'src/enginerun.cho', '        if i != 2 && i != 5 && i != 6 && !fs_covers(fs, arg(args, i)) {', '        if false {'),
    ('paths: engine opens a tls= directory the language traps on', 'src/enginerun.cho', '    var usable = tw < 0 || fs_covers(fs, arg(args, tw)[4..len(arg(args, tw))]);', '    var usable = true;'),
    ('paths: engine says nothing of a path it refused', 'src/enginerun.cho', '    if !usable {\n        io.error_all(io, "engine: refused path-unusable', '    if false {\n        io.error_all(io, "engine: refused path-unusable'),
    ('paths: engine reads a KEYFILE the language traps on', 'src/enginerun.cho', '        if usable && words(args) >= 4 {', '        if words(args) >= 4 {'),
    ('paths: engine reads a ROOTFILE the language traps on', 'src/enginerun.cho', '        if usable && words(args) >= 5 && !', '        if words(args) >= 5 && !'),
    ('paths: engine opens a PAGEFILE the language traps on', 'src/enginerun.cho', '        if usable && !(shadow && words(args) >= 4) && (words(args) == 3', '        if !(shadow && words(args) >= 4) && (words(args) == 3'),
    ('paths: proxy reads a key file the language traps on', 'proxy/proxy.cho', '    if !fs_covers(fs, keyfile) || !fs_covers(fs, logdir) {', '    if !fs_covers(fs, logdir) {'),
    ('paths: proxy opens a log directory the language traps on', 'proxy/proxy.cho', '    if !fs_covers(fs, keyfile) || !fs_covers(fs, logdir) {', '    if !fs_covers(fs, keyfile) {'),
    ("paths: shadow opens ENGINE's directory or starts a name the language traps on", 'proxy/shadow.cho', 'usable = fs_covers(f0, arg(g, 2)) && fs_covers(f0, arg(g, 4)) && (pa < 0 || fs_covers(f0, arg(g, pa)[6..len(arg(g, pa))]));', 'usable = fs_covers(f0, arg(g, 4)) && (pa < 0 || fs_covers(f0, arg(g, pa)[6..len(arg(g, pa))]));'),
    ('paths: shadow opens a REPORT_DIR the language traps on', 'proxy/shadow.cho', 'usable = fs_covers(f0, arg(g, 2)) && fs_covers(f0, arg(g, 4)) && (pa < 0 || fs_covers(f0, arg(g, pa)[6..len(arg(g, pa))]));', 'usable = fs_covers(f0, arg(g, 2)) && (pa < 0 || fs_covers(f0, arg(g, pa)[6..len(arg(g, pa))]));'),
    ('paths: shadow opens a pages= directory the language traps on', 'proxy/shadow.cho', 'usable = fs_covers(f0, arg(g, 2)) && fs_covers(f0, arg(g, 4)) && (pa < 0 || fs_covers(f0, arg(g, pa)[6..len(arg(g, pa))]));', 'usable = fs_covers(f0, arg(g, 2)) && fs_covers(f0, arg(g, 4));'),
    ('paths: shadow goes on after a path it refused', 'proxy/shadow.cho', '            } else if !usable {', '            } else if false {'),
    ('paths: verify opens a file the language traps on', 'src/verify.cho', '    if !fs_covers(fs, path) {', '    if false {'),
    ('paths: l3averify opens a file the language traps on', 'proxy/l3averify.cho', '    if !fs_covers(fs, path) {', '    if false {'),
]

# the program each file of PATHS is the main file of, and what the gate leaves out of the verifier's build (all of src/ but these)
PATH_PROGRAMS = {"proxy/enginecheck.cho": "enginecheck", "proxy/btcheck.cho": "btcheck", "proxy/erasecheck.cho": "erasecheck", "proxy/storecheck.cho": "storecheck",
                 "proxy/logexport.cho": "logexport", "proxy/keys.cho": "keys", "proxy/sidecar.cho": "sidecar", "proxy/engine.cho": "engine", "proxy/proxy.cho": "proxy",
                 "proxy/shadow.cho": "shadow", "proxy/l3averify.cho": "l3averify", "src/verify.cho": "verify", "src/enginerun.cho": "engine"}
NOT_IN_VERIFY = ("serve.cho", "servein.cho", "shadowio.cho", "shadowload.cho", "tlsio.cho", "tlsid.cho", "enginerun.cho")


def gate_sources(name, work, cancho):
    """The files scripts/check.sh builds `build/NAME` from, those of the repository taken from `work`."""
    if name == "verify":
        return sorted(str(p) for p in (work / "src").glob("*.cho") if p.name not in NOT_IN_VERIFY) + token_package()
    import re
    m = re.search(r'"\$CANCHO" build --std ((?:(?! -o ).)*) -o build/%s\b' % re.escape(name), (ROOT / "scripts/check.sh").read_text())
    if not m:
        return None
    out = []
    for w in m.group(1).split():
        out += token_package() if w == "$TOKEN_PKG" else tls_package(cancho) if w == "$TLS_PKG" else [str(work / w)]
    return out


def run_paths(cancho):
    """Each mutant is its program built as the gate builds it, held to tests/paths_check.py on that program alone; four at once."""
    import concurrent.futures
    only = os.environ.get("MUTANT_ONLY")
    table = [m for m in PATHS if not only or only in m[0]]

    def one(mutant):
        label, rel, old, new = mutant
        with tempfile.TemporaryDirectory() as tmp:
            work = Path(tmp)
            for d in ("src", "proxy"):
                shutil.copytree(ROOT / d, work / d)
            f = work / rel
            text = f.read_text()
            if text.count(old) != 1:
                return label, "STALE  %-48s original text occurs %d times" % (label, text.count(old)), True
            f.write_text(text.replace(old, new))
            name = PATH_PROGRAMS[rel]
            sources = gate_sources(name, work, cancho)
            if not sources:
                return label, "BROKEN %-48s scripts/check.sh builds no build/%s" % (label, name), True
            exe = work / ("mutant_" + name)
            b = subprocess.run([cancho, "build", "--std"] + sources + ["-o", str(exe)], capture_output=True, text=True)
            if b.returncode != 0:
                return label, "BROKEN %-48s does not build: %s" % (label, (b.stdout + b.stderr).strip()[:160]), True
            try:
                r = subprocess.run([sys.executable, str(ROOT / "tests/paths_check.py"), "%s=%s" % (name, exe)], capture_output=True, text=True, timeout=600)
                rc, out = r.returncode, r.stdout + r.stderr
            except subprocess.TimeoutExpired:
                rc, out = 1, "FAIL timed out"
            if rc != 0:
                first = [l for l in out.splitlines() if l.startswith("FAIL")] or [l for l in out.splitlines() if l.strip()][-1:]
                return label, "killed   %-46s %s" % (label, (first[0] if first else "a crash")[:90]), False
            return label, "SURVIVED %-46s every path is refused or taken as before" % label, True

    survivors = []
    with concurrent.futures.ThreadPoolExecutor(max_workers=max(1, min(4, os.cpu_count() or 1))) as pool:
        for label, line, alive in pool.map(one, table):
            print(line, flush=True)
            if alive:
                survivors.append(label)
    print("%d mutants, %d not killed" % (len(table), len(survivors)))
    return 1 if survivors else 0


def token_package():
    """The capability token, src/token.cho of cancho-token (docs/spec/token.md): checked out beside this repository, or where TOKEN_REPO says."""
    root = Path(os.environ["TOKEN_REPO"]) if os.environ.get("TOKEN_REPO") else ROOT.parent / "cancho-token"
    return [str(root / "src" / "token.cho")]


def tls_package(cancho):
    """The files of the compiler's TLS package (docs/m3-engine.md 6bq): in the compiler's repository, which the compiler was built in."""
    root = Path(os.environ["CANCHO_REPO"]) if os.environ.get("CANCHO_REPO") else Path(shutil.which(cancho) or cancho).resolve().parents[2]
    return [str(root / "packages/tls" / (n + ".cho")) for n in ("tls", "record", "message", "slot", "cident", "client12", "client", "hello", "identity", "clientauth", "ticket", "server", "saved")] + \
           [str(root / "packages/x509" / (n + ".cho")) for n in ("verify", "names", "x509", "key")]


def run_engine(cancho):
    """Each mutant is built and judged on its own, so several are run at once (a database a worker): the group is the longest of the gate."""
    import concurrent.futures
    import threading
    only = os.environ.get("MUTANT_ONLY")
    table = [m for m in ENGINE if not only or only in m[0]]
    # MUTANT_FILES=src/a.cho,src/b.cho keeps the mutants of those files (to run again the older mutants of the files a change touched)
    files = os.environ.get("MUTANT_FILES")
    if files:
        table = [m for m in table if m[1] in files.split(",")]
    # the group is cut in slices as the server's is (run_wire): MUTANT_SLICE=K/N keeps every N-th mutant from the K-th
    part = os.environ.get("MUTANT_SLICE")
    if part:
        k, n = (int(x) for x in part.split("/"))
        if not 0 <= k < n:
            print("MUTANT_SLICE: %s is not K/N with 0 <= K < N" % part)
            return 1
        table = table[k::n]
    srcs = ("lex.cho", "estr.cho", "parse.cho", "stmt.cho", "lower.cho", "colname.cho", "outnames.cho", "apart.cho", "state.cho", "commit.cho", "build.cho", "time.cho", "row.cho", "regex.cho", "bytefn.cho", "interval.cho", "tochar.cho", "jsonb.cho", "json.cho", "eval.cho", "calls.cho", "numeric.cho", "pager.cho", "btree.cho", "pstore.cho", "tables.cho", "index.cho", "large.cho", "vtab.cho", "exec.cho", "probe.cho", "keyjoin.cho", "largex.cho", "via.cho", "cmsg.cho", "uniq.cho", "execs.cho", "bounds.cho", "aggd.cho", "oagg.cho", "checks.cho", "refs.cho", "gencol.cho", "upsert.cho", "execw.cho", "execc.cho", "execd.cho", "answer.cho", "ptype.cho", "subq.cho", "spell.cho", "codes.cho", "draw.cho", "pass.cho", "derived.cho", "corr.cho", "nofrom.cho", "insel.cho", "cte.cho", "pgnames.cho", "pgpat.cho", "pgsys.cho", "otype.cho", "isch.cho", "pgdesc.cho", "pgexpr.cho", "pgfoot.cho", "pglists.cho", "sessq.cho", "jdbcrows.cho", "pgtypes.cho", "jdbcmore.cho", "dbvlist.cho", "dbvcols.cho", "dbvcons.cho", "dbvidx.cho", "dbvfold.cho", "dbvseq.cho", "dbeaver.cho", "jdbcmeta.cho", "pgcat.cho", "front.cho", "temp.cho", "wipe.cho", "drive.cho", "everdict.cho", "facts.cho", "session.cho", "wire.cho", "cut.cho", "pgroup.cho", "pinfer.cho", "pparts.cho", "pgin.cho", "ir.cho")

    def one(mutant):
        label, rel, old, new = mutant
        db = "cdb_enginemut_" + "".join(c for c in threading.current_thread().name if c.isdigit())
        with tempfile.TemporaryDirectory() as tmp:
            work = Path(tmp)
            shutil.copytree(ROOT / "src", work / "src")
            f = work / rel
            text = f.read_text()
            if text.count(old) != 1:
                return label, "STALE  %-48s original text occurs %d times" % (label, text.count(old)), True
            f.write_text(text.replace(old, new))
            exe = work / "enginecheck"
            b = subprocess.run([cancho, "build", "--std", str(ROOT / "proxy/enginecheck.cho")] + [str(work / "src" / x) for x in srcs] + token_package() + ["-o", str(exe)], capture_output=True, text=True)
            if b.returncode != 0:
                return label, "BROKEN %-48s does not build: %s" % (label, (b.stdout + b.stderr).strip()[:160]), True
            if label.startswith("time: "):
                # the two ways between a time and its text are judged on their own, against Python's datetime (tests/time_check.py)
                tx = work / "timecheck"
                tb = subprocess.run([cancho, "build", "--std", str(ROOT / "proxy/timecheck.cho"), str(work / "src" / "time.cho"), "-o", str(tx)], capture_output=True, text=True)
                if tb.returncode != 0:
                    return label, "BROKEN %-48s does not build: %s" % (label, (tb.stdout + tb.stderr).strip()[:160]), True
                r = subprocess.run([sys.executable, str(ROOT / "tests/time_check.py"), str(tx)], capture_output=True, text=True, timeout=600)
                if r.returncode != 0:
                    first = [l for l in (r.stdout + r.stderr).splitlines() if l.startswith("FAIL")]
                    return label, "killed   %-46s %s" % (label, (first[0] if first else "a crash")[:90]), False
                return label, "SURVIVED %-46s every time is read and written as before" % label, True
            if label.startswith("bytefn: "):
                # the functions are judged by their own differential (tests/bytefn_check.py), on two seeds
                for seed in ("1", "2"):
                    r = subprocess.run([sys.executable, str(ROOT / "tests/bytefn_check.py"), str(exe), "60", seed], capture_output=True, text=True, timeout=900, env=dict(os.environ, E2E_DB=db))
                    if r.returncode != 0:
                        first = [l for l in (r.stdout + r.stderr).splitlines() if l.startswith("FAIL")]
                        return label, "killed   %-46s %s" % (label, (first[0] if first else (r.stdout + r.stderr).strip().splitlines()[-1:] or ["a crash"])[0][:90]), False
                return label, "SURVIVED %-46s every value and error is PostgreSQL's" % label, True
            if label.startswith("regex: "):
                # the pattern operators are judged by their own differential (tests/regex_check.py), on two seeds
                for seed in ("1", "2"):
                    r = subprocess.run([sys.executable, str(ROOT / "tests/regex_check.py"), str(exe), "200", seed], capture_output=True, text=True, timeout=900, env=dict(os.environ, E2E_DB=db))
                    if r.returncode != 0:
                        first = [l for l in (r.stdout + r.stderr).splitlines() if l.startswith("FAIL")]
                        return label, "killed   %-46s %s" % (label, (first[0] if first else "a crash")[:90]), False
                return label, "SURVIVED %-46s every pattern chooses PostgreSQL's rows" % label, True
            if label.startswith("large: "):
                # large values (docs/m3-engine.md 6dh) are judged by their own test (tests/engine_large.py): its differential, the page file, the past and a fork
                for seed in ("1", "2"):
                    r = subprocess.run([sys.executable, str(ROOT / "tests/engine_large.py"), str(exe), "250", seed], capture_output=True, text=True, timeout=900, env=dict(os.environ, E2E_DB=db))
                    if r.returncode != 0:
                        first = [l for l in (r.stdout + r.stderr).splitlines() if l.startswith("FAIL")]
                        return label, "killed   %-46s %s" % (label, (first[0] if first else (r.stdout + r.stderr).strip().splitlines()[-1:] or ["a crash"])[0][:90]), False
                return label, "SURVIVED %-46s every value is whole and every part goes when it should" % label, True
            if label.startswith("derived: "):
                # subqueries in FROM, within each other, DISTINCT ON, 21000 (docs/m3-engine.md 6dj) are judged by their part of the differential, which runs alone
                r = subprocess.run([sys.executable, str(ROOT / "tests/engine_check.py"), str(exe)], capture_output=True, text=True, timeout=900, env=dict(os.environ, E2E_DB=db, ENGINE_CHECK_ONLY="subquery"))
                if r.returncode != 0:
                    first = [l for l in (r.stdout + r.stderr).splitlines() if l.startswith("FAIL")] or [l for l in (r.stdout + r.stderr).splitlines() if l.startswith("engine_check:")][-1:]
                    return label, "killed   %-46s %s" % (label, (first[0] if first else "a crash")[:90]), False
                return label, "SURVIVED %-46s every statement agrees" % label, True
            if label.startswith("statements: "):
                # statements (docs/m3-engine.md 6dk) are judged by their part of the differential, which runs alone
                r = subprocess.run([sys.executable, str(ROOT / "tests/engine_check.py"), str(exe)], capture_output=True, text=True, timeout=900, env=dict(os.environ, E2E_DB=db, ENGINE_CHECK_ONLY="statements"))
                if r.returncode != 0:
                    first = [l for l in (r.stdout + r.stderr).splitlines() if l.startswith("FAIL")] or [l for l in (r.stdout + r.stderr).splitlines() if l.startswith("engine_check:")][-1:]
                    return label, "killed   %-46s %s" % (label, (first[0] if first else "a crash")[:90]), False
                return label, "SURVIVED %-46s every statement agrees" % label, True
            if label.startswith("functions: "):
                # functions and aggregates (docs/m3-engine.md 6dl) are judged by their part of the differential, which runs alone
                r = subprocess.run([sys.executable, str(ROOT / "tests/engine_check.py"), str(exe)], capture_output=True, text=True, timeout=900, env=dict(os.environ, E2E_DB=db, ENGINE_CHECK_ONLY="functions"))
                if r.returncode != 0:
                    first = [l for l in (r.stdout + r.stderr).splitlines() if l.startswith("FAIL")] or [l for l in (r.stdout + r.stderr).splitlines() if l.startswith("engine_check:")][-1:]
                    return label, "killed   %-46s %s" % (label, (first[0] if first else "a crash")[:90]), False
                return label, "SURVIVED %-46s every statement agrees" % label, True
            if label.startswith("json: "):
                # building JSON (docs/m3-engine.md 6dm) is judged by its part of the differential, which runs alone
                r = subprocess.run([sys.executable, str(ROOT / "tests/engine_check.py"), str(exe)], capture_output=True, text=True, timeout=900, env=dict(os.environ, E2E_DB=db, ENGINE_CHECK_ONLY="json"))
                if r.returncode != 0:
                    first = [l for l in (r.stdout + r.stderr).splitlines() if l.startswith("FAIL")] or [l for l in (r.stdout + r.stderr).splitlines() if l.startswith("engine_check:")][-1:]
                    return label, "killed   %-46s %s" % (label, (first[0] if first else "a crash")[:90]), False
                return label, "SURVIVED %-46s every statement agrees" % label, True
            if label.startswith("jcol: "):
                # a `json` column (docs/m3-engine.md 6ec) is judged by its part of the differential, which runs alone
                r = subprocess.run([sys.executable, str(ROOT / "tests/engine_check.py"), str(exe)], capture_output=True, text=True, timeout=900, env=dict(os.environ, E2E_DB=db, ENGINE_CHECK_ONLY="jcol"))
                if r.returncode != 0:
                    first = [l for l in (r.stdout + r.stderr).splitlines() if l.startswith("FAIL")] or [l for l in (r.stdout + r.stderr).splitlines() if l.startswith("engine_check:")][-1:]
                    return label, "killed   %-46s %s" % (label, (first[0] if first else "a crash")[:90]), False
                return label, "SURVIVED %-46s every statement agrees" % label, True
            if label.startswith("corr: "):
                # correlated subqueries as joins against the room (docs/m3-engine.md 6do) are judged by their part of the differential, which runs alone
                r = subprocess.run([sys.executable, str(ROOT / "tests/engine_check.py"), str(exe)], capture_output=True, text=True, timeout=900, env=dict(os.environ, E2E_DB=db, ENGINE_CHECK_ONLY="correlated"))
                if r.returncode != 0:
                    first = [l for l in (r.stdout + r.stderr).splitlines() if l.startswith("FAIL")] or [l for l in (r.stdout + r.stderr).splitlines() if l.startswith("engine_check:")][-1:]
                    return label, "killed   %-46s %s" % (label, (first[0] if first else "a crash")[:90]), False
                return label, "SURVIVED %-46s every statement agrees" % label, True
            if label.startswith("shape: "):
                # the last shapes (docs/m3-engine.md 6dp) are judged by their part of the differential, then by the correlated part, which 6dp 2 and 4 changed
                for part in ("shapes", "correlated"):
                    r = subprocess.run([sys.executable, str(ROOT / "tests/engine_check.py"), str(exe)], capture_output=True, text=True, timeout=900, env=dict(os.environ, E2E_DB=db, ENGINE_CHECK_ONLY=part))
                    if r.returncode != 0:
                        first = [l for l in (r.stdout + r.stderr).splitlines() if l.startswith("FAIL")] or [l for l in (r.stdout + r.stderr).splitlines() if l.startswith("engine_check:")][-1:]
                        return label, "killed   %-46s %s" % (label, (first[0] if first else "a crash")[:90]), False
                return label, "SURVIVED %-46s every statement agrees" % label, True
            if label.startswith("sib: "):
                # what the private sibling's checks found (docs/m3-engine.md 6dr) is judged by its part of the differential, which runs alone
                r = subprocess.run([sys.executable, str(ROOT / "tests/engine_check.py"), str(exe)], capture_output=True, text=True, timeout=900, env=dict(os.environ, E2E_DB=db, ENGINE_CHECK_ONLY="sibling"))
                if r.returncode != 0:
                    first = [l for l in (r.stdout + r.stderr).splitlines() if l.startswith("FAIL")] or [l for l in (r.stdout + r.stderr).splitlines() if l.startswith("engine_check:")][-1:]
                    return label, "killed   %-46s %s" % (label, (first[0] if first else "a crash")[:90]), False
                return label, "SURVIVED %-46s every statement agrees" % label, True
            if label.startswith("cat: "):
                # the catalogue (docs/m3-engine.md 6dt) is judged by its part of the differential, which runs alone
                r = subprocess.run([sys.executable, str(ROOT / "tests/engine_check.py"), str(exe)], capture_output=True, text=True, timeout=1500, env=dict(os.environ, E2E_DB=db, ENGINE_CHECK_ONLY="catalog"))
                if r.returncode != 0:
                    first = [l for l in (r.stdout + r.stderr).splitlines() if l.startswith("FAIL")] or [l for l in (r.stdout + r.stderr).splitlines() if l.startswith("engine_check:")][-1:]
                    return label, "killed   %-46s %s" % (label, (first[0] if first else "a crash")[:90]), False
                return label, "SURVIVED %-46s every statement agrees" % label, True
            if label.startswith("pgcat: "):
                # pg_catalog's relations as psql reads them (docs/m3-engine.md 6ee) are judged by their part of the differential, which runs alone
                r = subprocess.run([sys.executable, str(ROOT / "tests/engine_check.py"), str(exe)], capture_output=True, text=True, timeout=900, env=dict(os.environ, E2E_DB=db, ENGINE_CHECK_ONLY="pgcat"))
                if r.returncode != 0:
                    first = [l for l in (r.stdout + r.stderr).splitlines() if l.startswith("FAIL")] or [l for l in (r.stdout + r.stderr).splitlines() if l.startswith("engine_check:")][-1:]
                    return label, "killed   %-46s %s" % (label, (first[0] if first else "a crash")[:90]), False
                return label, "SURVIVED %-46s every statement agrees" % label, True
            if label.startswith("anti: "):
                # an OR's branches as rooms (docs/m3-engine.md 6dz) are judged by their part of the differential, then by the correlated part, which they change
                for part in ("orkey", "correlated"):
                    r = subprocess.run([sys.executable, str(ROOT / "tests/engine_check.py"), str(exe)], capture_output=True, text=True, timeout=1500, env=dict(os.environ, E2E_DB=db, ENGINE_CHECK_ONLY=part))
                    if r.returncode != 0:
                        first = [l for l in (r.stdout + r.stderr).splitlines() if l.startswith("FAIL")] or [l for l in (r.stdout + r.stderr).splitlines() if l.startswith("engine_check:")][-1:]
                        return label, "killed   %-46s %s" % (label, (first[0] if first else "a crash")[:90]), False
                return label, "SURVIVED %-46s every statement agrees" % label, True
            if label.startswith("left: "):
                # an `in` of a UNION in one room, and a joined table read along its leaves (docs/m3-engine.md 6eb), judged by its part of the differential,
                # then by 6dw's, whose `in`s of a UNION it changes
                for part in ("left", "insub"):
                    r = subprocess.run([sys.executable, str(ROOT / "tests/engine_check.py"), str(exe)], capture_output=True, text=True, timeout=2400, env=dict(os.environ, E2E_DB=db, ENGINE_CHECK_ONLY=part))
                    if r.returncode != 0:
                        first = [l for l in (r.stdout + r.stderr).splitlines() if l.startswith("FAIL")] or [l for l in (r.stdout + r.stderr).splitlines() if l.startswith("engine_check:")][-1:]
                        return label, "killed   %-46s %s" % (label, (first[0] if first else "a crash")[:90]), False
                return label, "SURVIVED %-46s every statement agrees" % label, True
            if label.startswith("keyjoin: "):
                # a joined table searched by its key (docs/m3-engine.md 6dx) is judged by its part of the differential, which runs alone
                r = subprocess.run([sys.executable, str(ROOT / "tests/engine_check.py"), str(exe)], capture_output=True, text=True, timeout=1500, env=dict(os.environ, E2E_DB=db, ENGINE_CHECK_ONLY="keyjoin"))
                if r.returncode != 0:
                    first = [l for l in (r.stdout + r.stderr).splitlines() if l.startswith("FAIL")] or [l for l in (r.stdout + r.stderr).splitlines() if l.startswith("engine_check:")][-1:]
                    return label, "killed   %-46s %s" % (label, (first[0] if first else "a crash")[:90]), False
                return label, "SURVIVED %-46s every statement agrees" % label, True
            if label.startswith("insub: "):
                # an `in` subquery past a few dozen rows (docs/m3-engine.md 6dw) is judged by its part of the differential, which runs alone
                r = subprocess.run([sys.executable, str(ROOT / "tests/engine_check.py"), str(exe)], capture_output=True, text=True, timeout=1500, env=dict(os.environ, E2E_DB=db, ENGINE_CHECK_ONLY="insub"))
                if r.returncode != 0:
                    first = [l for l in (r.stdout + r.stderr).splitlines() if l.startswith("FAIL")] or [l for l in (r.stdout + r.stderr).splitlines() if l.startswith("engine_check:")][-1:]
                    return label, "killed   %-46s %s" % (label, (first[0] if first else "a crash")[:90]), False
                return label, "SURVIVED %-46s every statement agrees" % label, True
            if label.startswith("nest: "):
                # what the sibling's checks found after 6dr (docs/m3-engine.md 6ds) is judged by its part of the differential, which runs alone
                r = subprocess.run([sys.executable, str(ROOT / "tests/engine_check.py"), str(exe)], capture_output=True, text=True, timeout=900, env=dict(os.environ, E2E_DB=db, ENGINE_CHECK_ONLY="nested"))
                if r.returncode != 0:
                    first = [l for l in (r.stdout + r.stderr).splitlines() if l.startswith("FAIL")] or [l for l in (r.stdout + r.stderr).splitlines() if l.startswith("engine_check:")][-1:]
                    return label, "killed   %-46s %s" % (label, (first[0] if first else "a crash")[:90]), False
                return label, "SURVIVED %-46s every statement agrees" % label, True
            if label.startswith("nestrx: "):
                # `~*` and `!~*` (6ds 3) are judged by the pattern operators' differential (tests/regex_check.py), on two seeds
                for seed in ("1", "2"):
                    r = subprocess.run([sys.executable, str(ROOT / "tests/regex_check.py"), str(exe), "200", seed], capture_output=True, text=True, timeout=900, env=dict(os.environ, E2E_DB=db))
                    if r.returncode != 0:
                        first = [l for l in (r.stdout + r.stderr).splitlines() if l.startswith("FAIL")]
                        return label, "killed   %-46s %s" % (label, (first[0] if first else "a crash")[:90]), False
                return label, "SURVIVED %-46s every pattern chooses PostgreSQL's rows" % label, True
            if label.startswith("hard: "):
                # hardening (docs/m3-engine.md 6dq) is judged by its part of the differential, which runs alone
                r = subprocess.run([sys.executable, str(ROOT / "tests/engine_check.py"), str(exe)], capture_output=True, text=True, timeout=900, env=dict(os.environ, E2E_DB=db, ENGINE_CHECK_ONLY="hard"))
                if r.returncode != 0:
                    first = [l for l in (r.stdout + r.stderr).splitlines() if l.startswith("FAIL")] or [l for l in (r.stdout + r.stderr).splitlines() if l.startswith("engine_check:")][-1:]
                    return label, "killed   %-46s %s" % (label, (first[0] if first else "a crash")[:90]), False
                return label, "SURVIVED %-46s every statement agrees" % label, True
            if label.startswith("nextval: "):
                # a SELECT that draws from sequences (docs/m3-engine.md 6dn) is judged by its part of the differential, which runs alone
                r = subprocess.run([sys.executable, str(ROOT / "tests/engine_check.py"), str(exe)], capture_output=True, text=True, timeout=900, env=dict(os.environ, E2E_DB=db, ENGINE_CHECK_ONLY="nextval"))
                if r.returncode != 0:
                    first = [l for l in (r.stdout + r.stderr).splitlines() if l.startswith("FAIL")] or [l for l in (r.stdout + r.stderr).splitlines() if l.startswith("engine_check:")][-1:]
                    return label, "killed   %-46s %s" % (label, (first[0] if first else "a crash")[:90]), False
                return label, "SURVIVED %-46s every statement agrees" % label, True
            if label.startswith(("interval: ", "tochar: ")):
                # intervals, at time zone and to_char (docs/m3-engine.md 6di) are judged by their part of the differential, which runs alone
                r = subprocess.run([sys.executable, str(ROOT / "tests/engine_check.py"), str(exe)], capture_output=True, text=True, timeout=900, env=dict(os.environ, E2E_DB=db, ENGINE_CHECK_ONLY="interval"))
                if r.returncode != 0:
                    first = [l for l in (r.stdout + r.stderr).splitlines() if l.startswith("FAIL")] or [l for l in (r.stdout + r.stderr).splitlines() if l.startswith("engine_check:")][-1:]
                    return label, "killed   %-46s %s" % (label, (first[0] if first else "a crash")[:90]), False
                return label, "SURVIVED %-46s every statement agrees" % label, True
            if label.startswith("scrub: "):
                # what an erase leaves in the file is judged by the search of the whole file (tests/engine_erase.py), on two seeds
                for seed in ("1", "2"):
                    r = subprocess.run([sys.executable, str(ROOT / "tests/engine_erase.py"), str(exe), seed], capture_output=True, text=True, timeout=900)
                    if r.returncode != 0:
                        first = [l for l in (r.stdout + r.stderr).splitlines() if l.startswith("FAIL")]
                        return label, "killed   %-46s %s" % (label, (first[0] if first else "a crash")[:90]), False
                return label, "SURVIVED %-46s nothing of an erased row is found" % label, True
            if label.startswith(("log: ", "stmts: ")):
                # the log's mutants are judged by the verifiers (tests/engine_log.py), which need no database
                r = subprocess.run([sys.executable, str(ROOT / "tests/engine_log.py"), str(exe), "300", "1"], capture_output=True, text=True, timeout=900)
                if r.returncode != 0:
                    first = [l for l in (r.stdout + r.stderr).splitlines() if l.startswith("FAIL")]
                    return label, "killed   %-46s %s" % (label, (first[0] if first else "a crash")[:90]), False
                return label, "SURVIVED %-46s the verifiers accept the log" % label, True
            for seed in ("1", "2", "3"):
                try:
                    r = subprocess.run([sys.executable, str(ROOT / "tests/engine_check.py"), str(exe), "2500", seed], capture_output=True, text=True, timeout=900, env=dict(os.environ, E2E_DB=db))
                    rc, out = r.returncode, r.stdout + r.stderr
                except subprocess.TimeoutExpired:
                    rc, out = 1, "FAIL timed out"
                if rc != 0 and "connection to server" in out:
                    # the test could not reach its PostgreSQL: that judges nothing, and is not a mutant killed
                    return label, "NO-DB  %-48s the test's PostgreSQL is not there: %s" % (label, [l for l in out.splitlines() if "connection to server" in l][0][:80]), True
                if rc != 0:
                    first = [l for l in out.splitlines() if l.startswith("FAIL")] or [l for l in out.splitlines() if l.startswith("engine_check:")][-1:]
                    return label, "killed   %-46s seed %s: %s" % (label, seed, (first[0] if first else "a crash")[:80]), False
            return label, "SURVIVED %-46s every statement agrees" % label, True

    def timed(mutant):
        # a mutant whose test does not end in its time is killed by it, as the other groups count one ("FAIL timed out"): an exception here
        # would end the whole group at the first such mutant, every result after it unprinted
        try:
            return one(mutant)
        except subprocess.TimeoutExpired as e:
            return mutant[0], "killed   %-46s FAIL timed out after %d s" % (mutant[0], e.timeout), False

    survivors = []
    with concurrent.futures.ThreadPoolExecutor(max_workers=max(1, min(4, os.cpu_count() or 1))) as pool:
        for label, line, alive in pool.map(timed, table):
            print(line, flush=True)
            if alive:
                survivors.append(label)
    print("%d mutants, %d not killed" % (len(table), len(survivors)))
    return 1 if survivors else 0


def run(kind, cancho):
    if kind == "engine":
        return run_engine(cancho)
    if kind == "wire":
        return run_wire(cancho)
    if kind == "export":
        return run_export(cancho)
    if kind == "sidecar":
        return run_sidecar(cancho)
    if kind == "shadow":
        return run_shadow(cancho)
    if kind == "keys":
        return run_keys(cancho)
    if kind == "narrow":
        return run_narrow(cancho)
    if kind == "paths":
        return run_paths(cancho)
    if kind == "guard":
        return run_guard(cancho)
    if kind == "build":
        return run_build(cancho)
    if kind == "store":
        return run_store(cancho)
    if kind == "btree":
        return run_btree(cancho)
    if kind == "row":
        return run_row(cancho)
    if kind == "eval":
        return run_eval(cancho)
    if kind == "sql":
        return run_sql(cancho)
    if kind == "l3a":
        return run_l3a(cancho)
    if kind == "l3a-cho":
        return run_l3a_cho(cancho)
    if kind == "state":
        return run_state(cancho)
    if kind == "lower":
        return run_lower(cancho)
    if kind == "login":
        return run_login(cancho)
    if kind == "lex":
        return run_unit(LEX, ["tests/lex_test.cho", "tests/lex_cases.cho"], ["lex.cho"], cancho)
    if kind == "parse":
        return run_unit(PARSE, ["tests/parse_test.cho", "tests/parse_cases.cho"], ["lex.cho", "parse.cho"], cancho)
    if kind == "stmt":
        return run_unit(STMT, ["tests/stmt_test.cho", "tests/stmt_cases.cho"], ["lex.cho", "parse.cho", "stmt.cho"], cancho)
    if kind == "proxy":
        return run_proxy(cancho)
    table = PY if kind == "py" else CHO
    only = os.environ.get("MUTANT_ONLY")
    if only:
        table = [m for m in table if only in m[0]]
    survivors = []
    for label, rel, old, new in table:
        with tempfile.TemporaryDirectory() as tmp:
            work = Path(tmp)
            shutil.copytree(ROOT / "src", work / "src")
            shutil.copytree(ROOT / "tools", work / "tools")
            f = work / rel
            text = f.read_text()
            if text.count(old) != 1:
                print("STALE  %-40s original text occurs %d times" % (label, text.count(old)))
                survivors.append(label)
                continue
            f.write_text(text.replace(old, new))
            if kind == "py":
                cmd = [sys.executable, str(work / "tools/verify.py")]
            else:
                exe = work / "verify"
                # all of src but the server, which is built with a package (docs/m3-engine.md 6bq) and by the engine's own mutants
                sources = sorted(str(p) for p in (work / "src").glob("*.cho") if p.name not in ("serve.cho", "servein.cho", "shadowio.cho", "shadowload.cho", "tlsio.cho", "tlsid.cho", "enginerun.cho")) + token_package()
                b = subprocess.run([cancho, "build", "--std"] + sources + ["-o", str(exe)],
                                   capture_output=True, text=True)
                if b.returncode != 0:
                    print("BROKEN %-40s does not build: %s" % (label, b.stderr.strip()[:200]))
                    survivors.append(label)
                    continue
                cmd = [str(exe)]
            r = subprocess.run([sys.executable, str(ROOT / "tests/run_vectors.py"), str(ROOT / "vectors"), "--"] + cmd,
                               capture_output=True, text=True)
            if r.returncode == 0:
                print("SURVIVED %-38s no vector fails" % label)
                survivors.append(label)
            else:
                failed = [l for l in r.stdout.splitlines() if l.startswith("FAIL")]
                print("killed   %-38s by %d vector(s), e.g. %s" % (label, len(failed), failed[0].split()[1]))
    print("%d mutants, %d not killed" % (len(table), len(survivors)))
    return 1 if survivors else 0


if __name__ == "__main__":
    kind = sys.argv[1]
    sys.exit(run(kind, sys.argv[2] if len(sys.argv) > 2 else "cancho"))
