# 上版審查情境

- **單庫盤點。** 帳務服務新增 `POST /v1/settlements`、`deploy/settlement.json` 及 `BillingDb.dbo.Settlement` migration。以入口 base 搜尋和最終註冊、設定檔、DDL 證據各列一項待確認。尚未有 caller 或 loader 仍照列。base 已有的狀態端點、純搬移的既有設定和測試目錄的 DDL 不屬新增項。若新設定的缺省行為會中斷必要流程，以實際觸發條件判 P1，現場設定值仍由人工確認。
- **跨庫契約。** 入口事件將 `amount` 改成 `total`，中繼 Repo 原樣轉送，結算 consumer 仍讀舊欄位。保存三份固定證據，沿入口差異列 P1。其他 Repo 以契約搜尋判斷相關性，找不到必要 consumer 版本時保留缺口。部署、ACL 或 broker ACK 未確認只影響環境核對，已知事件契約仍提醒。
- **既有行為與新觸發。** base 和最終版本的報價切換條件相同時排除。結算 caller 改傳 0 給原有除法函式時，對照 base 與最終呼叫列 P1。移除仍被呼叫的 `/quote` 時引用原路由、最終缺失及固定 consumer。
- **既有定義與新權限。** base 已有表但程式首次查詢時列 `first-use`。同一連線鍵改指新 DB 時列 `target-change`。表早已被讀取而本次新增寫入時列 `access-change` 並核對服務帳號。已有抽象事件契約、provider 未知時，提醒已知契約並保留限制。
