# Group 功能鏈審查

比對入口 Repo 的 base/head。候選來自 Group 的直屬 Git 根，或 VS Code 宣告的 workspace roots。預設以每個候選擷取時已提交的 HEAD 建立固定證據，包含有效 detached HEAD。Supporting 取本機版本。缺少必要 Repo、HEAD 或物件時保留缺口。

由入口 base 與最終預覽的差異找出 API 呼叫／回應、事件 Topic／payload、共用契約及資料對應。依各候選的固定程式、別名或註冊處定向搜尋，再沿證實相關的 Repo 追查直接與間接上下游。核對處理結果、錯誤／重送路徑、授權與新舊相容性。刪除或改名時也查原消費端，循環用已訪問的 Repo／契約／路徑集合收斂。

確認[祖先分支無新增內容](review-rules.md#祖先分支無新增內容)的完整條件後，才可免追查。

Wiki／文件供導覽，證據取固定程式或部署來源。比對實際契約與替代名稱後，記錄 Repo 無關的依據。必要版本或對應缺失時依[缺口邊界](review-rules.md#靜態缺口與環境核對)填 `chain_gaps`。

請依[聯合上版與回滾](review-extensions.md)指定關聯 Repo 的現行與預計版本，並核對所有可達組合。未宣告聯合上版時沿用原本的 HEAD 審查。

## 草稿欄位

supporting_coverage 必須涵蓋 catalog 的每個 supporting Repo，恰一筆：

~~~json
{"repo":"repo-001","status":"reviewed","reason":"事件消費端已追查到結果與錯誤處理。","searches":["實際 supporting 搜尋的 search_id"],"evidence":[{"repo":"repo-001","source":"supporting","ref":"固定 SHA","path":"src/consumer.cs","line_start":10,"line_end":20}]}
~~~

status 為 reviewed、unrelated、not-reviewed。reviewed 須有內容證據；reviewed／unrelated 均須 supporting 全 Repo 搜尋紀錄，reason 說明語意判斷。版本未取得只能 not-reviewed，填具體原因並保留未完成。不能拿另一個 Repo 的同名檔案或入口 base 搜尋代替。

只有符合上述新政策完整條件時，另接受以下 `not-applicable`。初始骨架仍保留 `not-reviewed`，審查者確認後才更新；缺少 policy 的舊 context 不接受此狀態：

~~~json
{"repo":"repo-001","status":"not-applicable","reason":"全部固定版本已取得，入口比較分支已含於基礎版本且合併不新增內容，本次沒有需向此 Repo 延伸的變更。","searches":[],"evidence":[]}
~~~

functional_chain 每筆表示實際功能關係，編號 F-001 起，kind 為 api、event、contract、database、cache、other：

~~~json
{"id":"F-001","from_repo":"entry","to_repo":"repo-001","kind":"event","status":"reviewed","description":"入口發布 invoice.created，既有消費端讀取 amount。","diff_roots":["DIFF-001"],"diff_reason":"本次 producer 的事件欄位變更影響既有 consumer。","evidence":[{"repo":"entry","source":"merge-preview","ref":"預覽 tree SHA","path":"src/producer.cs","line_start":10,"line_end":15},{"repo":"repo-001","source":"supporting","ref":"固定 SHA","path":"src/consumer.cs","line_start":10,"line_end":20}]}
~~~

每條 reviewed 關係都須附兩端的固定證據。入口引用最終版本，關聯 Repo 各自引用 `supporting` 的計畫版本 SHA。`supporting-current` 可補充現況，也可用於分批部署核對。若缺少任一端的指定版本，這條關係無法證明連通。每個 related Repo 都須能沿已核對的關係連回入口，循環也一樣。未完成關係用 not-reviewed 加 reason，其他無法定位的缺口寫 chain_gaps。語意上仍需交代功能的起點、處理與結果，結構驗證不證明沒有漏掉關係。

新增資源的 baseline 仍是入口 base_sha 整個 Repo。其他服務曾使用相同資源不代表入口服務已有網路、帳號或操作權限；按實際服務身分核對，不能在 Group 內全域去重而遺漏權限。
