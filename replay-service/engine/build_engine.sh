#!/usr/bin/env bash
# Usage: build_engine.sh <revision, at least 8 hex digits, or a tag>
# Result: /engines/<rev8>/{bin/replay-stats,lib/*,share/s25rttr/RTTR,engine.json}
set -euo pipefail

REPO=${ENGINE_REPO:-https://github.com/Return-To-The-Roots/s25client.git}
FORK=${ENGINE_FORK:-https://github.com/rxhan/s25client.git} # searched if the official repository lacks the revision
OLDEST=397f2b2315e997504d4958bfbdea0af815ce559a # v0.9.5, replay format 7
HERE=$(dirname "$(readlink -f "$0")")
ENGINES=${ENGINES_DIR:-/engines}
CACHE=${CACHE_DIR:-/cache}
REV=${1:?"Usage: build_engine.sh <revision|tag>"}

[[ $REV =~ ^([0-9a-f]{8,40}|v[0-9]+(\.[0-9]+)+)$ ]] || { echo "Ungueltige Revision: $REV" >&2; exit 1; }
REV8=${REV:0:8}

# Fresh directory per build, removed on exit
WORK=$(mktemp -d "${CACHE:?}/build.XXXXXX")
trap 'rm -rf "${CACHE:?}/${WORK##*/}"' EXIT

fail() { # permanent failure: jobs waiting for this revision are rejected with this text
    echo "$1" >&2
    if [[ $REV =~ ^[0-9a-f]+$ ]]; then echo "$1" > "$ENGINES/$REV8.failed"; fi
    exit 3
}

GIT_CACHE=$CACHE/s25client.git
[[ -d $GIT_CACHE ]] || git init --quiet --bare "$GIT_CACHE"
# Only branches and tags of the official repository; never pull request refs
git -C "$GIT_CACHE" fetch --prune --tags "$REPO" '+refs/heads/*:refs/heads/*'
find_commit() { # <ref prefix>: sets FULL if REV is a tag there or a commit contained in its branches or tags
    local name=$REV
    [[ $REV == v* ]] && name=$1/tags/$REV
    FULL=$(git -C "$GIT_CACHE" rev-parse --verify --quiet "$name^{commit}") &&
        [[ -n $(git -C "$GIT_CACHE" for-each-ref --contains "$FULL" --count=1 "$1/heads" "$1/tags") ]]
}
SOURCE=$REPO
if ! find_commit refs; then
    # Kept under refs/fork, so the fork can never replace an official branch or tag. No pull requests here either:
    # anyone can open one. If the fork cannot be reached, the build stops here and is tried again later.
    git -C "$GIT_CACHE" fetch --prune --no-tags "$FORK" '+refs/heads/*:refs/fork/heads/*' '+refs/tags/*:refs/fork/tags/*'
    SOURCE=$FORK
    find_commit refs/fork ||
        fail "Diese RTTR-Version ist weder im offiziellen Repository noch im Fork von rxhan zu finden."
fi
REV8=${FULL:0:8}
git -C "$GIT_CACHE" merge-base --is-ancestor "$OLDEST" "$FULL" ||
    fail "Diese RTTR-Version ist zu alt. Unterstützt werden Versionen ab v0.9.5."
echo "== Baue $FULL aus $SOURCE"

SRC=$WORK/src
# The directory changes with every build, the cache should still work
export CCACHE_BASEDIR=$WORK CCACHE_NOHASHDIR=1
git clone --quiet --shared --no-checkout "$GIT_CACHE" "$SRC"
git -C "$SRC" checkout --quiet --detach "$FULL"
# Maps and dev tools are not needed
mapfile -t MODULES < <(git -C "$SRC" config -f "$SRC/.gitmodules" --get-regexp '\.path$' | awk '{print $2}' |
    grep -vE '^(data/RTTR/MAPS|external/dev-tools)$')
git -C "$SRC" submodule update --init --recursive --jobs 4 -- "${MODULES[@]}"

# The first set of patches that fits is used: patches/<rev8> (special cases), default (up to ef9709b6),
# camelcase (after the renaming of all methods), the same two for the fork, whose AddGC has a check of its own.
# s25client.patch belongs to the main repository,
# external__<name>.patch to external/<name>, for compilers and libraries newer than the RTTR version.
apply_patch() { # <dir> <patch>
    if git -C "$1" apply --check "$2" 2>/dev/null; then
        git -C "$1" apply "$2"
    else # already contained?
        git -C "$1" apply --reverse --check "$2" 2>/dev/null
    fi
}
SET=
for s in "$REV8" default camelcase default-fork camelcase-fork; do
    if [[ -f $HERE/patches/$s/s25client.patch ]] && apply_patch "$SRC" "$HERE/patches/$s/s25client.patch"; then
        SET=$s
        break
    fi
done
[[ -n $SET ]] || { echo "Kein Patch passt auf $REV8, bitte engine/patches/$REV8/ anlegen" >&2; exit 4; }
echo "-- Patches: $SET"
for p in "$HERE"/patches/external__*.patch; do
    m=$(basename "$p" .patch)
    apply_patch "$SRC/${m/__//}" "$p" || echo "-- $m: nicht noetig"
done

# Map scripts (campaigns) open windows: make these functions do nothing
sed -E -i '/^void LuaInterfaceGame(Base)?::([mM]sgBox(Ex2?)?|[mM]issionStatement3)\(/,/^\{/ s/^\{/{ return;/' \
    "$SRC/libs/s25main/lua/LuaInterfaceGame.cpp" "$SRC/libs/s25main/lua/LuaInterfaceGameBase.cpp"
(( $(cat "$SRC"/libs/s25main/lua/LuaInterfaceGame{,Base}.cpp | grep -c '^{ return;') == 4 )) ||
    echo "-- Achtung: Fenster aus Kartenskripten nicht vollstaendig abgeschaltet"

STATS=$SRC/extras/replay-stats
cp -r "$HERE/replay-stats" "$STATS"
if grep -q 'void registerWare' "$SRC/libs/s25main/GamePlayer.h"; then
    sed -E -i -f "$HERE/camelcase.sed" "$STATS/main.cpp" "$STATS/compat.h"
fi
echo 'add_subdirectory(replay-stats)' >> "$SRC/extras/CMakeLists.txt"

# Older versions rely on headers that newer compilers no longer include by themselves
cmake -S "$SRC" -B "$WORK/build" -G Ninja -DCMAKE_BUILD_TYPE=Release -DCMAKE_CXX_FLAGS="-include cstdint" -DBUILD_TESTING=OFF \
    -DRTTR_BUILD_UPDATER=OFF -DRTTR_BUNDLE=OFF -DRTTR_ENABLE_WERROR=OFF
cmake --build "$WORK/build" --target replay-stats --parallel "${BUILD_JOBS:-$(nproc)}"

BIN=$(find "$WORK/build" -type f -name replay-stats -perm -u+x | head -n1)
[[ -n $BIN ]] || { echo "replay-stats nicht gefunden" >&2; exit 5; }

OUT=$WORK/engine
mkdir -p "$OUT/bin" "$OUT/lib" "$OUT/share/s25rttr"
cp "$BIN" "$OUT/bin/"
strip "$OUT/bin/replay-stats"
if ldd "$BIN" | grep 'not found'; then exit 5; fi
# Everything but glibc, so the sandbox image needs no matching packages
ldd "$BIN" | awk '$3 ~ /^\// {print $3}' | grep -vE '/(libc|libm|libdl|librt|libpthread|libresolv)\.so' |
    xargs -r cp -L -t "$OUT/lib"
(cd "$SRC/data" && tar c --exclude=RTTR/MAPS --exclude=RTTR/MUSIC RTTR) | tar x -C "$OUT/share/s25rttr"
cat > "$OUT/engine.json" <<J
{"revision": "$FULL", "source": "$SOURCE", "commit_date": "$(git -C "$SRC" show -s --format=%cI "$FULL")", "built": "$(date -u +%FT%TZ)"}
J
# Does it start? (no arguments -> usage text and exit code 1)
USAGE=$(LD_LIBRARY_PATH=$OUT/lib "$OUT/bin/replay-stats" 2>&1 || true)
[[ $USAGE == *Usage* ]] || { echo "Engine startet nicht: $USAGE" >&2; exit 5; }

# Copy next to the final place, then swap in
rm -rf "${ENGINES:?}/${REV8:?}.new"
cp -r "$OUT" "$ENGINES/$REV8.new"
rm -rf "${ENGINES:?}/${REV8:?}" "${ENGINES:?}/${REV8:?}.failed"
mv "$ENGINES/$REV8.new" "$ENGINES/$REV8"
echo "== Fertig: $ENGINES/$REV8"
