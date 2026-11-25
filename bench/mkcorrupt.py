#!/usr/bin/env python3
# make corrupted copies of a pack whose trailer checksum is recomputed (so only internal checks can catch them)
import sys, hashlib, random, os, struct
src, tab, outdir = sys.argv[1], sys.argv[2], sys.argv[3]
data = bytearray(open(src, 'rb').read())
f = open(tab, 'rb'); n, maxu = struct.unpack('<QQ', f.read(16))
ents = [struct.unpack('<QQQ', f.read(24)) for _ in range(n)]   # (rawdeflate_off, clen-6, size)
random.seed(1)
def fix(b):
    b[-20:] = hashlib.sha1(b[:-20]).digest(); return b
cases = {}
for k in range(4):     # flip a byte inside some object's deflate data
    o, c, s = ents[random.randrange(n)]
    while c < 16: o, c, s = ents[random.randrange(n)]
    b = bytearray(data); b[o + c // 2] ^= 0x5a; cases['flip_data_%d' % k] = fix(b)
o, c, s = ents[n // 2]; b = bytearray(data); b[o + c + 1] ^= 1; cases['flip_adler'] = fix(b)          # Adler-32 byte
o, c, s = ents[n // 3]; b = bytearray(data); b[o - 3] ^= 0x01; cases['flip_header'] = fix(b)         # zlib header / obj header area
b = bytearray(data); b[-1] ^= 1; cases['bad_trailer'] = b
b = bytearray(data[:len(data) // 2]) + bytearray(20); cases['truncated'] = fix(b)
os.makedirs(outdir, exist_ok=True)
for k, b in cases.items(): open(os.path.join(outdir, k + '.pack'), 'wb').write(b)
print(' '.join(cases))
