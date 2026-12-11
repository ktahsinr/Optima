"""Command line for the Smart Desktop Optimizer. Run `sdo --help`."""
import argparse
import os
import shutil
import sys
import time

from . import common as C

HELP = """Smart Desktop Optimizer (CSE323)

  sudo sdo daemon              start the focus booster (keep this terminal open)
  sdo top                      live dashboard
  sdo status                   one-time status print
  sudo sdo boost on|off        switch the booster on or off
  sudo sdo learn APP --runs 3  learn which files APP reads at start (firefox, thunderbird, files)
  sudo sdo prefetch APP        load APP's files into RAM before you open it
  sdo apps                     show what the prefetcher has learned
  sudo sdo forget APP...       delete what was learned for these apps
  (add --fresh to a bench command to move its old results aside first)
  sudo sdo bench boost         experiment 1 (focus booster)
  sudo sdo bench launch        experiment 2 (prefetcher)
  sdo charts                   make PNG charts + summary.md from the results
  sdo doctor                   check that everything is set up
"""


def need_root(cmd):
    if os.geteuid() != 0:
        sys.exit(f"This needs admin rights. Run:  sudo sdo {cmd}")


def cmd_status():
    s = C.read_json(C.STATE_FILE)
    if not s or time.time() - s.get("time", 0) > 5:
        print("Daemon: not running (start it with: sudo sdo daemon)")
    else:
        f = s.get("focus") or {}
        print(f"Daemon: running (pid {s['pid']}), booster {'ON' if s['enabled'] else 'OFF'}")
        print(f"Focused window: {f.get('wm_class')} pid {f.get('pid')}  title: {f.get('title', '')[:60]}")
        print(f"Boosted: {s.get('boosted_app') or '-'} -> {', '.join(s.get('boosted_units', [])) or '-'}")
        print(f"Daemon cost: {s['overhead']['cpu_pct']}% CPU, {s['overhead']['rss_mb']} MB RAM; "
              f"{s.get('switches', 0)} focus switches, {s.get('cgroup_writes', 0)} cgroup writes")
        print(f"{'App cgroup':45} {'weight':>6} {'CPU%':>6} {'press%':>7}")
        for r in sorted(s["units"], key=lambda r: -r["cpu_pct"]):
            p = "-" if r["pressure"] is None else f"{r['pressure']:.1f}"
            print(f"{('*' if r['boosted'] else ' ') + r['name']:45} {r['weight']:>6} {r['cpu_pct']:>6.1f} {p:>7}")
        for e in s.get("errors", []):
            print("WARNING:", e)
    cmd_apps()


def cmd_apps():
    from . import prefetch as P
    apps = P.apps_summary()
    if not apps:
        print("Prefetcher: nothing learned yet (sudo sdo learn firefox --runs 3)")
        return
    print("Prefetcher:")
    for a in apps:
        cov = "-" if a["coverage"] is None else f"{a['coverage'] * 100:.0f}%"
        print(f"  {a['app']:12} {a['launches']} launches learned, ~{a['avg_files']:.0f} files / {a['avg_mb']:.0f} MB "
              f"per launch, prediction hit rate {cov}")


def check(ok, text, fix=""):
    print(("  [ OK ] " if ok else "  [FAIL] ") + text + ("" if ok or not fix else f"\n         fix: {fix}"))
    return ok


def cmd_doctor():
    name, uid, _g, home = C.desktop_user()
    print(f"Checking SDO for user {name} (uid {uid})")
    check(C.read_file("/proc/filesystems").find("cgroup2") >= 0 and os.path.exists("/sys/fs/cgroup/cgroup.controllers"),
          "cgroup v2 is mounted")
    check(os.path.isdir(C.app_slice(uid)), f"app.slice exists ({C.app_slice(uid)})", "log in to the desktop")
    sub = C.read_file(os.path.join(C.app_slice(uid), "cgroup.subtree_control")).split()
    check("cpu" in sub, f"cpu controller on for apps (subtree_control: {' '.join(sub) or 'empty'})",
          "the daemon switches it on when it starts (sudo sdo daemon)")
    check(bool(shutil.which("bpftrace")), "bpftrace installed", "sudo apt install bpftrace")
    check(os.path.exists("/sys/kernel/btf/vmlinux"), "kernel BTF present (/sys/kernel/btf/vmlinux)")
    ext = os.path.join(home, ".local/share/gnome-shell/extensions/sdo-focus@cse323.local/extension.js")
    check(os.path.exists(ext), "GNOME extension files installed", "run install_sdo.sh again")
    f = C.read_json(C.focus_file(uid))
    check(f is not None, f"extension is running (focus file {C.focus_file(uid)})",
          "log out and log in again, then run: gnome-extensions enable sdo-focus@cse323.local")
    if f:
        print(f"         focused now: {f.get('wm_class')} pid {f.get('pid')}")
    s = C.read_json(C.STATE_FILE)
    check(bool(s) and time.time() - s.get("time", 0) < 5, "daemon running", "sudo sdo daemon")
    try:
        import matplotlib  # noqa: F401
        import rich  # noqa: F401
        check(True, "python libraries rich and matplotlib")
    except ImportError:
        check(False, "python libraries rich and matplotlib", "sudo apt install python3-rich python3-matplotlib")


def main(argv=None):
    ap = argparse.ArgumentParser(prog="sdo", description=HELP, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd")
    d = sub.add_parser("daemon", help="run the focus booster")
    d.add_argument("--grace", type=float, default=2.0, help="seconds a window must stay focused before boosting")
    d.add_argument("--boost", type=int, default=500, help="cpu.weight for the focused app (1-10000)")
    d.add_argument("--low", type=int, default=50, help="cpu.weight for background apps (1-10000)")
    sub.add_parser("top", help="live dashboard")
    sub.add_parser("status", help="print status once")
    b = sub.add_parser("boost", help="switch the booster on or off")
    b.add_argument("state", choices=["on", "off"])
    l = sub.add_parser("learn", help="trace which files an app reads at start")
    l.add_argument("app")
    l.add_argument("--runs", type=int, default=1)
    l.add_argument("--seconds", type=int, default=15)
    l.add_argument("--tracer", choices=["auto", "bpftrace", "fanotify"], default="auto",
                   help="tracing method (auto = bpftrace, else fanotify)")
    p = sub.add_parser("prefetch", help="load an app's files into RAM")
    p.add_argument("app")
    p.add_argument("--budget", type=int, default=300, help="max MB to prefetch")
    sub.add_parser("apps", help="what the prefetcher learned")
    fo = sub.add_parser("forget", help="delete what was learned for some apps")
    fo.add_argument("apps", nargs="+")
    be = sub.add_parser("bench", help="run an experiment")
    be.add_argument("which", choices=["boost", "launch"])
    be.add_argument("--runs", type=int, default=5)
    be.add_argument("--apps", nargs="+", default=["firefox", "thunderbird", "files"])
    be.add_argument("--fresh", action="store_true", help="move old results of this experiment aside first")
    sub.add_parser("charts", help="make charts from results")
    sub.add_parser("doctor", help="check the setup")
    a = ap.parse_args(argv)

    if a.cmd == "daemon":
        need_root("daemon")
        from .booster import Booster
        C.set_control(boost=True)
        Booster(grace=a.grace, boost=a.boost, low=a.low).run()
    elif a.cmd == "top":
        from . import tui
        tui.run()
    elif a.cmd == "status":
        cmd_status()
    elif a.cmd == "boost":
        need_root("boost " + a.state)
        C.set_control(boost=(a.state == "on"))
        print(f"Booster switched {a.state}.")
    elif a.cmd == "learn":
        need_root("learn " + a.app)
        from . import tracer
        tracer.learn(a.app, a.runs, a.seconds, a.tracer)
    elif a.cmd == "prefetch":
        need_root("prefetch " + a.app)
        from . import prefetch as P
        P.prefetch(a.app, a.budget)
    elif a.cmd == "apps":
        cmd_apps()
    elif a.cmd == "forget":
        need_root("forget " + " ".join(a.apps))
        from . import prefetch as P
        for app in a.apps:
            print(f"Forgot {P.forget(app)} learned launches of {app}.")
    elif a.cmd == "bench":
        from . import bench
        if a.fresh:
            bench.start_fresh("boost.csv" if a.which == "boost" else "launch.csv")
        if a.which == "boost":
            bench.bench_boost(a.runs)
        else:
            bench.bench_launch(a.apps, a.runs)
    elif a.cmd == "charts":
        from . import charts
        charts.make_charts()
    elif a.cmd == "doctor":
        cmd_doctor()
    else:
        print(HELP)


if __name__ == "__main__":
    main()
