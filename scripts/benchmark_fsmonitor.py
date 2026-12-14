"""Compare default vs per-command FSMonitor opt-out on fresh local test repositories."""
import argparse
import json
from pathlib import Path
import statistics
import sys
import tempfile
import time

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tests"))
import support


def measure(runs):
    samples = []
    for i in range(runs):
        for off in ((False, True) if i % 2 == 0 else (True, False)):
            with tempfile.TemporaryDirectory(prefix="rr-monitor-") as folder:
                repo = support.fixture(Path(folder))
                times = []
                hashes = []
                for _ in range(2):
                    start = time.perf_counter()
                    hashes.append(support.context_helper.worktree_fingerprint(repo, no_fsmonitor=off))
                    times.append(time.perf_counter() - start)
                if hashes[0] != hashes[1] or hashes[0] != support.context_helper.worktree_fingerprint(
                        repo, no_fsmonitor=not off):
                    raise ValueError("FSMonitor options produced different worktree fingerprints.")
                samples.append({"run": i + 1, "mode": "disabled" if off else "default",
                                "first": times[0], "repeat": times[1]})
    return {"scope": "Fresh fixture and repeated scan, seconds. OS disk cache is not flushed.",
            "samples": samples, "medians": {mode: {
                stage: statistics.median(row[stage] for row in samples if row["mode"] == mode)
                for stage in ("first", "repeat")} for mode in ("default", "disabled")}}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--runs", type=int, default=5)
    args = parser.parse_args()
    if args.runs < 1:
        parser.error("--runs must be positive")
    print(json.dumps(measure(args.runs), indent=2))
