<div align="center">

# Optima

### Make the app you are using feel faster on Linux

**Focus booster** (cgroup v2 CPU and memory priority for the focused window) **+ launch prefetcher**
(learn what an app reads at start-up, load it into RAM before you open it)

![Linux](https://img.shields.io/badge/Linux-Ubuntu%2026.04%20arm64-E95420?logo=ubuntu&logoColor=white)
![Python](https://img.shields.io/badge/Python-3-3776AB?logo=python&logoColor=white)
![GNOME](https://img.shields.io/badge/GNOME-Wayland-4A86CF?logo=gnome&logoColor=white)
![eBPF](https://img.shields.io/badge/eBPF%20%2F%20fanotify-tracing-2E7D32)
![License](https://img.shields.io/badge/license-MIT-blue)

**-43%** time for the focused app's task under full load · **-68%** CPU pressure · **-24%** cold launch time · **0** lines of kernel code changed

*CSE323 Operating Systems project · Kazi Tahsin Raihan (ID 2222315042)*

</div>

---

## Demo video

[![Watch the demo](https://img.shields.io/badge/%E2%96%B6%20Watch%20the%20demo-Google%20Drive-1f3a5f?style=for-the-badge&logo=googledrive&logoColor=white)](https://drive.google.com/file/d/11UabeDSha4n71bqUcVFwVHhcWwao_IQI/view?usp=sharing)

A walkthrough of Optima: the problem, the focus booster under full CPU load, the prefetcher speeding up a
cold launch, and the results. [Open the video on Google Drive](https://drive.google.com/file/d/11UabeDSha4n71bqUcVFwVHhcWwao_IQI/view?usp=sharing).

<!-- To also show the video as a player here: edit this file on GitHub and drag the .mp4 onto the empty line below. -->

## In 30 seconds

Linux treats every desktop app the same. When a build or an update keeps the CPU busy, the window you
are typing in gets no more CPU than that background job, and the first launch of a big app after boot
waits on the disk one page fault at a time. The desktop knows what you care about; the kernel does not.

Optima passes that knowledge to the kernel through interfaces it already has:

| | Focus booster | Launch prefetcher |
| --- | --- | --- |
| **Knows** | which window has focus (GNOME Shell extension) | which files an app opens while it starts (eBPF or fanotify) |
| **Tells the kernel** | focused app `cpu.weight` 500 + `memory.low` 256 MB, other apps `cpu.weight` 50 | `posix_fadvise(WILLNEED)` on the learned files, in launch order |
| **Result** | focused task 2.22 s → 1.26 s, background job loses only 1.3% | Firefox 1.24 s → 1.00 s, Files 0.27 s → 0.20 s |

## Highlights

- **Works on modern Wayland.** Wayland hides the focused window from normal programs, so Optima ships its
  own GNOME Shell extension that reports focus changes and new windows through atomic JSON files.
- **Whole-app boosting.** Follows the focused PID's process tree to every cgroup the app uses (Firefox runs
  many processes), with a 2 s grace period so quick alt-tabs cost nothing, and audio, input and portal
  services are never slowed down.
- **Two tracers, one switch.** eBPF tracepoints (`bpftrace`) or fanotify with `FAN_MARK_FILESYSTEM`,
  chosen automatically. Snap apps in their own mount namespace are mapped back to host paths by device
  and inode.
- **Learns, ranks, verifies.** Launch history in SQLite, files ranked by how often and how early they are
  read, a 300 MB budget, and `mincore()` to check how much really reached the page cache.
- **Measured, not guessed.** A built-in benchmark suite (`sdo bench`) with alternating on/off runs, PSI
  pressure, page-fault and disk-read counters, and matplotlib charts.
- **Safe by design.** Only user-space, standard kernel interfaces. Every changed cgroup is restored on exit.
- **Easy to try.** One-file installer, `sdo doctor` self-check, and a live terminal dashboard (`sdo top`).

## Skills demonstrated

| Area | What this project shows |
| --- | --- |
| Linux internals | cgroup v2 (`cpu.weight`, `memory.low`, `subtree_control`), PSI, page cache, `/proc` and `/sys` |
| Kernel tracing | eBPF tracepoints with bpftrace, fanotify, mount namespaces, device/inode path mapping |
| Systems programming in Python | `posix_fadvise`, `mmap` + `mincore` via ctypes, process-tree walking, a root daemon with clean shutdown |
| Desktop integration | GNOME Shell extension (GJS) on Wayland |
| Data and tooling | SQLite launch history, `rich` terminal UI, matplotlib charts, a self-contained installer |
| Experimental method | controlled benchmarks, alternating runs, cache dropping, honest limitations |
| Problem solving | working around an eBPF load failure, a Wayland restriction and snap sandboxing (see the report) |

## Results at a glance

![Fixed task time](results/boost_task.png)
![Launch time](results/launch_time.png)

Full numbers and method are in [Results](#results) below.

---

## Details

### The problem

Linux treats all desktop apps the same. If a background job (a build, an update, an indexer) keeps the
CPU busy, the window you are typing in gets the same CPU share as that job, so it lags. And the first
launch of a big app after boot is slow because its libraries and data must be read from disk, one page
fault at a time, even though the app reads nearly the same files every time it starts.

The desktop knows what the user cares about (the focused window, the apps they open often), but the
kernel does not. Optima passes that knowledge to the kernel through its existing resource-control and
caching interfaces.

### Design

```
 GNOME Shell                          Optima daemon (root)                   Linux kernel
 +-------------------------+          +-------------------------------+       +---------------------------+
 | sdo-focus extension     |  JSON    | booster.py                    | write | cgroup v2: app.slice/*    |
 | focus change, new window| -------> | focused PID -> process tree   | ----> |   cpu.weight 500 / 50     |
 | /run/user/UID/sdo-*.json|          | -> app cgroups (app.slice)    |       |   memory.low 256 MB       |
 +-------------------------+          +-------------------------------+       |   cpu.pressure (PSI)      |
                                                                              |                           |
 sudo sdo learn APP                   tracer.py  (bpftrace or fanotify) <---- | tracepoints / fanotify    |
                                          | files opened during start-up      |                           |
                                          v                                   |                           |
                                      prefetch.py: SQLite history, ranking    |                           |
 sudo sdo prefetch APP  ----------->  posix_fadvise(WILLNEED), mincore() ---> | page cache                |
                                                                              +---------------------------+
```

#### Knowing which window has focus

Ubuntu 26.04 uses Wayland, where a normal program cannot ask which window has focus (a security
feature). Only the compositor, GNOME Shell, knows. Optima therefore ships a tiny GNOME Shell extension
(`extension/sdo-focus@cse323.local`) that writes the focused window's PID, window class and app id to
`/run/user/<uid>/sdo-focus.json` on every focus change, and every newly created window to
`sdo-window.json` (used to time app launches). Files are written atomically (temp file + rename).

#### Focus booster (`sdo/booster.py`)

systemd already places every GNOME app in its own cgroup under
`/sys/fs/cgroup/user.slice/user-<uid>.slice/user@<uid>.service/app.slice/`. The daemon:

1. Reads the focus file every 0.25 s.
2. Waits for a **2 s grace period**, so a quick alt-tab causes no cgroup writes at all.
3. Walks the focused PID's process tree (from `/proc/<pid>/stat`) and collects every app cgroup those
   processes live in (multi-process apps such as Firefox use several).
4. Once a second, enforces the policy on every app cgroup:
   - focused app: `cpu.weight = 500`, `memory.low = 256 MB`
   - system helpers (PipeWire, portals, D-Bus, keyring, input methods, ...): left at the default `100`,
     so sound and input never suffer
   - everything else: `cpu.weight = 50`
5. Makes sure the `cpu` and `memory` controllers are enabled down to `app.slice`
   (`cgroup.subtree_control`).
6. Writes its live state (weights, per-app CPU %, CPU pressure, its own CPU/RAM cost) to
   `/run/sdo/state.json` for the dashboard.

`cpu.weight` only matters under contention: on an idle machine nothing changes. On exit (Ctrl+C,
SIGTERM, or `sdo boost off`) every cgroup it touched is restored to the default weight of 100.

#### Launch prefetcher (`sdo/tracer.py`, `sdo/prefetch.py`)

**Learning.** `sudo sdo learn APP --runs 3` launches the app a few times and records every file it opens
in the first 15 s. To catch the very first file, the app is started as a paused shell that `exec`s the
app only once the tracer is ready. Two tracing methods are available (`--tracer auto` tries them in
order):

- **bpftrace (eBPF):** tracepoints `sched_process_fork`, `sched_process_exec` and `sys_enter_openat`.
  Fork events let Optima follow the app's whole process tree.
- **fanotify:** the kernel's file-access notification API, marked with `FAN_MARK_FILESYSTEM` on every
  disk filesystem so it also sees opens from snap apps (Firefox on Ubuntu is a snap and runs in its own
  mount namespace; Optima maps those paths back to host paths by device and inode). The app's process tree
  is followed by polling `/proc`, plus its session id for short-lived helpers.

Each trace is stored in an SQLite database (`/var/lib/sdo/sdo.db`). Pseudo-filesystems (`/proc`,
`/sys`, `/dev`, `/run`, `/tmp`) are skipped.

**Ranking.** Over the last 5 learned launches, files seen in more launches come first; ties go to files
opened earlier in the launch. The list stops at a size budget (300 MB by default). Each new trace also
records how much of it the old list already predicted (the "prediction hit rate").

**Prefetching.** `sudo sdo prefetch APP` opens each file in launch order and calls
`posix_fadvise(fd, 0, 0, POSIX_FADV_WILLNEED)`, which starts asynchronous read-ahead into the page cache.
It then measures how much of the list is really resident with `mmap` + `mincore()`, waiting until
98% is cached or the amount stops growing.

#### Dashboard and tools

- `sdo top`: live terminal dashboard (Python `rich`): booster state, per-app `cpu.weight`, CPU %,
  CPU pressure and RAM, recent focus switches, and what the prefetcher has learned.
- `sdo doctor`: checks cgroup v2, controllers, bpftrace, kernel BTF, the extension and the daemon.

### Repository layout

| Path | What it is |
| --- | --- |
| `sdo/cli.py` | Command line (`sdo ...`) |
| `sdo/booster.py` | Focus booster daemon |
| `sdo/tracer.py` | Launch tracer (bpftrace and fanotify) |
| `sdo/prefetch.py` | Launch history (SQLite), ranking, prefetcher, `mincore()` residency check |
| `sdo/common.py` | Helpers for `/proc`, cgroup files, the desktop user and session environment |
| `sdo/tui.py` | Live dashboard (`sdo top`) |
| `sdo/probe.py` | Benchmark workloads: wake-up latency probe, fixed CPU task, background CPU burner |
| `sdo/bench.py` | The two experiments |
| `sdo/charts.py` | matplotlib charts and `summary.md` |
| `bin/sdo` | Small launcher script for the package |
| `extension/sdo-focus@cse323.local/` | GNOME Shell extension that reports focus and new windows |
| `installer/header.sh`, `installer/build.sh` | Source of the one-file installer, and the script that builds it |
| `install_sdo.sh` | Built installer: `header.sh` + a base64 tar of the files above (generated, not edited by hand) |
| `results/` | Benchmark results and charts from the test VM |

Runtime files: live state in `/run/sdo/state.json`, launch history in `/var/lib/sdo/sdo.db`,
benchmark results in `~/sdo/results/`.

### Test environment

- MacBook Air (Apple M4), macOS, UTM (QEMU) virtual machine with 4 GB RAM
- Ubuntu 26.04.1 desktop, arm64, GNOME on Wayland, cgroup v2
- Python 3 with `python3-rich` and `python3-matplotlib`; `bpftrace`

### Install (Ubuntu 26.04 arm64 in UTM)

Run these in the Terminal app inside the Ubuntu VM, as your normal user.

1. Install git and download this repository:
   ```
   sudo apt install -y git
   git clone https://github.com/ktahsinr/Smart-Desktop-Optimizer-SDO-.git ~/sdo-src
   ```
2. Run the installer **without** sudo (it asks for your password itself). It installs
   `python3-rich`, `python3-matplotlib` and `bpftrace`, copies the code to `~/sdo`, adds the `sdo`
   command and installs the GNOME extension:
   ```
   bash ~/sdo-src/install_sdo.sh
   ```
3. Log out and log in again once, so GNOME Shell loads the extension.
4. Check the setup. Every line should say `[ OK ]` except "daemon running":
   ```
   sdo doctor
   ```

### Usage

```
sudo sdo daemon               start the focus booster (keep this terminal open)
sdo top                       live dashboard (Ctrl+C to quit)
sdo status                    print the status once
sudo sdo boost on|off         switch the booster on or off
sudo sdo learn APP --runs 3   learn which files APP reads at start (firefox, files, ...)
sudo sdo prefetch APP         load APP's files into RAM before you open it
sdo apps                      show what the prefetcher has learned
sudo sdo forget APP...        delete what was learned for these apps
sudo sdo bench boost          experiment 1 (focus booster)
sudo sdo bench launch         experiment 2 (prefetcher)
sdo charts                    make PNG charts + summary.md from the results
sdo doctor                    check the setup
```

Add `--fresh` to a `bench` command to move its old results aside first. `learn` accepts
`--tracer auto|bpftrace|fanotify`.

To reproduce the results below:

```
sudo sdo daemon                              # terminal 1, keep it open
sudo sdo bench boost                         # terminal 2, keep it focused
sudo sdo learn firefox --runs 3
sudo sdo learn files --runs 3
sudo sdo bench launch --apps firefox files
sdo charts
```

### Experiments

**Experiment 1: focus booster.** A background service (`sdo-load-*`, in its own app cgroup) keeps every
CPU busy with SHA-256 hashing. In the focused terminal, Optima measures (a) how late a 5 ms sleep wakes up
(p50/p95/p99), (b) how long a fixed CPU task takes (calibrated to about 3 s on the idle VM), (c) the
focused cgroup's `cpu.pressure` (PSI `some avg10`), and (d) how much work the background load got done,
which is the cost of the boost. 5 runs with Optima off and 5 with Optima on, alternating.

**Experiment 2: launch prefetcher.** For each app: close it, drop the page cache
(`sync; echo 3 > /proc/sys/vm/drop_caches`), then launch it either cold or right after `sdo prefetch`.
Optima measures the time until the app's first window appears (reported by the GNOME extension), MB read
from disk (`/proc/diskstats`) and major page faults (`/proc/vmstat`). 5 cold and 5 prefetched launches
per app, alternating.

### Results

Means over 5 runs per mode. Full tables are in [`results/summary.md`](results/summary.md), raw data in
`results/*.csv`, and the charts in `results/*.png`.

**Focus booster (under full background CPU load)**

| Metric | Result (Optima off → on) |
| --- | --- |
| Fixed CPU task in the focused app | 2.22 s → 1.26 s (**-43%**) |
| CPU pressure of the focused app (PSI `some avg10`) | **-68%** |
| Background job throughput (the cost of the boost) | -1.3% |

The focused app finished its work 43% faster and spent 68% less time waiting for the CPU, while the
background job lost only 1.3% of its throughput: the CPU time is mostly re-ordered, not taken away.

**Launch prefetcher (page cache dropped before every launch)**

| App | Launch cold | Launch with prefetch | Change | Major faults cold → prefetch |
| --- | --- | --- | --- | --- |
| Firefox | 1.24 s | 1.00 s | **-19%** | 526 → 345 |
| Files (Nautilus) | 0.27 s | 0.20 s | **-24%** | 304 → 46 |

Thunderbird was planned as a third app but was dropped, because it was not actually installed on the
test VM (no window ever opened), so there was nothing to measure.


### Limitations

- **Virtual machine.** macOS caches the VM's disk image in its own RAM, so "cold" reads inside Ubuntu
  are faster than on real hardware and the launch speed-ups are probably smaller than they would be on
  a real disk. The major-fault and disk-read numbers do not depend on this.
- **GNOME only.** Focus detection needs the GNOME Shell extension; other desktops would need their own
  reporter.
- **Learning is manual.** The prefetcher learns only when you run `sdo learn`, and prefetching is
  started by hand (`sdo prefetch`). Automatic learning on every launch and prefetching at login were left
  out to fit the project time.
- **Root daemon.** The daemon runs as root to write cgroup files; it is started by hand, not as a
  systemd service.
- **bpftrace on the test VM.** During development, bpftrace programs with the `sys_enter_openat` probe
  failed to load on the test kernel (error -13, permission denied) although simpler programs worked.
  The root cause was not found; this is why the fanotify fallback exists (`--tracer auto` uses it
  automatically).
- **Small sample.** 5 runs per mode, 2 apps, one machine.
- **CPU and memory only.** Disk I/O priority (`io.weight`) is not changed.

### License

MIT, see [LICENSE](LICENSE).
