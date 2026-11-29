#!/bin/bash
# Builds the baselines and all datasets into $WORK (see env.sh). Network access and ~80 GB of disk needed.
#   git 2.56.1 (dc = default sha1dc, ossl = OPENSSL_SHA1, i.e. no collision detection),
#   git + Chacon's SIMD sha1dc series, git + Schindelin's Rust sha1dc series (GitGitGadget #2240),
#   gitoxide (max-pure, includes sirocco), bare clones of git/git, linux, llvm-project,
#   repacks with delta depth 10/50/250, a pack with large blobs, a REF_DELTA pack, corrupted packs,
#   hand-built edge-case packs (mkspecial.py), and the weak-scaling slices of the linux pack.
set -e
source "$(dirname "$0")/env.sh"
cd "$WORK"; mkdir -p src inst data
command -v cargo >/dev/null || { echo "cargo (Rust) is required for git >= 2.52 and gitoxide"; exit 1; }

# --- repositories
for r in "git https://github.com/git/git.git" "linux https://github.com/torvalds/linux.git" "llvm https://github.com/llvm/llvm-project.git"; do
  set -- $r; [ -d $1.git ] || git clone --bare -q $2 $1.git
done

# --- git variants
[ -d src/repo.git ] || git init -q --bare src/repo.git
git -C src/repo.git fetch -q "$WORK/git.git" 'refs/tags/v2.56.1:refs/tags/v2.56.1'
git -C src/repo.git fetch -q https://github.com/gitgitgadget/git pull/2240/head:refs/heads/dscho
git -C src/repo.git fetch -q https://github.com/maschwenk/git pull/1/head:refs/heads/chacon
MK="NO_CURL=1 NO_EXPAT=1 NO_TCLTK=1 NO_GETTEXT=1 NO_PERL=1 NO_PYTHON=1 NO_GITWEB=1 NO_INSTALL_HARDLINKS=1"
build_git() { local ref=$1 name=$2; shift 2
  rm -rf src/$name; mkdir -p src/$name; git -C src/repo.git archive $ref | tar -x -C src/$name
  (cd src/$name && make -j"$(nproc)" $MK "$@" prefix="$WORK/inst/$name" all install > ../build_$name.log 2>&1) && echo "built git $name"; }
build_git v2.56.1 dc & build_git v2.56.1 ossl OPENSSL_SHA1=YesPlease & build_git chacon chacon & build_git dscho dscho DC_SHA1_RS=YesPlease & wait

# --- gitoxide
[ -d src/gitoxide ] || git clone -q --depth 1 https://github.com/GitoxideLabs/gitoxide src/gitoxide
(cd src/gitoxide && cargo build -q --release --no-default-features --features max-pure)

G=$GITREF
# --- delta depth variants of git/git
for d in 10 50 250; do [ -d data/d$d ] && continue
  git clone -q --bare --no-local git.git data/d$d; $G -C data/d$d -c pack.threads=32 repack -adfq --depth=$d --window=250; done
# --- git/git + three large compressible blobs (1.0 GB, 600 MB, 300 MB)
if [ ! -d data/big ]; then
  git clone -q --bare --no-local git.git data/big; rm -rf data/bigwt; mkdir data/bigwt; cd data/bigwt; $G init -q
  $G --git-dir="$WORK/linux.git" archive HEAD | head -c 1600000000 > all.tar
  head -c 1000000000 all.tar > big1.tar; tail -c 600000000 all.tar > big2.tar; head -c 300000000 all.tar > big3.tar; rm all.tar
  $G add big1.tar big2.tar big3.tar; $G -c user.name=x -c user.email=x@x commit -qm big; $G push -q "$WORK/data/big" HEAD:refs/heads/bigblobs
  cd "$WORK"; rm -rf data/bigwt; $G -C data/big -c pack.threads=32 repack -adq
fi
# --- REF_DELTA pack (no --delta-base-offset)
[ -f data/ref.pack ] || $G -C git.git pack-objects --revs --all --stdout < /dev/null > data/ref.pack
# --- corrupted copies of the git/git pack (trailer re-hashed so only internal checks can catch them)
if [ ! -d data/corrupt ]; then
  make -C "$HERE/.." build/packscan >/dev/null; "$BIN/packscan" "$(pack_of git)" data/git_tab.bin > /dev/null
  $PY "$HERE/mkcorrupt.py" "$(pack_of git)" data/git_tab.bin data/corrupt
fi
# --- hand-built edge cases: duplicate objects, a pack that forces a stitch re-walk with 2 chunks
[ -f data/special/stitch.pack ] || { mkdir -p data/special; $PY "$HERE/mkspecial.py" data/special; }
# --- weak scaling: the piece containing HEAD of `pack-objects --max-pack-size=206*T MB` (nested prefixes)
mkdir -p data/weak; HEADC=$($G -C linux.git rev-parse HEAD)
mkslice() { local t=$1 d=data/weak/tmp$1; [ -f data/weak/w$t.pack ] && return; rm -rf $d; mkdir -p $d
  $G -C linux.git pack-objects --all --revs --delta-base-offset --max-pack-size=$((206 * t))m "$WORK/$d/p" < /dev/null > /dev/null 2>&1
  for x in $d/*.idx; do $G show-index < $x | grep -q $HEADC && mv ${x%.idx}.pack data/weak/w$t.pack; done; rm -rf $d; }
for t in 1 2 4 8 16; do mkslice $t & done; wait
ln -sf "$(pack_of linux)" data/weak/w32.pack
echo setup-done
