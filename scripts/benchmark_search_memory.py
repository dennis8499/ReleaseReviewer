"""Measure retained publication memory after replaying six dense search records."""
from __future__ import annotations

import argparse
import gc
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import tracemalloc
from unittest.mock import patch

from benchmark_review import payload_digest


def measure(skill):
    sys.path.insert(0, str(skill / "scripts"))
    import evidence

    ref = "a" * 40
    manifest = {"repositories": [{"id": "entry", "path": "."}]}

    def grep(_manifest, args, **kwargs):
        query = args[args.index("-e") + 1]
        return b"".join(f"{ref}:src/app.py\0{n + 1}\0value = {query}\n".encode() for n in range(10_000))

    # Only the Git responses are synthetic. Use the real ledger reader and replay cache.
    with tempfile.TemporaryDirectory() as folder, \
            patch.object(evidence, "source_version", lambda *a, **kw: (ref, {"GIT_NO_LAZY_FETCH": "1"})), \
            patch.object(evidence, "command", grep):
        context = Path(folder)
        for i in range(6):
            evidence.record_search(context, evidence.search(manifest, context, "base", f"item_{i}"))
        with evidence.operation_cache(manifest, context) as cache:
            gc.collect()
            tracemalloc.start()
            try:
                records = evidence.validate_recorded_searches(context, manifest)
                gc.collect()
                retained, peak = tracemalloc.get_traced_memory()
            finally:
                tracemalloc.stop()
            counts = [r["match_count"] if "match_count" in r else len(r["matches"]) for r in records.values()]
            if counts != [10_000] * 6 or cache["search_runs"] != 6:
                raise ValueError("The full set of search records was not replayed.")
            return {"retained_bytes": retained, "peak_bytes": peak, "replayed_matches": sum(counts),
                    "records_with_matches": sum("matches" in row for row in records.values()),
                    "payload_sha256": payload_digest(skill)}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--baseline-skill-dir", type=Path)
    parser.add_argument("--candidate-skill-dir", type=Path,
                        default=Path(__file__).resolve().parents[1] / "skills/release-reviewer")
    parser.add_argument("--worker", type=Path, help=argparse.SUPPRESS)
    args = parser.parse_args()
    if args.worker:
        print(json.dumps(measure(args.worker.resolve())))
        return 0
    if not args.baseline_skill_dir:
        parser.error("--baseline-skill-dir is required")

    def run(skill):
        return json.loads(subprocess.check_output(
            [sys.executable, "-X", "utf8", "-B", __file__, "--worker", str(skill)]))

    before, after = run(args.baseline_skill_dir), run(args.candidate_skill_dir)
    reduction = 1 - after["retained_bytes"] / before["retained_bytes"]
    success = reduction >= 0.35 and after["records_with_matches"] == 0
    print(json.dumps({"baseline": before, "candidate": after, "reduction": reduction, "success": success}, indent=2))
    return 0 if success else 2


if __name__ == "__main__":
    sys.exit(main())
