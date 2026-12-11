"""Turn the benchmark CSVs into PNG charts and a summary table for the report.

    sdo charts            -> ~/sdo/results/*.png and ~/sdo/results/summary.md
"""
import csv
import os
import statistics

from . import common as C

OFF = "#9c9c9c"     # baseline (SDO off) in neutral gray
ON = "#257de0"      # SDO on in blue
INK = "#191919"
INK2 = "#666666"
GRID = "#e6e6e6"


def load(path):
    if not os.path.exists(path):
        return []
    with open(path) as f:
        return list(csv.DictReader(f))


def nums(rows, key):
    out = []
    for r in rows:
        try:
            v = float(r[key])
        except (KeyError, TypeError, ValueError):
            continue
        if v == v:   # skip NaN
            out.append(v)
    return out


def mean(v):
    return statistics.mean(v) if v else float("nan")


def pct(a, b):
    """Change from a (off) to b (on), in percent."""
    if not a or a != a or b != b:
        return float("nan")
    return (b - a) / a * 100


def setup_matplotlib():
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt
    plt.rcParams.update({
        "font.size": 10, "axes.edgecolor": INK2, "axes.labelcolor": INK, "xtick.color": INK2,
        "ytick.color": INK2, "axes.spines.top": False, "axes.spines.right": False,
        "axes.grid": True, "axes.grid.axis": "y", "grid.color": GRID, "grid.linewidth": 0.8,
        "axes.axisbelow": True, "legend.frameon": False, "figure.dpi": 100, "savefig.dpi": 200,
    })
    return plt


def paired_bars(plt, groups, off_vals, on_vals, labels, title, ylabel, path, note=None, fmt="{:.2f}"):
    """Bars for SDO off vs on in each group; every run shown as a dot on its bar."""
    n = len(groups)
    fig, ax = plt.subplots(figsize=(max(5.6, 2.0 * n + 1.4), 3.8))
    width = 0.36
    for i in range(n):
        for j, (vals, color) in enumerate(((off_vals[i], OFF), (on_vals[i], ON))):
            x = i + (j - 0.5) * (width + 0.03)
            m = mean(vals)
            if m == m:
                ax.bar(x, m, width, color=color, label=labels[j] if i == 0 else None, zorder=2)
                ax.scatter([x] * len(vals), vals, s=12, color=INK, alpha=0.55, zorder=3, linewidths=0)
                ax.annotate(fmt.format(m), (x, max(vals + [m])), xytext=(0, 4), textcoords="offset points",
                            ha="center", va="bottom", fontsize=8, color=INK)
    ax.set_xlim(-0.75, n - 0.25)
    ax.set_xticks(range(n))
    ax.set_xticklabels(groups)
    ax.set_ylabel(ylabel)
    ax.set_title(title, loc="left", fontsize=11, color=INK)
    ax.legend(loc="upper left", bbox_to_anchor=(0, -0.12), ncol=2, fontsize=9)
    if note:
        fig.text(0.99, 0.01, note, ha="right", va="bottom", fontsize=7.5, color=INK2)
    fig.tight_layout()
    fig.savefig(path)
    plt.close(fig)
    C.chown_to_user(path)
    return path


def make_charts(results=None):
    if results is None:
        results = os.path.join(C.desktop_user()[3], "sdo", "results")
    plt = setup_matplotlib()
    made, summary = [], ["# SDO benchmark summary", ""]

    # ---------------- Experiment 1
    rows = load(os.path.join(results, "boost.csv"))
    if rows:
        off = [r for r in rows if r["mode"] == "off"]
        on = [r for r in rows if r["mode"] == "on"]
        n_off, n_on = len(off), len(on)
        note = f"Bars = mean, dots = single runs (off: {n_off}, on: {n_on}). Background: CPU-heavy load in another app cgroup."
        made.append(paired_bars(
            plt, ["p50", "p95", "p99"],
            [nums(off, k) for k in ("lat_p50_ms", "lat_p95_ms", "lat_p99_ms")],
            [nums(on, k) for k in ("lat_p50_ms", "lat_p95_ms", "lat_p99_ms")],
            ["SDO off", "SDO on"], "Wake-up lateness of the focused app under load",
            "Lateness (ms), lower is better", os.path.join(results, "boost_latency.png"), note))
        made.append(paired_bars(
            plt, ["Fixed task (focused app)"], [nums(off, "work_s")], [nums(on, "work_s")],
            ["SDO off", "SDO on"], "Time for a fixed CPU task in the focused app",
            "Seconds, lower is better", os.path.join(results, "boost_task.png"), note))
        made.append(paired_bars(
            plt, ["Background load"], [nums(off, "bg_ops_per_s")], [nums(on, "bg_ops_per_s")],
            ["SDO off", "SDO on"], "Work done by the background app (the cost)",
            "Hash blocks per second", os.path.join(results, "boost_background.png"), note, fmt="{:.0f}"))
        summary += ["## Experiment 1: focus booster under load", "",
                    "| Metric | SDO off (mean) | SDO on (mean) | Change |", "| --- | --- | --- | --- |"]
        for key, label in (("lat_p50_ms", "Wake-up lateness p50 (ms)"), ("lat_p95_ms", "Wake-up lateness p95 (ms)"),
                           ("lat_p99_ms", "Wake-up lateness p99 (ms)"), ("work_s", "Fixed task time (s)"),
                           ("fg_cpu_pressure_avg10", "CPU pressure of focused app (avg10 %)"),
                           ("bg_ops_per_s", "Background throughput (blocks/s)")):
            a, b = mean(nums(off, key)), mean(nums(on, key))
            summary.append(f"| {label} | {a:.2f} | {b:.2f} | {pct(a, b):+.1f}% |")
        idle = nums(rows, "work_idle_s")
        if idle:
            summary += ["", f"Fixed task on an idle VM: {mean(idle):.2f} s. Runs: {n_off} off, {n_on} on.", ""]

    # ---------------- Experiment 2
    rows = load(os.path.join(results, "launch.csv"))
    if rows:
        apps = list(dict.fromkeys(r["app"] for r in rows))
        cold = {a: [r for r in rows if r["app"] == a and r["mode"] == "cold"] for a in apps}
        pre = {a: [r for r in rows if r["app"] == a and r["mode"] == "prefetch"] for a in apps}
        note = "Bars = mean, dots = single runs. Page cache dropped before every launch."
        made.append(paired_bars(
            plt, apps, [nums(cold[a], "launch_s") for a in apps], [nums(pre[a], "launch_s") for a in apps],
            ["Cold (no prefetch)", "With SDO prefetch"], "Time until the app's first window appears",
            "Seconds, lower is better", os.path.join(results, "launch_time.png"), note))
        made.append(paired_bars(
            plt, apps, [nums(cold[a], "disk_read_mb") for a in apps], [nums(pre[a], "disk_read_mb") for a in apps],
            ["Cold (no prefetch)", "With SDO prefetch"], "Data read from disk during the launch",
            "MB, lower is better", os.path.join(results, "launch_disk.png"), note, fmt="{:.0f}"))
        made.append(paired_bars(
            plt, apps, [nums(cold[a], "major_faults") for a in apps], [nums(pre[a], "major_faults") for a in apps],
            ["Cold (no prefetch)", "With SDO prefetch"], "Major page faults during the launch",
            "Faults, lower is better", os.path.join(results, "launch_faults.png"), note, fmt="{:.0f}"))
        summary += ["## Experiment 2: launch prefetcher", "",
                    "| App | Launch cold (s) | Launch with prefetch (s) | Change | Disk read cold / prefetch (MB) "
                    "| Major faults cold / prefetch | Prefetch cost (s, MB) |",
                    "| --- | --- | --- | --- | --- | --- | --- |"]
        for a in apps:
            lc, lp = mean(nums(cold[a], "launch_s")), mean(nums(pre[a], "launch_s"))
            summary.append(
                f"| {a} | {lc:.2f} | {lp:.2f} | {pct(lc, lp):+.1f}% | "
                f"{mean(nums(cold[a], 'disk_read_mb')):.0f} / {mean(nums(pre[a], 'disk_read_mb')):.0f} | "
                f"{mean(nums(cold[a], 'major_faults')):.0f} / {mean(nums(pre[a], 'major_faults')):.0f} | "
                f"{mean(nums(pre[a], 'prefetch_s')):.2f} s, {mean(nums(pre[a], 'prefetch_mb')):.0f} MB |")
        summary.append("")

    if not made:
        print(f"No results yet in {results}. Run 'sudo sdo bench boost' or 'sudo sdo bench launch' first.")
        return []
    spath = os.path.join(results, "summary.md")
    with open(spath, "w") as f:
        f.write("\n".join(summary) + "\n")
    C.chown_to_user(spath)
    print("\n".join(summary))
    print("Charts saved:")
    for p in made + [spath]:
        print("  " + p)
    return made
