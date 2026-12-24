# ReleaseReviewer｜上版審查

ReleaseReviewer 是獨立的 Codex Skill。以固定分支差異找出本次引入的 P0／P1 執行問題，沿契約追查相關 Repo，並列出新增 API、設定檔、資料表與其他部署依賴。報告與人工 Checklist 放在入口 Repo 的 `review-reports/`。

## 安裝與使用

目前支援 Windows、Codex、本機 Python 3.10+ 及支援 `merge-tree --write-tree` 與 `--merge-base` 的 Git；Linux 與 macOS 尚未納入支援矩陣。將 `skills/release-reviewer` 放入 Codex 的 Skills 目錄，或解壓正式版 ZIP。透過 GitlabWorkSpace 使用時，由工作台的 WorkflowKit 安裝對應版本。[GitHub Releases](https://github.com/dennis8499/ReleaseReviewer/releases)

~~~text
$release-reviewer Repo=OrderService 基礎分支=main 比較分支=feature/payment
$release-reviewer Repo=OrderService 基礎分支=origin/main 比較分支=origin/feature/payment
~~~

- **單庫** 開啟入口 Repo。審查範圍限此 Git 根目錄。
- **Group／多根工作區** 開啟含相關 Repo 的 Group 或已儲存的 `.code-workspace`。指定一個入口 Repo 比對分支，其他 Repo 預設以當時已提交的 HEAD 佐證契約與功能鏈，也可指定目前與預計上版的版本。名稱重複時用入口 Repo 的完整路徑。
- 短分支名使用本機已提交版本，明確遠端分支會精確同步。以固定快照完成審查或續跑。[Session 操作](skills/release-reviewer/references/session-workflow.md)

報告列明已確認阻擋、靜態缺口及人工核對事項。完成 Checklist 須填核對人、日期與實際證據，標記不適用須附理由。清單以外的正文由發布收據保護。

有待讀證據時，已列明缺口的「檢查未完成」報告仍可發布。要宣告完整，須先處理所有待讀證據。中斷的更新須先用原更新檔續傳。

[進度與進階選項](skills/release-reviewer/references/review-extensions.md)說明部署候選、同部署目標的共用核對、跨庫上版順序及前次問題追蹤。首次 Git 掃描過慢時可試用 `start --no-fsmonitor`。

## 驗證

~~~powershell
python -m pip install -r requirements-dev.txt
python -X utf8 -B -m unittest discover -s tests -v
python -X utf8 -B scripts/test_release_ci.py -v
python -X utf8 -B scripts/package_release.py --output-dir "<候選套件目錄>"
~~~

`requirements-dev.txt` 只包含打包 metadata 驗證用的開發依賴，不會放進 Skill 套件。Windows CI 使用 Python 3.10 與 3.14。

## 獨立發版

1. 一般 helper PR 執行上方驗證。變更 Skill 提示或規則要在合併前跑[完整模型盲測與獨立評分](docs/review-reliability.md)。正式發版前核對候選 payload、矩陣和評分摘要，payload hash 不同就重跑。保留 17 個案例與兩個 holdout 的結果。
2. 核對 `skills/release-reviewer/VERSION`、版本說明與 main 的候選提交，建立對應的 `vX.Y.Z`。tag 工作流程可沿用同提交十四天內的有效完整 CI，否則重跑矩陣。發布後核對 ZIP 和校驗檔。
3. WorkflowKit 可自行決定何時更新。CI 以 `scripts/verified_tests.py` 執行完整單元測試，僅在指定案例確實通過時記錄 `review.release-inventory/v1`。此項只覆蓋 API、設定及資料表變更清單。

本機可在 Skill 內容已提交時執行 `python -X utf8 -B scripts/verified_tests.py --preview-dir "$env:TEMP/reviewer-proof"`，只跑上述案例。另加 `--preview-archive <正式 ZIP 路徑>` 會逐檔比對並記錄該 ZIP 的 SHA-256。預檢供開發時使用，24 小時內有效，CI 不採用。

[v0.15.1 版本說明](docs/releases/v0.15.1.md) · [版本紀錄](CHANGELOG.md) · [發版證據](docs/releases/)
