"""Launch history (SQLite) and the prefetcher.

The tracer (tracer.py) records which files an app opens while it starts.
This module stores those traces, turns them into a ranked file list, and
loads that list into the page cache with posix_fadvise(POSIX_FADV_WILLNEED),
so the next launch reads from RAM instead of disk.
"""
import ctypes
import ctypes.util
import mmap
import os
import sqlite3
import time

from . import common as C

DEFAULT_BUDGET_MB = 300
SCHEMA = """
CREATE TABLE IF NOT EXISTS traces(
    id INTEGER PRIMARY KEY, app TEXT, time REAL, files INTEGER, bytes INTEGER,
    seconds REAL, coverage REAL);
CREATE TABLE IF NOT EXISTS trace_files(
    trace_id INTEGER, seq INTEGER, path TEXT, size INTEGER);
CREATE TABLE IF NOT EXISTS prefetch_log(
    id INTEGER PRIMARY KEY, app TEXT, time REAL, files INTEGER, bytes INTEGER,
    seconds REAL, cached_before REAL, cached_after REAL);
"""


def db(readonly=False):
    if readonly:
        if not os.path.exists(C.DB_FILE):
            return None
        con = sqlite3.connect(f"file:{C.DB_FILE}?mode=ro", uri=True)
    else:
        os.makedirs(C.DATA_DIR, exist_ok=True)
        os.chmod(C.DATA_DIR, 0o755)
        con = sqlite3.connect(C.DB_FILE)
        con.executescript(SCHEMA)
        os.chmod(C.DB_FILE, 0o644)
    return con


# ------------------------------------------------------------ page-cache residency (mincore)
_libc = ctypes.CDLL(ctypes.util.find_library("c"), use_errno=True)
_libc.mmap.restype = ctypes.c_void_p
_libc.mmap.argtypes = [ctypes.c_void_p, ctypes.c_size_t, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_long]
_libc.munmap.argtypes = [ctypes.c_void_p, ctypes.c_size_t]
_libc.mincore.argtypes = [ctypes.c_void_p, ctypes.c_size_t, ctypes.POINTER(ctypes.c_ubyte)]
PAGE = os.sysconf("SC_PAGE_SIZE")
MAP_FAILED = ctypes.c_void_p(-1).value


def cached_bytes(path):
    """How many bytes of a file are in RAM right now (page cache), using mincore()."""
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW)
    except OSError:
        return 0, 0
    try:
        size = os.fstat(fd).st_size
        if size == 0:
            return 0, 0
        addr = _libc.mmap(None, size, mmap.PROT_READ, mmap.MAP_SHARED, fd, 0)
        if addr in (None, MAP_FAILED):
            return 0, size
        try:
            pages = (size + PAGE - 1) // PAGE
            vec = (ctypes.c_ubyte * pages)()
            if _libc.mincore(addr, size, vec) != 0:
                return 0, size
            resident = sum(b & 1 for b in vec)
            return min(resident * PAGE, size), size
        finally:
            _libc.munmap(addr, size)
    finally:
        os.close(fd)


def cached_fraction(paths):
    total = res = 0
    for p in paths:
        r, s = cached_bytes(p)
        res += r
        total += s
    return (res / total) if total else 0.0


# ------------------------------------------------------------ history -> file list
def save_trace(app, files, seconds):
    """files: list of (path, size) in first-open order. Returns (trace_id, coverage)."""
    con = db()
    old = {p for p, _s in file_list(app, budget_mb=10**6, con=con)}
    total = sum(s for _p, s in files)
    hit = sum(s for p, s in files if p in old)
    coverage = (hit / total) if (old and total) else None
    cur = con.execute("INSERT INTO traces(app,time,files,bytes,seconds,coverage) VALUES(?,?,?,?,?,?)",
                      (app, time.time(), len(files), total, seconds, coverage))
    tid = cur.lastrowid
    con.executemany("INSERT INTO trace_files(trace_id,seq,path,size) VALUES(?,?,?,?)",
                    [(tid, i, p, s) for i, (p, s) in enumerate(files)])
    con.commit()
    con.close()
    return tid, coverage


def file_list(app, budget_mb=DEFAULT_BUDGET_MB, history=5, con=None):
    """Rank files from the last `history` launches of an app.

    Files seen in more launches come first; ties go to the file opened earlier
    in the launch. The list stops at the size budget.
    """
    own = con is None
    con = con or db(readonly=True)
    if con is None:
        return []
    ids = [r[0] for r in con.execute(
        "SELECT id FROM traces WHERE app=? ORDER BY time DESC LIMIT ?", (app, history))]
    if not ids:
        if own:
            con.close()
        return []
    q = ("SELECT path, COUNT(DISTINCT trace_id), AVG(seq) FROM trace_files WHERE trace_id IN (%s) "
         "GROUP BY path ORDER BY COUNT(DISTINCT trace_id) DESC, AVG(seq) ASC" % ",".join("?" * len(ids)))
    rows = con.execute(q, ids).fetchall()
    if own:
        con.close()
    budget = budget_mb * 2**20
    out, used = [], 0
    for path, _count, _seq in rows:
        try:
            st = os.stat(path)
        except OSError:
            continue
        if not os.path.isfile(path):
            continue
        if used + st.st_size > budget:
            continue
        out.append((path, st.st_size))
        used += st.st_size
    return out


def apps_summary():
    con = db(readonly=True)
    if con is None:
        return []
    rows = con.execute(
        "SELECT app, COUNT(*), MAX(time), AVG(files), AVG(bytes) FROM traces GROUP BY app ORDER BY app").fetchall()
    out = []
    for app, n, last, files, size in rows:
        cov = con.execute("SELECT coverage FROM traces WHERE app=? AND coverage IS NOT NULL "
                          "ORDER BY time DESC LIMIT 1", (app,)).fetchone()
        pf = con.execute("SELECT files, bytes, seconds, cached_after FROM prefetch_log WHERE app=? "
                         "ORDER BY time DESC LIMIT 1", (app,)).fetchone()
        out.append({"app": app, "launches": n, "last": last, "avg_files": files, "avg_mb": (size or 0) / 2**20,
                    "coverage": cov[0] if cov else None, "last_prefetch": pf})
    con.close()
    return out


# ------------------------------------------------------------ the prefetcher
def prefetch(app, budget_mb=DEFAULT_BUDGET_MB, wait=True, quiet=False):
    """Load an app's learned files into the page cache. Returns a stats dict."""
    files = file_list(app, budget_mb)
    if not files:
        raise SystemExit(f"No launch history for '{app}'. Run: sudo sdo learn {app}")
    paths = [p for p, _s in files]
    before = cached_fraction(paths)
    t0 = time.time()
    done = 0
    for path, _size in files:          # in launch order, so the first-needed files come first
        try:
            fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW)
        except OSError:
            continue
        try:
            os.posix_fadvise(fd, 0, 0, os.POSIX_FADV_WILLNEED)   # ask the kernel to read ahead
            done += 1
        finally:
            os.close(fd)
    after = cached_fraction(paths)
    if wait:
        # WILLNEED starts the reads but does not wait for them. Wait until the
        # data is really in RAM (or 30 s), so benchmarks measure a finished prefetch.
        # Stop at 98 %, or when the cached amount has not grown for 1 s (some files
        # can never be fully cached, e.g. when RAM is short), or after 30 s.
        deadline = time.time() + 30
        best, best_t = after, time.time()
        while after < 0.98 and time.time() < deadline and time.time() - best_t < 1.0:
            time.sleep(0.2)
            after = cached_fraction(paths)
            if after > best + 0.002:
                best, best_t = after, time.time()
    secs = time.time() - t0
    total = sum(s for _p, s in files)
    stats = {"app": app, "files": done, "bytes": total, "seconds": secs,
             "cached_before": before, "cached_after": after}
    con = db()
    con.execute("INSERT INTO prefetch_log(app,time,files,bytes,seconds,cached_before,cached_after) "
                "VALUES(?,?,?,?,?,?,?)", (app, time.time(), done, total, secs, before, after))
    con.commit()
    con.close()
    if not quiet:
        print(f"Prefetched {done} files ({total / 2**20:.1f} MB) for {app} in {secs:.2f} s. "
              f"In RAM before: {before * 100:.0f}%, after: {after * 100:.0f}%")
    return stats


def forget(app):
    """Delete all learned launches of an app."""
    con = db()
    ids = [r[0] for r in con.execute("SELECT id FROM traces WHERE app=?", (app,))]
    con.executemany("DELETE FROM trace_files WHERE trace_id=?", [(i,) for i in ids])
    con.execute("DELETE FROM traces WHERE app=?", (app,))
    con.execute("DELETE FROM prefetch_log WHERE app=?", (app,))
    con.commit()
    con.close()
    return len(ids)
