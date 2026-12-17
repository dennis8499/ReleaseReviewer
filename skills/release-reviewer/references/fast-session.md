Use each optional operation only when its `capabilities.features` flag is true. If `status_summary` is false use regular `status`; if `read_window` is false keep strict `read`; if `updates_file` is false use the supported draft workflow.

# 快速續跑

Workbench 複製的新審查提示會帶一個新的 `request_id`。沿用它重試同一份審查；讀取 `status --summary` 後才決定恢復點。重新同步時使用新 ID，避免把新 capture 混入舊證據。

## 批次證據操作

PowerShell 用 `Get-Content -Raw -Encoding UTF8 -LiteralPath $file` 讀取文件。查詢 artifact 根節點時省略 `--pointer`。部分 Windows PowerShell 版本會移除傳給 Python 的空字串。

大型任務先讀固定差異與 `required_coverage`，按功能鏈串起變更行、舊版、最終來源、必要父版本和跨庫使用端。支援 `worklist_slices` 時可在 `step --worklist` 加 `--worklist-offset 0 --worklist-limit 12 --response-format auto`。每批先處理待讀頁並保存判斷，再以 `worklist_progress.next_offset` 續讀同一清單，直到值為 null。切片保留原操作 ID。`complete` 只說明本批操作已執行。搭配 `status --summary` 的 `counts.worklist_remaining` 及草稿剩餘項對帳。已保存在 artifact 的結果可沿原 ID 取用。

一次 shell 呼叫先寫 UTF-8 JSON 陣列，再執行 step。即使只有一筆操作也保留 `[]`：

```powershell
$requestsFile = Join-Path $context "round-2.json"
$json = @'
[
  {"id":"billing-base","op":"search","source":"base","query":"BillingDb"},
  {"id":"service-window","op":"read-window","source":"head","path":"src/service.py","line_start":1,"line_count":80}
]
'@
[System.IO.File]::WriteAllText($requestsFile, $json, [System.Text.UTF8Encoding]::new($false))
python -X utf8 -B $script step --runtime-root $runtime --request-id $requestId --requests-file $requestsFile --response-format auto
```

用檔案傳遞大型 requests、草稿或 Base64 內容。`read-window` 用起始行和筆數，回傳實際行段、全文行數與下一段游標，檔尾自動截短。`features.literal_search_batch` 啟用時，連續且同 Repo／source／ref 的大小寫敏感字面搜尋會共用一次 Git grep，各自回傳結果與搜尋 ID。大小寫忽略查詢沿用逐筆搜尋。[行範圍與批次限制](session-details.md#ordered-rounds)

## 保存判斷與進度

`ReleaseReviewUpdates/v1` 的更新檔包含 request ID、預期 revision、update ID、draft JSON pointer 更新及進度：

```json
{
  "schema": "ReleaseReviewUpdates/v1",
  "request_id": "<本次 32 位 request ID>",
  "expected_revision": 0,
  "update_id": "coverage-service-1",
  "draft_updates": [
    {"pointer":"/coverage/0/status","value":"reviewed"},
    {"pointer":"/coverage/0/reason","value":"已讀取固定 head 與 merge-preview 行為。"}
  ],
  "progress": {
    "read_evidence_ids": ["<已讀的 artifact 或 search ID>"],
    "unread_cursor": {"artifact":"<artifact ID>","pointer":"/operations","offset":100},
    "excluded_questions": ["沒有變更的既有設定不屬於新增依賴"],
    "next_action": "追查 service.py 的呼叫端"
  }
}
```

將更新檔存成 UTF-8，以 `step --updates-file` 單獨保存或搭配下一批 `--requests-file`。草稿在證據操作前原子保存。相同 update ID 和內容可安全重試。調整內容時以目前 revision 和新 update ID 提交。Revision 衝突時先讀狀態，將修改合併到最新草稿。`read_evidence_ids` 只記已讀證據。完成語意判斷後才把草稿項目標記為 reviewed。

## 唯讀恢復

同一批 `step --response-format auto` 的證據有 `paging` 時，以管理式佇列為續讀入口。中斷後先從 `status --summary` 取得目前的佇列與 revision。

1. 把 `paging.paging_requests_file` 交給唯讀 `view --requests-file`。從 offset 0 讀取，`next_index` 只用於回傳它的同一份檔案。
2. `evidence_policy=received-pages/v1` 時，實讀後把回應中的 `paging_receipt` 物件原樣放入更新檔頂層 `paging_receipts` 陣列。可合併同一佇列中不重疊批次，合計最多 100 頁。`read_index` 每組保留 `repo/source/ref`，逐項核對 `reads` 的操作、路徑及 artifact，以 `content_id` 對到共用正文。禁止將待讀 ID 清單當作已讀證據。舊工作階段依回傳的 `paging_acknowledgements` 確認已讀頁面。更新回應遺失時以原 update ID 重送同一份更新檔。
3. 更新成功後，以回傳的最新續頁檔從 offset 0 接續。待讀數歸零即讀完該佇列。頁面確認記錄已讀進度，審查判斷填在草稿。

```powershell
python -X utf8 -B $script view --runtime-root $runtime --request-id $requestId --requests-file $pagingFile
python -X utf8 -B $script step --runtime-root $runtime --request-id $requestId --updates-file $updatesFile --response-format auto
```

確認前先檢查回應含有 `results`，保留完整收據。例如已將實讀的 JSON 回應存為 `$batch` 並準備好更新物件 `$update` 時，用 `$update['paging_receipts'] = @($batch.paging_receipt)`，再用 `ConvertTo-Json -Depth 100` 保存。收據只核對內容傳遞。仍須逐項判斷並引用固定證據。

沒有 `paging` 的 artifact 依回應的游標續讀。支援 `features.read_only_batch_view` 時，把最多 100 筆續讀放進同一 UTF-8 JSON 陣列，每筆保留自己的 `id`、pointer 與游標。

```json
[
  {"id":"diff-page","op":"view","artifact":"<artifact SHA-256>","pointer":"/operations","offset":0,"page_size":40},
  {"id":"source-window","op":"view","artifact":"<另一個 artifact SHA-256>","pointer":"/lines","offset":80,"page_size":80}
]
```

```powershell
python -X utf8 -B $script view --runtime-root $runtime --request-id $requestId --requests-file "<views.json>" --offset 0
```

回應為 `ReleaseReviewViewBatch/v1`，整體含換行不超過 24 KiB。`next_index` 是陣列中尚未回傳的第一筆，下次以同一檔案及該 `--offset` 續跑；比對 `requests_sha256` 確認清單未變。每筆 `result` 內的 `continue`、`fields_continue`、`next_page` 仍要各自讀完。Batch 的 `complete` 只代表清單已回傳，不代表頁面或語意審查完成。把剩餘 batch index 和各頁游標存入 progress 的 `unread_cursor`，同時保存已完成判斷；恢復時只讀待讀項目。舊 helper 繼續使用下方單頁命令。

```powershell
python -X utf8 -B $script status --summary --runtime-root $runtime --request-id $requestId
python -X utf8 -B $script view --runtime-root $runtime --request-id $requestId --artifact $artifact --pointer "/operations" --offset 0 --page-size 100
```

摘要的 `continue` 先從起點取得未回傳的第一頁。第一頁若另有大型欄位的 `continue`、`fields_continue` 或後續 `next_page`，分別讀取每個游標，直到涵蓋內容與所有兄弟項目。`view` 和 `status --summary` 是唯讀查詢，不跑 Git、不寫 artifact 或 manifest。舊 helper 沒宣告的功能不要使用；依 `capabilities.features` 逐項選用，新舊 helper 不相容時保留原 request 並回報具體欄位。

### 交付前的判斷

以 `check.next_action` 選下一步。`precheck_passed` 只代表結構檢查。依序處理中斷更新、未讀證據、草稿錯誤及剩餘判斷。`ready_for_finish=true` 時才執行完整驗證。已確認的 P1 仍要繼續查其餘範圍。

- `continue-reading` 時讀完可取得的頁面。修正錯誤參數並重試原請求，必要時從 `readable_offset` 或 `readable_cursor` 接續。中斷的固定工作清單可依 `status --summary` 的 `worklist_next_offset` 回到首筆未執行操作。自訂游標完成後用 `progress.unread_cursor=null` 清除。待讀頁數多、已有阻擋或想縮短回應都不構成受阻。
- 確實無法取得必要證據，將對應覆蓋標為 `not-reviewed` 並列出影響。尚有待讀頁或游標時，將本輪 `check` 的 `reading_key` 和實際情況一起寫入 `progress.read_obstruction`，例如 `{"reading_key":"<本輪摘要>","scope":"必要父版本與涉及路徑","reason":"缺少固定來源","attempt":"重讀原請求並核對來源後仍不可用"}`。重跑 `check`。仍有可讀頁時必須續讀。佇列或游標變動後重新核對原因，解除時將此欄設為 null。
- `publish-incomplete` 時依未完成範圍發布，保留已證實的阻擋與缺口。完整性以 `finish` 的發布收據為準。

## 修稿

支援 `saved_citations` 時，將 `{"id":"cite-service","op":"cite","read_id":"service-window","line_start":7,"line_end":8}` 放入下一輪 step 陣列。可直接使用回傳的 `evidence`，行號必須在已讀範圍內。省略兩端時引用該讀取的全部行段。核對 `diff_root_candidates` 和 `merge_parent_ids` 的實際關係，再說明因果。用 `repair_groups` 一次處理同類錯誤，依 `max_line_end`、`required_parent_ids` 及 JSON pointer 局部修稿。

從有實際行段的 `read-window` 或指定範圍的 `read` 結果取草稿的 `evidence`。使用完整 `ref` 和實際回傳的行號，可縮至支持判斷的最短行段。

```powershell
$citation = [ordered]@{
    repo = $readResult.repo
    source = $readResult.source
    ref = $readResult.ref
    path = $readResult.path
    line_start = $readResult.line_start
    line_end = $readResult.line_end
}
```

每批保存判斷前，確認變更覆蓋引用了要求的比較版本，結論引用對應的最終版本，跨 Repo 關係引用兩端的固定程式。無法證實的關係保留缺口和所缺證據。

`check.warnings` 中的 `baseline_relation` 和 `search_relation` 提醒你核對跨檔呼叫、改名、別名或等價移動。警告不會改變驗證結果。依實際程式判斷因果，勿為了消除警告而替換有效證據。若 `status --summary` 回傳 `draft_error`，修復原草稿的 JSON，再用相同 request 執行 `check`。

用同一個 `check` 的欄位錯誤、`expected_ref` 與 `diff_root_candidates` 合併修正。選差異起點前逐一核對引用與風險的因果關係。收到 `repair_stalled` 且可用證據未變時，保留該項待補證據及草稿，交代誰能提供什麼資料。取得新證據後從原 request 接續。其餘獨立項目可繼續審查。

## 發布結果分頁

支援 `features.published_outcome_paging` 時，大型發布結果的第一頁含 `outcome_paged=true`、總數與 `outcome_json_chunk`。從一個命令的第一頁開始，依序串接各頁已解碼的字串，不要加入換行。每次使用前一頁的 `next_outcome_cursor`。

~~~powershell
python -X utf8 -B $script status --summary --runtime-root $runtime --request-id $requestId --outcome-cursor $cursor
~~~

直到游標為 null，將串接結果解析為完整的 `ReleaseReviewOutcome/v1`。報告發布後即使暫存資料已清理，仍可從 `status --summary` 重新開始。不要混用不同命令的第一頁或跨 request 使用游標。
