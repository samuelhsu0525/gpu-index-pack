# Instrument git index-pack (builtin/index-pack.c) for the rebuttal phase breakdown (E1): print elapsed
# time after each phase of cmd_index_pack to stderr.  usage: mkgitprof.py <git-src>/builtin/index-pack.c, then build git.
import re,sys
p=sys.argv[1]; s=open(p).read()
s=s.replace("\tcurr_pack = open_pack_file(pack_name);\n","\tstruct timespec prof_ts; clock_gettime(CLOCK_MONOTONIC, &prof_ts); double prof_t0 = prof_ts.tv_sec + prof_ts.tv_nsec / 1e9;\n#define PROF(x) do { clock_gettime(CLOCK_MONOTONIC, &prof_ts); fprintf(stderr, \"\\nPROF %-12s %.3f\\n\", x, prof_ts.tv_sec + prof_ts.tv_nsec / 1e9 - prof_t0); } while (0)\n\tcurr_pack = open_pack_file(pack_name);\n",1)
for a,tag in [("\tparse_pack_objects(pack_hash);\n","pass1"),("\tresolve_deltas(&opts);\n","resolve"),("\tconclude_pack(fix_thin_pack, curr_pack, pack_hash);\n","conclude"),("\tfree(ref_deltas);\n","free_deltas"),
              ("\t\t\t\t    nr_objects, &opts, pack_hash);\n","write_idx"),("\t\t\t\t\t\tpack_hash, opts.flags);\n","write_rev")]:
    assert s.count(a)>=1,a; i=s.index(a, s.index("prof_t0")); s=s[:i]+a+"\tPROF(\"%s\");\n"%tag+s[i+len(a):]
a="\telse\n\t\tclose(input_fd);\n"; i=s.index(a, s.index("prof_t0")); s=s[:i]+a+"\tPROF(\"final\");\n"+s[i+len(a):]
open(p,"w").write(s)
