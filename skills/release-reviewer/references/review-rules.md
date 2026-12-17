# 審查規則

## 程式風險分級

核對本次引入、作者可修正且有實質影響的缺陷。用適用的 `AGENTS.md`、呼叫端及消費端確認預期契約、具體觸發條件和確實受影響的程式。逐一列完符合下表的根因，每個根因取一個最短的入口變更行段，並附必要的補充證據。排除未受本次改動影響的既有行為、預期變更及樣式或低影響項目。[Codex Code Review 準則](https://github.com/openai/codex/blob/f842849bec97326ad6fb40e9955b6ba9f0f3fc0d/codex-rs/core/review_prompt.md)

| 等級 | 判定 |
| --- | --- |
| P0 | 無額外輸入假設即造成上版、服務或主要使用中斷，或重大資料、安全事故，須立即處理 |
| P1 | 可證實的受支援輸入或操作會造成急迫的重大執行、相容性、資料或安全問題，須在上版前處理 |

用入口 `base_sha` 對照最終版本，證明本次新增的觸發條件、錯誤、後果和可行修正。新呼叫觸發未改動的舊函式也可成立。刪除或改名時查舊路徑與消費端，用最終路由表或 `final_absence` 證明缺失。跨 repo 問題須連回入口已審查的 Diff，並附固定上下游證據。設定缺少而失敗時須證明失敗路徑與條件，環境有無注入仍待核對。

## 核對是否阻擋上版

與合併審查核對同一組固定版本及合法輸入。逐一確認變更、可達路徑、實際後果與反證，不能直接沿用另一份報告的等級。已證實的嚴重資料遺失、重複執行或必要通知永久漏送可列 P1。部署值、權限契約或唯一性條件尚未確認時，記錄可排除風險的證據及查核人，按缺口性質放在靜態缺口或部署 Checklist。

| 情境 | 判斷前要確認 |
| --- | --- |
| 合併多筆明細 | 以兩筆主鍵相同但子帳或種類不同的合法資料，核對上游唯一性與最終入帳。總數相等仍須查歸屬。 |
| 主交易提交後寫紀錄失敗 | 追到生產端提交、重試、去重與補償。核對紀錄是否為必要業務資料，主交易是否可能重複。 |
| 空收件人被標為已送 | 確認空清單可達、寄件結果、持久狀態和後續排程是否仍可補送，核對略過規則。 |
| 目的路徑疑似測試環境 | 查正式環境覆寫來源與最終寫入點。只見預設字串時列有效值查核，保留環境未知。 |
| 未對應身分仍保留資料 | 對照業務契約、授權範圍及最終可見資料。核對刻意保留的意圖和權限是否相容，勿憑註解推定越權。 |

## 固定證據與覆蓋

引用 `repo`、`source`、完整 `ref`、Repo 相對 `path` 及必要的 `line_start`／`line_end`。以 manifest 的 base、head、merge-base、乾淨 merge-preview tree、merge-parent 或固定 supporting SHA 為準。merge-base 用於追溯分支歷史，入口 base 是新增判斷的基準。

| 必要差異 | 一般路徑引用 | 刪除／改名舊路徑引用 |
| --- | --- | --- |
| changed_files | head | merge-base 或 base |
| merge_preview.changed_files | merge-preview | head |
| release_changes | merge-preview | base |

用 worklist 和 `required_coverage` 核對每個新舊路徑及適用版本。語意查完才填 `reviewed`。僅查中繼資料或尚未查完填 `metadata-only` 或 `not-reviewed` 及原因，二進位或 gitlink 依實際可讀範圍處理。依 `required_merge_views` 查有效父版本及最終證據。掛在同一 request 上的讀取、搜尋與發布維持同一快照。

引用最小必要的非機密內容。helper 保存安全的合併預覽程式片段和內容 SHA-256。設定只用可公開的檔名與鍵名，省略設定值、認證與完整連線字串。實際執行才能記入 `tests_executed`，其餘記錄於 `tests_not_executed`。

## 靜態缺口與環境核對

必要 caller、consumer、mapping 或動態目標無法確認，且影響行為或相容性判斷時，記錄對應覆蓋缺口或 `chain_gaps`。已知契約、provider 與邏輯資源足以靜態判斷時，將實際部署、ACL、broker ACK／retry 或環境注入留給 Checklist 和限制。區分必要契約未知與現場狀態待查。

## 祖先分支無新增內容

只有 manifest 的 `ancestor-noop/v1` 通過完整證據才可判「本次不適用」。須有固定 base 至 head 的 `ancestor_path`、head 等於唯一 merge-base、比較分支差異為空、乾淨預覽 tree 等於 base tree、`release_changes` 為空，且所有 Repo 已擷取、無必要缺口。發布器從已封存的 commit 及 parent 連線驗證祖先關係。

成立時依骨架逐項填 `dependency_coverage` 與 `supporting_coverage` 為 `not-applicable`，附理由並保持證據和搜尋為空。不新增風險、部署提醒或功能鏈。舊 context 沿用其覆蓋政策。

## 草稿與發布

- 以 helper 建立的 `ReleaseReviewDraft/v3` 骨架為準。保留 `report_layout`，摘要寫本次固定版本實際結論。
- `code_risks` 按 P0、P1 排序，編號從 R-001 連續排列。填 `title`、`blocking_reason`、`baseline_reason`、`trigger`、`expected`、`actual`、`impact`、`recommendation`、`scenario` 及 `scenario_source`。`technical_details` 填 `explanation`、`impact_scope`、`engineering_fix`。靜態推導填 `code-derived`，實際重現且有執行紀錄才填 `reproduced`。
- `diff_roots` 用 manifest 的 DIFF ID，`diff_reason` 交代因果。`baseline_reason` 以入口 base 行為或固定 catalog 證實的新增路徑為證據。v2 的非空文字風險引用須有起訖行。
- [新增項欄位](resource-checks.md#草稿欄位)與 [Group 欄位](group-review.md#草稿欄位)按情境填寫。`dependency_coverage` 的每個分類保留 `kind`、`status`、`reason`、`evidence`。已查且有變更時引用最終版本，未查或證據不足填 `not-reviewed`。空新增清單仍須核對分類，說明檢查位置及沒有新增項目的依據。
- `finish` 從驗證結果產生報告與人工 Checklist，依序反映直接阻擋、必要缺口和待核對條件。已完成靜態檢查時只陳述固定範圍的結論。環境核對由負責人填寫。
