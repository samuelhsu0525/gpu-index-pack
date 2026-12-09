#!/usr/bin/env python3
# Hand-built packs for edge cases of pidx (used by setup.sh / correctness.sh):
#   dup.pack     the same blob stored twice, with REF_DELTA and OFS_DELTA children (accepted by git >= 2.50)
#   stitch.pack  blob payloads containing fake pack objects, laid out so that with exactly 2 pass-1 chunks
#                (-t 2 --cpt 1) chunk 1 syncs falsely inside one blob and its bogus walk jumps over the real
#                start of the next blob: exercises the stitch re-walk
#   postfail.pack     with 2 pass-1 chunks (-t 2 --cpt 1), chunk 1 accepts a false offset inside a blob (three fake
#                objects decode), then its walk hits a fake object that does not decode: the failure after
#                acceptance only ends that walk; the stitch discards it and the output must equal git's
#   postfail_bad.pack 3000 small blobs; blob 2000 is corrupt (stored block with LEN != ~NLEN) behind correctly
#                accepted chunk starts: the walk stops there, the sequential re-walk confirms the error on the
#                verified chain, and pidx must exit 128 (corrupt pack, no output), like git
# usage: mkspecial.py <output dir>
import hashlib, struct, sys, zlib, os

def objhdr(t, size):
    c = (t << 4) | (size & 15); size >>= 4; out = []
    while size:
        out.append(c | 0x80); c = size & 0x7f; size >>= 7
    out.append(c); return bytes(out)

def ofsenc(d):
    out = [d & 0x7f]; d >>= 7
    while d:
        d -= 1; out.insert(0, 0x80 | (d & 0x7f)); d >>= 7
    return bytes(out)

def varint(n):
    out = []
    while True:
        b = n & 0x7f; n >>= 7
        if n: out.append(b | 0x80)
        else: out.append(b); return bytes(out)

def stored_zlib(data):   # zlib stream made of one final stored block (len < 65536)
    assert len(data) < 65536
    return b'\x78\x01' + b'\x01' + struct.pack('<HH', len(data), len(data) ^ 0xffff) + data + struct.pack('>I', zlib.adler32(data))

def name(t, data):
    return hashlib.sha1(b'%s %d\0' % ({1: b'commit', 2: b'tree', 3: b'blob', 4: b'tag'}[t], len(data)) + data).digest()

def finish(objs, path):
    body = b'PACK' + struct.pack('>II', 2, len(objs)) + b''.join(objs)
    open(path, 'wb').write(body + hashlib.sha1(body).digest())

def delta(src, extra):   # copy all of src, then insert extra
    d = varint(len(src)) + varint(len(src) + len(extra))
    off, n = 0, len(src)
    while n:
        k = min(n, 0x10000)
        cmd = 0x80; args = b''
        for i in range(4):
            if (off >> (8 * i)) & 0xff: cmd |= 1 << i; args += bytes([(off >> (8 * i)) & 0xff])
        for i in range(3):
            v = k if k != 0x10000 else 0
            if (v >> (8 * i)) & 0xff: cmd |= 0x10 << i; args += bytes([(v >> (8 * i)) & 0xff])
        d += bytes([cmd]) + args; off += k; n -= k
    while extra:
        k = extra[:127]; d += bytes([len(k)]) + k; extra = extra[127:]
    return d

def dup_pack(path):
    B = b'base blob content\n' * 50
    objs, offs = [], []
    pos = 12
    def add(raw):
        nonlocal pos
        offs.append(pos); objs.append(raw); pos += len(raw)
    add(objhdr(3, len(B)) + zlib.compress(B))                      # 0: B
    add(objhdr(3, len(B)) + zlib.compress(B))                      # 1: B again (duplicate)
    d1 = delta(B, b'ref child\n')
    add(objhdr(7, len(d1)) + name(3, B) + zlib.compress(d1))       # 2: REF_DELTA on name(B)
    d2 = delta(B + b'ref child\n', b'grandchild\n')
    add(objhdr(7, len(d2)) + name(3, B + b'ref child\n') + zlib.compress(d2))   # 3: REF_DELTA on 2
    d3 = delta(B, b'ofs child of the second copy\n')
    add(objhdr(6, len(d3)) + ofsenc(pos - offs[1]) + zlib.compress(d3))         # 4: OFS_DELTA on 1
    T = b'other\n'
    add(objhdr(3, len(T)) + zlib.compress(T))                      # 5: unrelated blob
    finish(objs, path)

def stitch_pack(path):
    XN, YN = 50000, 30000
    O1 = b'first object\n'
    o1 = objhdr(3, len(O1)) + zlib.compress(O1)
    Z = b'tail object\n'
    z = objhdr(3, len(Z)) + zlib.compress(Z)
    # layout: 12 | o1 | X: hdr(3) + zlib stored(XN) | Y: hdr(3) + zlib stored(YN) | z | trailer
    xh, yh = objhdr(3, XN), objhdr(3, YN)
    x_off = 12 + len(o1); xdata_off = x_off + len(xh) + 2 + 5
    y_off = x_off + len(xh) + 2 + 5 + XN + 4; ydata_off = y_off + len(yh) + 2 + 5
    L = y_off + len(yh) + 2 + 5 + YN + 4 + len(z)
    lo1 = 12 + (L - 12) // 2
    assert xdata_off < lo1 < xdata_off + XN - 6000, (xdata_off, lo1)
    X = bytearray(XN); Y = bytearray(YN)
    # F1: valid small blob inside X, after lo1
    f1_at = lo1 - xdata_off + 500
    F1 = b'fake one\n'; f1 = objhdr(3, len(F1)) + stored_zlib(F1)
    X[f1_at:f1_at + len(f1)] = f1
    # F2: starts right after F1, one stored block whose data covers the rest of X, X's Adler-32, Y's
    # headers, and the first 64 bytes of Y; its Adler-32 sits in Y. Y's own start is never an F boundary.
    f2_at = f1_at + len(f1)
    y_cover = 64
    f2_hdr_len = 3 + 2 + 5                      # objhdr (size < 2^18 -> 3 bytes) + zlib hdr + stored hdr
    k = (XN - f2_at - f2_hdr_len) + 4 + (len(yh) + 2 + 5) + y_cover
    f2h = objhdr(3, k); assert len(f2h) == 3
    head = f2h + b'\x78\x01' + b'\x01' + struct.pack('<HH', k, k ^ 0xffff)
    X[f2_at:f2_at + len(head)] = head
    # X is final now except nothing else depends on it: its adler is fixed
    xadler = struct.pack('>I', zlib.adler32(bytes(X)))
    ystart = yh + b'\x78\x01' + b'\x01' + struct.pack('<HH', YN, YN ^ 0xffff)
    f2data = bytes(X[f2_at + len(head):]) + xadler + ystart + bytes(Y[:y_cover])
    assert len(f2data) == k
    Y[y_cover:y_cover + 4] = struct.pack('>I', zlib.adler32(f2data))
    # F3: valid blob inside Y right after F2
    f3_at = y_cover + 4
    F3 = b'fake three\n'; f3 = objhdr(3, len(F3)) + stored_zlib(F3)
    Y[f3_at:f3_at + len(f3)] = f3
    x = xh + stored_zlib(bytes(X)); y = yh + stored_zlib(bytes(Y))
    assert x.endswith(xadler)
    finish([o1, x, y, z], path)
    assert os.path.getsize(path) - 20 == L

def postfail_pack(path):
    XN = 50000
    O1 = b'first object\n'; o1 = objhdr(3, len(O1)) + zlib.compress(O1)
    Z = b'tail object\n'; z = objhdr(3, len(Z)) + zlib.compress(Z)
    xh = objhdr(3, XN); x_off = 12 + len(o1); xdata_off = x_off + len(xh) + 2 + 5
    L = xdata_off + XN + 4 + len(z)
    lo1 = 12 + (L - 12) // 2
    X = bytearray(XN)
    at = lo1 - xdata_off + 500
    for i in range(3):   # three fake objects that decode: the probe accepts at the first
        F = b'fake %d\n' % i; f = objhdr(3, len(F)) + stored_zlib(F)
        X[at:at + len(f)] = f; at += len(f)
    # fourth fake object: valid object and zlib headers, but its stored block has LEN != ~NLEN -> does not decode
    F = b'broken fake\n'
    bad = objhdr(3, len(F)) + b'\x78\x01' + b'\x01' + struct.pack('<HH', len(F), 0x1234) + F
    X[at:at + len(bad)] = bad
    finish([o1, xh + stored_zlib(bytes(X)), z], path)
    assert os.path.getsize(path) - 20 == L

def postfail_bad_pack(path):
    objs = []
    for i in range(3000):
        D = b'blob number %d\n' % i
        if i == 2000:
            objs.append(objhdr(3, len(D)) + b'\x78\x01' + b'\x01' + struct.pack('<HH', len(D), 0x1234) + D + b'\0\0\0\0')
        else:
            objs.append(objhdr(3, len(D)) + stored_zlib(D))
    finish(objs, path)

out = sys.argv[1]
dup_pack(os.path.join(out, 'dup.pack'))
stitch_pack(os.path.join(out, 'stitch.pack'))
postfail_pack(os.path.join(out, 'postfail.pack'))
postfail_bad_pack(os.path.join(out, 'postfail_bad.pack'))
