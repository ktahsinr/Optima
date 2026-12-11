# Results

Benchmark results and charts from the test VM (Ubuntu 26.04.1 arm64 in UTM).

| File | What it is |
| --- | --- |
| `summary.md` | Tables for both experiments (made by `sdo charts`) |
| `boost.csv` | Raw data, experiment 1 (one row per run) |
| `launch.csv` | Raw data, experiment 2 (one row per launch) |
| `boost_latency.png`, `boost_task.png`, `boost_background.png` | Charts, experiment 1 |
| `launch_time.png`, `launch_disk.png`, `launch_faults.png` | Charts, experiment 2 |

To make them yourself: run the benchmarks (see the main README), then `sdo charts`.
The files appear in `~/sdo/results/`.

> **TODO before submitting (delete this note afterwards):** copy `summary.md`, `boost.csv`,
> `launch.csv` and the six `.png` files from `~/sdo/results/` on the VM into this folder.
