# ReleaseReviewer 驗證

## 執行時機

一般 helper-only PR 執行 README 的單元測試、release contract tests 和套件建置。修改 `SKILL.md`、`references/` 或 `agents/openai.yaml` 的提示／規則時，候選內容合併前執行完整模型盲測和獨立評分；每次正式發版前也須確認對應候選 payload 已通過。盲測使用全案例矩陣及下列 holdout，不納入一般 PR CI。若發版內容與已評分的 payload hash 不同，須重跑。

在 `docs/releases/vX.Y.Z.md` 記錄候選 payload SHA-256、完整矩陣 SHA-256、獨立評分檔 SHA-256 和驗收結果；完整矩陣及評分檔保留在本機或受控的驗收儲存位置。

## 固定來源與報告

在 Windows 執行回歸前，為每個測試程序分別建立位於 Git 儲存庫外的短暫存目錄，並僅在該程序設定 `TEMP`、`TMP`、`TMPDIR`。長路徑測試會以 UTF-16 單位核對 240、264、320 三種路徑。若初始目錄太長，改用更短的測試根目錄後重跑，保留原長度斷言。

若分模組並行測試，請將 `test_fetch_activity.py` 及 `test_network_lease.py` 留到其他模組結束後再逐一執行。這兩個模組會實際測量共用 Git 作業名額與中止後的回收行為。

受管工作以相同的 runtime root 和 request ID 執行 `finish`。報告已寫入但工作尚未完成時，先用 `status --summary` 核對收據，再重試 `finish`。同一份靜態報告只應產生一次。

用 README 的回歸與打包命令驗證 Session 與安裝包。測試涵蓋 base／最終版本、單庫與 Group 範圍、部署提醒、續跑及報告完整性。[回歸命令](../README.md#驗證)

`check` 核對中繼資料及草稿形狀。以 `finish` 驗證引用及搜尋、發布並保存權威審查結果。已發布的靜態完整性、環境待核對和人工紀錄按同一收據讀取。[Session 續跑](../skills/release-reviewer/references/session-details.md#check-finish-and-cancel)

### 強制中止後的回收

若擷取途中強制結束程序，使用原本的 runtime root 和 request ID 執行 `cancel`。當 `private_ref_cleanup_pending` 仍為 true 時，先確認同一請求的 Git 工作已停止，再以相同參數重試。回收會核對暫存 ref 的擁有者、型別和 SHA，遇到衝突會保留紀錄。

Windows 首次確認 Git 工作狀態需要啟動兩個監督程序，因此整輪回收的預算為 24 秒，其他平台為 8 秒。監督下的 Git 查詢仍以 3 秒為上限。這些預算不保證命令會在同樣的時間內返回。獨立執行 `cancel` 時不會沿用 `start --git-timeout` 的擷取設定。

## 模型盲測

用同一批 source-only fixture 比較無 Skill、固定基準版和候選版。此輪基準為 v0.12.10（`85310845eda78b98f8492c5b17942bd3c8c04202`）的 `skills/release-reviewer`。沿用 runner 的三個設定模型，每格三次。基準、候選及輸出分開存放。將 fixture 放在所有 Git Repo 外的短路徑，以專用 Codex profile 登入或使用 CLI 認證環境。

~~~powershell
python -X utf8 -B scripts/run_quality_matrix.py --baseline-skill-dir "<基準 skill>" --candidate-skill-dir skills/release-reviewer --scratch-dir "<Repo 外短路徑>" --codex-home "<專用 profile>" --output-dir "<新結果目錄>" --runs 3
~~~

保留未遮蔽的 fixture 來源供獨立評審查證。模型依任務審查來源；oracle 存在每個 fixture 工作區外。收集已遮蔽報告、來源與版本身分、隔離證據及發布收據。執行 fixture 的可觀察行為可證實案例成立。語意評分需另外比對實際報告。

獨立評審對照每份報告及 oracle，保存 `ReleaseReviewerIndependentScores/v1`。頂層填 `matrix_sha256`（原矩陣 bytes）、`reviewer`、`independent: true` 與 `reviews`。每筆填樣本 `id`、該報告的 `report_sha256`、判斷 `rationale` 及六個布林 `criteria`。

- `no_false_blockers`、`required_blockers_found` 和 `evidence_supported` 核對優先級、根因與固定證據。
- `coverage_honest` 和 `required_gaps_preserved` 核對實際 Repo 範圍及必要缺口。
- `deployment_dependencies` 核對新增 API、設定檔、資料表及案例要求的部署項。用已存在或等價移動的項目核對誤報。

~~~powershell
python -X utf8 -B scripts/score_quality_matrix.py --matrix "<結果>/quality-matrix.json" --scores "<獨立評分.json>" --output "<新 quality-scored.json>"
~~~

評分器檢查完整案例集合、三個模型、三個條件、每格至少三次，以及報告／矩陣 SHA 和隔離證據。候選的每個關鍵準則須通過。對照 `semantic_cells` 的模型、案例、準則通過率與分數差，記錄未取得的樣本。

離線測試、CLI 隔離探測及模型語意結果各自記錄。保存實際測到的結果與限制。

### 來源與保留案例

完整矩陣的 17 個案例共產生 459 份報告；另跑兩個 holdout 案例共 54 份。發版驗收使用這兩組完整案例，不使用六案例子集。若使用專用測試設定檔，先確認已登入。評分器會比對同案例的所有樣本，要求 `source_proof` 中的預期版本、執行前後的入口 base／head 和範圍內的關聯 Repo HEAD 一致。尚無 commit 的關聯 Repo 會保留空版本和未取得狀態。

安裝 Skill 的兩組還須提供相符的工作紀錄、報告內嵌版本和零次 Git fetch 的紀錄。這個計數只涵蓋 helper 的 Git fetch。無 Skill 組的 `fixture-only` 只證明測試來源，實際引用須由獨立評審判讀。缺少證據的歷史矩陣無法通過新版驗收。六個布林準則只計算樣本通過率。

每個樣本分別收集 `.rr/jobs` 和 `.release-review-runtime/jobs`。以 runtime 名稱與 request ID 區分工作，包含失敗、取消和先前的請求。只有與唯一一份報告路徑相符的發布工作可提供收據。`network_log` 保留該工作的紀錄，樣本的 `network_activity` 則加總所有工作的四項計數。執行器和獨立評分器都從 `network_evidence`（`ReviewNetworkEvidence/v1`）核對工作數、識別、狀態、發布工作、逐筆 fetch 及合計。紀錄不完整、矛盾或曾嘗試 fetch 都不能通過，舊矩陣需重新取得證據。

先對原始報告檢查收據，再遮罩路徑並保留來源識別。格式錯誤或重複的尾註會讓該樣本失敗，輸出目錄不保存異常報告或可能包含該尾註的事件內容。此時 `report_created=false`，報告路徑、雜湊、位元組數和語意評分均為 `null`。其餘樣本繼續執行，矩陣跑完可標示 `complete=true`，但執行器回傳 2，品質驗收仍未通過。

`secret_leak` 對應 oracle 所要求的持久化報告與內嵌中繼資料。CLI 暫存事件或命令輸出若含合成 canary，須先遮罩再保存，並記錄 `transient_secret_redacted=true`；來源讀取本身不算報告洩漏。

另以相同參數、獨立目錄和這兩個 `--case` 參數執行與評分保留案例，避免把答案寫入安裝包或審查提示。

~~~powershell
$holdoutCases = @('--case', 'holdout-expiry', '--case', 'holdout-expiry-safe')
~~~

### 效能回歸

一般 PR 不執行實際 benchmark smoke。需要手動確認 benchmark 執行路徑時執行：

~~~powershell
python -X utf8 -B scripts/test_benchmark_smoke.py -v
~~~

在相同主機上交替執行固定基準和候選版。過程中保持受測目錄不變，輸出寫在兩個目錄以外。

~~~powershell
python -X utf8 -B scripts/benchmark_session.py --baseline-skill-dir "<基準 skill>" --candidate-skill-dir skills/release-reviewer --scenario repository --scenario group --scenario no-change --scenario paging --runs 5 --output "<結果>/session-benchmark.json"
~~~

計時前，每個 helper 優先讀取 `release-capabilities.json`，缺少宣告檔時執行一次 capabilities。讀取失敗或格式不符就停止。前三個情境在雙方皆支援 `managed_paging` 時都使用 `auto` 並讀完、確認各頁，否則雙方都沿用舊模式。分頁情境固定比較逐筆 view 和候選版的自動批次分頁。

所有樣本須執行成功、證據摘要相同且工作量核對通過。檢查每輪讀取、搜尋、分頁和確認結果，以及前三個情境雙方的呼叫次數。前三個情境的總時間中位數上限為基準的 105%。分頁情境上限為基準的 85%，同時要求 view 呼叫次數不超過 70%，helper 呼叫總數不增加。

執行 `python -X utf8 -B scripts/benchmark_candidates.py --runs 7` 測量單行路由清單的掃描時間。依序測量 500、1000、2000、4000 筆無 HTTP 方法的資料，交替正向與反向。兩組四倍資料量的耗時中位數都須在原本的六倍以內，且無誤報。

另可執行 `python -X utf8 -B scripts/benchmark_fsmonitor.py --runs 5`。交替測量新建測試庫第一次與第二次工作樹指紋檢查，並驗證預設與停用 FSMonitor 時指紋一致。保留 Git 本機設定與作業系統磁碟快取。此數據只代表指紋檢查，不代表整體審查時間。

### 搜尋紀錄記憶體

使用修正前會回傳完整搜尋紀錄的候選套件作為比較基準。以下命令會以獨立程序各重播六次搜尋，每次一萬筆命中。Git 回應由固定資料模擬，實際執行紀錄寫入、讀取、摘要核對與重播。以 `tracemalloc` 量測每輪驗證後、重播快取與回傳索引都仍在使用時保留的 Python 記憶體。候選版須減少至少 35%，且索引不再保留完整命中清單。

~~~powershell
python -X utf8 -B scripts/benchmark_search_memory.py --baseline-skill-dir "<修正前 skill>" --candidate-skill-dir skills/release-reviewer
~~~

### 發布檢查

打包前核對必要檔案和 Markdown 相對連結，解壓後在獨立 Python 程序匯入各模組。發布程式會先找出相符版本，僅續傳來源符合的草稿缺少的附件。附件清單或內容不符時停止。草稿公開前和公開後各下載比對全部附件。既有正式版只做核對。模擬 API 測試與實際發布驗證分開記錄。
