#!/usr/bin/env python3
import sys
# stdin: "<objectsize> <deltabase> <objectname>" from git cat-file --batch-all-objects
Z='0'*40
idx={}; size=[]; base=[]
for line in sys.stdin:
    s,b,n=line.split()
    idx[n]=len(size); size.append(int(s)); base.append(b)
N=len(size)
bi=[-1 if b==Z else idx[b] for b in base]; del base, idx
dep=[-1]*N
for i in range(N):
    st=[]; j=i
    while j!=-1 and dep[j]<0: st.append(j); j=bi[j]
    d=0 if j==-1 else dep[j]+1
    for k in reversed(st): dep[k]=d; d+=1
haskid=[False]*N
for i in range(N):
    if bi[i]>=0: haskid[bi[i]]=True
D=max(dep)+1
lv=[0]*D; lvk=[0]*D; cnt=[0]*D
for i in range(N):
    lv[dep[i]]+=size[i]; cnt[dep[i]]+=1
    if haskid[i]: lvk[dep[i]]+=size[i]
G=1e9
print("objects %d  deltas %d  reconstructed total %.1f GB  max obj %.1f MB"%(N,sum(1 for x in bi if x>=0),sum(size)/G,max(size)/1e6))
peak=0;pd=0
for d in range(D):
    p=lv[d]+(lvk[d-1] if d else 0)
    if p>peak: peak,pd=p,d
print("level-sync peak (level d outputs + level d-1 bases with children): %.1f GB at d=%d"%(peak/G,pd))
print("bases-with-children total %.1f GB"%(sum(lvk)/G))
for d in range(min(D,8)): print(" d%-2d n=%-8d out %.1f GB  withkids %.1f GB"%(d,cnt[d],lv[d]/G,lvk[d]/G))
