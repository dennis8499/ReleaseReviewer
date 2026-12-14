"""Measure scaling on minified registries with no HTTP method (no external I/O)."""
import argparse
import json
from pathlib import Path
import statistics
import sys
import time

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "skills/release-reviewer/scripts"))
import release_candidates


def measure(runs):
    sizes = (500, 1000, 2000, 4000)
    changes = [{"path": "registry.js", "status": "A"}]
    headers = (b"diff --git a/registry.js b/registry.js", b"+++ b/registry.js", b"@@ -0,0 +1 @@")
    patches = {n: (*headers, b"+[" + b",".join([b'{"routes":[]}'] * n) + b"]") for n in sizes}
    timings = {n: [] for n in sizes}
    release_candidates.scan(changes, patches[sizes[0]])
    for i in range(runs):
        for n in (reversed(sizes) if i % 2 else sizes):
            start = time.perf_counter()
            rows = release_candidates.scan(changes, patches[n])
            timings[n].append(time.perf_counter() - start)
            if rows:
                raise ValueError("Empty route registries must not produce candidates.")
    medians = {n: statistics.median(samples) for n, samples in timings.items()}
    ratios = {f"{n} to {4*n}": medians[4*n] / medians[n] for n in sizes if 4*n in medians}
    return {"samples_seconds": timings, "median_seconds": medians, "fourfold_ratios": ratios,
            "success": all(ratio <= 6 for ratio in ratios.values())}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--runs", type=int, default=7)
    args = parser.parse_args()
    if args.runs < 3:
        parser.error("--runs must be at least 3")
    result = measure(args.runs)
    print(json.dumps(result, indent=2))
    sys.exit(0 if result["success"] else 2)
