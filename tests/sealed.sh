#!/bin/sh
# build/sealed/@TOOL@ (docs/m3-engine.md 6ed, slice X2): build/@TOOL@ over a sealed page file, `pagekey=` and the key beside this script added to its command line
# (before a last `check-purge`, which must stay last), so that a test written for a plain file runs unchanged on a sealed one. scripts/check.sh makes it.
d=$(cd "$(dirname "$0")" && pwd)
n=$#
i=0
added=0
for a do
    i=$((i + 1))
    if [ "$i" -eq "$n" ] && [ "$a" = check-purge ]; then
        set -- "$@" "pagekey=$d/page.key"
        added=1
    fi
    set -- "$@" "$a"
done
shift "$n"
if [ "$added" -eq 0 ]; then
    set -- "$@" "pagekey=$d/page.key"
fi
exec "$d/../@TOOL@" "$@"
