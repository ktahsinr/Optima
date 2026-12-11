"""Launch tracer: records every file an app opens while it starts.

Two tracing methods (the first one that works is used):

  bpftrace (eBPF)  Kernel tracepoints sched_process_fork, sched_process_exec and
                   sys_enter_openat print every fork, exec and open in the system.
                   Python then keeps only the app's own process tree.
  fanotify         The kernel's file-access notification API (no eBPF). We mark
                   every disk filesystem and receive an event, with the PID, for
                   every file opened. Python again keeps only the app's processes.

How a trace works:
  1. We start a tiny shell that waits (it will become the app).
  2. We start the tracer and wait until it is ready.
  3. We let the shell continue: it exec()s the app.
  4. After N seconds we stop tracing, close the app and save the file list.
"""
import ctypes
import ctypes.util
import os
import select
import shutil
import signal
import struct
import subprocess
import threading
import time

from . import common as C
from . import prefetch as P

# No maps and no filters inside the kernel: the simplest possible eBPF programs.
BPF_PROGRAM = r"""
BEGIN { printf("READY\n"); }
tracepoint:sched:sched_process_fork { printf("F %d %d\n", pid, args.child_pid); }
tracepoint:sched:sched_process_exec { printf("E %d %s\n", pid, str(args.filename)); }
tracepoint:syscalls:sys_enter_openat { printf("O %d %s\n", pid, str(args.filename)); }
"""

SKIP_PREFIXES = ("/proc/", "/sys/", "/dev/", "/run/", "/tmp/", "/memfd:")


# ------------------------------------------------------------ app control
def find_app_pids(app):
    words = [w[:15] for w in C.app_info(app)["match"]]   # /proc comm is at most 15 chars
    return [p for p in C.all_pids() if C.comm(p) in words]


def close_app(app, timeout=10):
    """Ask the app to quit (SIGTERM), then force it (SIGKILL) if it does not."""
    pids = find_app_pids(app)
    for p in pids:
        try:
            os.kill(p, signal.SIGTERM)
        except OSError:
            pass
    end = time.time() + timeout
    while time.time() < end and find_app_pids(app):
        time.sleep(0.2)
    for p in find_app_pids(app):
        try:
            os.kill(p, signal.SIGKILL)
        except OSError:
            pass
    time.sleep(0.5)
    return bool(pids)


def launch_paused(app):
    """Start a shell that waits for a newline on stdin and then becomes the app."""
    cmd = C.as_user_cmd(C.app_info(app)["cmd"])
    return subprocess.Popen(["sh", "-c", 'read _go; exec "$@"', "sh", *cmd],
                            stdin=subprocess.PIPE, stdout=subprocess.DEVNULL,
                            stderr=subprocess.DEVNULL, text=True, start_new_session=True)


def session_id(pid):
    stat = C.read_file(f"/proc/{pid}/stat")
    try:
        return int(stat.rsplit(")", 1)[1].split()[3])
    except (IndexError, ValueError):
        return None


def mount_table(pid="self"):
    """[(mount point, root inside the filesystem, 'major:minor')] from /proc/<pid>/mountinfo."""
    out = []
    for line in C.read_file(f"/proc/{pid}/mountinfo").splitlines():
        f = line.split(" - ")[0].split()
        if len(f) >= 5:
            out.append((f[4].replace("\\040", " "), f[3].replace("\\040", " "), f[2]))
    return out


def _under(path, prefix):
    return prefix == "/" or path == prefix or path.startswith(prefix.rstrip("/") + "/")


def host_path(pid, path, fd, ns_cache):
    """Turn a path seen by fanotify into the same file's path as we (the host) see it.

    Snap apps run in their own mount namespace, so a file they open may have a
    different path there. We match the file by device number and walk the mount
    tables of both namespaces. Returns None if the file cannot be found from here.
    """
    try:
        st = os.fstat(fd)
    except OSError:
        return None
    try:
        hs = os.stat(path)
        if (hs.st_dev, hs.st_ino) == (st.st_dev, st.st_ino):
            return path
    except OSError:
        pass
    dev = f"{os.major(st.st_dev)}:{os.minor(st.st_dev)}"
    try:
        ns = os.readlink(f"/proc/{pid}/ns/mnt")
    except OSError:
        return None
    if ns not in ns_cache:
        ns_cache[ns] = mount_table(pid)
    if "host" not in ns_cache:
        ns_cache["host"] = mount_table()
    candidates = [m for m in ns_cache[ns] if m[2] == dev and _under(path, m[0])]
    if not candidates:
        return None
    mp, root, _d = max(candidates, key=lambda m: len(m[0]))
    fs_path = os.path.normpath(root.rstrip("/") + "/" + path[len(mp.rstrip("/")):].lstrip("/"))
    for hmp, hroot, hdev in ns_cache["host"]:
        if hdev != dev or not _under(fs_path, hroot):
            continue
        cand = os.path.normpath(hmp.rstrip("/") + "/" + fs_path[len(hroot.rstrip("/")):].lstrip("/"))
        try:
            hs = os.stat(cand)
        except OSError:
            continue
        if (hs.st_dev, hs.st_ino) == (st.st_dev, st.st_ino):
            return cand
    return None


def descendants(root, forks):
    """All PIDs reachable from root through (parent, child) fork records."""
    kids = {}
    for parent, child in forks:
        kids.setdefault(parent, set()).add(child)
    tree, todo = set(), [root]
    while todo:
        p = todo.pop()
        if p in tree:
            continue
        tree.add(p)
        todo.extend(kids.get(p, ()))
    return tree


# ------------------------------------------------------------ method 1: bpftrace
class BpftraceTracer:
    name = "bpftrace"

    def __init__(self):
        self.forks = []            # (parent, child)
        self.opens = []            # (pid, path) in arrival order
        self.cwd = {}              # pid -> working directory, for relative paths
        self.ready = threading.Event()
        self.proc = None
        self.root = 0

    def start(self):
        bpftrace = shutil.which("bpftrace")
        if not bpftrace:
            raise RuntimeError("bpftrace is not installed")
        env = dict(os.environ, BPFTRACE_MAX_STRLEN="200")
        self.proc = subprocess.Popen([bpftrace, "-B", "line", "-e", BPF_PROGRAM],
                                     stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, env=env)
        self.thread = threading.Thread(target=self._reader, daemon=True)
        self.thread.start()
        t0 = time.time()
        while time.time() - t0 < 30:
            if self.ready.wait(0.2):
                return
            if self.proc.poll() is not None:
                break
        self.proc.kill()
        err = self.proc.stderr.read() if self.proc.stderr else ""
        raise RuntimeError("bpftrace did not start: " + (err.strip()[-600:] or "no error text"))

    def _reader(self):
        for line in self.proc.stdout:
            line = line.rstrip("\n")
            if line == "READY":
                self.ready.set()
                continue
            parts = line.split(" ", 2)
            if len(parts) != 3:
                continue
            kind = parts[0]
            try:
                pid = int(parts[1])
            except ValueError:
                continue
            if kind == "F":
                try:
                    self.forks.append((pid, int(parts[2])))
                except ValueError:
                    pass
            elif kind in ("O", "E"):
                path = parts[2]
                if not path.startswith("/") and pid not in self.cwd:
                    try:
                        self.cwd[pid] = os.readlink(f"/proc/{pid}/cwd")
                    except OSError:
                        self.cwd[pid] = None
                self.opens.append((pid, path))

    def watch(self, root_pid):
        self.root = root_pid

    def stop(self):
        self.proc.send_signal(signal.SIGINT)
        try:
            self.proc.wait(10)
        except subprocess.TimeoutExpired:
            self.proc.kill()
        self.thread.join(3)
        tree = descendants(self.root, self.forks)
        out = []
        for pid, path in self.opens:
            if pid not in tree:
                continue
            if not path.startswith("/"):
                base = self.cwd.get(pid)
                if not base:
                    continue
                path = os.path.join(base, path)
            out.append(os.path.normpath(path))
        return out


# ------------------------------------------------------------ method 2: fanotify
FAN_CLOEXEC, FAN_NONBLOCK, FAN_CLASS_NOTIF = 0x1, 0x2, 0x0
FAN_MARK_ADD, FAN_MARK_MOUNT, FAN_MARK_FILESYSTEM = 0x1, 0x10, 0x100
FAN_OPEN, FAN_OPEN_EXEC = 0x20, 0x1000
AT_FDCWD = -100
EVENT = struct.Struct("=IBBHQii")       # struct fanotify_event_metadata (24 bytes)
DISK_FS = {"ext4", "ext3", "ext2", "btrfs", "xfs", "squashfs", "vfat", "f2fs", "fuseblk", "overlay"}


class FanotifyTracer:
    name = "fanotify"

    def __init__(self):
        self.events = []           # (pid, path)
        self.sid = {}              # pid -> session id (the app runs in its own session)
        self.ns_cache = {}         # mount namespace -> its mount table
        self.tree = set()
        self.root = 0
        self.running = False

    def start(self):
        libc = ctypes.CDLL(ctypes.util.find_library("c"), use_errno=True)
        libc.fanotify_init.argtypes = [ctypes.c_uint, ctypes.c_uint]
        libc.fanotify_mark.argtypes = [ctypes.c_int, ctypes.c_uint, ctypes.c_uint64, ctypes.c_int, ctypes.c_char_p]
        flags = os.O_RDONLY | getattr(os, "O_LARGEFILE", 0) | os.O_CLOEXEC
        self.fd = libc.fanotify_init(FAN_CLASS_NOTIF | FAN_CLOEXEC | FAN_NONBLOCK, flags)
        if self.fd < 0:
            raise RuntimeError(f"fanotify_init failed: {os.strerror(ctypes.get_errno())}")
        marked, seen = 0, set()
        for line in C.read_file("/proc/self/mountinfo").splitlines():
            left, _, right = line.partition(" - ")
            fields = left.split()
            if len(fields) < 5 or not right:
                continue
            mnt = fields[4].replace("\\040", " ")
            fstype = right.split()[0]
            if fstype not in DISK_FS or mnt in seen:
                continue
            seen.add(mnt)
            # FAN_MARK_FILESYSTEM watches the whole filesystem, also where it is mounted
            # again inside another mount namespace (snap apps such as Firefox run in
            # their own namespace). FAN_OPEN_EXEC needs Linux 5.0. Try the best first.
            done = False
            for how in (FAN_MARK_FILESYSTEM, FAN_MARK_MOUNT):
                for mask in (FAN_OPEN | FAN_OPEN_EXEC, FAN_OPEN):
                    if libc.fanotify_mark(self.fd, FAN_MARK_ADD | how, mask, AT_FDCWD, mnt.encode()) == 0:
                        marked += 1
                        done = True
                        break
                if done:
                    break
        if not marked:
            os.close(self.fd)
            raise RuntimeError("fanotify could not watch any filesystem")
        self.running = True
        self.reader = threading.Thread(target=self._read_loop, daemon=True)
        self.reader.start()

    def _read_loop(self):
        me = os.getpid()
        while self.running:
            r, _, _ = select.select([self.fd], [], [], 0.2)
            if not r:
                continue
            try:
                buf = os.read(self.fd, 256 * 1024)
            except BlockingIOError:
                continue
            except OSError:
                break
            off = 0
            while off + EVENT.size <= len(buf):
                event_len, _v, _r, _ml, _mask, fd, pid = EVENT.unpack_from(buf, off)
                if event_len < EVENT.size:
                    break
                off += event_len
                if fd < 0:
                    continue
                try:
                    if pid != me:
                        if pid not in self.sid:
                            self.sid[pid] = session_id(pid)
                        path = host_path(pid, os.readlink(f"/proc/self/fd/{fd}"), fd, self.ns_cache)
                        if path:
                            self.events.append((pid, path))
                except OSError:
                    pass
                finally:
                    os.close(fd)

    def watch(self, root_pid):
        """fanotify has no fork events, so we poll /proc for the app's process tree."""
        self.tree = {root_pid}
        self.root = root_pid

        def poll():
            while self.running:
                kids = C.children_map()
                for p in list(self.tree):
                    self.tree.update(C.process_tree(p, kids))
                time.sleep(0.05)
        self.poller = threading.Thread(target=poll, daemon=True)
        self.poller.start()

    def stop(self):
        self.running = False
        self.reader.join(2)
        self.poller.join(2)
        os.close(self.fd)
        # A process belongs to the app if we saw it in the tree, or if it is in the
        # app's session (short-lived helpers may exit before the next /proc poll).
        return [os.path.normpath(p) for pid, p in self.events
                if pid in self.tree or self.sid.get(pid) == self.root]


# ------------------------------------------------------------ trace + learn
def start_tracer(method="auto", verbose=True):
    methods = {"bpftrace": [BpftraceTracer], "fanotify": [FanotifyTracer],
               "auto": [BpftraceTracer, FanotifyTracer]}[method]
    errors = []
    for cls in methods:
        t = cls()
        try:
            t.start()
            return t
        except RuntimeError as e:
            errors.append(f"{cls.name}: {e}")
            if verbose and cls is not methods[-1]:
                print(f"Note: {cls.name} did not work, so SDO uses {methods[-1].name} instead.")
    raise SystemExit("No tracing method worked:\n" + "\n".join(errors))


def trace_launch(app, seconds=15, method="auto", verbose=True):
    """Launch `app`, trace its opens for `seconds`, close it. Returns ([(path, size)], seconds, method)."""
    if find_app_pids(app):
        print(f"{app} is already running; closing it first so we see a real start-up.")
        close_app(app)

    tracer = start_tracer(method, verbose)
    app_proc = launch_paused(app)
    tracer.watch(app_proc.pid)
    t0 = time.time()
    app_proc.stdin.write("\n")
    app_proc.stdin.close()
    if verbose:
        print(f"Tracing {app} with {tracer.name} for {seconds} s ... (let it open, do not click anything)")
    time.sleep(seconds)
    paths = tracer.stop()
    elapsed = time.time() - t0
    close_app(app)

    files, seen = [], set()
    for path in paths:
        if path in seen or path.startswith(SKIP_PREFIXES):
            continue
        seen.add(path)
        try:
            st = os.stat(path)
        except OSError:
            continue
        if os.path.isfile(path) and st.st_size > 0:
            files.append((path, st.st_size))
    return files, elapsed, tracer.name


def learn(app, runs=1, seconds=15, method="auto"):
    for i in range(runs):
        files, secs, used = trace_launch(app, seconds, method)
        if not files:
            print(f"Launch {i + 1}/{runs}: no files recorded for {app} (did it open?). Not saved.")
            continue
        tid, coverage = P.save_trace(app, files, secs)
        total = sum(s for _p, s in files) / 2**20
        msg = (f"Launch {i + 1}/{runs}: {app} opened {len(files)} files ({total:.1f} MB), traced with {used}. "
               f"Saved as trace #{tid}.")
        if coverage is not None:
            msg += f" The old prefetch list already covered {coverage * 100:.0f}% of these bytes."
        print(msg)
        if total < 30 and app in ("firefox", "thunderbird"):
            print(f"  Warning: {total:.0f} MB is small for {app}. Did its window really open? "
                  "If not, run the learn command again.")
        if i + 1 < runs:
            time.sleep(2)
