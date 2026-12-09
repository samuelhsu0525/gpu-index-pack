#!/usr/bin/env python3
# stdin -> stdout at a fixed rate (Mbit/s), to replay a pack download at a given bandwidth.
# usage: ratelimit.py <Mbit/s> < in > out      (0 = unlimited)
import sys, time
rate = float(sys.argv[1]) * 1e6 / 8; inp, out = sys.stdin.buffer, sys.stdout.buffer
B = 1 << 16; t0 = time.time(); sent = 0
while True:
    b = inp.read(B)
    if not b: break
    out.write(b); sent += len(b)
    if rate > 0:
        d = t0 + sent / rate - time.time()
        if d > 0: time.sleep(d)
out.flush()
