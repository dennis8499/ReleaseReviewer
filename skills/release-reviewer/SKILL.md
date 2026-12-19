---
name: release-reviewer
description: 上版審查指定 Repo 的分支差異，追查跨 Repo 契約，找出 P0／P1 執行問題，提醒新增 API、設定檔及資料表，交付含人工 Checklist 的繁中報告。
---

# Release Reviewer｜上版審查

## 1. 固定範圍與版本

確認入口 Repo、base 與 head，並沿用使用者宣告的完整工作區邊界。單庫以入口 Git 根作為 `--workspace`；Group 以完整宣告工作區根作為 `--workspace`，入口 Repo 的實際路徑作為 `--project`。提示中的 `Workspace boundary` 是 Group 的工作區根。`capabilities` 與 `start` 使用同一工作區；VS Code 多根工作區帶 `--workspace-file`。以 `scripts/review_session.py capabilities` 做[執行環境預檢](references/session-workflow.md#runtime-預檢)，通過後立即執行下方 `start`。Capture 完成條件是 `start` 回傳 `request_id`、`runtime_root`、`context_dir`、`draft_path` 和 `files`，且 manifest 列出工作區內每個可用 Git Repo，再進入 `step`。

~~~powershell
python -X utf8 -B "<skill>/scripts/review_session.py" start --workspace "<workspace>" --project "<Repo>" --base "<base>" --head "<head>"
~~~

沿用工作台提供的 runtime 與 request ID。需要指定 `--runtime-root` 時使用所有 Git Repo 外的可寫路徑。保留 `request_id`、`runtime_root`、`context_dir`、`draft_path` 和 `files`。依擷取的工作區指示、適用的 `AGENTS.md` 與固定快照審查。

## 2. 完成審查與草稿

~~~powershell
python -X utf8 -B "<skill>/scripts/review_session.py" step --runtime-root "<runtime>" --request-id "<id>" --worklist "<context>/review-worklist.json" --response-format auto
~~~

- 讀完必要差異、合併父版本及呼叫鏈，逐項列出本次引入且可證實的 P0／P1 執行問題。[審查規則](references/review-rules.md)
- Group 從前後版本的 API、事件、契約及資料對應搜尋候選 Repo。核對相關的直接與間接上下游、刪除或改名的舊消費端，保存必要缺口。[契約與功能鏈](references/group-review.md)
- 比對入口 base 全庫與乾淨合併結果，逐項列出新增正式 API、設定檔、資料表及其他部署依賴。完成每項草稿覆蓋判斷。[新增項與依賴](references/resource-checks.md)

沿用目前模型做靜態審查，依明確授權執行專案測試、部署或環境核對。保存 `ReleaseReviewDraft/v3`。有 `paging` 時續讀管理式佇列，每批保存判斷與已讀頁面。[續頁與草稿引用](references/fast-session.md)

如有 `release_candidates`、`rollout_pairs` 或 `previous_review`，依[部署盤點與版本追蹤](references/review-extensions.md)核對。為問題填入穩定的 `tracking`，歷史修正須有最終行段證據。

遇到首次使用、既有行為或跨庫判定時，查閱[審查情境](references/review-examples.md)。

## 3. 檢查並交付

~~~powershell
python -X utf8 -B "<skill>/scripts/review_session.py" check --runtime-root "<runtime>" --request-id "<id>"
python -X utf8 -B "<skill>/scripts/review_session.py" finish --runtime-root "<runtime>" --request-id "<id>"
~~~

依 `check` 的摘要、關聯提醒與剩餘覆蓋在同一快照[修稿](references/fast-session.md#修稿)，由 `finish` 驗證證據並發布。以 `status --summary`（舊 helper 用 `status`）核對發布收據。如有 `outcome_paged`，先[讀完發布結果](references/fast-session.md#發布結果分頁)。回覆靜態完整性、阻擋、缺口、Checklist 項數及入口 Repo 的報告連結。[報告格式](references/report-style.md)

中斷更新須重送原檔。依 `check.next_action` 讀完可取得的證據，再修稿及交付。確實受阻時按[續讀與受阻處理](references/fast-session.md#唯讀恢復)記錄範圍、原因與嘗試，才可帶缺口發布「檢查未完成」。重試、取消或清理見 [Session 操作](references/session-details.md#check-finish-and-cancel)。
