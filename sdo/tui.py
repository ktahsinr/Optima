"""Live terminal dashboard:  sdo top   (no sudo needed, press Ctrl+C to quit)"""
import time

from rich import box
from rich.console import Group
from rich.live import Live
from rich.panel import Panel
from rich.table import Table
from rich.text import Text

from . import common as C
from . import prefetch as P


def header(state):
    t = Text()
    if not state or time.time() - state.get("time", 0) > 5:
        t.append("Daemon not running. ", style="bold red")
        t.append("Start it in another terminal: sudo sdo daemon")
        return Panel(t, title="Smart Desktop Optimizer", border_style="red")
    on = state.get("enabled")
    t.append("Booster: ")
    t.append("ON" if on else "OFF", style="bold green" if on else "bold yellow")
    focus = state.get("focus") or {}
    t.append("   Focused window: ")
    t.append(f"{focus.get('wm_class') or '?'} (pid {focus.get('pid', '?')})", style="bold")
    t.append("\nBoosted app: ")
    t.append(state.get("boosted_app") or "-", style="bold cyan")
    w = state.get("weights", {})
    t.append(f"   cpu.weight: focused {w.get('boost')}, background {w.get('low')}, default {w.get('normal')}")
    ov = state.get("overhead", {})
    t.append(f"\nFocus switches: {state.get('switches', 0)}   cgroup writes: {state.get('cgroup_writes', 0)}"
             f"   daemon cost: {ov.get('cpu_pct', 0):.2f}% CPU, {ov.get('rss_mb', 0):.0f} MB RAM")
    for e in state.get("errors", [])[-2:]:
        t.append("\n" + e, style="red")
    return Panel(t, title="Smart Desktop Optimizer", border_style="green" if on else "yellow")


def unit_table(state):
    tab = Table(box=box.SIMPLE_HEAD, expand=True, title="Apps (cgroups under app.slice)", title_justify="left")
    tab.add_column("App")
    tab.add_column("cpu.weight", justify="right")
    tab.add_column("CPU %", justify="right")
    tab.add_column("CPU pressure avg10 %", justify="right")
    tab.add_column("RAM MB", justify="right")
    rows = sorted((state or {}).get("units", []), key=lambda r: (-r["boosted"], -r["cpu_pct"]))
    for r in rows[:14]:
        style = "bold cyan" if r["boosted"] else ""
        pressure = "-" if r["pressure"] is None else f"{r['pressure']:.1f}"
        mem = "-" if r["mem_mb"] is None else f"{r['mem_mb']:.0f}"
        name = ("> " if r["boosted"] else "  ") + r["name"]
        tab.add_row(name, str(r["weight"]), f"{r['cpu_pct']:.1f}", pressure, mem, style=style)
    return tab


def events_table(state):
    tab = Table(box=box.SIMPLE_HEAD, expand=True, title="Recent focus switches", title_justify="left")
    tab.add_column("Time")
    tab.add_column("App")
    tab.add_column("Boosted cgroups")
    for e in reversed((state or {}).get("events", [])[-5:]):
        tab.add_row(time.strftime("%H:%M:%S", time.localtime(e["time"])), e["app"],
                    ", ".join(C.pretty_unit(u) for u in e["units"]))
    return tab


def prefetch_table():
    tab = Table(box=box.SIMPLE_HEAD, expand=True, title="Prefetcher (learned launches)", title_justify="left")
    for col in ("App", "Launches learned", "Files / MB per launch", "Prediction hit rate", "Last prefetch"):
        tab.add_column(col)
    try:
        apps = P.apps_summary()
    except Exception:
        apps = []
    for a in apps:
        cov = "-" if a["coverage"] is None else f"{a['coverage'] * 100:.0f}%"
        pf = a["last_prefetch"]
        last = "-" if not pf else f"{pf[0]} files, {pf[1] / 2**20:.0f} MB in {pf[2]:.1f} s ({pf[3] * 100:.0f}% in RAM)"
        tab.add_row(a["app"], str(a["launches"]), f"{a['avg_files']:.0f} / {a['avg_mb']:.0f}", cov, last)
    if not apps:
        tab.add_row("(none yet: sudo sdo learn firefox --runs 3)", "", "", "", "")
    return tab


def render():
    state = C.read_json(C.STATE_FILE)
    return Group(header(state), unit_table(state), events_table(state), prefetch_table(),
                 Text("Ctrl+C to quit", style="dim"))


def run():
    try:
        with Live(render(), refresh_per_second=2, screen=True) as live:
            while True:
                time.sleep(1)
                live.update(render())
    except KeyboardInterrupt:
        pass
