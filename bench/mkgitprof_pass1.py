# Instrument the components of git index-pack's serial pass 1 (parse_pack_objects): zlib inflate, sha1dc of
# non-delta objects, sha1dc of the whole pack, CRC32, read(), and sha1_object(); prints "PASS1 <name> <s>" lines
# when pass 1 ends.  Run after mkgitprof.py (it adds the phase timers).
# usage: mkgitprof_pass1.py <git-src>/builtin/index-pack.c, then build git.
import sys
p = sys.argv[1]; s = open(p).read()
def sub(a, b, n=1):
    global s
    assert s.count(a) >= n, a; s = s.replace(a, b, n)

timers = ['inflate', 'hash_obj', 'hash_pack', 'crc32', 'read', 'sha1_object']
head = ('#include <time.h>\nstatic double prof_acc[%d]; enum { %s };\n' % (len(timers), ', '.join('P_' + t for t in timers)) +
        'static inline double prof_now(void) { struct timespec t; clock_gettime(CLOCK_MONOTONIC, &t); return t.tv_sec + t.tv_nsec / 1e9; }\n'
        '#define TIMED(k, stmt) do { double prof_s = prof_now(); stmt; prof_acc[k] += prof_now() - prof_s; } while (0)\n')
sub('static void flush(void)\n', head + 'static void flush(void)\n')
sub('\t\tgit_hash_update(&input_ctx, input_buffer, input_offset);\n',
    '\t\tTIMED(P_hash_pack, git_hash_update(&input_ctx, input_buffer, input_offset));\n')
sub('\t\tssize_t ret = xread(input_fd, input_buffer + input_len,\n\t\t\t\tsizeof(input_buffer) - input_len);\n',
    '\t\tssize_t ret; TIMED(P_read, ret = xread(input_fd, input_buffer + input_len,\n\t\t\t\tsizeof(input_buffer) - input_len));\n')
sub('\tinput_crc32 = crc32(input_crc32, input_buffer + input_offset, bytes);\n',
    '\tTIMED(P_crc32, input_crc32 = crc32(input_crc32, input_buffer + input_offset, bytes));\n')
# unpack_entry_data: the inflate loop and the object hash
i = s.index('static void *unpack_entry_data(')
j = s.index('static void *unpack_raw_entry(', i)
body = s[i:j]
body = body.replace('\t\tstatus = git_inflate(&stream, 0);\n', '\t\tTIMED(P_inflate, status = git_inflate(&stream, 0));\n', 1)
body = body.replace('\t\t\tgit_hash_update(&c, last_out, stream.next_out - last_out);\n',
                    '\t\t\tTIMED(P_hash_obj, git_hash_update(&c, last_out, stream.next_out - last_out));\n', 1)
body = body.replace('\t\tgit_hash_final_oid(oid, &c);\n', '\t\tTIMED(P_hash_obj, git_hash_final_oid(oid, &c));\n', 1)
assert body.count('TIMED') == 3, body
s = s[:i] + body + s[j:]
# sha1_object() calls made from pass 1
i = s.index('static void parse_pack_objects(')
j = s.index('\n}\n', i)
body = s[i:j]
a = '\t\t\tsha1_object(data, NULL, obj->size, obj->type,\n\t\t\t\t    &obj->idx.oid);\n'
assert a in body; body = body.replace(a, '\t\t\tTIMED(P_sha1_object, sha1_object(data, NULL, obj->size, obj->type,\n\t\t\t\t    &obj->idx.oid));\n', 1)
s = s[:i] + body + s[j:]
# report at the pass-1 phase timer added by mkgitprof.py
dump = ''.join('fprintf(stderr, "PASS1 %%-12s %%.3f\\n", "%s", prof_acc[P_%s]); ' % (t, t) for t in timers)
sub('\tPROF("pass1");\n', '\tPROF("pass1");\n\t' + dump + '\n')
open(p, 'w').write(s)
