"""Shared helpers for the Smart Desktop Optimizer (SDO).

Everything here is plain Linux: files in /proc (processes), /sys/fs/cgroup
(cgroup v2 resource control) and /run (runtime state).
"""
import json
import os
import pwd
import subprocess
import time

CGROUP_ROOT = "/sys/fs/cgroup"
STATE_DIR = "/run/sdo"                      # live state written by the daemon
STATE_FILE = os.path.join(STATE_DIR, "state.json")
CONTROL_FILE = os.path.join(STATE_DIR, "control.json")
DATA_DIR = "/var/lib/sdo"                   # learned launch history (SQLite)
DB_FILE = os.path.join(DATA_DIR, "sdo.db")

# Apps used in the experiments. "cmd" starts the app, "match" are words that
# identify its window and its processes (process name, window class).
APPS = {
    "firefox": {"cmd": ["firefox"], "match": ["firefox"]},
    "thunderbird": {"cmd": ["thunderbird"], "match": ["thunderbird"]},
    "files": {"cmd": ["nautilus", "--new-window"], "match": ["nautilus"]},
}


def app_info(name):
    """Return the config for an app; unknown names just run the command of that name."""
    return APPS.get(name, {"cmd": [name], "match": [name]})


# ---------------------------------------------------------------- the desktop user
def desktop_user():
    """The normal (non-root) user who owns the desktop.

    When you run `sudo sdo ...`, sudo stores your real user in SUDO_UID/SUDO_USER.
    """
    uid = os.environ.get("SUDO_UID")
    if uid is None:
        uid = os.getuid()
        if uid == 0:  # root without sudo: fall back to the first normal user
            for p in pwd.getpwall():
                if p.pw_uid >= 1000 and p.pw_shell.endswith("sh"):
                    uid = p.pw_uid
                    break
    p = pwd.getpwuid(int(uid))
    return p.pw_name, p.pw_uid, p.pw_gid, p.pw_dir


SESSION_VARS = ("DISPLAY", "WAYLAND_DISPLAY", "XAUTHORITY", "DBUS_SESSION_BUS_ADDRESS", "XDG_RUNTIME_DIR",
                "XDG_SESSION_TYPE", "XDG_CURRENT_DESKTOP", "XDG_SESSION_DESKTOP", "DESKTOP_SESSION",
                "XDG_DATA_DIRS", "XDG_CONFIG_DIRS", "GNOME_SETUP_DISPLAY")
_env_cache = {}


def user_env(uid):
    """Environment a program needs to open a window on the user's desktop.

    The real values (for example DISPLAY and XAUTHORITY, which X11 apps such as
    Thunderbird need through XWayland) are taken from the user's systemd session
    environment; the rest are safe defaults.
    """
    if uid in _env_cache:
        return dict(_env_cache[uid])
    run = f"/run/user/{uid}"
    env = {"XDG_RUNTIME_DIR": run, "DBUS_SESSION_BUS_ADDRESS": f"unix:path={run}/bus",
           "WAYLAND_DISPLAY": "wayland-0", "DISPLAY": ":0", "XDG_SESSION_TYPE": "wayland",
           "XDG_CURRENT_DESKTOP": "ubuntu:GNOME"}
    try:
        sockets = [f for f in os.listdir(run) if f.startswith("wayland-") and not f.endswith(".lock")]
        if sockets:
            env["WAYLAND_DISPLAY"] = sorted(sockets)[0]
        auth = sorted(f for f in os.listdir(run) if f.startswith(".mutter-Xwaylandauth"))
        if auth:
            env["XAUTHORITY"] = os.path.join(run, auth[-1])
    except OSError:
        pass
    try:
        out = subprocess.run(systemctl_user("show-environment"), capture_output=True, text=True, timeout=10).stdout
        for line in out.splitlines():
            key, _, value = line.partition("=")
            if key in SESSION_VARS and value:
                env[key] = value.strip("'\"")
    except (OSError, subprocess.SubprocessError):
        pass
    _env_cache[uid] = env
    return dict(env)


def as_user_cmd(cmd):
    """Wrap a command so root runs it as the desktop user, inside their session."""
    name, uid, _gid, home = desktop_user()
    env = [f"{k}={v}" for k, v in user_env(uid).items()] + [f"HOME={home}", f"USER={name}", "PATH=/snap/bin:/usr/local/bin:/usr/bin:/bin"]
    if os.getuid() != 0:
        return list(cmd)
    return ["runuser", "-u", name, "--", "env"] + env + list(cmd)


def systemctl_user(*args):
    """`systemctl --user` for the desktop user, also when we are root."""
    name, _uid, _gid, _home = desktop_user()
    if os.getuid() == 0:
        return ["systemctl", "--user", "-M", f"{name}@", *args]
    return ["systemctl", "--user", *args]


def focus_file(uid=None):
    if uid is None:
        uid = desktop_user()[1]
    return f"/run/user/{uid}/sdo-focus.json"


def window_file(uid=None):
    if uid is None:
        uid = desktop_user()[1]
    return f"/run/user/{uid}/sdo-window.json"


def chown_to_user(path):
    """Files we create while running under sudo should belong to the user, not root."""
    if os.getuid() != 0:
        return
    _name, uid, gid, _home = desktop_user()
    try:
        os.chown(path, uid, gid)
    except OSError:
        pass


# ---------------------------------------------------------------- JSON files
def read_json(path, default=None):
    try:
        with open(path) as f:
            return json.load(f)
    except (OSError, ValueError):
        return default


def write_json(path, data):
    """Write atomically (temp file + rename) so readers never see half a file."""
    tmp = f"{path}.tmp{os.getpid()}"
    with open(tmp, "w") as f:
        json.dump(data, f, indent=1)
    os.chmod(tmp, 0o644)
    os.replace(tmp, path)


def control():
    """On/off switches for the two halves of SDO (used for fair benchmarks)."""
    c = read_json(CONTROL_FILE, {}) or {}
    return {"boost": c.get("boost", True)}


def set_control(**kw):
    os.makedirs(STATE_DIR, exist_ok=True)
    c = control()
    c.update(kw)
    write_json(CONTROL_FILE, c)


# ---------------------------------------------------------------- processes
def read_file(path, default=""):
    try:
        with open(path) as f:
            return f.read()
    except OSError:
        return default


def comm(pid):
    return read_file(f"/proc/{pid}/comm").strip()


def all_pids():
    return [int(p) for p in os.listdir("/proc") if p.isdigit()]


def children_map():
    """Map parent PID -> list of child PIDs, built from /proc/<pid>/stat."""
    kids = {}
    for pid in all_pids():
        stat = read_file(f"/proc/{pid}/stat")
        if not stat:
            continue
        # The process name is in brackets and may contain spaces, so split after ')'.
        try:
            ppid = int(stat.rsplit(")", 1)[1].split()[1])
        except (IndexError, ValueError):
            continue
        kids.setdefault(ppid, []).append(pid)
    return kids


def process_tree(root_pid, kids=None):
    """root_pid plus all of its descendants."""
    if kids is None:
        kids = children_map()
    out, todo = [], [root_pid]
    while todo:
        p = todo.pop()
        out.append(p)
        todo.extend(kids.get(p, []))
    return out


def proc_cgroup(pid):
    """The cgroup v2 path of a process, e.g. /user.slice/.../app.slice/app-gnome-firefox-123.scope"""
    for line in read_file(f"/proc/{pid}/cgroup").splitlines():
        if line.startswith("0::"):
            return line[3:].strip()
    return ""


# ---------------------------------------------------------------- cgroups
def app_slice(uid=None):
    """Directory of the user's app.slice: every GNOME app gets its own child cgroup here."""
    if uid is None:
        uid = desktop_user()[1]
    return f"{CGROUP_ROOT}/user.slice/user-{uid}.slice/user@{uid}.service/app.slice"


def app_unit_of(cgroup_path):
    """For a cgroup path, the name of its direct child of app.slice (the 'app unit'), or ''."""
    parts = cgroup_path.strip("/").split("/")
    if "app.slice" in parts:
        i = parts.index("app.slice")
        if i + 1 < len(parts):
            return parts[i + 1]
    return ""


def list_app_units(uid=None):
    base = app_slice(uid)
    try:
        return sorted(d for d in os.listdir(base) if os.path.isdir(os.path.join(base, d)))
    except OSError:
        return []


def cg_read(unit, filename, uid=None):
    return read_file(os.path.join(app_slice(uid), unit, filename)).strip()


def cg_write(path, value):
    with open(path, "w") as f:
        f.write(str(value))


def cpu_pressure(path):
    """'some avg10' from a cpu.pressure file: % of time something waited for CPU (last 10 s)."""
    for line in read_file(path).splitlines():
        if line.startswith("some"):
            for field in line.split():
                if field.startswith("avg10="):
                    return float(field[6:])
    return None


def cpu_usage_usec(path):
    for line in read_file(path).splitlines():
        if line.startswith("usage_usec"):
            return int(line.split()[1])
    return 0


def pretty_unit(unit):
    """Shorten 'app-gnome-org.gnome.Nautilus-1234.scope' to 'org.gnome.Nautilus' for display."""
    name = unit
    for suffix in (".scope", ".service"):
        if name.endswith(suffix):
            name = name[: -len(suffix)]
    for prefix in ("app-gnome-", "app-", "snap."):
        if name.startswith(prefix):
            name = name[len(prefix):]
            break
    name = name.replace("\\x2d", "-")
    parts = name.rsplit("-", 1)
    if len(parts) == 2 and (parts[1].isdigit() or len(parts[1]) >= 16):
        name = parts[0]
    return name[:40]


def now():
    return time.time()
