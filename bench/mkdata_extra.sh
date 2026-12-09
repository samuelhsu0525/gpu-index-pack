#!/bin/bash
# Extra datasets (rebuttal): small repositories, binary-heavy repositories, a large REF_DELTA pack, and
# incremental packs like those of a fetch (complete, not thin), all in data/extra/<name>.pack
# Clones use GITNET (default: the system git), since the reference git may be built without https support.
source "$(dirname "$0")/env.sh"; cd "$WORK"; G=$GITREF; mkdir -p data/extra
for u in sindresorhus/awesome madler/zlib jqlang/jq libgit2/libgit2 curl/curl redis/redis \
         godotengine/godot-demo-projects twitter/twemoji; do n=$(basename $u)
  [ -f data/extra/$n.pack ] && continue
  rm -rf data/extra/$n.git; ${GITNET:-git} clone -q --bare https://github.com/$u data/extra/$n.git
  ln -sf "$(ls $WORK/data/extra/$n.git/objects/pack/*.pack)" data/extra/$n.pack
  echo "$n $(git -C data/extra/$n.git rev-parse HEAD) $(stat -c %s data/extra/$n.pack)"
done
# large pack with REF_DELTA instead of OFS_DELTA (pack-objects without --delta-base-offset, deltas reused)
[ -f data/extra/llvm_ref.pack ] || $G -C llvm.git -c pack.threads=$THREADS pack-objects --revs --all --stdout < /dev/null > data/extra/llvm_ref.pack
# incremental packs of linux (what a fetch of one release candidate / one release / four releases brings)
for r in v7.4-rc3..v7.4-rc4 v7.3..v7.4-rc4 v7.0..v7.4-rc4; do n=inc_${r//../_}
  [ -f data/extra/$n.pack ] || printf '%s\n^%s\n' ${r#*..} ${r%..*} | $G -C linux.git -c pack.threads=$THREADS pack-objects --revs --delta-base-offset --stdout > data/extra/$n.pack
done
ls -laL data/extra/*.pack
