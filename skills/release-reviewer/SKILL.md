---
name: release-reviewer
description: 上版前比對一個 Repo 的基礎分支與比較分支。找出本次直接引入的 P0／P1 阻擋與新增部署依賴，交付含可編輯人工核對清單的繁體中文 Release Report。
---

# Release Reviewer｜上版檢查

取得**入口 Repo、基礎分支、比較分支**。缺漏或有歧義時先補齊。工作區取自 VSCode，已儲存工作區使用 `--workspace-file`。Group 的 supporting Repo 取自明確的直屬 Git 根目錄或 VSCode roots。沿用目前模型，由同一 agent 對固定來源做靜態審查。

## 1. 固定證據

在入口 Repo 的 cwd 先查 `scripts/review_session.py capabilities`。有 `runtime_paths` 時核對 session 路徑；明確遠端分支另核對 `git_network` 路徑與設定來源。單庫的 session runtime 位於所有 Git Repo 外，工作台提供的 runner runtime 與 Git 鎖位置各自沿用。[Runtime 預檢](references/session-workflow.md#runtime-預檢)

~~~powershell
python -X utf8 -B "<skill-dir>/scripts/review_session.py" start --workspace "<工作區>" --project "<Repo path>" --base "<基礎分支>" --head "<比較分支>"
~~~

工作台提供 `--request-id` 時照原樣攜帶；重試沿用原 ID，重新同步使用新 ID。短分支名只讀本機，明確的遠端 base/head 通過本機預檢後才精確 fetch；同步失敗保留錯誤。Supporting Repo 固定當下已提交 HEAD。capture 完成後，全程使用同一快照及已保存的搜尋證據。審查不呼叫 GitLab API。

保存 `request_id`、`runtime_root`、`context_dir`、`draft_path` 與 `files`。讀取已擷取的 workspace instructions、各 Repo 適用的 `AGENTS.md` 與[審查規則](references/review-rules.md)。Group 再讀[契約與功能鏈](references/group-review.md)。

## 2. 逐項判斷阻擋、依賴與缺口

從 worklist 批次核對必要變更、最終合併結果、適用 merge parents 及 caller／consumer。刪除或改名追查舊使用者和最終版本。引用 Repo、source、ref、SHA、路徑及最小必要行段。回應含 `paging` 時依[批次續讀](references/fast-session.md#唯讀恢復)讀完必要頁面，舊 helper 沿原游標。

~~~powershell
python -X utf8 -B "<skill-dir>/scripts/review_session.py" step --runtime-root "<runtime>" --request-id "<id>" --worklist "<context>/review-worklist.json" --response-format auto
~~~

| 判斷 | 寫入草稿的依據 |
| --- | --- |
| 直接上版阻擋 | P0／P1 須串起本次變更、可達觸發、最終錯誤、上版影響與修正方向。`baseline_reason` 指出相較入口 base 的新條件，附 base 引用或固定 catalog 證實的新增路徑。舊函式被新呼叫觸發、刪除端點等案例見[整合情境](references/review-examples.md)。 |
| 新增部署依賴 | 對七類依賴查入口 base 整個 Repo 的使用證據、部署定義、目標與操作權限。首次使用、改目標或新增權限依[部署核對規則](references/resource-checks.md)列提醒。例如新增使用一張表，程式路徑可成立時，列待核對的建表順序與服務帳號權限。 |
| 必要證據缺口 | 每個 supporting Repo 和必要 caller、consumer 或 mapping 都須有判斷。版本、provider、別名或對應無法驗證時記錄缺口。一次搜尋零命中仍須檢查替代名稱和實際註冊處。 |

完成語意判斷後才標記 reviewed。用 `ReleaseReviewDraft/v3` 保存結果；支援 `ReleaseReviewUpdates/v1` 時，先提交本批已讀證據、判斷與續讀進度，再開始下一批。寫非機密鍵名及邏輯識別，保留各類覆蓋缺口。預設靜態審查；專案測試及部署驗證須有使用者明確要求與實際紀錄。

## 3. 核對草稿與發布收據

~~~powershell
python -X utf8 -B "<skill-dir>/scripts/review_session.py" check --runtime-root "<runtime>" --request-id "<id>"
python -X utf8 -B "<skill-dir>/scripts/review_session.py" finish --runtime-root "<runtime>" --request-id "<id>"
~~~

依 check 診斷在同一快照[修稿](references/fast-session.md#修稿)。支援 `summary_preview` 時核對遮蔽後摘要，將骨架文字換成實際結論。finish 在入口 Repo 的 `review-reports/` 交付一份[繁中報告](references/report-style.md)。Checklist 初始為待確認，確認須填核對人、日期、證據，不適用須附理由。人工更新限清單邊界。

核對 `status --summary` 收據，舊 helper 用 `status`。回覆報告連結、已檢查範圍的直接阻擋、靜態缺口及待人工確認的上版條件。exit 3 可沿原 ID 修正，例如 `publication.io` 修復指定寫入位置後重試 finish。exit 2 回報終止錯誤。修稿保留 context，成功、取消、終止或最終放棄時依[續跑與清理](references/session-details.md)處理。
