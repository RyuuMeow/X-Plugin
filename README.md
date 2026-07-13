# X Plugin

這是一個為 [CLI-Downloader](https://github.com/RyuuMeow/CLI-Downloader) 提供 X（前 Twitter）下載支援的插件。

## 支援的 URL 格式

本插件支援以下格式的 X 網址：

* **單篇貼文（Post）**：下載單一貼文中的所有圖片與影片。
  * `https://x.com/<username>/status/<post_id>`
  * `https://x.com/<username>/status/<post_id>/photo/1` 等附帶路徑亦會自動處理
* **使用者媒體頁面（Media Tab）**：以批次模式瀏覽並選取下載該使用者的所有媒體貼文。
  * `https://x.com/<username>/media`
* **使用者主頁（Profile）**：以批次模式瀏覽並選取下載該使用者的所有貼文（含圖片、影片、GIF）。
  * `https://x.com/<username>`
  * `https://x.com/<username>/` 及附帶查詢參數的網址亦會自動處理

> **注意**：使用者主頁 `/media` 與一般主頁 `/` 的差異在於前者僅列出含有媒體的貼文，後者列出所有貼文（含純文字）。

## 使用方式

### CLI 命令

```bash
# 下載單一貼文
download https://x.com/username/status/123456789

# 批次瀏覽使用者的所有媒體貼文
download https://x.com/username/media

# 批次瀏覽使用者的所有貼文
download https://x.com/username
```

### 互動式批次選取

當執行批次下載時，CLI-Downloader 會切換到 **Operation** 分頁，顯示：

* 可勾選的貼文列表（支援圖片／影片／GIF 預覽縮圖）
* 分頁導航（上一頁／下一頁）
* 操作按鈕：
  * **Select page** — 選取當前頁面全部貼文
  * **Select all** — 跨頁選取全部貼文
  * **Deselect all** — 取消全部選取
  * **Download selected** — 下載已選取的貼文

建議流程：先用 `download <url>` 取得列表，在 Operation 分頁勾選想要的貼文，再點擊 **Download selected** 開始下載。

## 認證（Browser Auth）

若要下載私人帳號的內容、或是需要登入才能查看的貼文，請在 CLI-Downloader 的互動式設定頁面設定：

1. 開啟 `Plugins / X / Auth / Session`
2. 點擊 `Login` 按鈕
3. 在彈出的隔離瀏覽器視窗中登入你的 X 帳號
4. 登入完成後，瀏覽器會自動關閉並保存工作階段

插件會自動驗證工作階段是否有效（檢查 `auth_token` 與 `ct0` cookie 是否存在）。

> **安全性**：插件不會保存或記錄你的密碼，僅使用瀏覽器提供的 session cookie。

## 模板變數（Template Variables）

在下載路徑模板中可使用以下變數：

| 變數 | 說明 |
|------|------|
| `{author_name}` | 貼文作者顯示名稱（若 API 未返回則使用 @username） |
| `{username}` | 貼文作者的 @username |
| `{post_id}` | 貼文 ID（雪花 ID） |
| `{title}` | 貼文文字內容（最多 100 字，超過自動截斷） |
| `{gallery_id}` | 圖庫 ID（等同於貼文 ID） |

**預設資料夾模板**：`{author_name}/{post_id}-{title}`

*多媒體貼文的單個檔案會自動加上 `_1`、`_2` 等後綴編號。*

## 常用模板範例

```
# 依作者分資料夾，檔名用 post_id
{author_name}/{post_id}

# 依使用者名稱分類
{username}/{post_id}-{title}

# 全部放在同一個資料夾
downloads/{post_id}_{author_name}
```

## 插件設定（Settings）

| 設定名稱 | 類型 | 預設值 | 說明 |
|----------|------|--------|------|
| `http.user_agent` | string | Chrome 131 UA | HTTP 請求使用的 User-Agent |
| `http.timeout_seconds` | number | `30.0`（1.0 ~ 120.0） | 請求超時秒數 |
| `api.user_media_query_id` | string | （空字串） | GraphQL UserMedia 查詢 ID。留空時自動從頁面 JS 發現 |
| `api.user_tweets_query_id` | string | （空字串） | GraphQL UserTweets 查詢 ID。留空時自動從頁面 JS 發現 |

> **關於 Query ID**：X 的 GraphQL API 使用動態 query ID（嵌入在主 JS bundle 中）。插件會在首次請求時自動下載並解析 main JS 以取得最新的 query ID。你也可以手動指定以節省請求。

## 下載策略

本插件使用 **Direct** 下載策略：

* **圖片**：自動轉換為原始畫質（`?name=orig`），支援 jpg / png / webp / gif 格式
* **影片與 GIF**：自動選擇最高位元率（bitrate）的 mp4 variant
* 所有資源請求均附帶 `Referer: https://x.com/` header，確保 CDN 允許存取

不支援 torrent 下載。

## 網路行為與速率限制

| 設定 | 值 |
|------|-----|
| 最大並行請求數 | 1 |
| 最小請求間隔 | 1.5 秒 |
| 可重試的 HTTP 狀態碼 | 429（Too Many Requests）、503（Service Unavailable） |
| 最大重試次數 | 4 |
| 最大退避時間 | 300 秒（5 分鐘） |

這些設定確保插件遵守 X 的速率限制，避免觸發暫時性封鎖。

## 已知限制

1. **API 時間線範圍限制**
   X 的 UserTweets GraphQL API 透過 cursor 分頁僅能返回一定範圍內的貼文。非常舊的貼文可能無法在批次列表中顯示。遇到此情況請使用單篇貼文 URL 直接下載。

2. **轉推（Retweets）過濾**
   批次列表自動排除轉推（retweets），因為 profile 的 `media_count` 不計入轉推。若需下載包含轉推的媒體，請使用單篇 URL 下載。

3. **Guest API 限制**
   未登入時，X API 僅返回少量推文。建議設定 Browser Auth 以取得完整內容。

4. **Query ID 變更**
   X 可能隨時更新其 JS bundle 中的 query ID。插件會在每次請求時自動發現最新的 query ID，但如果發現失敗（例如 JS bundle URL 變更），可在設定中手動指定 `api.user_tweets_query_id`。

5. **影片 URL 時效性**
   影片直接 URL（`video.twimg.com`）可能在一定時間後過期。請在下載清單建立後盡快執行下載。

## 疑難排解

### 批次頁面顯示 0 筆資料

* 確認已設定 Browser Auth（X 限制未登入存取）
* 檢查 `api.user_tweets_query_id` 設定是否正確
* 嘗試重新啟動 CLI-Downloader 以觸發 query ID 自動發現

### 部分貼文在批次列表中缺失

* 這通常是因為貼文太舊，超出 API cursor 可達範圍
* 解決方案：使用單篇貼文 URL 直接下載
  ```bash
  download https://x.com/<username>/status/<post_id>
  ```

### 下載失敗：post was not present in the page response

* X 的貼文頁面不包含服務端渲染資料
* 插件會自動降級使用 GraphQL API（TweetResultByRestId）解析
* 若仍失敗，請確認 query ID 已正確自動發現或手動設定

### 路徑模板變數空白

* `{author_name}` 在部分 API 回應中可能為空（X 不返回顯示名稱）
* 此時會使用 @username 作為 fallback
* 建議在模板中同時使用 `{author_name}` 與 `{username}` 作為備援

### 全選數量與顯示數量不一致

* 這是 X API 自身限制所導致：profile 顯示的總貼文數可能超過 API 實際可返回的數量
* 插件已自動以 API 實際返回數為準，確保分頁與全選數量一致

## 免責聲明（Disclaimer）

**本插件僅供學術研究、網路協定與程式設計技術之教學示範用途使用，不得
用於任何商業用途或違反目標網站服務條款、當地法規之行為。**

本插件為 [CLI-Downloader](https://github.com/RyuuMeow/CLI-Downloader) 之社群擴充元件，示範如何解析特定網站之公開
頁面結構與 API 回應，作為網路請求、資料解析與自動化技術之程式設計
參考範例，不具持續性服務屬性。

- **關於目標網站**：本插件僅為技術層面的介接工具，**對目標網站之
  營運主體、內容來源合法性、著作權歸屬、內容分級或其提供服務是否
  符合當地法規，不做任何調查、保證、背書或評論**。使用者應自行判斷
  並確認該網站及其內容來源之合法性，開發者不因插件支援特定網站而
  暗示或保證該網站之正當性。
- **關於付費／限制內容存取**：本插件不含任何繞過付費牆、破解驗證或
  規避存取控制之機制。若使用者選擇存取需登入或付費之內容，前提為
  使用者本身**已具備合法帳號權限**（如已登入、已訂閱、已付費），
  插件僅代為載入使用者**自行於官方網站登入**取得之 Session／Cookie，
  其存取範圍完全對應該帳號原有之權限，插件本身不擴大、不繞過任何
  平台既有的存取限制。
- 透過本插件存取或下載之任何內容，其著作權、授權與合法性歸屬於原
  網站或原著作權人，本插件與其開發者**不擁有、不主張、不轉移**任何
  相關權利，亦不對內容本身之真實性、合法性負責。**嚴禁將下載內容
  用於商業用途、公開散布、二次上傳或大量轉載。**
- 使用者應自行確認其使用行為符合目標網站服務條款（Terms of Service）
  及所在地區之相關法規。因使用本插件所生之任何後果——包括但不限於
  帳號限制／停權、著作權爭議、法律責任或其他任何損失——**概由使用者
  自行承擔**，與插件開發者、貢獻者無關。
- 本插件依現狀（AS IS）提供，不保證其功能正確性、完整性，亦不保證
  於目標網站政策或結構變更後仍可持續運作。

**若您無法確認目標網站之合法性、無法保證您的使用行為符合當地法規與
目標網站服務條款，請勿安裝或使用本插件。使用本插件即代表您已閱讀、
理解並同意上述所有條款。**

------

*本插件透過 X GraphQL API 取得資料，不依賴服務端渲染 HTML。所有 query ID 均自動從頁面 JS bundle 發現，無需手動更新。*
