#!/bin/bash
# Worst cases for the speculative pass 1 (rebuttal): packs from mkadversarial.py in data/adv.
#   fakechain     every chunk guesses wrong and is discarded; the stitch re-walks the whole pack sequentially
#   oneblob_*     one object: nothing to split (incompressible / compressible content)
source "$(dirname "$0")/env.sh"; cd "$WORK"
for r in 1 2 3; do for f in fakechain oneblob_rand oneblob_text; do P=data/adv/$f.pack; cat $P > /dev/null
  gitrun dc $THREADS $P $f
  pidxrun pidx 1 $P $f --sha1=dc
  pidxrun pidx $THREADS $P $f --sha1=dc
  pidxrun pidx-rs $THREADS $P $f --sha1=dc-rs
done; done
echo "#### fakechain: threads and chunks"
P=data/adv/fakechain.pack
for t in 2 4 8 16 32; do pidxrun pidx $t $P fakechain --sha1=dc; done
for c in 1 4 64; do pidxrun pidx $THREADS $P fakechain --sha1=dc --cpt $c; done
