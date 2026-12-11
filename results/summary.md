# SDO benchmark summary

## Experiment 1: focus booster under load

| Metric | SDO off (mean) | SDO on (mean) | Change |
| --- | --- | --- | --- |
| Wake-up lateness p50 (ms) | 0.06 | 0.06 | +0.0% |
| Wake-up lateness p95 (ms) | 0.06 | 0.06 | +0.3% |
| Wake-up lateness p99 (ms) | 0.06 | 0.07 | +7.4% |
| Fixed task time (s) | 2.22 | 1.26 | -43.0% |
| CPU pressure of focused app (avg10 %) | 10.74 | 3.48 | -67.6% |
| Background throughput (blocks/s) | 155766.58 | 153685.62 | -1.3% |

Fixed task on an idle VM: 1.13 s. Runs: 5 off, 5 on.

## Experiment 2: launch prefetcher

| App | Launch cold (s) | Launch with prefetch (s) | Change | Disk read cold / prefetch (MB) | Major faults cold / prefetch | Prefetch cost (s, MB) |
| --- | --- | --- | --- | --- | --- | --- |
| firefox | 1.24 | 1.00 | -19.0% | 409 / 285 | 526 / 345 | 1.34 s, 300 MB |
| files | 0.27 | 0.20 | -24.2% | 354 / 191 | 304 / 46 | 1.18 s, 300 MB |

