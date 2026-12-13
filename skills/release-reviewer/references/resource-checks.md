# 新增項與上版核對

逐項比對入口 base 全 Repo 與乾淨合併預覽。從變更的路由／服務註冊、設定與部署檔、SQL 或 ORM migration 找定義，沿套用順序、別名、載入、連線與資料對應查證。

| 正式新增項 | 識別與證據 | 上版核對 |
| --- | --- | --- |
| API | 已註冊的 HTTP method 與掛載後路徑，或公開服務的 operation。必要時帶服務名稱區別同一路徑 | 目標環境路由、版本、授權與呼叫契約 |
| 設定檔 | Repo 相對檔案路徑及新檔定義。正式設定檔尚無 loader 時仍列出，說明使用狀態 | 部署檔案、載入、預設行為與注入 |
| DB 表 | DB／schema／table 及 SQL／ORM 定義。新表尚無 caller 時仍列出 | 套用目標、migration 順序、相容性及服務帳號權限 |

新增定義用 `resource-definition`。依實際身分去重，排除等價搬移、既有項目、測試、範例及註解。既有設定的值改動或新增未使用的鍵，只有固定證據顯示新增讀取、部署 binding 或目標變更才形成提醒。路由改到新的對外地址時，核對新定義及舊呼叫端的影響。預覽未完成時記錄缺口，將 head 已知候選放限制。上版準備由環境核對結果判定。

## 其他新增使用

定義已存在、本次才有正式使用時列 `first-use`。沿載入、環境變數、client／adapter、ORM、SQL fragment、部署 manifest 或 IaC 證據，檢查 base 全庫。只命中定義或註解不證明既有使用。確認實際連線、資源及服務身分，再依 `target-change` 或 `access-change` 提醒改目標、操作或權限。同名不同 DB／schema 或服務身分分別查證，既有物件新用欄位時只列新增欄位。

## 外部類型與 provider 證據

用固定 client、adapter、factory 或部署來源識別 provider。只有抽象事件 API 而已知 Topic／payload 時，以 `other` 加 `identified` 保留契約提醒，未查 provider 記入限制。必要目標無法解析時保留已知識別、`unknown` 及缺口。

| 類型 | 查證與人工核對 |
| --- | --- |
| FTP | host、port、主動／被動模式、帳號、目錄與操作。核對防火牆、資料通道、認證及權限 |
| SFTP | host、port、服務身分、金鑰來源、目錄與操作。核對連線、主機金鑰及權限 |
| Redis | DB、key prefix／channel、命令、TTL 與序列化。核對 ACL、相容性及初始化 |
| Kafka | 固定 Kafka 證據、Topic、Producer／Consumer／Group、payload 與 offset。核對 Broker、ACL、重送及相容性 |
| 其他 | 實際目標、邏輯資源、操作與服務契約。核對網路、建立順序與存取權限 |

保留固定程式或部署定義中可公開的 host／IP、port、protocol、FTP 模式及目錄，使 Checklist 能連回目標。環境注入的未知實值以邏輯鍵指稱，待環境確認。省略密碼、token、私鑰與完整連線字串。

將階層式設定鍵填入 `config_changes` 的 `kind=config-key` 與 `name`，例如 `Authorization:Policies:Checkout`。同一鍵名會出現在依賴、Checklist 和相關缺口。名稱只填鍵，不附設定值或認證標頭。無法區分鍵名與憑證的內容仍會遮罩。

## 草稿欄位

每項新增定義或依賴填 `id`、`kind`、`name`、`introduction`、`description`、`baseline_reason`、`baseline_searches`、`recommendation`、`evidence`、`diff_roots`、`diff_reason`。引用入口最終版本的註冊、定義或使用，並保存入口 base 全庫搜尋 ID。逐筆對帳同一紀錄的 Repo、source、ref、query 和命中數。需要在正文引用時用該筆 ID，搜尋條件與命中內容留在 owned 紀錄。

| 欄位 | 類型及補充資訊 |
| --- | --- |
| `config_changes` | C-001 起。kind 為 config-key、environment-variable 或 config-file。填 `definition_status`（defined、missing-definition、external、unknown）及 `definition_evidence`，defined 必須引用最終定義 |
| `db_changes` | D-001 起。kind 為 connection、database、table、column、view、procedure。填 `connection` 及 `resolution`（identified、unknown） |
| `external_changes` | E-001 起。kind 為 ftp、sftp、redis、kafka、other。包含 `connection` 及 `resolution` |
| `api_changes` | A-001 起。kind 為 api，introduction 為 resource-definition。name 填 API 身分，例如 `POST /v1/settlements`。新 context 的骨架包含此欄與 api 覆蓋項 |

新審查沿 `api_changes` 骨架填新增 API 及 api 覆蓋。舊 context 續跑依原草稿欄位與七類覆蓋完成。未取得某類必要證據時保持對應覆蓋為 `not-reviewed`。helper 生成待確認 Checklist。人工完成核對才填核對人、日期及實際證據，不適用須附理由。[整合情境](review-examples.md)
