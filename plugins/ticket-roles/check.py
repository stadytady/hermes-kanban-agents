import ctypes as c, os, sys, resource

resource.setrlimit(resource.RLIMIT_FSIZE,(64*1024*1024,)*2)
resource.setrlimit(resource.RLIMIT_CPU,(int(sys.argv[2]),)*2)
lib = c.CDLL("libseccomp.so.2")
lib.seccomp_init.restype = c.c_void_p
ctx = c.c_void_p(lib.seccomp_init(0x7fff0000))
if not ctx:
    raise SystemExit("Cannot set up seccomp")
for name in "socket socketpair ptrace process_vm_readv process_vm_writev kill tkill pidfd_open pidfd_getfd pidfd_send_signal io_uring_setup mount unshare setns setsid setpgid".split():
    nr = lib.seccomp_syscall_resolve_name(name.encode())
    if nr < 0 or lib.seccomp_rule_add(ctx,0x50001,nr,0):
        raise SystemExit("Cannot restrict "+name)
if lib.seccomp_load(ctx):
    raise SystemExit("Cannot activate seccomp")
os.execv("/bin/bash",["bash","--noprofile","--norc","-c",sys.argv[1]])
