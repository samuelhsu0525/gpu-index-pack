# Shared settings and helpers for the benchmark scripts. Override any variable by exporting it first.
#   WORK     working directory for git builds, datasets and outputs (needs ~80 GB free)
#   BIN      directory with the pidx binaries (default: ../build)
HERE=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)
export WORK=${WORK:-$HERE/../work}
export BIN=${BIN:-$HERE/../build}
export PY=${PY:-python3}
export THREADS=${THREADS:-32}
export GITREF=${GITREF:-$WORK/inst/dc/bin/git}          # reference git, built by setup.sh
export GIX=${GIX:-$WORK/src/gitoxide/target/release/gix}
export CUDA_VISIBLE_DEVICES=${CUDA_VISIBLE_DEVICES:-0}
mkdir -p "$WORK/out"
OUT=$WORK/out

pack_of() { ls "$WORK/$1.git/objects/pack/"*.pack | head -1; }     # pack_of linux -> path of its pack
load()    { cut -d' ' -f1 /proc/loadavg; }

# pidxrun <binary> <threads> <pack> <tag> [options...]   (prints pidx's own phase timers)
pidxrun() { local b=$1 t=$2 p=$3 tag=$4 input; shift 4
  if [[ $b == pidx-gpu* && -n ${GPU_BUDGET:-} ]]; then set -- --budget "$GPU_BUDGET" "$@"; fi
  echo "## $b T=$t $tag $* load=$(load)"; rm -f "$OUT/b.idx" "$OUT/b.rev"
  case $p in */*.git/objects/pack/*) input=${p%/objects/pack/*}; input=${input##*/}; echo "  input_repo=${input%.git}";; esac
  "$BIN/$b" -t "$t" "$@" -o "$OUT/b.idx" --rev "$OUT/b.rev" "$p" 2>&1 | sed 's/^/  /'; }
# gitrun <variant> <threads> <pack> <tag>   (variant = dc | ossl | chacon | dscho, see setup.sh)
gitrun() { echo "## git $1 T=$2 $4 load=$(load)"
  /usr/bin/time -f "TOTAL %e s RSS %M KB" "$WORK/inst/$1/bin/git" index-pack --threads="$2" -v --rev-index -o "$OUT/g.idx" "$3" 2>&1 >/dev/null | $PY -u "$HERE/tsp.py"; }
# gixrun <threads> <pack> <tag>
gixrun() { echo "## gix T=$1 $3 load=$(load)"; rm -rf "$OUT/gx"; mkdir -p "$OUT/gx"
  /usr/bin/time -f "TOTAL %e s RSS %M KB" "$GIX" --threads "$1" free pack index create -p "$2" "$OUT/gx" 2>&1 | grep TOTAL; }
