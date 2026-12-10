---
name: release-reviewer
description: 上版審查指定 Repo 的分支差異，追查跨 Repo 契約，找出 P0／P1 執行問題，提醒新增 API、設定檔及資料表，交付含人工 Checklist 的繁中報告。
---

# Release Reviewer｜上版審查

## 1. 固定範圍與版本

確認入口 Repo、base 與 head 分支。在入口 Repo 查 `scripts/review_session.py capabilities`，依[執行環境預檢](references/session-workflow.md#runtime-預檢)確認 runtime 可用。單庫將 `--workspace` 指向入口 Git 根。Group 使用已宣告工作區，VS Code 多根工作區帶 `--workspace-file`。

~~~powershell
python -X utf8 -B "<skill>/scripts/review_session.py" start --workspace "<workspace>" --project "<Repo>" --base "<base>" --head "<head>"
~~~

沿用工作台提供的 runtime 與 request ID。預檢要求指定 runtime 時，用所有 Git Repo 外可寫的 `--runtime-root`。短分支名讀本機，明確遠端分支才精確同步。保留 `request_id`、`runtime_root`、`context_dir`、`draft_path` 和 `files`。後續以固定快照、擷取的工作區指示和適用的 `AGENTS.md` 為準。

## 2. 完成審查與草稿

~~~powershell
python -X utf8 -B "<skill>/scripts/review_session.py" step --runtime-root "<runtime>" --request-id "<id>" --worklist "<context>/review-worklist.json" --response-format auto
~~~

- 依[審查規則](references/review-rules.md)讀完必要差異、合併父版本及呼叫鏈。逐項列完本次引入且可證實的 P0／P1 執行問題。
- Group 依[契約與功能鏈](references/group-review.md)從變更前後的 API、事件、契約及資料對應搜尋候選 Repo，核對有關的直接與間接上下游。追查刪除、改名的舊消費端。必要版本或對應缺失時保存缺口。
- 依[新增項與依賴](references/resource-checks.md)比對入口 base 全庫與乾淨合併結果，逐項列出新增正式 API、設定檔及資料表，連同其他新增部署依賴。每個草稿覆蓋項須有判斷。用[審查情境](references/review-examples.md)核對首次使用、舊行為及跨庫反例。

沿用目前模型做靜態審查。專案測試、部署或環境核對按使用者的明確授權執行。保存 `ReleaseReviewDraft/v3`。有 `paging` 時依管理式佇列續讀，每批保存判斷與已讀頁面。[續頁與草稿引用](references/fast-session.md)

## 3. 檢查並交付

~~~powershell
python -X utf8 -B "<skill>/scripts/review_session.py" check --runtime-root "<runtime>" --request-id "<id>"
python -X utf8 -B "<skill>/scripts/review_session.py" finish --runtime-root "<runtime>" --request-id "<id>"
~~~

核對摘要與剩餘覆蓋，依診斷在同一快照[修稿](references/fast-session.md#修稿)。以 `status --summary` 核對發布收據（舊 helper 用 `status`），從收據回覆靜態完整性、阻擋、缺口與 Checklist 項數，附入口 Repo 的[報告連結](references/report-style.md)。恢復、取消或清理見 [Session 操作](references/session-details.md#check-finish-and-cancel)。
