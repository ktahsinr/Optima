"""The two experiments. Each runs every test with SDO off and on, alternating,
and saves one CSV row per run to ~/sdo/results/.

  sudo sdo bench boost    Experiment 1: focus booster under heavy CPU load
  sudo sdo bench launch   Experiment 2: cold app launch with and without prefetch
"""
import csv
import os
import subprocess
import sys
import time

from . import common as C
from . import prefetch as P
from . import probe
from . import tracer

PKG_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def results_dir():
    _n, _u, _g, home = C.desktop_user()
    d = os.path.join(home, "sdo", "results")
    os.makedirs(d, exist_ok=True)
    C.chown_to_user(d)
    return d


def append_row(name, row):
    path = os.path.join(results_dir(), name)
    new = not os.path.exists(path)
    with open(path, "a", newline="") as f:
        w = csv.DictWriter(f, fieldnames=list(row.keys()))
        if new:
            w.writeheader()
        w.writerow(row)
    C.chown_to_user(path)
    return path


def start_fresh(name):
    """Rename an old results file to name.old-<time> so a new run starts clean."""
    path = os.path.join(results_dir(), name)
    if os.path.exists(path):
        new = f"{path}.old-{time.strftime('%Y%m%d-%H%M%S')}"
        os.rename(path, new)
        print(f"Old results moved to {new}")


def say(msg):
    print(time.strftime("%H:%M:%S"), msg, flush=True)


# ================================================================ Experiment 1
def daemon_state():
    s = C.read_json(C.STATE_FILE)
    if not s or time.time() - s.get("time", 0) > 5 or not os.path.exists(f"/proc/{s.get('pid')}"):
        return None
    return s


def wait_until_boosted(my_unit, timeout=60):
    t0 = time.time()
    warned = False
    while time.time() - t0 < timeout:
        s = daemon_state()
        if s and my_unit in s.get("boosted_units", []):
            return True
        if not warned and time.time() - t0 > 4:
            say(">>> Click on THIS terminal window and leave it in front. Waiting for SDO to boost it ...")
            warned = True
        time.sleep(0.5)
    return False


def start_load(unit, procs, out):
    _n, uid, _g, _h = C.desktop_user()
    try:
        os.remove(out)
    except OSError:
        pass
    cmd = ["systemd-run", "--user", "--unit", unit, "--collect", "--quiet",
           "-E", f"PYTHONPATH={PKG_DIR}", sys.executable, "-m", "sdo.probe", "burn",
           "--procs", str(procs), "--out", out]
    if os.getuid() == 0:
        cmd.insert(2, "-M")
        cmd.insert(3, f"{C.desktop_user()[0]}@")
    subprocess.run(cmd, check=True)


def stop_load(unit, out):
    subprocess.run(C.systemctl_user("stop", unit), check=False)
    for _ in range(50):
        data = C.read_json(out)
        if data:
            return data
        time.sleep(0.2)
    return {"ops_per_s": float("nan")}


def bench_boost(runs=5, load_procs=None, samples=1000):
    if os.geteuid() != 0:
        raise SystemExit("Please run with sudo: sudo sdo bench boost")
    if not daemon_state():
        raise SystemExit("The SDO daemon is not running. Open a second terminal and run: sudo sdo daemon")
    _n, uid, _g, _h = C.desktop_user()
    my_unit = C.app_unit_of(C.proc_cgroup(os.getpid()))
    if not my_unit:
        raise SystemExit("This terminal is not inside an app cgroup, so it cannot be boosted. "
                         "Run the benchmark from the Terminal app.")
    procs = os.cpu_count()
    load_procs = load_procs or procs
    say(f"This terminal runs in cgroup '{my_unit}'. CPUs: {procs}. Background load: {load_procs} busy processes.")
    say("Keep THIS terminal window focused for the whole test (about 2 minutes per run). Do not use the VM meanwhile.")

    C.set_control(boost=False)
    time.sleep(1.5)
    say("Calibrating the fixed task on an idle machine ...")
    blocks, idle_s = probe.calibrate(3.0, procs)
    say(f"Fixed task = {blocks} MiB hashed per process; takes {idle_s:.2f} s when idle.")

    out = f"/run/user/{uid}/sdo-burn.json"
    path = None
    try:
        for run in range(1, runs + 1):
            for mode in (("off", "on") if run % 2 else ("on", "off")):
                C.set_control(boost=(mode == "on"))
                time.sleep(1.5)
                if mode == "on" and not wait_until_boosted(my_unit):
                    say("SDO did not boost this terminal (was it focused?). Skipping this run.")
                    continue
                unit = f"sdo-load-{run}-{mode}"
                start_load(unit, load_procs, out)
                time.sleep(3)                      # let the load and the weights settle
                lat = probe.latency(samples)
                work_s = probe.work(blocks, procs)
                pressure = C.cpu_pressure(os.path.join(C.CGROUP_ROOT, C.proc_cgroup(os.getpid()).lstrip("/"), "cpu.pressure"))
                bg = stop_load(unit, out)
                row = {"run": run, "mode": mode,
                       "lat_p50_ms": round(lat["p50"], 3), "lat_p95_ms": round(lat["p95"], 3),
                       "lat_p99_ms": round(lat["p99"], 3), "lat_max_ms": round(lat["max"], 3),
                       "work_s": round(work_s, 3), "work_idle_s": round(idle_s, 3),
                       "bg_ops_per_s": round(bg["ops_per_s"], 1), "fg_cpu_pressure_avg10": pressure,
                       "time": time.strftime("%Y-%m-%d %H:%M:%S")}
                path = append_row("boost.csv", row)
                say(f"run {run} SDO {mode:3}: latency p99 {row['lat_p99_ms']:.2f} ms, fixed task {work_s:.2f} s, "
                    f"background {row['bg_ops_per_s']:.0f} ops/s")
                time.sleep(2)
    finally:
        C.set_control(boost=True)
    if path:
        say(f"Saved results to {path}. Make charts with: sdo charts")


# ================================================================ Experiment 2
def disk_read_bytes():
    """Bytes read from all real disks since boot (/proc/diskstats, field 6 = sectors read)."""
    disks = {d for d in os.listdir("/sys/block") if not d.startswith(("loop", "ram", "zram", "sr"))}
    total = 0
    for line in C.read_file("/proc/diskstats").splitlines():
        f = line.split()
        if len(f) > 5 and f[2] in disks:
            total += int(f[5]) * 512
    return total


def major_faults():
    for line in C.read_file("/proc/vmstat").splitlines():
        if line.startswith("pgmajfault "):
            return int(line.split()[1])
    return 0


def drop_caches():
    os.sync()
    with open("/proc/sys/vm/drop_caches", "w") as f:
        f.write("3\n")
    time.sleep(1)


def is_app_window(info, app):
    words = C.app_info(app)["match"]
    pid = int(info.get("pid") or 0)
    names = [C.comm(pid) if pid else "", info.get("wm_class", ""), info.get("app_id", ""),
             info.get("gtk_app_id", "")]
    blob = " ".join(n.lower() for n in names if n)
    return any(w.lower() in blob for w in words)


def timed_launch(app, timeout=90):
    """Start the app and wait for its first window. Returns (seconds, MB read, major faults)."""
    wfile = C.window_file()
    disk0, fault0 = disk_read_bytes(), major_faults()
    t0 = time.time()
    subprocess.Popen(C.as_user_cmd(C.app_info(app)["cmd"]), stdout=subprocess.DEVNULL,
                     stderr=subprocess.DEVNULL, start_new_session=True)
    while time.time() - t0 < timeout:
        info = C.read_json(wfile) or {}
        if info.get("time", 0) >= t0 and is_app_window(info, app):
            secs = info["time"] - t0
            return secs, (disk_read_bytes() - disk0) / 2**20, major_faults() - fault0
        time.sleep(0.02)
    last = C.read_json(wfile) or {}
    say(f"   (last new window seen: class '{last.get('wm_class')}', app '{last.get('app_id')}', "
        f"pid {last.get('pid')} '{C.comm(last.get('pid') or 0) if last.get('pid') else ''}'; "
        f"{app} processes running: {len(tracer.find_app_pids(app))})")
    return None, (disk_read_bytes() - disk0) / 2**20, major_faults() - fault0


def bench_launch(apps, runs=5, budget_mb=P.DEFAULT_BUDGET_MB):
    if os.geteuid() != 0:
        raise SystemExit("Please run with sudo: sudo sdo bench launch")
    if not os.path.exists(C.window_file()):
        raise SystemExit("The SDO Focus Reporter extension is not running (no window file). "
                         "Run 'sdo doctor' for help.")
    for app in apps:
        if not P.file_list(app, budget_mb):
            raise SystemExit(f"No launch history for {app}. First run: sudo sdo learn {app} --runs 3")
    say(f"Testing {', '.join(apps)}: {runs} cold launches without and {runs} with prefetch each. "
        "Please do not touch the VM until it finishes.")
    path = None
    for app in apps:
        for run in range(1, runs + 1):
            for mode in (("cold", "prefetch") if run % 2 else ("prefetch", "cold")):
                tracer.close_app(app)
                drop_caches()
                pf = {"seconds": 0.0, "bytes": 0}
                if mode == "prefetch":
                    pf = P.prefetch(app, budget_mb, quiet=True)
                secs, read_mb, faults = timed_launch(app)
                time.sleep(3)
                tracer.close_app(app)
                if secs is None:
                    say(f"{app} run {run} {mode}: no window seen within 90 s, skipped")
                    continue
                row = {"app": app, "run": run, "mode": mode, "launch_s": round(secs, 3),
                       "disk_read_mb": round(read_mb, 1), "major_faults": faults,
                       "prefetch_s": round(pf["seconds"], 3), "prefetch_mb": round(pf["bytes"] / 2**20, 1),
                       "time": time.strftime("%Y-%m-%d %H:%M:%S")}
                path = append_row("launch.csv", row)
                say(f"{app:12} run {run} {mode:8}: window after {secs:.2f} s, read {read_mb:.0f} MB from disk, "
                    f"{faults} major faults")
    if path:
        say(f"Saved results to {path}. Make charts with: sdo charts")
