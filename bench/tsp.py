#!/usr/bin/env python3
import sys,time
t0=time.time();buf=b"";seen=set()
while True:
    c=sys.stdin.buffer.read(1)
    if not c: break
    if c in (b"\r",b"\n"):
        s=buf.decode(errors="ignore");buf=b""
        k=s.split(":")[0]
        if k and k not in seen: seen.add(k);print("%7.2f start %s"%(time.time()-t0,k))
        if "done" in s: print("%7.2f %s"%(time.time()-t0,s.strip()))
    else: buf+=c
print("%7.2f end"%(time.time()-t0))
