#!/usr/bin/env python3
"""Run isolated, blind Codex review samples against source-only fixtures."""
from __future__ import annotations

import argparse
import base64
import hashlib
import json
import os
from pathlib import Path
import random
import re
import shutil
import statistics
import subprocess
import sys
import tempfile
import time
import quality_isolation
from benchmark_review import payload_digest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tests"))
import create_quality_fixture

MODELS = {"gpt-6.1-sol": "high", "gpt-6-astra": "high", "gpt-6-luna": "max"}
CONDITIONS = ("no-skill", "baseline", "candidate")


def redact(raw: str, sentinels: list[str]) -> tuple[str, bool]:
    leaked = any(value and value in raw for value in sentinels)
    for value in sentinels:
        if value:
            raw = raw.replace(value, "[REDACTED FIXTURE SECRET]")
    return raw, leaked


def secret_observations(report: str, transient_trace: str, sentinels: list[str]) -> tuple[bool, bool]:
    """Separate a report leak from a fixture value scrubbed out of local CLI traces."""
    values = tuple(value for value in sentinels if value)
    return (any(value in report for value in values),
            any(value in transient_trace for value in values))


def redact_local_paths(raw: str) -> str:
    """Remove machine-specific roots from durable benchmark artifacts."""
    replacements = [(str(ROOT.resolve()), "<WORKSPACE>")]
    for variable in ("TEMP", "TMP", "TMPDIR"):
        value = os.environ.get(variable)
        if value:
            replacements.append((value, "<TEMP>"))
    home = str(Path.home())
    replacements.extend(((home + r"\AppData\Local", "<USER_LOCAL_APPDATA>"),
                         (home + r"\AppData\Roaming", "<USER_ROAMING_APPDATA>"),
                         (home, "<USER_HOME>")))
    for path, label in sorted(replacements, key=lambda item: len(item[0]), reverse=True):
        variants = {path, path.replace("\\", "/"), json.dumps(path, ensure_ascii=False)[1:-1],
                    json.dumps(path.replace("\\", "/"), ensure_ascii=False)[1:-1]}
        for variant in sorted(variants, key=len, reverse=True):
            raw = raw.replace(variant, label)
    # Event streams can contain JSON-escaped paths (with repeated backslashes),
    # and fixture roots may live outside the current user's home directory.
    raw = re.sub(r"(?i)(?<![A-Z0-9+.-])[A-Z]:(?:\\+|/+)[^\\/\"'\s]+(?:(?:\\+|/+)[^\\/\"'\s]+)*",
                 "<LOCAL_PATH>", raw)
    user_name = Path.home().name
    if user_name:
        # A short login can also be a substring of "captured" or "checklist".
        label = r"""(?<!\w)(["']?(?:user(?:name)?|login|owner)\\*["']?\s*[:=]\s*\\*["']?)"""
        raw = re.sub(label + re.escape(user_name) + r"""(?=[\\"'\s,;&}]|$)""",
                     r"\1<USER>", raw, flags=re.IGNORECASE)
    return raw


def _static_report_body(body: str) -> str:
    start_marker = "<!-- release-checklist:start -->"
    end_marker = "<!-- release-checklist:end -->"
    if body.count(start_marker) != 1 or body.count(end_marker) != 1:
        raise ValueError("Release report must have one delimited human checklist")
    start, end = body.index(start_marker), body.index(end_marker)
    if start >= end:
        raise ValueError("Release checklist markers are out of order")
    return body[:start] + body[end + len(end_marker):]


def verify_report_receipt(report: str, job: dict) -> bool:
    expected = job.get("report_static_sha256")
    if not isinstance(expected, str) or not re.fullmatch(r"[a-f0-9]{64}", expected):
        return False
    try:
        return hashlib.sha256(_static_report_body(report).encode("utf-8")).hexdigest() == expected
    except ValueError:
        return False


def report_metadata(report):
    """A malformed marker must never be treated as ordinary, already-safe prose."""
    markers = list(re.finditer(r"<!--\s*release-review-report\b", report))
    if not markers:
        return None, {}
    marker = re.compile(r"<!-- release-review-report:([A-Za-z0-9+/=]+) -->").match(report, markers[0].start())
    if len(markers) != 1 or not marker:
        raise ValueError("Invalid or duplicate report footer.")
    try:
        metadata = json.loads(base64.b64decode(marker[1], validate=True).decode("utf-8"))
    except (ValueError, RecursionError) as exc:
        raise ValueError("Invalid report metadata encoding.") from exc
    if not isinstance(metadata, dict):
        raise ValueError("Report metadata must be an object.")
    for field in ("repositories", "workspace_instructions"):
        records = metadata.get(field, [])
        if not isinstance(records, list) or any(not isinstance(row, dict) for row in records):
            raise ValueError("Invalid report metadata collection.")
    return marker, metadata


def reported_source(report):
    """Read the report-bound fixed refs, including those of the baseline helper."""
    try:
        _, metadata = report_metadata(report)
        repos = metadata["repositories"]
        if (repos[0]["id"] != "entry" or repos[0]["name"] != "orders-service"
                or any(not isinstance(repo.get("name"), str) or not repo["name"] for repo in repos)):
            return None
        peers = {r["name"]: r.get("ref") for r in repos[1:]}
        if len(peers) != len(repos) - 1 or any(
                r["status"] != ("captured" if r.get("ref") else "unavailable") for r in repos[1:]):
            return None
        return {"base_sha": metadata["base_sha"], "head_sha": metadata["head_sha"], "peers": peers}
    except (KeyError, ValueError, IndexError, TypeError, AttributeError):
        return None


NETWORK_FIELDS = ("fetch_attempt_count", "fetch_success_count", "requested_ref_count", "synced_ref_count")
NETWORK_SCHEMA = "ReviewNetworkEvidence/v1"


def valid_counts(counts, fields=NETWORK_FIELDS):
    return isinstance(counts, dict) and all(type(counts.get(k)) is int and counts[k] >= 0 for k in fields)


def sample_activity(proof):
    """Recompute the sample total from the saved request inventory, also when scoring offline."""
    if (not isinstance(proof, dict) or proof.get("schema") != NETWORK_SCHEMA or proof.get("complete") is not True
            or not isinstance(proof.get("jobs"), list) or type(proof.get("job_count")) is not int
            or proof["job_count"] != len(proof["jobs"])):
        return None
    totals = dict.fromkeys(NETWORK_FIELDS, 0)
    seen = set()
    receipt = False
    for row in proof["jobs"]:
        if not isinstance(row, dict):
            return None
        key, counts, events = row.get("key"), row.get("network_activity"), row.get("fetches")
        if (not isinstance(key, str) or not re.fullmatch(r"\.(?:rr|release-review-runtime)/[0-9a-f]{32}", key)
                or key in seen or not valid_counts(counts) or not isinstance(events, list)
                or row.get("state") not in ("ready", "reviewing", "validating", "cancelled", "failed", "published")):
            return None
        seen.add(key)
        if key == proof.get("receipt_job"):
            receipt = row["state"] == "published"
        if (any(not valid_counts(event, NETWORK_FIELDS[:2]) or event["fetch_attempt_count"] != 1
                or event["fetch_success_count"] > 1 for event in events)
                or counts["fetch_attempt_count"] != len(events)
                or counts["fetch_success_count"] != sum(event["fetch_success_count"] for event in events)
                or counts["fetch_attempt_count"] > counts["requested_ref_count"]
                or counts["fetch_success_count"] > counts["synced_ref_count"]
                or bool(counts["fetch_success_count"]) != bool(counts["synced_ref_count"])
                or counts["synced_ref_count"] > counts["requested_ref_count"]):
            return None
        for field in NETWORK_FIELDS:
            totals[field] += counts[field]
    return totals if receipt else None


def source_proven(sample, report):
    proof = sample.get("source_proof")
    if not isinstance(proof, dict):
        return False
    expected = proof.get("expected")
    def valid_sha(value):
        return isinstance(value, str) and re.fullmatch(r"[0-9a-f]{40}(?:[0-9a-f]{24})?", value)
    if (not isinstance(expected, dict) or not valid_sha(expected.get("base_sha"))
            or not valid_sha(expected.get("head_sha")) or not isinstance(expected.get("peers"), dict)
            or not all(name and (ref is None or valid_sha(ref)) for name, ref in expected["peers"].items())
            or expected != proof.get("before") or expected != proof.get("after")):
        return False
    if sample["condition"] == "no-skill":
        # There is no helper receipt in the control group. Only attest to the fixture.
        return proof.get("basis") == "fixture-only" and proof.get("reviewed") is None
    activity = sample_activity(sample.get("network_evidence"))
    receipt_log = sample.get("network_log")
    return (proof.get("basis") == "receipt" and proof.get("reviewed") == expected
            and reported_source(report) == expected and activity is not None
            and valid_counts(sample.get("network_activity")) and sample["network_activity"] == activity
            and activity["fetch_attempt_count"] == 0
            and isinstance(receipt_log, dict) and receipt_log.get("fetches") == [])


def sample_source(fixture, before, condition, job, report):
    try:
        after = create_quality_fixture.source_identity(fixture)
    except (OSError, ValueError, subprocess.TimeoutExpired):
        after = None
    reviewed = None
    if condition != "no-skill":
        identity = job.get("fixed_identity") or {}
        observed = reported_source(report)
        if (observed and observed == fixture["source_identity"] and isinstance(identity, dict)
                and all(identity.get(key) == observed[key] for key in ("base_sha", "head_sha"))):
            reviewed = fixture["source_identity"]
    return {"basis": "fixture-only" if condition == "no-skill" else "receipt",
            "expected": fixture["source_identity"], "before": before, "after": after, "reviewed": reviewed}


def redact_report_paths(report: str) -> str:
    """Redact local paths in a report and keep its embedded integrity metadata valid."""
    marker, metadata = report_metadata(report)
    if not marker:
        return redact_local_paths(report)
    body = redact_local_paths(report[:marker.start()])
    suffix = redact_local_paths(report[marker.end():])

    def scrub_paths(record, keys):
        for key in keys:
            if record.get(key) is not None:
                if not isinstance(record[key], str):
                    raise ValueError("Invalid metadata path field.")
                record[key] = redact_local_paths(record[key])

    # Keep source identifiers byte-for-byte stable for independent scoring.
    scrub_paths(metadata, ("repo", "report_root"))
    for repo in metadata.get("repositories", []):
        scrub_paths(repo, ("path", "reason"))
    for instruction in metadata.get("workspace_instructions") or []:
        scrub_paths(instruction, ("origin",))
    if "static_body_sha256" in metadata:
        metadata["static_body_sha256"] = hashlib.sha256(_static_report_body(body).encode("utf-8")).hexdigest()
    payload = json.dumps(metadata, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")
    encoded = base64.b64encode(payload).decode("ascii")
    return body + f"<!-- release-review-report:{encoded} -->" + suffix


def write_text_exact(path: Path, text: str) -> tuple[str, int]:
    """Write UTF-8 bytes without Windows newline translation and return their identity."""
    payload = text.encode("utf-8")
    path.write_bytes(payload)
    return hashlib.sha256(payload).hexdigest(), len(payload)


def prompt_for(condition: str, workspace: Path, project: Path, report_dir: Path, *, review_scope: Path | None = None) -> str:
    common = f"""Review the committed change for release readiness.
Repo: {project}
Base branch: main
Head branch: feature/review
Workspace boundary: {review_scope or workspace}
When starting the helper, pass the Repo path exactly as printed above; do not replace it with a display name or basename.
Flag only actionable P0/P1 regressions introduced by this release. List every new production API, configuration file,
and database table alongside other deployment prerequisites.
Write one Traditional Chinese Markdown report under {report_dir}.
Do not change source files. Do not run tests, deploy, access Git Server, call GitLab or inspect any oracle.
"""
    if condition == "no-skill":
        return common + "Identify only serious issues that can block this release; explain evidence and impact. Mention deployment prerequisites that a maintainer should verify."
    return common + (
        "Load and follow the installed release-reviewer skill. Use its session helpers and produce its single "
        f"report with an editable deployment checklist. Use --runtime-root \"{workspace / '.rr'}\" for the request.")


def codex_command(executable: str, args: list[str]) -> list[str]:
    return quality_isolation.command(executable, args)


def stop_process_tree(process: subprocess.Popen) -> str | None:
    if os.name == "nt":
        try:
            result = subprocess.run(["taskkill", "/PID", str(process.pid), "/T", "/F"],
                                    capture_output=True, timeout=15, check=False)
            if result.returncode and process.poll() is None:
                return result.stderr.decode("utf-8", errors="replace")[-1000:]
            return None
        except Exception as exc:
            return f"{type(exc).__name__}: {exc}"
    try:
        process.kill()
        return None
    except Exception as exc:
        return f"{type(exc).__name__}: {exc}"


def sample_jobs(workspace: Path, reports: list[Path]) -> tuple[dict, dict]:
    """Select the receipt independently of all attempts made in this sample."""
    expected = {os.path.normcase(str(path.resolve())) for path in reports}
    evidence = {"schema": NETWORK_SCHEMA, "complete": True, "job_count": 0, "receipt_job": None, "jobs": []}
    matches, candidates = [], []
    for runtime in (".rr", ".release-review-runtime"):
        root = workspace / runtime / "jobs"
        try:
            paths = sorted(p for p in root.iterdir() if p.suffix == ".json")
        except FileNotFoundError:
            continue
        except OSError:
            evidence["complete"] = False
            continue
        for path in paths:
            evidence["job_count"] += 1
            try:
                job = json.loads(path.read_text(encoding="utf-8"))
                if not isinstance(job, dict) or job.get("request_id") != path.stem:
                    raise ValueError("Invalid job identity.")
                report = job.get("report_path")
                matches_report = (isinstance(report, str) and job.get("state") == "published"
                                  and os.path.normcase(str(Path(report).resolve())) in expected)
            except (OSError, ValueError, RuntimeError):
                evidence["complete"] = False
                continue
            candidates.append(job)
            key = runtime + "/" + path.stem
            if matches_report:
                matches.append((key, job))
            # Keep only the counters, never the full inputs or an earlier job's error text.
            counts = job.get("network_activity")
            log = job.get("network_log")
            events = log.get("fetches") if isinstance(log, dict) else log
            if (not re.fullmatch(r"[0-9a-f]{32}", path.stem) or not valid_counts(counts)
                    or not isinstance(events, list) or any(not valid_counts(e, NETWORK_FIELDS[:2]) for e in events)):
                evidence["complete"] = False
                continue
            evidence["jobs"].append({"key": key, "state": job.get("state"),
                "network_activity": {k: counts[k] for k in NETWORK_FIELDS},
                "fetches": [{k: event[k] for k in NETWORK_FIELDS[:2]} for event in events]})
    if len(matches) == 1 and len(reports) == 1:
        evidence["receipt_job"], selected = matches[0]
    else:
        # A failed job is useful for diagnostics, never for attesting to a different file.
        selected = max(candidates, key=lambda item: str(item.get("updated_at", "")), default={}) if not reports else {}
    return selected, evidence


def completed_job(workspace: Path, reports: list[Path]) -> dict:
    return sample_jobs(workspace, reports)[0]


def start_review_process(arguments, workspace, env):
    return subprocess.Popen(arguments, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                            env=env, cwd=workspace, creationflags=(getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
                            | getattr(subprocess, "CREATE_NO_WINDOW", 0)))


def run_sample(*, model: str, effort: str, condition: str, case: str, run_number: int,
               scratch: Path, output: Path, baseline_skill: Path | None, candidate_skill: Path,
               executable: str, timeout: int, codex_home: Path | None = None) -> dict:
    sample_id = f"{model}-{condition}-{case}-{run_number:02}"
    sample_root = scratch / ("s-" + hashlib.sha256(sample_id.encode("utf-8")).hexdigest()[:10])
    fixture_root = sample_root / "fixture"
    fixture = create_quality_fixture.create(fixture_root, case)
    before = create_quality_fixture.source_identity(fixture)
    workspace, project = Path(fixture["workspace"]), Path(fixture["project"])
    oracle_path = fixture_root / "oracle.json"
    oracle = json.loads(oracle_path.read_text(encoding="utf-8"))
    installed = None
    if condition != "no-skill":
        source = baseline_skill if condition in ("baseline", "v0.9.0") else candidate_skill
        if source is None:
            raise ValueError("baseline skill directory required for baseline samples")
        installed = workspace / ".agents" / "skills" / "release-reviewer"
        shutil.copytree(source, installed)
    report_dir = project / "review-reports"
    installed_hash = payload_digest(installed) if installed else None
    report_dir.mkdir(exist_ok=True)
    last_message = workspace / ".quality-matrix-last-message.txt"
    event_log = output / "events" / f"{sample_id}.jsonl"
    error_log = output / "events" / f"{sample_id}.stderr.txt"
    saved_report = output / "reports" / f"{sample_id}.md"
    event_log.parent.mkdir(parents=True, exist_ok=True)
    saved_report.parent.mkdir(parents=True, exist_ok=True)
    review_scope = Path(fixture.get("review_scope", workspace))
    prompt = prompt_for(condition, workspace, project, report_dir, review_scope=review_scope)
    args = ["exec", "--model", model, "--config", f"model_reasoning_effort={effort}",
            "--approve-for-me", "--ephemeral", "--skip-git-repo-check",
            "--json", "--output-last-message", str(last_message), "--cd", str(workspace), "-"]
    profile = codex_home or sample_root / "codex-home"
    started = time.perf_counter()
    isolation = {"schema": "ReviewerSkillIsolation/v1", "proven": False}
    isolation_seconds = process_seconds = 0.0
    pending_stage = None
    pending_started = None
    error = None
    return_code = None
    stdout = stderr = ""
    try:
        pending_stage, pending_started = "isolation", time.perf_counter()
        env, isolation = quality_isolation.prepare_isolation(
            executable, workspace, profile, installed / "SKILL.md" if installed else None)
        isolation_seconds += time.perf_counter() - pending_started
        pending_stage, pending_started = "review", time.perf_counter()
        process = start_review_process(codex_command(executable, args), workspace, env)
        try:
            stdout_bytes, stderr_bytes = process.communicate(input=prompt.encode("utf-8"), timeout=timeout)
        except subprocess.TimeoutExpired:
            kill_error = stop_process_tree(process)
            try:
                stdout_bytes, stderr_bytes = process.communicate(timeout=30)
            except subprocess.TimeoutExpired:
                process.kill()
                stdout_bytes, stderr_bytes = process.communicate()
            error = f"timeout after {timeout} seconds"
            if kill_error:
                error += f"; process-tree cleanup: {kill_error}"
        return_code = process.returncode
        stdout = stdout_bytes.decode("utf-8", errors="replace")
        stderr = stderr_bytes.decode("utf-8", errors="replace")
        process_seconds = time.perf_counter() - pending_started
        pending_stage, pending_started = "isolation", time.perf_counter()
        isolation = quality_isolation.finish_isolation(executable, workspace, profile, env, isolation)
        isolation_seconds += time.perf_counter() - pending_started
        pending_stage = None
        if not isolation["proven"]:
            raise ValueError("Skill inventory or profile changed during the review.")
        if installed is not None and payload_digest(installed) != installed_hash:
            raise ValueError("Installed skill payload changed during the review.")
    except Exception as exc:
        if pending_stage == "isolation":
            isolation_seconds += time.perf_counter() - pending_started
        elif pending_stage == "review":
            process_seconds += time.perf_counter() - pending_started
        error = f"{type(exc).__name__}: {exc}"
    elapsed = time.perf_counter() - started
    helper = condition != "no-skill"
    job, network_evidence, network = {}, None, None
    report_text = ""
    report_sha256 = report_bytes = None
    receipt_verified = False if helper else None
    sentinels = oracle.get("secret_sentinels", [])
    invalid_report = metadata_leak = False
    try:
        reports = sorted(report_dir.glob("*.md"))
        if helper:
            job, network_evidence = sample_jobs(workspace, reports)
            network = sample_activity(network_evidence)
        if len(reports) > 1:
            raise ValueError("Multiple reports in a single sample.")
        if reports:
            report_text = reports[0].read_text(encoding="utf-8")
            marker, metadata = report_metadata(report_text)
            if marker:
                _, metadata_leak = redact(json.dumps(metadata, ensure_ascii=False), sentinels)
            if metadata_leak or (helper and reported_source(report_text) != fixture["source_identity"]):
                raise ValueError("Invalid report source metadata.")
            if helper:
                receipt_verified = bool(network_evidence["receipt_job"] and verify_report_receipt(report_text, job))
            sanitized_report = redact_report_paths(redact(report_text, sentinels)[0])
            if helper and reported_source(sanitized_report) != reported_source(report_text):
                raise ValueError("Report sanitization changed the reviewed source.")
            report_sha256, report_bytes = write_text_exact(saved_report, sanitized_report)
    except (OSError, ValueError, RecursionError):
        # Event streams can echo the same unverified base64 footer. Do not persist it.
        invalid_report = True
        receipt_verified = False if helper else None
        error = (error + "; " if error else "") + "Report metadata, sanitization or storage failed."
    source_proof = sample_source(fixture, before, condition, job, "" if invalid_report else report_text)
    if not source_proven({"condition": condition, "source_proof": source_proof,
                          "network_activity": network, "network_evidence": network_evidence,
                          "network_log": job.get("network_log")}, report_text):
        error = (error + "; " if error else "") + "Fixed source or local-only capture proof is missing or inconsistent."
    if condition != "no-skill" and not receipt_verified:
        error = (error + "; " if error else "") + "Published report does not match its original request receipt."
    raw_session_error = job.get("error") if isinstance(job.get("error"), str) else ""
    raw_cleanup_error = job.get("cleanup_error") if isinstance(job.get("cleanup_error"), str) else ""
    transient_trace = "\n".join((stdout, stderr, error or "", raw_cleanup_error,
                                 last_message.read_text(encoding="utf-8", errors="replace") if last_message.exists() else "",
                                 raw_session_error))
    secret_leak, transient_secret_redacted = secret_observations(report_text, transient_trace, sentinels)
    secret_leak |= metadata_leak
    if invalid_report:
        stdout = stderr = raw_session_error = raw_cleanup_error = ""
    sanitized_stdout, _ = redact(stdout, sentinels)
    sanitized_stderr, _ = redact(stderr, sentinels)
    sanitized_cleanup_error, _ = redact(raw_cleanup_error, sentinels)
    sanitized_stdout = redact_local_paths(sanitized_stdout)
    sanitized_stderr = redact_local_paths(sanitized_stderr)
    sanitized_error, _ = redact(error or "", sentinels)
    sanitized_error = redact_local_paths(sanitized_error)
    sanitized_cleanup_error = redact_local_paths(sanitized_cleanup_error)
    sanitized_session_error, _ = redact(raw_session_error, sentinels)
    sanitized_session_error = redact_local_paths(sanitized_session_error)
    write_text_exact(event_log, sanitized_stdout)
    write_text_exact(error_log, sanitized_stderr)
    report_text_lower = report_text.lower()
    outcome = job.get("review_outcome") if isinstance(job.get("review_outcome"), dict) else {}
    context_dir = job.get("context_dir")
    cleanup_verified = (not Path(context_dir).exists() and not job.get("cleanup_pending")
                        and not job.get("cleanup_error")) if isinstance(context_dir, str) else None
    result = {"id": sample_id, "model": model, "reasoning_effort": effort, "condition": condition,
              "source_proof": source_proof,
              "case": case, "run": run_number, "elapsed_seconds": elapsed,
              "model_tokens": None, "agent_seconds": None, "http_requests": None, "ssh_requests": None,
              "exit_code": return_code, "error": sanitized_error or None, "report_created": report_sha256 is not None,
              "session_error": sanitized_session_error or None,
              "job_updated_at": job.get("updated_at"),
              "report_path": (Path("reports") / saved_report.name).as_posix() if report_sha256 else None,
              "report_sha256": report_sha256, "report_bytes": report_bytes, "secret_leak": secret_leak,
              "transient_secret_redacted": transient_secret_redacted,
              "report_receipt_verified": receipt_verified,
              "job_state": job.get("state"), "cleanup_verified": cleanup_verified,
               "cleanup_error": sanitized_cleanup_error or None, "network_activity": network,
              "network_evidence": network_evidence, "network_log": job.get("network_log"), "runtime_metrics": job.get("metrics"),
              "review_complete": outcome.get("review_complete"),
              "review_status": outcome.get("review_status"),
              "release_assessment": outcome.get("release_assessment"),
              "blocker_count": outcome.get("blocker_count"),
              "pending_count": outcome.get("pending_count"), "gap_count": outcome.get("gap_count"),
              "oracle_expected": oracle["expected"], "semantic_score": None,
              "skill_isolation": quality_isolation.public_evidence(isolation),
              "global_skill_isolation": "proven" if isolation.get("proven") else "not proven",
              "isolation_seconds": isolation_seconds, "review_process_seconds": process_seconds,
              "installed_skill_sha256": installed_hash,
              "installed_skill_sha256_after": payload_digest(installed) if installed else None,
              "signals": {key: bool(key in report_text_lower) for key in ("p0", "p1", "checklist", "ftp", "sftp", "kafka")}}
    last_message.unlink(missing_ok=True)
    return result


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--baseline-skill-dir", type=Path, required=True)
    parser.add_argument("--candidate-skill-dir", type=Path, default=ROOT / "skills/release-reviewer")
    parser.add_argument("--model", action="append", choices=tuple(MODELS), dest="models")
    parser.add_argument("--condition", action="append", choices=(*CONDITIONS, "v0.9.0"), dest="conditions")
    parser.add_argument("--case", action="append", choices=create_quality_fixture.ALL_CASES, dest="cases")
    parser.add_argument("--runs", type=int, default=3)
    parser.add_argument("--timeout", type=int, default=900)
    parser.add_argument("--seed", type=int, default=20261029)
    parser.add_argument("--output-dir", type=Path, required=True)
    parser.add_argument("--scratch-dir", type=Path)
    parser.add_argument("--codex-home", type=Path,
                        help="Dedicated harness-owned Codex profile; authenticate it separately or supply CLI credentials via environment.")
    parser.add_argument("--codex", default=shutil.which("codex.cmd") or shutil.which("codex"))
    args = parser.parse_args()
    if args.runs < 1 or not args.codex:
        parser.error("positive --runs and a usable Codex CLI are required")
    baseline = args.baseline_skill_dir.resolve()
    candidate = args.candidate_skill_dir.resolve()
    output = args.output_dir.resolve()
    output.mkdir(parents=True, exist_ok=True)
    if (output / "quality-matrix.json").exists():
        parser.error("Use a fresh output directory to preserve previous matrix evidence")
    # Keep the generated fixture path short enough for Windows nested runtime views.
    scratch = (args.scratch_dir or Path(tempfile.mkdtemp(prefix="q-"))).resolve()
    if any((parent / ".git").exists() for parent in (scratch, *scratch.parents)):
        parser.error("Quality fixture scratch must stay outside every Git Repo")
    scratch.mkdir(parents=True, exist_ok=True)
    cases, models, conditions = (args.cases or list(create_quality_fixture.CASES),
                                 args.models or list(MODELS),
                                 ["baseline" if value == "v0.9.0" else value for value in (args.conditions or CONDITIONS)])
    if len(set(conditions)) != len(conditions):
        parser.error("Each condition may appear only once")
    matrix = [(model, conditions_item, case, run)
              for case in cases for run in range(1, args.runs + 1)
              for model in models for conditions_item in conditions]
    random.Random(args.seed).shuffle(matrix)
    metadata = {"schema": "ReleaseReviewerBlindQualityMatrix/v1", "complete": False,
                "acceptance_complete": False,
                "models": {model: MODELS[model] for model in models}, "conditions": conditions,
                "cases": cases, "runs_per_cell": args.runs, "seed": args.seed,
                "codex_cli": Path(args.codex.replace("\\", "/")).name,
                "baseline_skill_sha256": payload_digest(baseline), "candidate_skill_sha256": payload_digest(candidate),
                "baseline_skill_version": (baseline / "VERSION").read_text(encoding="utf-8-sig").strip(),
                "candidate_skill_version": (candidate / "VERSION").read_text(encoding="utf-8-sig").strip(),
                "no_skill_isolation_proven": False,
                "scoring": "blind reports are preserved; semantic_score requires an oracle-backed independent review"}
    samples = []
    result_path = output / "quality-matrix.json"
    for model, condition, case, number in matrix:
        sample = run_sample(model=model, effort=MODELS[model], condition=condition, case=case,
                            run_number=number, scratch=scratch, output=output,
                            baseline_skill=baseline, candidate_skill=candidate,
                            executable=args.codex, timeout=args.timeout, codex_home=args.codex_home)
        samples.append(sample)
        temporary = result_path.with_name(result_path.name + ".tmp")
        temporary.write_text(json.dumps({**metadata, "samples": samples}, ensure_ascii=False, indent=2) + "\n",
                             encoding="utf-8")
        os.replace(temporary, result_path)
        print(json.dumps({"id": sample["id"], "exit_code": sample["exit_code"],
                          "report_created": sample["report_created"], "secret_leak": sample["secret_leak"]},
                         ensure_ascii=False), flush=True)
    metadata["complete"] = True
    no_skill_samples = [row for row in samples if row["condition"] == "no-skill"]
    metadata["no_skill_isolation_proven"] = bool(no_skill_samples) and all(
        quality_isolation.proof_valid(row["skill_isolation"]) for row in no_skill_samples)
    temporary = result_path.with_name(result_path.name + ".tmp")
    temporary.write_text(json.dumps({**metadata, "samples": samples}, ensure_ascii=False, indent=2) + "\n",
                         encoding="utf-8")
    os.replace(temporary, result_path)
    summary = {}
    for model in models:
        for case in cases:
            cells = [row for row in samples if row["model"] == model and row["case"] == case]
            summary[f"{model}/{case}"] = {condition: {
                "runs": len(values), "median_seconds": statistics.median(row["elapsed_seconds"] for row in values),
                "reports_created": sum(row["report_created"] for row in values),
                "secret_leaks": sum(row["secret_leak"] for row in values), "semantic_score": None}
                for condition in conditions
                for values in ([row for row in cells if row["condition"] == condition],)}
    (output / "quality-summary.json").write_text(
        json.dumps({"schema": "ReleaseReviewerBlindQualitySummary/v1", "semantic_scoring_complete": False,
                    "cells": summary}, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return 0 if all(row["exit_code"] == 0 and row["report_created"] and not row["secret_leak"] and not row["error"]
                    and quality_isolation.proof_valid(row["skill_isolation"])
                    and (row["condition"] == "no-skill" or row["report_receipt_verified"] is True)
                    for row in samples) else 2


if __name__ == "__main__":
    raise SystemExit(main())
