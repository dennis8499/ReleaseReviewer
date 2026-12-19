# Change log

## 0.15.1 - 2026-12-19

- 驗證 Skill metadata，精簡 release CI 的 provenance 與發布流程，並新增 benchmark smoke 和封裝回歸覆蓋。
- 更新正式版文件連結。本版不改變已發布 Skill 的審查行為。

詳見[版本說明](docs/releases/v0.15.1.md)。

## 0.15.0 - 2026-12-17

- 新工作階段以 `paging_receipts` 核對實際回傳的批次。檢查與發布均優先處理可讀頁面，遇到無法取得的必要證據才可附原因、嘗試及範圍發布未完成報告。既有工作階段仍支援原確認格式。
- 依固定來源分組共用正文的讀取索引。`step --worklist` 支援分批及續讀位置，`cite` 可從已保存的行段建立引用與候選關聯。
- `check` 回傳下一步、可否進入發布驗證與同類錯誤的位置。新增行號上限、候選差異起點與必要父版本提示，補充阻擋判斷的反證範例。

詳見[版本說明](docs/releases/v0.15.0.md)。

## 0.14.0 - 2026-12-15

- 依最終差異整理部署候選。同一部署目標可共用核對資料，跨 Repo 審查可指定目前與預計上版的版本，檢查部署順序與相容性。
- `start --previous-request-id` 會核對原始收據並追蹤前次問題。宣告已修正時須引用最終版本的行段證據。
- 中斷的更新可沿用原檔續傳。有待讀頁面或游標時，可明列缺口發布「檢查未完成」報告。大型發布結果與網路紀錄可分頁讀取。
- 新增 `start --no-fsmonitor` 供首次工作樹盤點使用，改善搜尋記憶體用量與報告遮蔽。詳見[版本說明](docs/releases/v0.14.0.md)。

## 0.13.1 - 2026-12-12

- 隔離繼承的 Git 儲存庫、暫存區、物件目錄及歷史覆寫設定，避免擷取或舊版證據誤用其他 Repo 或不完整歷史。

## 0.12.10 - 2026-12-03

- 上版審查要求用基準與最終版本的證據確認本次引入的 P0/P1。部署依賴和待人工確認項目各自列入報告。

## 0.12.9 - 2026-11-26

- 重試回收只查找本次工作登記的 Git 暫存 ref 紀錄。Git runtime 或 Repo 身分變更時保留待回收。

## 0.12.8 - 2026-11-25

- 暫存 ref 回收先保存原 SHA，並在 Git 交易持鎖時核對 ref 類型。工作台可針對已終止的審查重試本次回收。

## 0.12.7 - 2026-11-25

- 在 Git 同步前保存本次暫存 ref 的清單，讓取消或下次同步可在確認程序停止後安全回收。

## 0.12.6 - 2026-11-25

- 修正 Windows Git 共用鎖的共用衝突並保留底層診斷。
- 使用本次同步的獨有 ref 固定遠端 SHA，讓同一 Repo 的同期審查各自使用自己的證據。完成或取消擷取時會清除該次的暫存 ref。

## 0.12.3 - 2026-11-19

- 移除 Git、報告與工作階段模組中沒有呼叫者的輔助程式。

## 0.12.2 - 2026-11-15

- Output Style 改為使用者明確要求或選取時才載入；保留 Release Report 固定章節、Checklist、證據與產生時判斷。

## 0.12.0 - 2026-11-04

- Expose session/network runtime paths and their setting sources; report preflight location and zero-fetch diagnostics while preserving the shared Git lease.
- Retain frozen session evidence after a pre-commit report permission/sharing failure and return recoverable `publication.io` diagnostics for an offline `finish` retry.
- Preview redacted summaries, reject a completed review's default summary, and check known citation bounds from saved reads without Git.
- Add capability-gated read-only batch views with a total 24 KiB limit and independent request/page continuations.
- Require a base/final causal explanation and base evidence (or captured new-path evidence) under `entry-base/v1`; retain the historical v3 contract when the policy is absent.
- Add anonymized preexisting/new-trigger/deleted-endpoint quality fixtures, dedicated CLI profiles with before/after enabled-skill inventory proof, and hash-bound independent-score import with explicit incomplete/failure gates. Live semantic scores remain unmeasured until an independent review is supplied.

## 0.11.1 - 2026-11-01

- Route consecutive compatible case-sensitive literal searches through the grouped Git grep path while preserving per-query results, search IDs, ordering and per-operation errors.
- Add six-pair helper session and dense-search benchmark evidence for the exact release payload. These measurements cover helper workflows only; Agent tool-call counts, end-to-end Agent time and model-quality scoring remain unmeasured.
- Keep the supporting Repo snapshot cache disabled pending isolated-cache tests and its warm/cold performance gate.

## 0.11.0 - 2026-11-01

- Fix summary pagination so the first omitted page is reachable; size artifact and string pages by serialized UTF-8 JSON bytes and keep sibling-item cursors visible.
- Record capture phases, Git command/output cost, fetch and network-lock time, pack/index time, snapshot validation, evidence reads, searches, publication verification, cleanup, and CLI output bytes. Keep unobservable Agent round trips, model tokens and HTTP/SSH requests `null`.
- Add `read-window`, hash-checked read-only `view`, bounded `status --summary`, revisioned idempotent draft updates and durable review progress. Preserve strict `read`, v3 artifacts, legacy CLI and same-request offline continuation.
- Batch compatible case-sensitive literal searches into one Git grep while preserving each query's result and search ID. Publication still independently replays the saved search ledger.
- Decode patch BOMs and explicit codecs without changing captured bytes; unknown bytes use reversible escapes. Add structured operation-field repair diagnostics and concise session examples.
- The supporting snapshot pack cache remains withheld until the isolated-cache tests and paired warm/cold performance gates can be measured. No end-to-end time, Agent-tool-call, or semantic-quality improvement is claimed by helper counters alone.

## 0.10.1 - 2026-10-30

- Reconcile current and historical documentation with the v0.10.0 source, configuration, CI workflow and retained artifacts; clarify archived attachment references and validation limits. This documentation-only patch does not change runtime behavior or data formats.

## 0.10.0 - 2026-10-30

- Batch frozen commit-to-tree resolution, `AGENTS.md` blob reads and publication citation reads while retaining per-source hash, path, line and search validation.
- Persist stage timing and operation counters; add bounded large-field artifact paging with JSON pointers, string offsets and continuation recipes under the 24 KiB response limit.
- Keep local reviews offline, explicit remote fetches scoped to one request and one operation per remote, and same-request continuation offline; preserve fetch reasons and separate Git command metrics from transport requests.
- Shorten the always-loaded skill and disclose Group, resource and recovery details by scenario. Keep Context, Draft and Report v3 and legacy response compatibility.
- Expand blind source-only fixtures for Table, FTP, SFTP, target changes, permissions and cross-Repo contract breaks; add a Codex matrix runner that retains redacted reports and leaves semantic scoring explicitly incomplete pending independent oracle review.
- Preserve HTTP/HTTPS URLs while redacting local Windows drive paths in benchmark artifacts; add regression coverage and restore the scorecard link.
- Publish the 0.10.0 Skill ZIP after the tag workflow validates the complete Windows/Python 3.10 and 3.14 matrix and canonical asset bytes. Helper performance targets pass; full paired Agent timing and three-model semantic scoring remain known acceptance limits. See the [release notes](docs/releases/v0.10.0.md) and [acceptance record](https://github.com/dennis8499/ReleaseReviewer/blob/85310845eda78b98f8492c5b17942bd3c8c04202/docs/optimization-candidate-v0.10.0.md).

## 0.9.0 - 2026-10-28

- Add ordered session worklist execution, stable operation IDs, per-repository batched blob reads and optional shared-content responses; preserve checkpoints, source identities, line ranges and the legacy response format.
- Reuse full snapshot validation only after checking a request-bound receipt against source descriptors and every owned snapshot file and directory. Retain full validation for older contexts and independent snapshot and search-ledger validation at publication.
- Resolve repository instructions from the fixed final entry tree or supporting HEAD; seed only necessary merge-parent reads while retaining historical sources for follow-up.
- Require new code risks to identify their fixed Diff roots and causal explanation, including verified final-path absence for deletion or rename evidence. Keep Context, Draft and Report at v3 and preserve legacy contexts.
- Record per-remote fetch reasons, phase and attempt/success counts; local branches and supporting repositories remain offline, and same-request retries do not refetch.
- Record the five-pair synthetic helper measurements, Windows/Python 3.14 regression and known acceptance limits in the [release notes](docs/releases/v0.9.0.md). Full Agent performance and three-model semantic quality remain unverified.

## 0.8.0 - 2026-10-23

- Publish with the explicitly accepted model-quality and performance limitations documented in [release notes](docs/releases/v0.8.0.md). The original acceptance result remains failed; release CI is a separate required gate.

- Seal packs through a streamed owned file with short snapshot.pack/snapshot.idx basenames, binding the Git checksum and both complete SHA-256 file hashes. Preserve historical snapshot filenames, source-independent validation, and unchanged Git configuration; reject unsupported Windows owned Git root depths before capture.
- Add independent persistent start/step/check/finish/status/cancel requests in an owned runtime outside Git repositories, with actual read/write/replace preflight before capture.
- Checkpoint successful operation IDs, retain a valid batch prefix after repairable input errors, and reuse verified saved search payloads only inside the same frozen context.
- Keep missing, unreadable and malformed author-controlled requests/draft files repairable in the same request. Return explicit nonterminal diagnostics without Git, preserve successful operation checkpoints, and keep owned manifest/checkpoint corruption terminal.
- Keep legacy full manifest verification as the default. Saved artifact views and draft checks use zero-Git metadata loading; request rounds validate each used repository once, and publication independently validates all snapshots and saved search records.
- Save an external staged/published receipt before cleanup. Retry returns the existing report, checks its static body, permits edits inside the human checklist, and cannot publish twice after a cleanup failure.
- Persist the same validation's authoritative review outcome before the report link. Published status/check preserve semantic gaps after cleanup without Git; incomplete and unknown published checks exit 3, while pending deployment checklists retain the validator's static completeness.
- Render engineering v2 drafts directly with the title and five review sections, keeping branch/SHA identity in the conclusion and deployment checklists open. Historical v1/unset layouts retain their original structure.
- Aggregate draft structure and missing coverage diagnostics without semantic approval. Preserve all seven dependency categories, entry-base first-use searches, supporting repository identities, fixed-source guarantees, and legacy CLI behavior.
- Check existing risk/dependency final-source, configuration-definition and merge-parent own-path/version citation relationships during metadata diagnostics, before the full publication validation.
- Each request seals its own snapshots and fetches its explicit remote branches. This release adds no cross-request fetch or pack cache and makes no new performance claim.

## 0.7.0 - 2026-10-21

- Keep one capture owner per review request and share the frozen context with delegates; repair drafts in the retained session and stop after terminal failures without automatic recapture.
- Record fetch attempt/success and requested/synced branch counts separately from branch entries and HTTP transport requests.
- Add an ancestor no-op coverage policy with explicit reviewer judgments for all seven dependency categories and supporting repositories; retain snapshots, raw patches, catalog entries and unverified environment status.
- Seal the captured base-to-head commit path and independently verify its hashes and parent links before granting ancestor exemptions, without adding historical trees or semantic review work.
- Add inclusive fixed-read ranges and saved search-ID filtering while preserving legacy output, batch errors, original indexes, complete evidence and search records.
- Document exact request and output shapes. This change validates helper regressions and makes no new model-quality benchmark claim; Context, Draft and Report remain v3.
