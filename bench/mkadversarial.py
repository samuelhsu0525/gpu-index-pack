#!/usr/bin/env python3
# Worst-case packs for pidx's speculative pass 1 (rebuttal):
#   fakechain.pack  real blobs of ~60 KB, each stored as one zlib *stored* block (as deflate does for
#                   incompressible data), whose bytes hold a continuous chain of small fake objects that also
#                   decode. The chain runs across every real object boundary but never lands on a real object
#                   start, so every pass-1 chunk accepts a false offset, walks only fake objects to its end, and
#                   is discarded: the stitch re-walks the whole pack sequentially. Upper bound of the loss.
#   oneblob_rand.pack  a single incompressible blob (nothing to split; deflate emits stored blocks)
#   oneblob_text.pack  a single compressible blob (nothing to split)
# usage: mkadversarial.py <output dir> [size MB, default 1024]
import hashlib, struct, sys, zlib, os

def objhdr(t, size):
    c = (t << 4) | (size & 15); size >>= 4; out = []
    while size:
        out.append(c | 0x80); c = size & 0x7f; size >>= 7
    out.append(c); return bytes(out)

def write_pack(path, n, body_parts):
    h = hashlib.sha1()
    with open(path, 'wb') as f:
        hd = b'PACK' + struct.pack('>II', 2, n); f.write(hd); h.update(hd)
        for b in body_parts: f.write(b); h.update(b)
        f.write(h.digest())

def fakechain(path, total, S=60000, K=4000):
    n = total // (S + 14)
    R = [12 + i * (S + 14) for i in range(n)]          # real object starts
    D = [r + 10 for r in R]                            # real data starts
    L = R[-1] + S + 14
    out = bytearray(L)
    hdr = objhdr(3, S); assert len(hdr) == 3
    for i, r in enumerate(R):
        out[r:r + 10] = hdr + b'\x78\x01' + b'\x01' + struct.pack('<HH', S, S ^ 0xffff)
        out[D[i]:D[i] + 8] = struct.pack('>Q', i)      # unique content per real blob
    fields = []                                        # (pos of 4-byte adler, start, len) computed left to right
    for i in range(n): fields.append((D[i] + S, D[i], S))
    def clear(a, b):                                   # [a,b) must not touch framing or the index bytes
        i = max(0, (a - 12) // (S + 14))
        for j in (i, i + 1):
            if j < n and a < D[j] + 16 and b > R[j]: return False
            if j < n and a < R[j] + S + 14 and b > D[j] + S: return False
        return True
    f = D[0] + 16; nf = 0
    while True:
        e = f + 14 + K
        if not clear(e - 4, e + 10):
            j = (e - 12) // (S + 14) + 1
            if j >= n: break
            e = D[j] + 20
        if e + 10 > L - 14 - 4: break
        k = e - 14 - f; assert k < 65536
        out[f:f + 10] = objhdr(3, k) + b'\x78\x01' + b'\x01' + struct.pack('<HH', k, k ^ 0xffff)
        fields.append((e - 4, f + 10, k)); f = e; nf += 1
    fields.sort()
    for pos, a, ln in fields: out[pos:pos + 4] = struct.pack('>I', zlib.adler32(out[a:a + ln]))
    write_pack(path, n, [bytes(out[12:])])
    print('fakechain: %d real objects, %d fake objects, %.1f MB' % (n, nf, (L + 20) / 1e6))

def oneblob(path, data):
    z = zlib.compress(data, 1)
    write_pack(path, 1, [objhdr(3, len(data)), z])
    print('%s: blob %.1f MB, pack %.1f MB' % (os.path.basename(path), len(data) / 1e6, (len(z) + 32) / 1e6))

out = sys.argv[1]; mb = int(sys.argv[2]) if len(sys.argv) > 2 else 1024
fakechain(os.path.join(out, 'fakechain.pack'), mb << 20)
oneblob(os.path.join(out, 'oneblob_rand.pack'), os.urandom(mb << 20))
words = [b'lorem', b'ipsum', b'dolor', b'sit', b'amet', b'pack', b'index', b'delta', b'object', b'git']
import random; random.seed(1)
line = lambda: b' '.join(random.choice(words) for _ in range(12)) + b'\n'
block = b''.join(line() for _ in range(20000))
oneblob(os.path.join(out, 'oneblob_text.pack'), (block * ((mb << 20) // len(block) + 1))[:mb << 20])
