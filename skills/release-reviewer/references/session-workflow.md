# Persistent release review sessions

Use the [Skill workflow](../SKILL.md) for a new review and the [session reference](session-details.md#start-and-resume) for existing v3 contexts.

## Start and freeze

Pass the entry Repo's exact path and the requested base and head. Follow [Skill workflow §1](../SKILL.md#1-固定範圍與版本) for Group workspace mapping and the `start` completion check before `step`. Use `--workspace-file` for a declared VS Code workspace. Retry with the same `--request-id` and use a new ID for resync.

Short branch names capture committed local versions. Explicit remote refs are fetched once per remote after preflight. Supporting Repos use committed local HEADs. Complete capture for every available Repo, then review the frozen workspace instructions and applicable `AGENTS.md`. Later steps, repairs and publication use the same evidence offline.

### Runtime 預檢

Read `capabilities` once. Enable an optional operation only when its own `features` flag is true. Use `start --help` with older helpers that lack `capabilities`.

With `features.runtime_paths`, the read-only `capabilities --workspace <workspace> --runtime-root <session-runtime>` returns `runtime_paths.session` and `runtime_paths.git_network`, each with `path` and `setting_source`. When the session path reports `explicit_required=true`, pass a writable `--runtime-root` outside every Git Repo. Both that root and the selected Repo's `review-reports/` must allow read, write and replace operations.

Explicit remote refs use the separate Git network runtime. Use the shared location the Workbench provided. Local branches use only the session runtime. For a Group runner or a pre-capture `dubious ownership` diagnostic, follow the [Workbench runtime procedure](runtime-controls.md#workbench-執行環境).

A preflight failure reports `preflight.kind`, `path`, `setting_source`, `fetch_started=false` and `fetch_attempt_count=0`. Fix the named setting. Start a new capture with a new request ID after a terminal failure.

## Review and publish

Start with the generated worklist and use ordered request files for later reads and searches. For request examples, saved progress and paging, use [fast session](fast-session.md).

`check` reports structural diagnostics and remaining coverage. `finish` verifies the frozen evidence and saved searches, publishes the report and cleans the owned context. Inspect the report and verify its receipt with `status --summary` or legacy `status`. For recovery, publication I/O errors and the saved review outcome, consult [check, finish and cancel](session-details.md#check-finish-and-cancel).
