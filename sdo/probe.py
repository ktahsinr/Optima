"""Small workloads for the focus-booster experiment.

  latency  - sleep 5 ms again and again and record how late we wake up
             (this is what makes a busy desktop feel laggy)
  work     - a fixed amount of CPU work (SHA-256 hashing) split over N
             processes; we measure how long it takes
  burn     - background CPU load that counts how much work it got done
             (run as:  python3 -m sdo.probe burn --procs 4 --out FILE)
"""
import argparse
import hashlib
import json
import multiprocessing as mp
import os
import signal
import statistics
import time

BLOCK = b"\x5a" * (1 << 20)      # 1 MiB of data to hash
CTX = mp.get_context("fork")


def percentile(values, p):
    values = sorted(values)
    if not values:
        return 0.0
    k = (len(values) - 1) * p / 100
    lo = int(k)
    hi = min(lo + 1, len(values) - 1)
    return values[lo] + (values[hi] - values[lo]) * (k - lo)


def latency(samples=1000, sleep_s=0.005):
    """Wake-up lateness in milliseconds: p50, p95, p99, max."""
    late = []
    for _ in range(samples):
        t = time.perf_counter()
        time.sleep(sleep_s)
        late.append((time.perf_counter() - t - sleep_s) * 1000)
    return {"p50": percentile(late, 50), "p95": percentile(late, 95),
            "p99": percentile(late, 99), "max": max(late), "mean": statistics.mean(late)}


def _hash_loop(n):
    h = hashlib.sha256()
    for _ in range(n):
        h.update(BLOCK)
    return h.hexdigest()


def work(blocks_per_proc, procs=None):
    """Run a fixed amount of hashing in `procs` processes; return seconds taken."""
    procs = procs or os.cpu_count()
    t = time.perf_counter()
    workers = [CTX.Process(target=_hash_loop, args=(blocks_per_proc,)) for _ in range(procs)]
    for w in workers:
        w.start()
    for w in workers:
        w.join()
    return time.perf_counter() - t


def calibrate(target_s=3.0, procs=None):
    """Pick a work size that takes about target_s seconds on an idle machine."""
    n = 50
    t = work(n, procs)
    n = max(50, int(n * target_s / max(t, 1e-3)))
    return n, work(n, procs)


# ------------------------------------------------------------ background burner
def _burn_worker(counter, stop):
    signal.signal(signal.SIGTERM, signal.SIG_IGN)   # the main process decides when to stop
    signal.signal(signal.SIGINT, signal.SIG_IGN)
    h = hashlib.sha256()
    local = 0
    while not stop.is_set():
        for _ in range(16):
            h.update(BLOCK[:65536])
        local += 16
        if local >= 256:
            with counter.get_lock():
                counter.value += local
            local = 0


def burn(procs, out, max_seconds=600):
    counter = CTX.Value("q", 0)
    stop = CTX.Event()
    workers = [CTX.Process(target=_burn_worker, args=(counter, stop)) for _ in range(procs)]
    t0 = time.time()
    for w in workers:
        w.start()
    # Only set a plain flag in the signal handler (setting the shared Event from
    # inside a signal handler can deadlock); the loop below then stops the workers.
    flag = {"stop": False}
    signal.signal(signal.SIGTERM, lambda *_: flag.update(stop=True))
    signal.signal(signal.SIGINT, lambda *_: flag.update(stop=True))
    while not flag["stop"] and time.time() - t0 < max_seconds:
        time.sleep(0.1)
    stop.set()
    for w in workers:
        w.join(5)
    secs = time.time() - t0
    with open(out, "w") as f:
        json.dump({"ops": counter.value, "seconds": secs, "ops_per_s": counter.value / secs}, f)


def main():
    ap = argparse.ArgumentParser()
    sub = ap.add_subparsers(dest="cmd", required=True)
    b = sub.add_parser("burn")
    b.add_argument("--procs", type=int, default=os.cpu_count())
    b.add_argument("--out", required=True)
    sub.add_parser("latency")
    a = ap.parse_args()
    if a.cmd == "burn":
        burn(a.procs, a.out)
    else:
        print(json.dumps(latency(), indent=1))


if __name__ == "__main__":
    main()
