"""Read saved evidence in batches and checkpoint only explicitly received pages."""
from __future__ import annotations

from pathlib import Path

import review_coordinator as coordination
import review_runtime


SCHEMA = "ReleaseReviewPaging/v1"
RECEIPT_POLICY = "received-pages/v1"
LIMIT = 24 * 1024
PAGE_LIMIT = LIMIT - 2048


def cleanup_fields(record, *, summary=False):
    """Keep retry signals without copying an unbounded fetch log into each page."""
    fields = {}
    if "cleanup_pending" in record:
        fields["cleanup_pending"] = record["cleanup_pending"]
    if record.get("cleanup_pending") and record.get("cleanup_error"):
        fields["cleanup_error"] = coordination.safe_error(record["cleanup_error"])[:512]
    log = record.get("network_log")
    if not isinstance(log, dict):
        log = record
    flags = {key: True for key in ("private_ref_cleanup_pending", "repository_private_ref_cleanup_pending")
             if log.get(key)}
    if flags:
        if summary:
            fields.update(flags)
        else:
            fields["network_log"] = flags
    return fields


def network_fields(job):
    return {key: job[key] for key in ("network_activity", "network_log") if key in job}


def _log_binding(record):
    # Bind the actual serialization, including the ordering of keys used for offsets.
    return coordination.digest(["network_log", record["request_id"],
                                review_runtime.canonical(record["network_log"]).decode("utf-8")])


def _defer_log(page, source, summary):
    page.pop("network_log", None)
    page.update(cleanup_fields(source, summary=summary))
    page.update(network_log_paged=True, next_network_log_cursor=_log_binding(source) + ".0")


def _add_chunk(page, raw, cursor, binding, kind):
    field = kind + "_json_chunk"
    following = "next_" + kind + "_cursor"
    offset = 0
    if cursor is not None:
        token, _, position = cursor.partition(".")
        if token != binding or not position.isascii() or not position.isdecimal() or len(position) > 16:
            raise ValueError(f"Invalid or stale published {kind} cursor.")
        offset = int(position)
        if offset >= len(raw):
            raise ValueError(f"Published {kind} cursor exceeds the saved result.")
    page[following] = f"{binding}.{len(raw)}"
    page[field] = ""
    available = PAGE_LIMIT - len(review_runtime.canonical(page))
    # Measure the escaped string in its final UTF-8 JSON envelope.
    lo, hi = 0, min(available, len(raw) - offset)
    while lo < hi:
        mid = (lo + hi + 1) // 2
        if len(review_runtime.canonical(raw[offset:offset + mid])) - 2 <= available:
            lo = mid
        else:
            hi = mid - 1
    if not lo:
        raise ValueError("Cannot fit published receipt text into one page.")
    page[field] = raw[offset:offset + lo]
    offset += lo
    page[following] = f"{binding}.{offset}" if offset < len(raw) else None
    return page


def network_log_page(job, cursor):
    """Called only after the report receipt has been verified."""
    if job.get("network_log") is None:
        raise ValueError("This receipt has no network log.")
    page = {"schema": "ReleaseReviewNetworkLogPage/v1", "request_id": job["request_id"],
            "state": job["state"], "publication_complete": job["state"] == "published",
            "network_log_paged": True, **cleanup_fields(job, summary=True)}
    if "network_activity" in job:
        page["network_activity"] = job["network_activity"]
    raw = review_runtime.canonical(job["network_log"]).decode("utf-8")
    return _add_chunk(page, raw, cursor, _log_binding(job), "network_log")


def publication_response(result, outcome, limit, *, cursor=None, summary=False):
    """Keep a complete outcome inline when only the network log exceeds the limit."""
    if result.get("network_log") is None:
        result = {**result, "network_log_available": False}
    if cursor is None:
        if len(review_runtime.canonical(result)) <= limit:
            return result
        if result.get("network_log") is not None:
            compact = result.copy()
            _defer_log(compact, result, summary)
            if len(review_runtime.canonical(compact)) <= limit:
                return compact
    return published_page(result, outcome, cursor, summary=summary)


def published_page(result, outcome, cursor=None, *, summary=False):
    """Page the verified job receipt without creating artifacts in a cleaned session."""
    raw = review_runtime.canonical(outcome).decode("utf-8")
    binding = coordination.digest([result["request_id"], outcome])

    # A projection must never look like a complete, gap-free v1 receipt.
    projection = {key: outcome[key] for key in (
        "review_complete", "review_status", "outcome_available", "release_assessment",
        "environment_status", "pending_count", "pending_confirmation_count", "blocker_count"
    ) if key in outcome}
    projection.update(outcome_paged=True, gap_count=len(outcome["gaps"]))
    projection["remaining_counts"] = {k: len(v) for k, v in outcome.get("remaining", {}).items()
                                      if isinstance(v, list)}
    keys = ("schema", "request_id", "state", "phase", "report_path", "report_static_sha256",
            "publication_complete", "check_passed", "precheck_passed",
            "evidence_verified", "evidence_validation", "git_commands", "draft_check")
    page = {key: result[key] for key in keys if key in result}
    page.update(cleanup_fields(result, summary=summary))
    if "check_passed" in result:
        page["errors"] = []
    if summary:
        page["publication"] = {**result["publication"], "review_outcome": projection}
        page["counts"] = result.get("counts")
        page["review_progress"] = None
    else:
        page.update(review_outcome=projection, **projection)
    page["outcome_paged"] = True
    page.update(network_fields(result))
    if result.get("network_log") is None:
        page["network_log_available"] = False
    elif len(review_runtime.canonical(page)) > PAGE_LIMIT - 1024:
        _defer_log(page, result, summary)
    return _add_chunk(page, raw, cursor, binding, "outcome")


class PagingIntegrityError(RuntimeError):
    """An owned checkpoint or evidence artifact failed validation."""


def _artifact(context, identifier):
    try:
        return review_runtime.load_view(context, identifier)
    except (OSError, ValueError) as exc:
        raise PagingIntegrityError(str(exc)) from exc


def value_at(value, pointer):
    if not isinstance(pointer, str) or pointer and not pointer.startswith("/"):
        raise ValueError("view pointer must be a JSON pointer")
    for token in pointer.split("/")[1:]:
        token = token.replace("~1", "/").replace("~0", "~")
        value = value[int(token)] if isinstance(value, list) else value[token]
    return value


def child_pointer(parent, child):
    return parent + "/" + str(child).replace("~", "~0").replace("/", "~1")


def request(artifact, pointer, offset=0, page_size=100, string_offset=0, operation_id=None):
    args = {"artifact": artifact, "pointer": pointer, "offset": offset,
            "page_size": page_size, "string_offset": string_offset}
    return {"id": coordination.digest(args), **args,
            **({"operation_id": operation_id} if operation_id is not None else {})}


def load(context, identifier, artifact):
    if artifact is None:
        return {"schema": SCHEMA, "request_id": identifier, "pending": [], "acknowledged": []}
    state = _artifact(context, artifact)
    if (not isinstance(state, dict) or state.get("schema") != SCHEMA
            or state.get("request_id") != identifier
            or not isinstance(state.get("pending"), list) or not isinstance(state.get("acknowledged"), list)):
        raise PagingIntegrityError("Paging checkpoint does not belong to this Release Reviewer request.")
    return state


def description(context, artifact, state):
    return {"paging_requests_file": str(context / "views" / (artifact + ".json")),
            "paging_artifact": artifact, "pending_count": len(state["pending"]),
            "acknowledged_count": len(state["acknowledged"])}


def enqueue(state, pages):
    known = set(state["acknowledged"]) | {row["id"] for row in state["pending"]}
    for page in pages:
        if page["id"] not in known:
            state["pending"].append(page)
            known.add(page["id"])


def resume_update(context, identifier, current, staged):
    """Old sessions could enqueue more reads between staging and retrying an update."""
    if not staged or current == staged or not current:
        return staged or current
    newer = load(context, identifier, current)
    saved = load(context, identifier, staged)
    merged = load(context, identifier, None)
    merged["acknowledged"] = list(dict.fromkeys(saved["acknowledged"] + newer["acknowledged"]))
    enqueue(merged, saved["pending"] + newer["pending"])
    return review_runtime.store_view(context, merged)


def seed(context, state, outcome, *, grouped=False):
    pages = []
    index = []
    size = 0
    count = 0
    def flush():
        nonlocal size, count
        if index:
            pages.append(request(review_runtime.store_view(context, {"read_index": index}), ""))
            index.clear()
            size = count = 0

    for row in outcome["operations"]:
        artifact = row["artifact"]
        if isinstance(row["result"], dict) and "content_id" in row["result"]:
            if grouped:
                # Consecutive reads share the source triple. Keep every path, operation,
                # artifact and body reference in order. Charge only incremental JSON bytes.
                result = row["result"]
                source = {name: result[name] for name in ("repo", "source", "ref")}
                item = {"operation_id": row["id"], "artifact": artifact,
                        **{name: value for name, value in result.items() if name not in source}}
                same_source = index and all(index[-1][k] == v for k, v in source.items())
                group = {**source, "reads": [item]}
                addition = len(review_runtime.canonical(item if same_source else group)) + 1
                if count >= 100 or size + addition > PAGE_LIMIT - 1024:
                    flush()
                    same_source = False
                    addition = len(review_runtime.canonical(group)) + 1
                if same_source:
                    index[-1]["reads"].append(item)
                else:
                    index.append(group)
                size += addition
                count += 1
                continue
            artifact = review_runtime.store_view(context, row["result"])
        flush()
        pages.append(request(artifact, "", operation_id=row["id"]))
    flush()
    for identifier, content in outcome.get("contents", {}).items():
        artifact = review_runtime.store_view(context, {"content_id": identifier, **content})
        pages.append(request(artifact, ""))
    enqueue(state, pages)


def _read(context, reader, page, cache):
    artifact = page["artifact"]
    if artifact not in cache:
        cache[artifact] = _artifact(context, artifact)
    value = cache[artifact]
    options = {k: v for k, v in page.items() if k not in {"id", "operation_id"}}
    result = reader(context, **options, byte_limit=PAGE_LIMIT, _value=value)
    return result, value_at(value, page["pointer"])


def _next(page, result, value):
    artifact, pointer = page["artifact"], page["pointer"]
    links = []
    fields, parent = [], pointer
    if isinstance(value, dict) and "value" not in result:
        fields = result["fields"]
    elif isinstance(value, list) and result.get("items"):
        start = result["offset"]
        shown = result["items"]
        actual = value[start:start + len(shown)]
        if shown != actual and isinstance(actual[0], dict):
            fields, parent = shown[0]["fields"], child_pointer(pointer, start)
            if shown[0].get("fields_continue"):
                links.append(shown[0]["fields_continue"])
            if result.get("next_page"):
                links.append(result["next_page"])
    if parent == pointer and result.get("continue"):
        links.append(result["continue"])
    if parent == pointer and result.get("next_page"):
        links.append(result["next_page"])
    for field in fields:
        # Captured patches expose the same text in labelled file/hunk segments.
        owner = value if parent == pointer else value[result["offset"]]
        if (field == "text" and "raw_sha256" in owner and isinstance(owner.get("segments"), list)
                and all(isinstance(x, dict) and isinstance(x.get("text"), str) for x in owner["segments"])
                and "".join(x["text"] for x in owner["segments"]) == owner["text"]):
            continue
        links.append({"artifact": artifact, "pointer": child_pointer(parent, field)})
    return [request(operation_id=page.get("operation_id"),
                    **{key: value for key, value in link.items() if key != "op"}) for link in links]


def view(context, identifier, state, reader, offset=0, *, _following=None):
    pending = state["pending"]
    if not 0 <= offset <= len(pending):
        raise ValueError("Paging offset exceeds the current checkpoint.")
    response = {"schema": "ReleaseReviewPagingBatch/v1", "request_id": identifier, "results": [],
                "paging_acknowledgements": [], "pending_count": len(pending),
                "next_index": offset if offset < len(pending) else None}
    # Read-only views do not alter the ledger. Bind a compact proof to the immutable
    # queue and the actual returned content, not to the list of outstanding IDs.
    binding = coordination.digest(state)
    response["paging_receipt"] = {"queue": binding, "offset": offset, "count": 0, "sha256": "0" * 64}
    cache = {}
    for index in range(offset, min(offset + 100, len(pending))):
        page = pending[index]
        try:
            result, value = _read(context, reader, page, cache)
        except (IndexError, KeyError, TypeError, ValueError) as exc:
            message = coordination.safe_error(exc)[:512]
            if len(review_runtime.canonical({**response, "error": message})) + 2 <= LIMIT:
                response["error"] = message
            break
        row = {"id": page["id"], "result": result}
        if "operation_id" in page:
            row["operation_id"] = page["operation_id"]
        candidate = {**response, "results": [*response["results"], row],
                     "paging_receipt": {**response["paging_receipt"], "count": len(response["results"]) + 1},
                     "paging_acknowledgements": [*response["paging_acknowledgements"], page["id"]],
                     "next_index": index + 1 if index + 1 < len(pending) else None}
        if len(review_runtime.canonical(candidate)) + 2 > LIMIT:
            if not response["results"]:
                response["error"] = "Evidence page and controls exceed the response limit."
            break
        response = candidate
        if _following is not None:
            _following.extend(_next(page, result, value))
    if response["results"]:
        response["paging_receipt"]["sha256"] = coordination.digest(
            [identifier, binding, offset, response["results"]])
    else:
        response.pop("paging_receipt")
    return response


def confirm(context, identifier, state, reader, document, *, strict):
    """Reconstruct each received response. Never advance from pending IDs alone."""
    supplied = document.get("paging_acknowledgements")
    receipts = document.get("paging_receipts")
    if not strict and receipts is None:
        return acknowledge(context, state, supplied, reader)
    if not isinstance(receipts, list) or not 1 <= len(receipts) <= 100:
        raise ValueError("/paging_receipts must contain receipts from viewed batches.")
    ids, following = [], []
    for receipt in receipts:
        if (not isinstance(receipt, dict) or type(receipt.get("offset")) is not int
                or type(receipt.get("count")) is not int or not 1 <= receipt["count"] <= 100 - len(ids)):
            raise ValueError("/paging_receipts invalid batch or more than 100 pages.")
        batch = view(context, identifier, state, reader, receipt["offset"], _following=following)
        if batch.get("paging_receipt") != receipt:
            raise ValueError("/paging_receipts returned content or queue differs. Read the latest paging_requests_file.")
        ids.extend(batch["paging_acknowledgements"])
    if "paging_acknowledgements" in document and supplied != ids:
        raise ValueError("/paging_acknowledgements must match the returned batches exactly.")
    if len(ids) != len(set(ids)):
        raise ValueError("/paging_receipts must not overlap.")
    return _advance(context, state, ids, following)


def acknowledge(context, state, identifiers, reader):
    if (not isinstance(identifiers, list) or len(identifiers) > 100
            or not all(isinstance(key, str) for key in identifiers)
            or len(identifiers) != len(set(identifiers))):
        raise ValueError("/paging_acknowledgements must list up to 100 unique received page IDs.")
    pending = {row["id"]: row for row in state["pending"]}
    if any(key not in pending for key in identifiers):
        raise ValueError("/paging_acknowledgements contains a page outside the current checkpoint.")
    cache, following = {}, []
    for key in identifiers:
        page = pending[key]
        result, value = _read(context, reader, page, cache)
        following.extend(_next(page, result, value))
    return _advance(context, state, identifiers, following)


def _advance(context, state, identifiers, following):
    acknowledged = set(identifiers)
    state["acknowledged"].extend(identifiers)
    state["pending"] = [page for page in state["pending"] if page["id"] not in acknowledged]
    enqueue(state, following)
    return review_runtime.store_view(context, state)


def from_file(context, identifier, path):
    file = Path(path).absolute()
    # The managed paging state is immutable and verified by its owned artifact ID.
    if (file.parent == context.resolve() / "views" and file.suffix == ".json"
            and coordination.DIGEST.fullmatch(file.stem)):
        state = _artifact(context, file.stem)
        if isinstance(state, dict) and state.get("schema") == SCHEMA:
            if state.get("request_id") != identifier:
                raise ValueError("Paging checkpoint belongs to a different request.")
            return state
    return None
