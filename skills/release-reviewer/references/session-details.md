# Persistent release review sessions

Use the request facade for new reviews. Publish a request created by `review_session.py start` only with `finish` and its original runtime root and request ID. Direct `release_report.py` publication rejects these managed requests before cleanup. Legacy standalone contexts created by `git_review_context.py` still support `evidence.py`, `release_report.py` and `cleanup --context-dir`.

## Start and resume

Before calculating remaining work, the summary checks the same scope and worklist bytes as the request receipt. A scope mismatch invalidates the counts. When `summary_truncated=true`, use `review_progress.revision`, `pending_update`, the full `unread_cursor` and the saved counts. Evidence IDs and excluded questions can contain only the most recent entries. A truncated list is not the full history.

New requests record `line_policy=git-lf/v1`. Unmarked requests with `scope_policy` also use LF. Older v3 requests without either field keep their decoded `splitlines()` numbering, including for new reads, citation checks and excerpts. Never mix policies inside a request or rewrite an old checkpoint to change its numbering.

See [start and freeze](session-workflow.md#start-and-freeze) for the entry and workspace inputs. Group requests default to `.release-review-runtime/` outside all repositories. An optional `--request-id` is 32 lowercase hexadecimal characters. Reuse it with identical inputs to resume a request. A resync or a change of inputs uses a new ID.

The runtime marker is `.release-reviewer-runtime.json`, schema `ReleaseReviewRuntime/v1`. Each `jobs/<id>.json` uses `ReleaseReviewSession/v1`. New contexts use an owned `release-reviewer-session/v2` marker under `sessions/<id>/`; legacy v1 sessions retain their system-temp boundary. This runtime belongs only to Release Reviewer. Each request fetches its explicit remote branches and seals its own snapshots. `--refresh` and `--auth-scope` are accepted for workbench routing; they do not enable a shared fetch or pack cache.

`network_activity` counts fetch Git commands and requested/synced refs. `network_log` records why sync was requested, its phase and each remote's attempted and successful fetch count, including failures. Local branches record `local-branches` and no fetches; HTTP and SSH request counts are `null` when not observed, not inferred from Git commands. Status and same-request retries retain the original log without another sync.

`start` prepares the unfinished `ReleaseReviewDraft/v3` draft and worklist with the applicable dependency categories and freezes the entry and supporting identities. `status` returns the request state, original paths, checkpoints and metadata diagnostics after conversation compaction.

## Ordered rounds

New requests bind the fixed versions, repository identities, change sets, required parent views, policies, gaps and initial worklist to a separate job `scope_digest` under `review-scope/v1`. Only edit the draft and use the supported progress operations. Changing fixed inputs prevents further validation and publication. Sessions created without this policy keep their previous contract.

An explicit VS Code workspace must declare a local folder. Unsupported folder entries are reported as scope gaps when other folders can be inspected. An empty or remote-only workspace fails before capture.

Use the [batch request procedure](fast-session.md#批次證據操作) to submit an ordered UTF-8 operation array. This example reads the entry instructions, a changed file and search results from both the entry base and a supporting Repo.

```json
[
  {"id":"entry-instructions","op":"instructions","repo":"entry"},
  {"id":"read-head","op":"read","repo":"entry","source":"head","path":"src/service.py","line_start":1,"line_end":20},
  {"id":"base-alias","op":"search","repo":"entry","source":"base","query":"INVOICE_API_URL"},
  {"id":"consumer-alias","op":"search","repo":"repo-001","source":"supporting","query":"InvoiceCreated"}
]
```

For the initial reads use `step --worklist <context>/review-worklist.json --response-format auto`. The helper derives stable operation IDs from each complete worklist request; repeating the same worklist reuses checkpoints. `--worklist` and `--requests-file` are mutually exclusive. The worklist retains all parent-view metadata, but initially reads only `required_merge_views`; other captured parents remain available for follow-up. For later rounds save the ordered operations above. Reads support inclusive line bounds; supporting sources use the fixed catalog Repo ID and `source="supporting"`. Merge-parent reads include its captured full `ref`. `list` returns fixed paths, `patch` accepts `diff.patch`, `release.patch` or `merge-output.txt`. `instructions` returns the entry's final clean merge-preview tree (or head if no preview) or the supporting Repo's captured HEAD; apply root and nested instructions only to their applicable paths. Workspace-ancestor instructions are separate frozen files; the mutable Repo worktree cannot replace fixed Repo instructions.

`read-window` accepts `line_start >= 1` and `1 <= line_count <= 1000`. It returns the actual `line_count`, `line_end`, `total_lines`, `content_sha256`, `requested_line_count`, and `next_line_start`/`next_window`; the window is shortened at EOF. A start beyond EOF returns an empty `lines` array with no next cursor. Existing `read` line bounds stay strict and inclusive. Consecutive case-sensitive literal searches that share Repo, source and ref can be sent together; the helper uses one multi-pattern Git grep call and still records each query separately. `ignore_case=true` uses the existing path.

The [draft update request](fast-session.md#保存判斷與進度) accepts a UTF-8 file up to 1 MiB and saves up to 256 KiB of progress. An evidence failure retains the committed draft update and the successful operation prefix. A revision conflict points to `/expected_revision`.

Each new context records the full start validation and binds its source description, directory inventory and every snapshot file hash to the request. Each round checks that receipt against the complete contents and structure of each used Repo, once per Repo, before reusing the prior structural validation. Added loose objects, changed controls, source descriptors, pack or index are terminal damage. Older contexts without the policy perform the original full validation. Successful IDs are checkpoints: identical input returns the saved artifact and does not append another logical result. A failed operation has no checkpoint and may be corrected under its original ID. `complete=false`, `next_index` and the valid prefix identify what remains. Changing an already successful ID's input is an error; use a new ID for new work.

A missing, unreadable or invalid UTF-8 JSON requests file returns exit 3 with `terminal=false`, `recoverable=true`, `context_retained=true` and `phase="input-repair"`. The job remains `reviewing`; create or correct that file and repeat `step` with the same request and operation IDs. Saved successful prefixes remain authoritative and are reused. These file-input diagnostics use owned metadata and execute zero Git commands. A damaged manifest or successful checkpoint artifact is a terminal owned-evidence error; it is never repaired by rereading the business repository.

Search computation may be reused across rounds inside one frozen context. Source identity and artifact checksums are still checked. Search records remain hash-addressed evidence, preserve the source/Repo/query identity, and are independently replayed at publication. Cache damage rebuilds the optional cache; owned snapshot damage terminates the request. Entry-base first-use searches and supporting-service searches remain different evidence.

`--response-format auto` selects the smaller response. In `ReleaseReviewStep/v2`, a full read retains its Repo, source, ref and path, and its `content_id` is the SHA-256 of its original blob bytes and points to `contents[content_id].lines`; different sources remain distinct evidence even when their lines are shared. Bounded reads retain their own line numbers. The default legacy response remains unchanged.

The CLI response is bounded to 24 KiB. When a summary omits content, its `continue` starts at the original content pointer and offset zero. Read that first page before following its nested string/field cursor. Track a page's `next_page` separately so large fields and later sibling items are both visited. If a summary includes `fields_continue`, follow it too; all reported offsets are relative to the selected list or object. Large strings use the largest prefix that fits the actual serialized UTF-8 byte limit.

If a step response returns an artifact, navigate the complete saved result with operations such as:

```json
[{"id":"page-1","op":"view","artifact":"<64-hex>","pointer":"/operations/0/result/lines","offset":0,"page_size":100}]
```

Use `next_offset` or `next_string_offset` until the selected content is read. The standalone `view --runtime-root <runtime> --request-id <id> --artifact <id> --pointer <pointer> --offset <n> --page-size <n> --string-offset <n>` reads and hash-validates a page without checkpointing it. The older step `op="view"` remains available and saves an operation checkpoint. `evidence_complete` means the full result was saved, not that semantic review is complete or that the reviewer has read it. Both view modes execute zero Git commands; standalone `view` does not write artifact or manifest files.

`status --summary --runtime-root <runtime> --request-id <id>` returns request identity and phase, completed/remaining worklist counts, draft path/revision, durable progress, and publication outcome. It reads metadata and draft diagnostics only: no Git, artifact write, or manifest update. Older helpers without this capability retain regular `status`.

For a shared response navigate `/contents/<content_id>/lines`; for a legacy response navigate `/operations/<index>/result/lines`. The saved artifact contains the entire result, even if the first response is only a summary.

Patch operations retain the captured raw patch bytes and SHA-256; their display is segmented by file header and hunk with byte offsets. UTF-8, UTF-16 and UTF-32 BOMs are decoded explicitly. When needed, pass a known codec using `{"id":"patch-1","op":"patch","path":"diff.patch","encoding":"cp1252"}`. Unknown or invalid bytes are rendered with reversible byte escapes and `display_has_byte_escapes=true`; do not treat those escaped lines as a fully decoded source excerpt.

## Measurements

`capture_seconds` retains its original whole-capture meaning. New fields separate capture phase timings, capture Git command time/output bytes, fetch time, network-lock wait, pack creation, index creation, snapshot validation, request-owner and manifest-lock wait, evidence reads, searches, publication verification and cleanup. `step_output_bytes` keeps its existing Git-output meaning; `cli_stdout_bytes`/`cli_stderr_bytes` measure serialized stateful CLI output. Pure read-only `view`, `status --summary` and `capabilities` do not persist metrics. Agent tool round trips, model tokens, and HTTP/SSH request counts remain `null` when the host does not expose them. Do not infer an efficiency gain from helper Git counters alone.

## Check, finish and cancel

A draft citation with a path absent from the selected fixed catalog is repairable. Snapshot, ledger and Git integrity failures remain terminal. Both report layouts require a scenario and technical details. Only `engineering-review/v2` requires expected and actual behavior. Check the advisory `warnings` for possible baseline or search mismatches. With LF numbering, CRLF counts as a single terminator. A literal carriage return in a cited line is displayed as `\r`.

When a published CLI response has `outcome_paged=true`, retain its `outcome_json_chunk` and use `status --summary --outcome-cursor <next_outcome_cursor>` with the same runtime and request. Append decoded chunks in order until the cursor is null and parse once. Every page verifies the static receipt without Git or artifact writes. The full outcome remains in the job.

With `features.published_network_log_paging`, read `network_activity` on every published page. If `network_log_paged=true`, the inline log may contain only cleanup flags. Use `status --summary --runtime-root <root> --request-id <id> --network-log-cursor <next_network_log_cursor>` to read from offset zero. Append each decoded `network_log_json_chunk` until `next_network_log_cursor` is null, then parse once. Follow the outcome cursor separately, even when both are present. Never supply both cursors to one command. If cleanup changes the log, obtain a fresh cursor and restart log assembly. These read-only pages also verify the report after context cleanup. Older receipts may return `network_log_available=false`. Missing counters do not establish zero fetches.

If the file was committed before an interrupted callback, verified pages are readable even while `publication.complete` (or `publication_complete`) is false. Retry `finish` once with the original ID to finalize the same report. A pending context cleanup is separate from Git ref cleanup. Check `cleanup_pending` and both `private_ref_cleanup_pending` and `repository_private_ref_cleanup_pending` on each page. The last two flags appear at the top level in summaries and under `network_log` in full status responses.

`check --runtime-root <runtime> --request-id <id>` aggregates draft shape and missing coverage errors using metadata. It returns `evidence_verified=false`; it cannot grant semantic approval or verify actual deployed conditions. Correct the draft, then call `finish` with the same runtime and ID.

When advertised, `summary_preview` is redacted and `summary_is_default` identifies the scaffold text. A complete result must replace it before publication; a genuinely incomplete scaffold remains publishable as incomplete. Saved read artifacts supply known citation line bounds without Git. These hints do not replace full source validation.

The metadata check also enforces existing citation relationships: reviewed changed paths, final-entry evidence for risks and deployment dependencies, final configuration definitions, and each necessary merge-parent view's own paths and versions. It does not create graph nodes or infer new semantic relationships. A missing, unreadable or invalid UTF-8 JSON draft is a repairable `draft-repair` error; correct `draft_path` and retry the same request. Draft-file failures are checked before Git validation, while a readable draft still receives the full independent source and saved-search validation at `finish`.

New contexts use `risk_causality_policy=diff-causality/v1`. Each `code_risks` item needs `diff_roots` and a substantive `diff_reason`, with a citation to one selected root's before or after location. A deletion or rename may prove final absence with `final_absence`, for example `[{"repo":"entry","source":"merge-preview","ref":"<final tree SHA>","path":"removed/file.py"}]`, together with a cited old-version location and its deletion/rename Diff root. The fixed final tree must actually lack that path. This establishes evidence structure, not the causal or severity judgment; the agent must still explain why the missing behavior produces the claimed impact. Older contexts retain their original draft requirements.

`finish` keeps the full snapshot, citation, resource, chain and all-search-ledger validation. The fresh verification cache is separate from the reading cache. It records the report's static-body checksum outside the context before cleanup. Retry returns the same report after verifying that checksum; manual edits inside the Checklist are allowed. A cleanup failure keeps the publication receipt and never triggers another report. Static-body changes are reported without overwriting the report.

Capture the publication command's stdout in the caller or its handoff location. Keep the owned context free of open output handles during report validation and cleanup.

With `features.publication_retry`, a permission or sharing error while creating the report destination, writing its temporary file, or committing its link/rename returns exit 3 with `phase=publication-retry`, `publication.io`, path and stage. It preserves the same frozen context for an offline `finish` retry. Snapshot access failures and receipt/integrity damage remain terminal. Cancellation still removes the owned context. After inspecting the final report, use `status --summary` (legacy `status`) to verify the receipt before delivery.

The same authoritative validation result is saved as `job.review_outcome` (`ReleaseReviewOutcome/v1`) together with the staged report receipt before the atomic report link. It preserves `review_complete`, `review_status`, `gaps`, the release assessment and deployment-pending counts after context cleanup. `publication_complete` describes publication only; an incomplete static review can still have a successfully published report. Supporting, coverage and chain gaps come from the validator, not from a new interpretation of the draft or Markdown.

Before publication, `check` tests draft structure: a valid unfinished draft can return exit 0 while `remaining` lists semantic work. After publication, `status` and `check` read the saved authoritative outcome without Git or a new semantic validation (`evidence_verified=false`, `evidence_validation="previous-published-validation"`). Published `check` returns exit 0 only for a known complete static review, and exit 3 for incomplete or unknown outcomes. A pending deployment Checklist does not make a complete static review incomplete. Human Checklist edits and cleanup retries preserve the original semantic outcome. Older receipts without a valid outcome return `outcome_available=false`, `review_complete=null`, `review_status="unknown"` and a nonempty availability explanation; they cannot claim a gap-free review.

Exit 0 means the operation succeeded, exit 3 indicates repairable input/draft or pre-commit publication I/O errors in the same context, and exit 2 indicates a terminal error. `cancel` marks only that request, removes its owned context after the current local operation reaches a cancellation point, and leaves other requests and historical reports untouched. Use the same request's `status` to inspect the result. Existing `cleanup --context-dir` remains available for old sessions.
