# 審查進度、部署盤點與版本追蹤

先用 `review_session.py capabilities` 確認已安裝版本的 `features` 支援所需功能。沿用既有 runtime、草稿及更新檔格式。可直接改草稿或以 `step --updates-file` 更新下列陣列，後者需沿用當前修訂號。

## 中斷與待讀證據

- `status --summary` 的 `review_progress.pending_update` 為真時，保留原始更新檔。用同一 `request_id`、`update_id`、原始修訂號與相同內容重送 `step --updates-file`。可用 `status`、`view` 查看進度，放棄工作用 `cancel`。更新尚未復原前，`check` 與 `finish` 都會回傳 3，保留快照。
- 重送時工具依原順序套用尚未寫入的修改。若草稿已更新，會接續保存進度。遇到草稿衝突時，先另存人工修改，再還原更新前或完整更新後的草稿並重送原更新檔。確認修訂號增加後，再套回人工修改。
- `check` 的 `unread_evidence.pending_pages` 與 `has_cursor` 分開表示受管理的待讀頁與審查者保存的游標。按[續讀流程](fast-session.md)實讀後送出頁面確認，完成自訂續讀時清除 `progress.unread_cursor`。預檢只檢查結構，完整性由 `finish` 依固定證據判定。
- 可讀證據未讀完時先接續原請求。新工作階段即使填了 `not-reviewed` 也須先續讀。確實受阻時依[交付前的判斷](fast-session.md#交付前的判斷)說明原因、嘗試與範圍，未完成報告保留待讀數量及已確認的阻擋。人工 Checklist 的待確認項目獨立計算。發布收據的分頁與待讀原始證據分開。
- 若 Git 初次工作樹掃描很慢，可在 `start` 加 `--no-fsmonitor`。此選項只影響本次兩次工作樹指紋檢查的索引列舉，不改使用者或 Repo 設定。時間見 `metrics.worktree_scan`。

## 候選與人工清單

乾淨合併預覽的 `review-worklist.json` 可能含 `release_candidates`。以 `Q-…` 的路徑、行號及規則定位，對照入口 base、最終定義、實際呼叫及舊消費端。候選只提示可能的變更，每個差異區塊每條規則至多列一處。即使沒有命中，也須照[部署依賴規則](resource-checks.md)逐類覆蓋。

`candidate_reviews` 每筆填 `id`、`status`、`reason`。分類為 `new`（正式新增或變更）、`existing`（原有）、`moved`（等價搬移）、`test`（測試）、`not-reviewed`（必要待查）。未填或 `untriaged` 僅提醒，必要待查才產生缺口。正式新增項另外附完整來源、基礎版本搜尋和部署核對。候選不會自動產生風險或 Checklist。

逐項追查 API、設定、SQL／migration、Kafka、Redis、排程及 HTTP／檔案服務。遇移除欄位、改名、型別縮限、必填或唯一限制，確認舊版本讀寫、既有資料、回填順序與回滾相容性。已證實且由本次引入的 P0／P1 依[問題規則](review-rules.md)另列。

只有已確認同一連線、目標與服務身分的 `db_changes` 資料表才填以下欄位。使用非敏感識別名稱，無法驗證時省略。

~~~json
{"deployment_scope":{"target":"billing-prod","service_identity":"invoice-worker"}}
~~~

`resolution=identified` 且三者相同時，共用網路及傳輸保護兩項，列明全部依賴編號。結構、遷移與權限仍按表逐項確認。清單顯示產生時的待核對數。

## 聯合上版與回滾

只在已宣告的工作區關聯 Repo 使用。將下例作為 `start --workspace-context-json` 的 JSON 值，使用實際路徑。

~~~json
{"repositories":[{"path":"C:/work/Consumer","rollout":{"current":"main","planned":"release","deploy_first":"entry","rollback_first":"peer"}}]}
~~~

未指定 `rollout` 時沿用該 Repo 擷取當下已提交的 HEAD。啟用時，兩個版本分別接受本機分支、已存在的完整 `refs/remotes/…` 或完整 commit SHA，省略的版本取 HEAD。分支按完整 Git 參照查找並固定成 commit SHA。缺少指定分支時，即使有同名標籤也會停止。工具不推定線上版本，也不切換工作樹。

- `deploy_first` 與 `rollback_first` 可填 `entry`、`peer` 或預設 `either`，無回滾安排時後者可填 `none`。
- `rollout_pairs` 必含舊舊、新新。入口先部署或關聯先回滾時核對新舊，關聯先部署或入口先回滾時核對舊新。順序未定時兩個過渡組合都查。
- 入口舊、新分別引用 `base`、`merge-preview`，關聯舊、新分別引用 `supporting-current`、`supporting`。使用工作清單列出的 Repo、來源與完整 SHA 讀取並引用兩端證據。原有關聯覆蓋仍使用 `supporting`。
- `rollout_checks` 每個組合填 `id`、`status`、`reason`、`evidence`。相容或不相容分別填 `compatible`、`incompatible`，均須附兩端證據。無法查證填 `not-reviewed` 並說明。待查或不相容時保留部署缺口，證實的 P0／P1 另列。

## 前次問題

用同一 runtime 的新工作執行 `start --previous-request-id <先前已發布的工作 ID>`。須為同一入口 Repo，前次報告正文須符合發布收據。比對依據保存於新工作快照的 `previous_review`。人工清單可繼續編輯。

若前次收據記載問題索引摘要，索引遺失或內容不符時會停止比對。請先核對前次工作和原始收據。舊版未記載摘要時仍可比對，缺少識別的問題保留「待重新確認」。

在 `code_risks` 項目中可加上穩定識別。啟用 `diff-causality/v1` 時，`tracking.path` 須對應該問題所選 Diff 起點，並引用入口 Repo 同一路徑及版本。新增用新路徑，刪除用舊路徑，改名可引用改名前或後的對應版本。僅供說明的其他檔案無法識別根因。

~~~json
{"tracking":{"kind":"division-by-zero","path":"src/service.py","symbol":"average"}}
~~~

同 Repo、種類、路徑與符號相符時列為「仍然存在」。前次完整且有完整識別資料才可判定「本次新增」。缺識別或前次問題本次未提及時保留「待重新確認」。舊版報告可繼續使用。

針對未配對的舊問題，在 `history_reviews` 填 `previous_id`、`status`、`reason`、`evidence`。超出本次範圍填 `out-of-scope`，無法確認填 `unconfirmed`。確認原觸發情境已修正才填 `fixed`，須引用乾淨 `merge-preview` 的原根因或此次改名路徑與行段。工具用原始路徑的 SHA-256 核對證據，顯示資料仍會遮蔽。複製檔案無法證明原檔已修正。若舊索引只有遮蔽過的路徑，請保留 `unconfirmed`。由審查者查證程式行為，工具核對引用版本及範圍。歷史分類不取代本次的風險清單。
