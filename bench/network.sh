#!/bin/bash
# Indexing during a clone (rebuttal). git indexes while the pack arrives (pass 1 overlaps the download);
# pidx starts after the download. The pack stream is replayed at fixed bandwidths with ratelimit.py:
#   git:  ratelimit | git index-pack --stdin          (what a clone does)
#   pidx: ratelimit > file; pidx file                 (download, then index)
# plus one real clone from GitHub of each repo to measure the network bandwidth actually available.
source "$(dirname "$0")/env.sh"; cd "$WORK"
G=$GITREF; RL="$PY $HERE/ratelimit.py"; mkdir -p $OUT/net
for repo in git linux llvm; do P=$(pack_of $repo); cat $P > /dev/null
  for bw in 100 400 1000 0; do
    echo "## net git $repo bw=$bw load=$(load)"
    rm -rf $OUT/net/g.git; $G init -q --bare $OUT/net/g.git
    /usr/bin/time -f "TOTAL %e s" bash -c "$RL $bw < $P | $G -C $OUT/net/g.git index-pack --stdin --threads=$THREADS --rev-index > /dev/null" 2>&1 | tail -1
    echo "## net pidx $repo bw=$bw load=$(load)"
    /usr/bin/time -f "DOWNLOAD %e s" bash -c "$RL $bw < $P > $OUT/net/p.pack" 2>&1 | tail -1
    "$BIN/pidx-gpu-rs" -t $THREADS --gpu --sha1=dc-rs -o $OUT/net/p.idx --rev $OUT/net/p.rev $OUT/net/p.pack | grep -o 'total [0-9.]* s' | sed 's/^/GPU /'
    "$BIN/pidx-rs" -t $THREADS --sha1=dc-rs -o $OUT/net/p.idx --rev $OUT/net/p.rev $OUT/net/p.pack | grep -o 'total [0-9.]* s' | sed 's/^/RS /'
    rm -f $OUT/net/p.pack
  done
done
rm -rf $OUT/net
# real clones from GitHub: network bandwidth available here, and git's own clone timeline
for u in git/git torvalds/linux; do
  echo "## clone $u load=$(load)"; rm -rf $OUT/clone.git
  /usr/bin/time -f "TOTAL %e s" ${GITNET:-git} clone --bare --progress https://github.com/$u $OUT/clone.git 2>&1 | $PY -u "$HERE/tsp.py"
  du -sb $OUT/clone.git/objects/pack/*.pack; rm -rf $OUT/clone.git
done
