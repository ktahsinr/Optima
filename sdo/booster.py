"""Focus booster: the daemon half of SDO.

Every GNOME app runs in its own cgroup (a child of the user's app.slice).
When you focus a window, SDO finds that window's process tree, finds the app
cgroups it lives in, and:
  * raises their cpu.weight (default 500) and sets memory.low (protects its RAM),
  * lowers cpu.weight of all other app cgroups (default 50),
so the kernel's scheduler gives the app you are looking at most of the CPU
when the machine is busy. When the machine is idle nothing changes: weights
only matter under contention.

A grace period (default 2 s) means a quick alt-tab does not cause any writes.
"""
import os
import signal
import time

from . import common as C

BOOST_WEIGHT = 500
NORMAL_WEIGHT = 100
LOW_WEIGHT = 50
MEMORY_LOW = 256 * 1024 * 1024          # bytes of RAM protected for the focused app

# Never slow these down (sound, portals, accessibility, ...).
PROTECT = ("pipewire", "wireplumber", "pulse", "xdg-", "at-spi", "dbus", "gvfs",
           "gnome-keyring", "evolution", "ibus", "mutter", "gnome-shell")


class Booster:
    def __init__(self, grace=2.0, boost=BOOST_WEIGHT, low=LOW_WEIGHT, verbose=True):
        self.name, self.uid, _gid, _home = C.desktop_user()
        self.grace = grace
        self.boost = boost
        self.low = low
        self.verbose = verbose
        self.focus_path = C.focus_file(self.uid)
        self.focus = {}               # last focus info from the GNOME extension
        self.candidate_pid = 0        # focused, but still inside the grace period
        self.candidate_since = 0.0
        self.boosted_pid = 0          # the window we are boosting now
        self.boosted_units = set()
        self.touched = set()          # every unit whose files we changed (to restore later)
        self.events = []              # recent focus switches, for the dashboard
        self.errors = []
        self.enabled = True
        self.usage_prev = {}          # unit -> (time, usage_usec) for CPU %
        self.started = time.time()
        self.switches = 0
        self.writes = 0
        self.running = True

    # ------------------------------------------------------------ helpers
    def log(self, msg):
        if self.verbose:
            print(time.strftime("%H:%M:%S"), msg, flush=True)

    def error(self, msg):
        if msg not in self.errors:
            self.errors = (self.errors + [msg])[-5:]
            self.log("WARNING: " + msg)

    def is_protected(self, unit):
        u = unit.lower()
        return any(p in u for p in PROTECT)

    def units_for_pid(self, pid):
        """App cgroups used by a window's process and all its children."""
        units = set()
        for p in C.process_tree(pid):
            unit = C.app_unit_of(C.proc_cgroup(p))
            if unit:
                units.add(unit)
        return units

    def ensure_controllers(self):
        """Make sure the cpu and memory controllers are switched on down to app.slice.

        A cgroup only has a cpu.weight file if its parent lists 'cpu' in
        cgroup.subtree_control. systemd usually does this, but we check every time.
        """
        base = C.app_slice(self.uid)
        if "cpu" in C.read_file(os.path.join(base, "cgroup.subtree_control")).split():
            return
        levels = ["user.slice", f"user-{self.uid}.slice", f"user@{self.uid}.service", "app.slice"]
        path = C.CGROUP_ROOT
        for level in levels:
            path = os.path.join(path, level)
            for ctrl in ("+cpu", "+memory"):
                try:
                    C.cg_write(os.path.join(path, "cgroup.subtree_control"), ctrl)
                except OSError as e:
                    if ctrl == "+cpu":
                        self.error(f"could not enable cpu controller in {path}: {e}")
        self.log("enabled cpu/memory controllers for app.slice")

    def set_unit(self, unit, weight, mem_low):
        base = os.path.join(C.app_slice(self.uid), unit)
        for fname, value in (("cpu.weight", weight), ("memory.low", mem_low)):
            path = os.path.join(base, fname)
            if not os.path.exists(path):
                continue
            current = C.read_file(path).strip()
            if current == str(value) or (fname == "memory.low" and current == "0" and value == 0):
                continue
            try:
                C.cg_write(path, value)
                self.writes += 1
                self.touched.add(unit)
            except OSError as e:
                if fname == "cpu.weight":
                    self.error(f"cannot write {path}: {e}")

    # ------------------------------------------------------------ main logic
    def read_focus(self):
        info = C.read_json(self.focus_path)
        if info is None:
            if not self.errors:
                self.error(f"no focus file {self.focus_path}: is the 'SDO Focus Reporter' extension on? (log out and in once after installing)")
            return
        pid = int(info.get("pid") or 0)
        if pid != int(self.focus.get("pid") or 0):
            self.candidate_pid = pid
            self.candidate_since = time.time()
        self.focus = info

    def maybe_switch(self):
        pid = self.candidate_pid
        if not pid or pid == self.boosted_pid:
            return
        if time.time() - self.candidate_since < self.grace:
            return                      # still in the grace period
        units = self.units_for_pid(pid)
        if not units:
            # e.g. GNOME's own overview: not an app, keep the previous boost
            self.candidate_pid = 0
            return
        self.boosted_pid = pid
        self.boosted_units = units
        self.switches += 1
        label = self.focus.get("wm_class") or C.comm(pid)
        self.events = (self.events + [{"time": time.time(), "pid": pid, "app": label,
                                        "units": sorted(units)}])[-12:]
        self.log(f"focus -> {label} (pid {pid}) boosting {', '.join(C.pretty_unit(u) for u in units)}")

    def enforce(self):
        """Write the wanted weights to every app cgroup (also catches newly started apps)."""
        self.ensure_controllers()
        if self.boosted_pid and os.path.exists(f"/proc/{self.boosted_pid}"):
            fresh = self.units_for_pid(self.boosted_pid)   # new tabs/children
            if fresh:
                self.boosted_units = fresh
        for unit in C.list_app_units(self.uid):
            if unit in self.boosted_units:
                self.set_unit(unit, self.boost, MEMORY_LOW)
            elif self.is_protected(unit):
                self.set_unit(unit, NORMAL_WEIGHT, 0)
            else:
                self.set_unit(unit, self.low, 0)

    def restore(self):
        """Put every cgroup we changed back to the defaults."""
        for unit in list(self.touched):
            self.set_unit(unit, NORMAL_WEIGHT, 0)
        self.touched.clear()
        self.boosted_pid = 0
        self.boosted_units = set()
        self.log("all weights restored to default (100)")

    # ------------------------------------------------------------ state for the dashboard
    def unit_rows(self):
        rows = []
        t = time.time()
        base = C.app_slice(self.uid)
        for unit in C.list_app_units(self.uid):
            d = os.path.join(base, unit)
            usage = C.cpu_usage_usec(os.path.join(d, "cpu.stat"))
            prev = self.usage_prev.get(unit)
            cpu = 0.0
            if prev and t > prev[0]:
                cpu = (usage - prev[1]) / 1e6 / (t - prev[0]) * 100
            self.usage_prev[unit] = (t, usage)
            mem = C.read_file(os.path.join(d, "memory.current")).strip()
            rows.append({
                "unit": unit,
                "name": C.pretty_unit(unit),
                "weight": C.read_file(os.path.join(d, "cpu.weight")).strip() or "-",
                "cpu_pct": round(max(cpu, 0.0), 1),
                "pressure": C.cpu_pressure(os.path.join(d, "cpu.pressure")),
                "mem_mb": round(int(mem) / 2**20, 1) if mem.isdigit() else None,
                "boosted": unit in self.boosted_units,
            })
        return rows

    def own_overhead(self):
        stat = C.read_file("/proc/self/stat").rsplit(")", 1)[1].split()
        cpu_s = (int(stat[11]) + int(stat[12])) / os.sysconf("SC_CLK_TCK")
        rss_mb = int(stat[21]) * os.sysconf("SC_PAGE_SIZE") / 2**20
        up = max(time.time() - self.started, 1e-6)
        return {"cpu_pct": round(cpu_s / up * 100, 2), "rss_mb": round(rss_mb, 1)}

    def write_state(self):
        state = {
            "time": time.time(),
            "pid": os.getpid(),
            "enabled": self.enabled,
            "grace_s": self.grace,
            "weights": {"boost": self.boost, "normal": NORMAL_WEIGHT, "low": self.low},
            "focus": self.focus,
            "boosted_pid": self.boosted_pid,
            "boosted_app": C.comm(self.boosted_pid) if self.boosted_pid else "",
            "boosted_units": sorted(self.boosted_units),
            "units": self.unit_rows(),
            "events": self.events,
            "errors": self.errors,
            "switches": self.switches,
            "cgroup_writes": self.writes,
            "overhead": self.own_overhead(),
        }
        C.write_json(C.STATE_FILE, state)

    # ------------------------------------------------------------ loop
    def run(self):
        os.makedirs(C.STATE_DIR, exist_ok=True)
        os.chmod(C.STATE_DIR, 0o755)
        signal.signal(signal.SIGTERM, lambda *_: setattr(self, "running", False))
        self.log(f"SDO booster started for user {self.name} (uid {self.uid}); grace {self.grace}s, "
                 f"weights boost={self.boost} background={self.low}. Ctrl+C to stop.")
        if not os.path.isdir(C.app_slice(self.uid)):
            self.error(f"{C.app_slice(self.uid)} not found: is the user logged in to the desktop?")
        last_slow = 0.0
        try:
            while self.running:
                enabled = C.control()["boost"]
                if enabled != self.enabled:
                    self.enabled = enabled
                    self.log("booster " + ("ON" if enabled else "OFF"))
                    if not enabled:
                        self.restore()
                    self.focus = {}
                self.read_focus()
                if self.enabled:
                    self.maybe_switch()
                if time.time() - last_slow >= 1.0:
                    last_slow = time.time()
                    if self.enabled:
                        self.enforce()
                    self.write_state()
                time.sleep(0.25)
        except KeyboardInterrupt:
            pass
        finally:
            self.restore()
            self.enabled = False
            self.write_state()
            self.log("SDO booster stopped")
