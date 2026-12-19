#!/usr/bin/env bash
# Builds requested engines one after the other. The dispatcher leaves an empty file named after the revision in
# /requests. Nothing but that name is taken from there.
set -uo pipefail

REQUESTS=${REQUESTS_DIR:-/requests}
ENGINES=${ENGINES_DIR:-/engines}
CACHE=${CACHE_DIR:-/cache}
PER_DAY=${BUILDS_PER_DAY:-10}
HERE=$(dirname "$(readlink -f "$0")")
mkdir -p "$CACHE/logs"
rm -rf "${CACHE:?}"/build.* # left over if the container was stopped during a build
declare -A tries next

trap 'exit 0' TERM
while true; do
    for f in "$REQUESTS"/*; do
        rev=${f##*/}
        [[ $rev =~ ^[0-9a-f]{8}$ && -f $f ]] || continue
        if [[ -f $ENGINES/$rev/engine.json || -f $ENGINES/$rev.failed ]]; then
            rm -f "$f"
            continue
        fi
        (( $(date +%s) >= ${next[$rev]:-0} )) || continue
        # A log per build, so counting logs limits the builds per day
        (( $(find "$CACHE/logs" -name '*.log' -mmin -1440 | wc -l) < PER_DAY )) || continue
        (( $(df --output=avail -k "$CACHE" | tail -n1) > 4000000 )) || { echo "Zu wenig Speicherplatz"; break; }
        tries[$rev]=$(( ${tries[$rev]:-0} + 1 ))
        log=$CACHE/logs/$rev-${tries[$rev]}.log
        echo "$rev: Build startet (Versuch ${tries[$rev]})"
        bash "$HERE/build_engine.sh" "$rev" > "$log" 2>&1 &
        wait $!
        rc=$?
        echo "$rev: Ende mit $rc, $(tail -n1 "$log")"
        if (( rc == 0 || rc == 3 )); then
            rm -f "$f"
            (( rc == 0 )) || rm -f "$log" # nothing was built, e.g. a made-up version
        elif (( ${tries[$rev]} >= 3 )); then
            echo "Diese RTTR-Version ließ sich nicht automatisch einrichten." > "$ENGINES/$rev.failed"
            rm -f "$f"
        else
            next[$rev]=$(( $(date +%s) + 600 )) # perhaps only the network
        fi
    done
    find "$CACHE/logs" -name '*.log' -mtime +30 -delete
    find "$ENGINES" -maxdepth 1 -name '*.failed' -mmin +1440 -delete # may work by now, e.g. pushed later
    sleep 10 &
    wait $!
done
