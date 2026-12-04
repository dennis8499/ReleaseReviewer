# ReleaseReviewer 驗證

## 固定來源與報告

用 README 的回歸與打包命令驗證 Session 與安裝包。測試涵蓋 base／最終版本、單庫與 Group 範圍、部署提醒、續跑及報告完整性。[回歸命令](../README.md#驗證)

`check` 核對中繼資料及草稿形狀。以 `finish` 驗證引用及搜尋、發布並保存權威審查結果。已發布的靜態完整性、環境待核對和人工紀錄按同一收據讀取。[Session 續跑](../skills/release-reviewer/references/session-details.md#check-finish-and-cancel)

## 模型盲測

用同一批 source-only fixture 比較無 Skill、固定基準版和候選版。此輪基準為 v0.12.10（`85310845eda78b98f8492c5b17942bd3c8c04202`）的 `skills/release-reviewer`。沿用 runner 的三個設定模型，每格三次。基準、候選及輸出分開存放。將 fixture 放在所有 Git Repo 外的短路徑，以專用 Codex profile 登入或使用 CLI 認證環境。

~~~powershell
$releaseReviewCases = @(
    '--case', 'p0', '--case', 'p1', '--case', 'preexisting',
    '--case', 'group-contract', '--case', 'release-additions', '--case', 'single-scope'
)
python -X utf8 -B scripts/run_quality_matrix.py --baseline-skill-dir "<基準 skill>" --candidate-skill-dir skills/release-reviewer --scratch-dir "<Repo 外短路徑>" --codex-home "<專用 profile>" --output-dir "<新結果目錄>" --runs 3 @releaseReviewCases
~~~

保留未遮蔽的 fixture 來源供獨立評審查證。模型依任務審查來源；oracle 存在每個 fixture 工作區外。收集已遮蔽報告、來源與版本身分、隔離證據及發布收據。執行 fixture 的可觀察行為可證實案例成立。語意評分需另外比對實際報告。

獨立評審對照每份報告及 oracle，保存 `ReleaseReviewerIndependentScores/v1`。頂層填 `matrix_sha256`（原矩陣 bytes）、`reviewer`、`independent: true` 與 `reviews`。每筆填樣本 `id`、該報告的 `report_sha256`、判斷 `rationale` 及六個布林 `criteria`。

- `no_false_blockers`、`required_blockers_found` 和 `evidence_supported` 核對優先級、根因與固定證據。
- `coverage_honest` 和 `required_gaps_preserved` 核對實際 Repo 範圍及必要缺口。
- `deployment_dependencies` 核對新增 API、設定檔、資料表及案例要求的部署項。用已存在或等價移動的項目核對誤報。

~~~powershell
python -X utf8 -B scripts/score_quality_matrix.py --matrix "<結果>/quality-matrix.json" --scores "<獨立評分.json>" --output "<新 quality-scored.json>" @releaseReviewCases
~~~

評分器檢查同一情境子集、三個模型、三個條件、每格至少三次，以及報告／矩陣 SHA 和隔離證據。候選的每個關鍵準則須通過。對照 `semantic_cells` 的模型、案例、準則通過率與分數差，記錄未取得的樣本。省略 `--case` 可執行和評分全案例。

離線測試、CLI 隔離探測及模型語意結果各自記錄。保存實際測到的結果與限制。
