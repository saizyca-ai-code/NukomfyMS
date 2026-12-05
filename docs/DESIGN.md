# NukomfyMS 設計規格

| 項目 | 內容 |
|---|---|
| 版本 | v0.2（M1 規格草案） |
| 日期 | 2026-12-04 |
| 狀態 | 方向已定，細節待討論 |

---

## 1. 目標

[Nukomfy](https://github.com/francescolorussi/Nukomfy) 讓 TD 把 ComfyUI 工作流做成 Nuke gizmo，artist 在 comp 裡調幾個 knob 就能送到網路上的 ComfyUI 算圖、結果直接讀回 Nuke。它已經可用，但缺兩樣東西：

1. **任務排程**：現在是 artist 自己挑機器（或自動挑「第一台閒置的」），每台機器各排各的 ComfyUI 佇列，沒有中央佇列、優先權、失敗重試，也不會把一段影格分給多台機器。
2. **算圖機管理**：機器清單是每個人 Nuke 裡的設定檔，沒有心跳、失聯偵測、停用／排空、遠端管理 ComfyUI 程序。

NukomfyMS 保留 Nukomfy 的使用方式（Library、gizmo、共用資料夾、Read Output），加上一個中央 **Dispatcher** 與每台算圖機上的 **Worker**。

### 1.1 不做的事

- 不跟 ComfyFarm（另一個內部專案）掛鉤：不共用程式、不呼叫它的 API。Worker 與排程的設計**概念**參考 ComfyFarm（見 §7、§8 註記）。
- 不改變 Nukomfy 的檔案模型：輸入輸出仍走共用資料夾，Dispatcher 與 Worker 不搬檔案。

---

## 2. 決策紀錄

| # | 議題 | 決定 |
|---|---|---|
| N1 | 整合方式 | **Fork Nukomfy**，送出面板加一個「Farm」目標，送到 Dispatcher。不採「Dispatcher 假裝成一台 ComfyUI、Nuke 不改」：Render Manager 只看得到一台機器、混合作業系統時路徑轉換會錯、跟上游的 API 細節綁太緊 |
| N2 | 算圖機端 | **獨立的 Worker 程式**（不放進 Suite），做法照 ComfyFarm Worker：pull + lease、5 秒心跳、心跳回應帶指令、可管理 ComfyUI 程序（managed／attach）、錯誤分類與重試 |
| N3 | 影格分段 | **第一版就做**。只有標記為「可分段」的 workflow 才切；跨影格的模型（影片模型等）不可切 |
| N4 | Repo | 獨立 repo，與 ComfyFarm 分開 |
| N5 | 檔案 | 沿用 Nukomfy 的共用資料夾：Nuke 把上游算成序列放到共用的輸入快取，`NukomfyRead` 從共用路徑讀、`NukomfyWrite` 寫到共用路徑。**具體做法**：所有算圖機與合成師共用同一個網路共享磁碟（算圖機不接專案槽）；Nukomfy 的輸入快取路徑與輸出路徑範本都設在這個共享磁碟下，由管理者用 `settings_overrides` 鎖定。路徑一律用 **UNC**（`\\server\share\...`），不用磁碟代號（以服務或排程執行的 Worker／ComfyUI 看不到使用者的磁碟對應）；合成師若習慣用磁碟代號，以 Path Substitutions 轉成 UNC。執行 ComfyUI 的帳號要能寫入共享磁碟。最後寫進專案資料夾由合成師在自己的 Nuke 完成（Read Output 讀回後用 Write 輸出），專案槽的寫入紀錄就是該使用者。共享磁碟的清理見 Q11 |
| N6 | Prompt 轉換 | 仍在 Nuke 端把 UI 格式 workflow 轉成 API 格式（上游的 `ui_to_api`）；送到 Dispatcher 的是 API 格式 prompt + `extra_data` + `prompt_id`，Worker 原封不動送進 ComfyUI。這樣 Suite 的任務歷史、進度轉送、Nuke 的 Read Output 都照舊能用 |
| N7 | Dispatcher 技術堆疊（Q3） | Python 3.11+、**FastAPI**、Pydantic v2、**SQLAlchemy 2 + SQLite**（WAL 模式，lease 在 `BEGIN IMMEDIATE` 交易中挑選）。規模是幾十台算圖機、每台每 2～5 秒一次請求，SQLite 足夠，而且免架資料庫、好部署。SQL 寫成可攜的，日後要換 PostgreSQL 只換連線字串、lease 改用 `FOR UPDATE SKIP LOCKED` |
| N8 | 路徑轉換（Q2） | 算圖機**全部是 Windows**，第一版**不做跨作業系統的路徑轉換**。Nuke 送出 Farm 時以「目標系統 = Windows」套用上游既有的 Path Substitutions（Nuke 在 Linux／macOS 時才有作用）；Worker 註冊時回報作業系統，Dispatcher 只派給 Windows Worker。日後若加入其他系統，再改成「Nuke 為每種系統各產生一份 prompt、Dispatcher 依 Worker 系統挑選」 |
| N9 | 第一版排程範圍（Q7） | 基本：節點相容檢查、同一 task 在同一台失敗 2 次就排除該台、Worker 模式（active／draining／disabled）、作業系統相符。另外做**優先權**（0–100，預設 50）與 **Pool**（Worker 可屬於多個 pool，Job 可指定 pool）。Tags、模型親和性延後（親和性在 M3 分段之後再評估）。誰能設定優先權、Job 怎麼指定 pool，細化 API 時決定 |
| N10 | 身分驗證（Q4） | 目標是讓合成師馬上能用、環境是內網，第一版**合成師不登入**：照上游自動帶系統帳號（`core/identity.py`），只用於顯示與篩選「我的 job」，不做權限控管（跟上游一樣，誰都能取消）。**Worker** 用一組共用的 worker token（寫在 `worker.yaml`），防止裝錯或測試用的 Worker 連上正式 Dispatcher 領走 task。**管理操作**（排空、停用、重啟 ComfyUI、調整優先權）由 Dispatcher 統一一組管理密碼，取代上游每台各一組（與 Q5 相關）。日後要個人身分再加 users 表，送出流程不變 |
| N11 | 優先權（Q12） | **合成師送出時可以自己設定**（0–100，預設 50），由合成師之間自行協調；送出後誰都能改（Farm 佇列分頁，不需要管理密碼）。送出者名稱照上游 `core/identity.py` 取 Windows 登入帳號（`os.getlogin()`），公司電腦以 AD 管理，取得的就是 AD 帳號，job 可依此辨識是誰送的 |
| N12 | Pool（Q13） | **優先服務**：Worker 先做自己 pool 的工作（多個 pool 依順序），閒著時也做沒指定 pool 的工作；不做專屬保留 |
| N13 | Nuke 的即時狀態（Q14） | **輪詢**：Farm 佇列頁每 2～3 秒用 `GET /jobs?updated_since=` 取得有變動的 job，只用 Nuke 內建套件 |
| N14 | 每台的 slot（Q15） | **一個 Worker 程序管一個 ComfyUI**；多張顯卡的機器開多個 Worker（不同名稱與 port） |
| N15 | 遠端管理啟動參數 | 沒有 Docker 可用，為了不必逐台連進去改，ComfyUI 的啟動參數放在 Dispatcher，由管理者遠端修改（8.4）：**共用預設＋單台覆寫**，**只能改參數與環境變數**（Python 與 ComfyUI 的位置留在本機 `worker.yaml`）；Worker 在工作空檔重啟 ComfyUI 套用，啟動失敗退回上一組能用的。M1 就做（Worker 的設定檔格式依賴它），機器面板上的編輯畫面在 M4 |
| N16 | 直接送機器（Q1） | **保留**：送出面板的機器下拉選單多一個「Farm」，原本的機器照舊；管理者可用 `settings_overrides` 鎖定「只能送 Farm」。上游程式改動最少，Farm 有問題時也有退路 |
| N17 | Farm 佇列的顯示範圍 | **預設顯示全部人的 job**，可切換「只看我的」：看得到整個 Farm 在忙什麼、自己排第幾，方便合成師協調優先權（N11） |
| N18 | 重複送出與輸出覆寫檢查（Q10） | 沿用上游的判斷與對話框，只把資料來源換掉：「同一個 gizmo 還有沒有在跑的 job」改查 Dispatcher（我的、未結束的 job，比對 `metadata` 的 nk 檔與 node 名稱），「取消執行中的」改呼叫 Dispatcher；輸出覆寫檢查本來就是 Nuke 直接掃共享磁碟，不變。細節見 9.1 |
| N19 | Nuke 版本（Q8） | 以 **Nuke 16** 為主要測試版本（Python 3.11、PySide6），之後盡量讓合成師都用 16 以上。上游支援 14.1+，Nuke 端新程式仍避開 3.10 以上才有的語法（例如 `match`），維持與上游相同的相容範圍 |
| N20 | 分段細節（Q6） | **TD 設定、合成師送出時可改**：Add Workflow 標記「可分段」與預設段長（存 `metadata.json`，預設不可分段），送 Farm 時送出面板顯示段長，可改，設 0 就不切。**第一版不做前後重疊（handles）**，需要前後影格的模型標成不可分段。**多條序列輸入影格數不同時不切**，整段一個 task 並提示原因；單張輸入每段都帶同一張。本機紀錄**每段一筆**（同上游一個 prompt 一筆）。各段用同一組 seed。細節見 §6 |
| N21 | 算圖機管理介面的位置 | Render Manager 的 **Farm 分頁分成「Jobs」與「Render Nodes」兩個子分頁**：Farm 的東西集中一處，不動上游的機器清單。合成師也看得到算圖機狀態，管理操作才需要密碼 |
| N22 | Nuke 端的管理密碼 | **第一次做管理操作時詢問，記在記憶體到關 Nuke**，不寫進任何檔案（同上游每台機器管理密碼的做法）。密碼錯誤時清掉重問 |
| N23 | 逾時 | **第一版不做自動逾時**：卡住的 task 由人在 Farm 分頁取消或重試。§7 的 `timeout` 分類延後 |
| N24 | Suite 與 Dispatcher 重疊的管理功能（Q5） | **由 Dispatcher 統一管理**：Worker 管的機器上，Suite 的可用狀態、重啟、每台管理密碼停用，改在 Render Nodes 操作（排空／停用、重啟 ComfyUI）。直接送機器（N16）仍可用，只是那台的管理功能交給 Dispatcher。做法見 §9.4 |
| N26 | 啟動參數的編輯方式 | **照命令列寫**（跟 bat 裡 `main.py` 後面一樣），不用手寫 JSON：共用預設與單台各一個文字框，單台疊在共用之上、同一個選項以單台為準；單台可勾「不用共用預設」；`!--選項` 拿掉共用預設的單一項；環境變數一行一個 `NAME=VALUE`。只改 Nuke 的對話框，Dispatcher 的 `{args, env}` 格式不變。一個選項只能帶一個值（ComfyUI 少數可帶多個值的選項第一版不支援） |
| N27 | 新增 workflow 的節點資訊來源 | **有設定 Farm 時，Dispatcher 也是來源**（`/api/v1/object_info/{type}`，合併所有在線算圖機的節點），Settings > Machines 可以空著。Machines 清單有機器時兩邊都查 |
| N28 | Farm 與上游直送機制的整合 | **Farm 為主、上游直送退為進階用**：送出面板選 Farm 時，下方改顯示 Farm 算圖機的唯讀清單（名稱、狀態、正在算的 task、GPU、剩餘顯示記憶體、Pool；選了 Pool 只列那個 Pool 的機器），選 Specific machine 才顯示上游的機器表格；Settings > Machines 沒有機器時，送出面板不顯示 Specific machine，Render Manager 視窗隱藏上游的 Render Manager 分頁、預設打開 Farm（之後加了機器就再顯示）；Settings > Machines 加一行說明 Farm 的算圖機在哪裡看。「Farm 裡指定某一台」另外排 |
| N25 | 安裝用的版本放 `dist/` | 使用者要裝到算圖機與合成師電腦的版本，由 `tools/build_dist.py` 從 repo 組出 `dist/`（不進 git），一眼看得出哪份是正式要用的。上游原始碼只留在 `main` 的第一個 commit 比對用，不另外放副本 |

---

## 3. 架構

```
Nuke（nuke/Nukomfy，fork）
  │  送出 Job（API prompt × N 段）、查詢佇列、管理機器
  ▼
Dispatcher（dispatcher/，新）── 佇列、排程、Worker 登錄、心跳、指令
  ▲  register / heartbeat / lease / 回報
  │
Worker（worker/，新）── 每台算圖機一個
  │  POST /prompt、WebSocket 進度、管理 ComfyUI 程序
  ▼
ComfyUI + comfyui_suite（fork）── NukomfyRead／NukomfyWrite 讀寫共用資料夾
```

| 資料夾 | 內容 |
|---|---|
| `nuke/Nukomfy/` | Nuke 外掛（fork）。安裝：把 `nuke/` 加進 `NUKE_PATH`，`menu.py` 寫 `import Nukomfy` |
| `comfyui_suite/` | ComfyUI 外掛（fork）。裝在每台算圖機的 ComfyUI `custom_nodes/` |
| `dispatcher/` | 中央排程服務（新） |
| `worker/` | 算圖機上的 Worker（新） |
| `docs/` | 設計文件、上游手冊 |

---

## 4. 上游現況（研究紀錄）

路徑相對於 `nuke/Nukomfy/`（N）與 `comfyui_suite/`（S）。

### 4.1 送出流程

- Gizmo 的 Render 按鈕（`gizmos/gizmo_builder.py` `_add_submit_read_row`）開啟 `gui/submit_panel.py` 的 `SubmitPanel`（約 3.1k 行，整條流程都在這個 QDialog 裡，沒有 service 層）。
- Gizmo 不內嵌 workflow，只在隱藏 knob 存 base64 JSON（`workflows/_payload.py`）與 Library 的 workflow id／hash。
- `_on_submit`：在 Library 找 `workflow.json`、比對 hash；`client/machines.check_machine` 查目標機器（`/api/system_stats` + Suite 的 `/nukomfy/manager/ping`）；`_preflight_workflow_nodes` 用目標機器的 `/object_info` 檢查缺少的節點。
- `_submit_to`（`submit_panel.py:2054`）：影格範圍檢查、同一機器佇列上的重複送出檢查（看 `/api/queue` 的 `extra_data`）、輸出覆寫確認（`utils/fs_safe`）、寫輸入快取（`data/input_cache_writer.write_input_cache`：Nuke 本機 `executeMultiple` 算上游，用 `write_templates/*.nk` 寫到共用資料夾，逐格 hash 重用）。
- `_run_submit_pipeline`（`submit_panel.py:2357`）：載入 UI 格式 workflow → `ui_to_api`（`workflows/workflow_converter.py:581`，**需要目標機器的 `/object_info`**）→ 套 knob 值 → `inject_input_paths`（`:2248`，設定 `NukomfyRead` 的路徑與 `first_frame`／`last_frame`）→ 每個 batch 迭代 `apply_seed_control`、`inject_output_params`（`:2282`，設定 `NukomfyWrite` 的 `file_path`、`frame_start`）。輸入輸出路徑都經過 `client/path_substitution.substitute_path(path, machine)`，**依目標機器的作業系統**轉換。
- 組 `extra_data`（`nfy_*`：job_id、送出者、機器、nk 檔、node、輸出路徑、範圍、seed、workflow 資訊…），在 client 端產生 `prompt_id`（uuid4），`client/comfy_api.post_prompt`（`comfy_api.py:274`）送 `POST /api/prompt`，`data/db.record_submit` 記進本機 SQLite（`~/.nuke/nukomfy_history.db`）。
- 挑機器：使用者在面板選；或 `_try_auto_select`（`submit_panel.py:1308`）挑清單中第一台閒置的。這是唯一的「排程」。
- 讀回結果：`gizmos/gizmo_actions.read_outputs` 依 gizmo knob 重建輸出路徑、掃磁碟建立 Read node，不經過伺服器。

### 4.2 機器與管理

- `client/machines.py`：`Machine(id, name, url, enabled, locked, hidden_url)`，存在 `~/.nuke/nukomfy_machines.json`；管理者可用 `settings_overrides/nukomfy_machines.json` 鎖定全域清單。
- 「Nukomfy Manager」是 Suite 自己的 `/nukomfy/*` API 加 ComfyUI 側欄，不是 ComfyUI-Manager。`client/manager_client.py` 包裝這些 API。
- 可用狀態（availability）是 Suite 裡的合作式旗標，只有 Nuke UI 會遵守。重啟：`/nukomfy/admin/reboot`（S `server/reboot.py`）。管理密碼：每台機器各自一組（S `server/auth.py`，N `gui/_admin_gate.py`）。

### 4.3 Render Manager

- `gui/render_queue_panel.py`（約 3.5k 行）：`gui/workers.UnifiedFetchWorker` 輪詢每台啟用的機器（`/api/queue`、`/api/jobs`、`/nukomfy/progress`、`/nukomfy/jobs/history`），合併到以機器 URL 為 key 的 `gui/_render_data_store.RenderDataStore`。即時進度：`client/ws_client.ProgressMonitor` 每台一條 WebSocket，聽 Suite 的 `nukomfy.progress`／`nukomfy.lifecycle`。
- My Jobs（`render_queue_myjobs.py`）來自本機 SQLite；Abort 走 `/nukomfy/abort`，Remove 走 `POST /api/queue {delete}`。
- 伺服器端歷史：S `server/job_history_db.py`，只追蹤帶 `nfy_job_id` 的 prompt。

### 4.4 Suite 的 HTTP API（S `server/routes.py`）

- 不需驗證：`GET /nukomfy/manager/ping`、`GET /nukomfy/availability`、`GET /nukomfy/progress`。
- 管理密碼：`set_password`、`auth`、`reboot`、`force_abort`、`force_remove`、`availability/set`、`integrity/restore`、`rate_limit_status`。
- 一般：`POST /nukomfy/abort`；歷史：`/nukomfy/jobs/history[...]`、`/nukomfy/history/{nfy_job_id}`、`/nukomfy/activity/*`。
- Nuke 另外直接用 ComfyUI 原生 API：`/api/prompt`、`/api/queue`、`/api/jobs`、`/api/system_stats`、`/object_info`、`/ws`。
- 節點：`NukomfyRead`、`NukomfyWrite`、`NukomfyOCIOColorSpace`、`NukomfyMultiLayerPack`／`Unpack`（需要 OpenImageIO ≥ 3.1.10、fileseq）。

### 4.5 可以下手的地方

- HTTP 幾乎都集中在 `client/comfy_api.py` 與 `client/manager_client.py`（以 `base_url` 為參數的函式）。零星直接呼叫：`machines.check_machine`、`workflow_converter.fetch_object_info`、`client/system_capture.py`、`gui/add_workflow_parser.py`、`client/ws_client.py`。
- 困難處：沒有後端介面；`machine.url` 散在 GUI 各處（`render_queue_panel` 約 78 處、`_render_data_store` 45、`submit_panel` 29）；送出流程假設「送出前就知道目標機器」（`object_info`、路徑轉換、重複送出檢查都依賴它）。

---

## 5. 送出到 Farm（草案）

1. 送出面板多一個目標「Farm」（與現有機器並列）。選 Farm 時顯示 Farm 專屬設定：分段（§6）、優先權（待決定是否開放）。
2. `object_info` 改向 Dispatcher 取得（Worker 註冊時回報的 inventory，見 §8），用來做 `ui_to_api` 與缺節點檢查。前提是各台算圖機的 custom node 與模型一致；Dispatcher 只把 task 派給具備所需節點類別的 Worker。
3. 依分段設定產生 N 份 API prompt（每段一個 `prompt_id`），每份各自套 `inject_input_paths`／`inject_output_params`／`apply_seed_control`，`extra_data` 加上 farm job／task 資訊。
4. `POST` 到 Dispatcher 建立一個 Job（含 N 個 Task），本機 SQLite 記下 job 與各 task 的 `prompt_id`。
5. Task 被 Worker 領走、送進某台 ComfyUI 之後，就是那台機器上一個正常的 Nukomfy prompt：Suite 的歷史、進度、Render Manager 的機器視圖都照舊能用。

**路徑轉換**：見 N8，第一版算圖機全是 Windows，Farm 送出一律以 Windows 為目標系統。

---

## 6. 影格分段（決策見 N3、N20）

- **誰設定**：TD 在 Add Workflow 標記 `farm.chunkable`（bool，預設 false）與 `farm.chunk_size`（預設段長，例如 10），存進 `metadata.json`。gizmo 建立時帶進來；送 Farm 時送出面板顯示「Chunk size」，合成師可改，0 = 不切。送到指定機器時不分段。
- **可以分段的條件**（送出時檢查，不符合就整段一個 task，並在送出面板說明原因）：workflow 標成可分段；所有輸出都是序列（上游 io_mode 不是 Single），所以 Batch 一定是 1（上游本來就規定有序列輸出時不能 batch，分段與 batch 不會同時出現）；所有序列輸入的影格數相同。單張輸入每段帶同一張。
- **假設**：輸出第 i 格對應輸入第 i 格（逐格處理的模型）。不符合的模型（影片模型、插格、需要前後影格的）由 TD 標成不可分段。
- **第 k 段**（段長 n，從 0 起）：每條序列輸入的 `NukomfyRead` `first_frame`／`last_frame` = 該輸入的起始格 + k·n 起算 n 格（最後一段可能較短）；每個 `NukomfyWrite` 的 `frame_start` = 該輸出的起始格 + k·n。各段寫到同一個輸出資料夾，合起來是一條完整序列，Read Outputs 照舊讀整個資料夾。
- **不做前後重疊（handles）**。
- **seed**：各段用同一組（上游 seed control 只依 batch 推進，分段不推進）。
- **送出**：一次送出 = 一個 Farm job，每段一個 task（各自的 `prompt_id`、`nfy_job_id`，`frame_first`／`frame_last` 是該段的輸入範圍）。輸入快取照上游整段先寫完再送出。
- **本機紀錄**：每段一筆（同上游一個 prompt 一筆），`nfy_output_ranges` 記該段的輸出範圍。
- **Farm 佇列**：task 列顯示「Frames a–b」取代「Batch n」。Job 狀態由各 task 彙整；單段失敗只重試那一段（Dispatcher 已支援）。
- **重複送出檢查**（N18）不變：以 job 為單位。

### 6.1 M3 實作紀錄（2026-12-04）

- **程式位置**：純邏輯 `nuke/Nukomfy/farm/chunks.py`（讀設定、`plan` 決定怎麼切與不切的原因、`apply` 套到 prompt、本機紀錄的範圍）；送出面板的 Chunk 欄與預估段數在 `gui/farm_submit.py`；Add Workflow 的 Farm 區塊在 `gui/farm_workflow.py`。上游 `submit_panel.py` 的 batch 迴圈改走 `(batch_idx, chunk)`，`add_workflow.py` 只接線。
- **設定來源**：送出時依 gizmo 的 workflow UUID 找到 Library 裡的 `metadata.json` 讀 `farm`，不存在 gizmo 上，所以 TD 改了設定，既有的 gizmo 下次送出就生效。
- **送出面板**：Target 列在 workflow 可分段時多「Chunk」欄（預設 = TD 的段長，`Off` = 不切）與說明：「N chunks」或不切的原因（例如輸出是單張、序列輸入影格數不同），每 0.7 秒依面板目前的影格範圍更新。
- **Dispatcher 不用改**：task 本來就有 `frame_first`／`frame_last`，Farm 分頁的 task 列有範圍時顯示「Frames a-b」。

---

## 7. Dispatcher（草案）

職責：Job／Task 佇列、排程、Worker 登錄與心跳、管理指令、給 Nuke 的查詢與即時狀態。

- **資料模型**：Job 1:n Task。Task 狀態參考 ComfyFarm：`queued → assigned → running → completed`，另有 `failed`、`canceled`、`suspended`；沒有上傳階段。
- **排程**（參考 ComfyFarm 的 lease 設計）：Worker 有空 slot 時 `lease`，Dispatcher 在交易中挑第一個符合條件的 task（節點相容、未被排除、Worker 為 active），lease 60 秒，心跳延長，過期收回重排。排序：pool 順序 → 優先權 → 排隊先後（範圍見 N9）。
- **錯誤分類與重試**（參考 ComfyFarm）：`oom` 釋放記憶體後換台重試、`missing_node`／`missing_model` 標記不相容換台、`worker_lost`／`comfy_crash` 重排、同一 task 在同一台失敗 2 次就排除該台、`preempted`（管理者強制中斷）重排且不算次數。
- **API**：見 7.4（Nuke）、7.5（管理）、8.2（Worker）。
- 技術堆疊與資料庫見 N7；身分驗證見 N10。

> 參考：ComfyFarm 設計文件的 §8（Job 生命週期、錯誤分類）、§9（排程、lease）、§10（Worker Agent）。路徑由交接說明提供，不寫進這個公開 repo。

### 7.1 資料表（SQLite）

id 一律是 uuid 字串，時間是 UTC ISO 8601 字串，`json` 欄位存 JSON 文字。

**jobs**
| 欄位 | 說明 |
|---|---|
| `id` | Dispatcher 產生 |
| `nfy_job_id` | Nuke 端的 job id（上游 `extra_data.nfy_job_id`），**unique**，同時當作防重複送出的 key：網路重試送同一個 id 直接回傳既有的 job |
| `name` | 顯示用（例如 `<nk 檔>/<gizmo 名稱>`） |
| `submitted_by`、`submitter_host` | Nuke 自動帶的系統帳號與主機名稱（N10） |
| `status` | 由 task 彙整，見 7.3 |
| `priority` | 0–100，預設 50；合成師送出時可設定（N11） |
| `pool_ids` | json，空陣列 = 不限 |
| `frame_first`、`frame_last` | 整個 job 的範圍，顯示用 |
| `metadata` | json：nk 檔、node、workflow id／名稱、輸出路徑等，給佇列頁面顯示，Dispatcher 不解讀 |
| `created_at`、`started_at`、`finished_at`、`updated_at` | `updated_at` 供 Nuke 增量查詢 |

**tasks**（一段影格一個；不分段的 job 只有一個）
| 欄位 | 說明 |
|---|---|
| `id`、`job_id`、`index` | `index` 從 0 起 |
| `prompt_id` | Nuke 產生，**unique**。重試沿用同一個（Suite 歷史、Nuke 的 Render Manager 都以它對應） |
| `prompt`、`extra_data` | json，原封不動轉給 ComfyUI（N6） |
| `required_nodes` | json，送出時從 `prompt` 的 `class_type` 取出，排程比對用 |
| `frame_first`、`frame_last` | 這一段的範圍 |
| `status` | 見 7.3 |
| `priority`、`pool_ids`、`queued_at` | 從 job 複製，排程查詢不用 join |
| `attempt_count`、`max_attempts` | 預設最多 3 次 |
| `excluded_worker_ids` | json |
| `lease_worker_id`、`lease_expires_at` | 目前持有者 |
| `cancel_requested_at` | 執行中取消時標記 |
| `progress`、`current_node` | 0–1，心跳更新 |
| `error` | json：`{code, message, detail}` |
| `started_at`、`finished_at`、`updated_at` | |

**task_attempts**：`id`、`task_id`、`worker_id`、`status`、`error_code`、`error_message`、`error_detail`、`started_at`、`finished_at`。

**workers**
| 欄位 | 說明 |
|---|---|
| `id`、`name` | `name` unique，取自 `worker.yaml`，預設 hostname（N10：token 是共用的，以名稱識別） |
| `status` | `online`／`offline`，由心跳決定 |
| `mode` | `active`／`draining`／`disabled`，管理者設定 |
| `os`、`agent_version`、`comfyui_version` | |
| `comfyui_mode` | `managed`／`attach` |
| `comfyui_state` | `starting`、`running`、`stopping`、`stopped`、`unreachable` |
| `comfyui_desired` | `running`／`stopped`，管理者設定 |
| `comfyui_url` | 合成師的 Nuke 連得到的 ComfyUI 網址（`worker.yaml` 的 `public_url`），Render Manager 從 task 連到機器視圖用 |
| `gpus` | json：`[{index, name, vram_total_mb, vram_free_mb, util}]` |
| `node_types` | json：節點類別清單 |
| `object_info_hash` | 指向 `object_info_blobs` |
| `pending_commands` | json，下一次心跳送出 |
| `last_heartbeat_at`、`registered_at` | |

**object_info_blobs**：`hash`、`content`（gzip 後的 `/object_info`，幾 MB）。各台內容相同時只存一份。

**pools**：`id`、`name`（unique）、`description`。**worker_pools**：`worker_id`、`pool_id`、`position`（小的優先）。

**settings**：key／value，放可以從管理介面改的設定。管理密碼與 worker token 放在 Dispatcher 設定檔（只存 hash），不放資料庫。

### 7.2 排程

- **Lease**：在 `BEGIN IMMEDIATE` 交易中，依「pool 順序 → 優先權（大的先）→ `queued_at`」掃 `queued` 的 task，第一個符合條件的指派給這台：
  - Worker `mode = active`、`comfyui_state = running`、`comfyui_desired = running`
  - `required_nodes` ⊆ Worker 的 `node_types`
  - Worker 不在 `excluded_worker_ids`
  - Pool：task 的 `pool_ids` 為空，或 Worker 至少屬於其中一個
  - 作業系統是 Windows（N8）
- **Pool 順序**（同 ComfyFarm）：Worker 先接排在它第一個 pool 的工作，再第二個，**沒指定 pool 的工作最後**。所以 pool 是「優先服務」，不是「專屬保留」（N12）。
- Lease 60 秒，每次心跳延長；背景程序每 10 秒收回過期的 lease，task 以 `worker_lost` 重新排隊。超過 30 秒沒有心跳的 Worker 標成 `offline`。
- 同一 task 在同一台失敗 2 次，該台加入 `excluded_worker_ids`；所有可用的 Worker 都被排除時 task 直接失敗。
- 送出時如果目前沒有任何相容的 Worker，job 仍照常排隊，建立 job 的回應附上警告。

### 7.3 狀態

**Task**：`queued → assigned → running → completed`，另有 `failed`、`canceled`、`suspended`。

| 轉換 | 時機 |
|---|---|
| `queued → assigned` | Worker lease 到 |
| `assigned → running` | Worker 回報 ComfyUI 已接受（`POST /prompt` 成功） |
| `assigned/running → queued` | 可重試的錯誤、lease 過期 |
| `running → completed／failed` | Worker 回報完成／不可重試的錯誤或次數用完 |
| `queued/suspended → canceled` | 取消，直接生效 |
| `assigned/running → canceled` | 取消時先標 `cancel_requested_at`，下一次心跳回應帶 `cancel`，Worker 中斷 ComfyUI 後回報 |
| `queued ↔ suspended` | 暫停／恢復 |

**Job**（由 task 彙整，依序判斷）：有 `running`／`assigned` → `running`；全部 `completed` → `completed`；還有 `queued` → `queued`；全部是 `suspended` → `suspended`；有 `failed` → `failed`；其餘 → `canceled`。只有部分 task 失敗時，job 是 `failed`，但其他段的結果仍然有效，可以只重試失敗的段。

**錯誤分類**：照 §7 開頭的清單。M1 先做 `worker_lost`、`comfy_crash`、`internal`（一般錯誤，依次數重試）；其餘分類在 M4。

### 7.4 Nuke 用的 API（`/api/v1`，不需驗證）

| 方法 | 路徑 | 說明 |
|---|---|---|
| GET | `/object_info` | 給 `ui_to_api` 與缺節點檢查用：所有 online Worker 的 `object_info` 合併（取最近註冊的一份為底，再補上其他台才有的節點）。每個節點的 `input` 各區段照 `input_order` 排序回傳：上游 `ui_to_api` 照這個排列順序對應 widget 值，順序錯了值會放錯欄位 |
| POST | `/jobs` | 建立 job：`{nfy_job_id, name, submitted_by, submitter_host, priority, pool_ids, metadata, tasks: [{prompt_id, prompt, extra_data, frame_first, frame_last}]}`。新建回 201，`nfy_job_id` 已存在回 200 與既有的 job；附 `warnings`（例如沒有相容的 Worker） |
| GET | `/jobs` | 列表，篩選 `submitted_by`、`status`；`updated_since` 只回傳之後有變動的（Nuke 輪詢用） |
| GET | `/jobs/{id}` | 含所有 task（不含 `prompt` 本體，太大；要看用 `/tasks/{id}`） |
| POST | `/jobs/{id}/cancel`、`/retry`、`/suspend`、`/resume` | `retry` 只重排 `failed`／`canceled` 的 task |
| POST | `/jobs/{id}/priority` | `{priority}`，誰都能改（N11），同步到這個 job 的所有 task |
| GET | `/tasks/{id}` | 含 `prompt`、attempts、目前在哪台（含 `comfyui_url`） |
| POST | `/tasks/{id}/cancel`、`/retry` | 單段操作 |
| GET | `/workers` | Worker 清單與狀態（機器面板用） |
| GET | `/pools` | pool 清單（送出面板選 pool 用） |
| GET | `/ping` | 連線測試與 Farm 概況：`workers_online`、`workers_idle`、`tasks_queued`、`tasks_running`（送出面板顯示用） |
| GET | `/object_info/{type}` | 同 ComfyUI 格式的單一節點（上游 `fetch_object_info` 的備援路徑） |
| GET | `/tasks?prompt_ids=a,b` | 依 `prompt_id` 查 task（最多 200 個）：Nuke 同步本機紀錄、判斷輸入快取是否還在用 |

即時狀態：Nuke 每 2～3 秒用 `updated_since` 輪詢（N13）。

### 7.5 管理 API（`/api/v1/admin`，帶管理密碼）

Header `X-NMS-Admin-Password`。錯誤次數過多時依 IP 暫時封鎖（同上游 Suite 的做法）。

| 方法 | 路徑 | 說明 |
|---|---|---|
| POST | `/workers/{id}/mode` | `{mode: active｜draining｜disabled}` |
| POST | `/workers/{id}/comfyui` | `{action: start｜stop｜restart｜free, force}`；`start`／`stop`／`restart` 只限 managed，attach 回 409 |
| DELETE | `/workers/{id}` | 移除已離線的 Worker |
| PUT | `/workers/{id}/pools` | `{pool_ids: [...]}`，順序即優先順序 |
| POST／PATCH／DELETE | `/pools[/{id}]` | 管理 pool |
| | `/launch_config/...` | ComfyUI 啟動參數，見 8.4 |

---

## 8. Worker（草案）

做法照 ComfyFarm Worker，去掉檔案上傳下載：

1. 啟動：`managed` 模式先啟動 ComfyUI（一律加 `--disable-assets`），`attach` 模式連既有的 ComfyUI；等 `/system_stats` 有回應。
2. 收集 inventory：`/object_info`（節點類別）、模型清單、`/system_stats`（作業系統、GPU、VRAM）→ `register`。
3. 每 5 秒 `heartbeat`：ComfyUI 狀態、GPU 使用率、執行中 task 的進度；回應帶指令（`cancel`、`drain`、`restart_comfyui`、`stop_comfyui`、`free_memory`、`refresh_inventory`）。
4. 有空 slot 就 `lease`；拿到 task 後連 ComfyUI WebSocket，`POST /prompt`（帶 Nuke 產生的 `prompt_id` 與 `extra_data`），聽 `progress`／`executing`／`execution_error`／`execution_success`，回報進度與結果。
5. ComfyUI 掛掉或連續健康檢查失敗就重啟，執行中的 task 回報 `comfy_crash`。

- 用 ComfyUI 的 `python_embeded` 執行，只依賴 aiohttp、pyyaml。連 Dispatcher 與 ComfyUI 一律不走系統 proxy。
- 設定檔 `worker.yaml` 只放本機才知道的東西（Dispatcher URL、token、名稱、Python 與 ComfyUI 的位置）；ComfyUI 的啟動參數由 Dispatcher 遠端管理（N15、8.4）。
- 程式結構參考 ComfyFarm Worker（agent／comfy／process／task 分模組），去掉檔案上傳下載、多 slot、已載入模型推算。
- 算圖機仍要裝 `comfyui_suite`（提供 `NukomfyRead`／`NukomfyWrite`、進度轉送、任務歷史）。
- 一個 Worker 程序管一個 ComfyUI（一個 slot）；目前算圖機都是單張顯卡（N14）。

### 8.1 設定檔（`worker.yaml`）

```yaml
dispatcher_url: http://dispatcher.example.local:8700
worker_token: xxxxxxxx          # 也可用環境變數 NMS_WORKER_TOKEN
name: render-01                 # 省略時用 hostname
comfyui:
  mode: managed                 # managed：Worker 啟動與重啟；attach：連已在執行的 ComfyUI
  # managed 模式：執行檔與位置固定在本機，遠端改不到（N15）。相對路徑以這個檔案所在資料夾為準
  python: ../python_embeded/python.exe
  main: ../ComfyUI/main.py
  # attach 模式才需要：
  # url: http://127.0.0.1:8188
  # 合成師的 Nuke 連得到的位址；省略時用 http://<hostname>:<port>
  # public_url: http://render-01.example.local:8188
```

ComfyUI 的 port 與其他參數不寫在這裡，由 Dispatcher 下發（8.4）。

### 8.2 Worker API（`/worker/v1`，`Authorization: Bearer <worker token>`）

| 方法 | 路徑 | 說明 |
|---|---|---|
| POST | `/register` | `{name, os, agent_version, comfyui_version, comfyui_mode, comfyui_url, gpus, node_types, object_info_hash}` → `{worker_id, object_info_needed}`。同名 Worker 之前持有的 task 以 `worker_lost` 重新排隊（Worker 重啟） |
| PUT | `/object_info/{hash}` | `object_info_needed` 為 true 時上傳（gzip）。Worker 保留 ComfyUI 回傳的 key 順序，不排序 |
| POST | `/inventory` | 只更新 `node_types`／`object_info_hash`（ComfyUI 重啟或收到 `refresh_inventory` 後），執行中的 task 不受影響 |
| POST | `/heartbeat` | `{comfyui_state, gpus, launch_version, launch_error, task: {task_id, attempt_id, progress, current_node} 或 null}` → `{comfyui_desired, mode, launch_version, commands: [...]}`。延長持有中 task 的 lease |
| GET | `/launch_config` | 這台合併後的啟動參數（8.4），附 `version` |
| POST | `/lease` | 沒有可做的 task 回 204；有則回 `{task_id, attempt_id, prompt_id, prompt, extra_data}` |
| POST | `/tasks/{id}/started` | ComfyUI 已接受 prompt → task 變 `running` |
| POST | `/tasks/{id}/complete` | |
| POST | `/tasks/{id}/fail` | `{error_code, message, detail}` |

- 心跳回應的 `commands`：`cancel`（帶 task_id）、`restart_comfyui`、`stop_comfyui`、`free_memory`、`refresh_inventory`。
- Worker 回報的 task 如果已經不是它持有的（lease 過期後被收回、已取消），Dispatcher 回 409，Worker 要中斷 ComfyUI 上的這個 prompt：避免同一段被兩台同時算、寫同一批輸出檔。

### 8.3 執行一個 Task

1. `lease` 拿到 task。
2. 連 ComfyUI WebSocket（`clientId` = attempt_id），`POST /prompt {prompt, prompt_id, extra_data, client_id}`。ComfyUI 回驗證錯誤 → `fail`（M4 再細分 `missing_node`／`missing_model`）。成功 → `started`。
3. 聽 `executing`／`progress` 換算進度（算法同 ComfyFarm：已完成節點數加目前節點的進度，除以需執行的節點數），跟心跳一起送。
4. `execution_success` → `complete`；`execution_error` → `fail`；`execution_interrupted` 而且是因為取消 → 回報取消。
5. 輸出由 `NukomfyWrite` 直接寫到共享磁碟（N5），Worker 不處理檔案。
6. 沒拿到 task 就等 2 秒再 `lease`。

### 8.4 遠端管理啟動參數（N15）

沒有 Docker 等部署工具，改參數要逐台連進去改很麻煩，所以 ComfyUI 的啟動參數放在 Dispatcher，由管理者遠端修改。

- **兩層**：一份**共用預設**（全部算圖機）＋**單台覆寫**。兩者都是：
  - `args`：ComfyUI 參數，以選項為 key：`{"--port": "8188", "--output-directory": "\\\\server\\share\\out", "--disable-xformers": true}`。值為 `true` 表示不帶值的旗標；單台覆寫設成 `null` 表示拿掉共用預設的那一項。
  - `env`：環境變數，合併規則同上。
- **能改的範圍**：只有參數與環境變數。Python 執行檔與 `main.py` 的位置在本機 `worker.yaml`，遠端改不到，管理密碼外洩也不能拿來在算圖機上執行任意程式。選項名稱必須以 `--` 開頭。
- **Worker 一律加上**：`--listen`（讓合成師的 Nuke 連得到）、`--disable-auto-launch`、`--disable-assets`，不能被拿掉。`--port` 沒設定時用 8188。
- **套用**：每次修改，該台的 `launch_version` 加一。心跳回應的 `launch_version` 跟 Worker 目前的不同時，Worker 用 `GET /launch_config` 取得新參數，**等手上的 task 做完、不再 lease 新的**，再重啟 ComfyUI。管理者可以選「立刻套用」：執行中的 task 以 `preempted` 重新排隊。
- **失敗時退回**：新參數讓 ComfyUI 啟動失敗或逾時，Worker 退回上一組能用的參數重新啟動，並在心跳回報 `launch_error`（版本與錯誤訊息、log 最後幾行），機器面板上看得到。
- **Dispatcher 連不上時**：Worker 把最後一次成功的參數存在本機（`data/launch_config.json`），開機時先用這份啟動 ComfyUI，連上後再比對版本。
- attach 模式的 ComfyUI 不是 Worker 啟動的，不套用。

資料表 **launch_configs**：`scope`（`default` 或 worker id）、`args`（json）、`env`（json）、`updated_at`。**workers** 另加 `launch_version`（Dispatcher 端最新）、`launch_applied_version`（Worker 回報）、`launch_error`（json）。

管理 API（7.5）：

| 方法 | 路徑 | 說明 |
|---|---|---|
| GET／PUT | `/launch_config/default` | 共用預設；修改後所有 Worker 的 `launch_version` 加一 |
| GET／PUT | `/workers/{id}/launch_config` | 單台覆寫 |
| GET | `/workers/{id}/launch_config/effective` | 合併後的結果與完整的命令列，修改前可預覽 |
| POST | `/workers/{id}/launch_config/apply` | `{now: true}`：立刻套用，不等 task 做完 |

---

## 9. Nuke 端改動（草案）

- **設定**：Dispatcher URL（不需要 token，N10）；可用 `settings_overrides` 由管理者統一鎖定。另一個設定「只能送 Farm」（N16），管理者鎖定後機器下拉選單只剩 Farm。
- **送出面板**：Farm 目標、優先權（N11）、Pool；分段設定在 M3（§5、§6）。
- **Render Manager**：新增「Farm 佇列」分頁，列出 Job／Task（含尚未派出的），可取消、重試；task 開始執行後可連到原本的機器視圖。
- **機器面板**：從 Dispatcher 讀 Worker 清單與狀態；管理者可停用、排空、重啟 ComfyUI（M4）。
- **My Jobs**：本機 SQLite 記錄 Farm job。

上游檔案只做接線修改，新功能寫在新模組（例如 `client/farm_api.py`、`gui/farm_*.py`），見 AGENTS.md「修改上游程式」。

### 9.1 M2：送出到 Farm（不分段）

沿用上游 `_submit_to` → `_run_submit_pipeline` 的整條流程，只在依賴「目標機器」的地方換成 Farm 的版本：

| 上游依賴目標機器的地方 | Farm 的做法 |
|---|---|
| `check_machine`（`/system_stats`、Suite ping） | `GET /api/v1/ping`；沒有 online 的 Worker 時提醒（仍可送出排隊） |
| `fetch_object_info(m.url)`（`ui_to_api`、缺節點檢查） | `GET /api/v1/object_info`（所有 online Worker 合併） |
| `substitute_path(path, machine)` | 以「目標系統 = Windows」的虛擬機器物件轉換（N8） |
| `_find_my_in_flight_for_gizmo(m.url, …)`（重複送出、輸入快取衝突、輸出使用中） | 改查 Dispatcher：`GET /jobs?submitted_by=<我>&status=queued,running,suspended`，比對 `metadata` 的 nk 檔與 node 名稱（N18）。選「取消執行中的」時呼叫 Dispatcher 取消並等到 `canceled` |
| `_stop_jobs_and_wait(m.url, …)` | 同上，改呼叫 Dispatcher |
| `post_prompt(m.url, …)` | 收集所有 batch 的 prompt，最後一次 `POST /api/v1/jobs` |
| `collect_submit_capture(m, …)`（送出環境紀錄） | 不探測機器，只記錄 Nuke 端資訊 |
| 輸出覆寫檢查（`utils/fs_safe`，掃共享磁碟上的檔案） | 不變：Nuke 直接讀共享磁碟（N5） |

- **一次 Render = 一個 Farm job**。上游的 batch（多個 seed）每一次迭代原本是一個 prompt、各有一個 `nfy_job_id`；Farm 模式下每次迭代變成 job 裡的一個 task，`extra_data` 照上游原樣（各自的 `nfy_job_id`、`nfy_*` 欄位），所以 Suite 的任務歷史與 Render Manager 的機器視圖照舊能對上。Dispatcher 的 `jobs.nfy_job_id` 存這次送出另外產生的 id（防重複送出用）。
- `metadata` 帶 Farm 佇列顯示與重複檢查需要的資訊：`nk_file`、`node_name`、`workflow_name`、`output_paths`、`batch_count`。
- 本機 SQLite 照上游記錄每個 batch（機器欄位記「Farm」），另外記 farm job id；task 被派到哪台後，My Jobs 可以連到那台的機器視圖。
- 送出成功的對話框顯示 Farm job 與目前排第幾。

### 9.2 M2：Farm 佇列分頁

- Render Manager 新增分頁，每 2～3 秒用 `updated_since` 輪詢（N13）。**預設顯示全部人的 job**，可切換「只看我的」（N17）。
- 欄位：名稱（nk 檔／node）、送出者、狀態、進度、優先權、Pool、目前在哪台、送出時間。展開看各 task（batch）與錯誤訊息。
- 操作：取消、重試（失敗／取消的 task）、暫停／恢復。第一版不驗證身分，誰都能操作（N10）。
- 調整優先權：送出後**誰都能改**（N11），Farm 佇列分頁直接編輯，不需要管理密碼。

### 9.2.1 M2 實作紀錄（2026-12-04）

- **程式位置**：新模組 `nuke/Nukomfy/farm/`（`api` Dispatcher client、`target` Farm 虛擬機器、`jobs` 純邏輯、`compat` 上游函式的 Farm 版、`sync` 本機紀錄同步）與 `gui/farm_submit.py`、`gui/farm_queue.py`、`gui/farm_settings.py`。上游檔案只做接線，清單見 `docs/upstream.md`。
- **設定**：`farm_dispatcher_url`（空字串 = 不顯示 Farm）、`farm_only`（管理者在 settings_overrides 鎖定）、`farm_default_priority`。Settings > Jobs 有 Farm 區塊（網址、Test、預設優先權）。
- **送出面板**：機器清單上方加「Target」列，選 Farm（預設）或「指定機器」；Farm 時可設優先權與 Pool，並顯示在線／閒置算圖機與排隊數。`farm_only` 時機器清單隱藏。沒有算圖機在線時無法檢查節點，擋下送出並說明。
- **Farm 虛擬機器**：`url = <Dispatcher>/api/v1`，上游的 `fetch_object_info(m.url)` 直接可用；本機紀錄與輸入快取 in-use 的 `machine_url` 也是這個值，以結尾 `/api/v1` 辨識。
- **本機紀錄**：上游的 SQLite schema 沒有遷移機制，所以**不另存 farm job id**，需要時用 `GET /tasks?prompt_ids=` 反查。Farm 分頁輪詢時約每 10 秒把已結束的 task 寫回本機紀錄（My Jobs 的 History、Read Outputs 用）。
- **已知限制**：My Jobs 的 Active 對 Farm job 顯示「awaiting」（上游的即時狀態來自機器輪詢），即時狀態與操作請看 Farm 分頁；Farm job 的輸入快取，Dispatcher 查不到時一律視為還在使用（保守，交給快取 TTL 清理）。
- **介面文字**：沿用上游的英文。

### 9.3 M2 測試方式

- Nuke 端純邏輯（組 Farm job、重複檢查的比對）寫自動測試，不需要 Nuke。
- 本機實跑：測試用 ComfyUI 裝上 `comfyui_suite`，以 managed Worker 接本機 Dispatcher；Nuke 16 送出，確認 Farm 佇列、Read Output。
- 做到 Nuke 裡看得到 Farm 佇列時，開驗收 issue 請使用者測。

### 9.4 M4：算圖機管理、錯誤重試（N21–N25）

- **Render Nodes 子分頁**（Farm 分頁內）：每台 Worker 一列：名稱、狀態（online／offline）、模式（active／draining／disabled）、ComfyUI 狀態、目前的 task、GPU／VRAM、Pool、版本、啟動參數錯誤。輪詢 `GET /workers`，只在看得到時輪詢（同 Jobs）。
- **管理操作**（帶管理密碼，N22）：切換模式（Activate／Drain／Disable）、ComfyUI（Start／Stop／Restart／Free memory；attach 模式只有 Free memory）、移除離線的 Worker、設定 Worker 的 Pool（順序即優先順序）、Pool 的新增／改名／刪除、啟動參數（共用預設與單台覆寫的編輯、合併後命令列預覽、立刻套用）。
- **Jobs 子分頁**：已結束的 task 也顯示是哪台算的（Dispatcher 的 task 回傳加上最後一次 attempt 的 Worker）。
- **錯誤細分**（Worker 判斷、Dispatcher 依類別處理）：
  - `oom`（ComfyUI 回報記憶體不足）：Worker 先請 ComfyUI 釋放記憶體，task 重新排隊並排除這台（換台重試），算一次失敗。
  - `missing_node`（prompt 驗證找不到節點類別）、`missing_model`（模型清單裡沒有指定的檔案）：排除這台、重新排隊，不算失敗次數；Worker 同時重新回報 inventory。所有 Worker 都被排除時 task 失敗，錯誤訊息寫明缺什麼。
  - 其他 prompt 驗證錯誤：`invalid_input`，不重試（同 M1）。
- **Suite 交給 Dispatcher 管（N24）**：Worker 以 managed 模式啟動 ComfyUI 時加環境變數 `NUKOMFYMS_WORKER=<worker 名稱>`（attach 模式由管理者自己在 ComfyUI 的啟動環境設定）。Suite 看到這個變數時：可用狀態固定為可用，設定可用狀態與重啟的 API 回 409（`reason: farm_managed`）並說明改由 Farm 管理，ping 回應多 `farm_worker` 欄位；ComfyUI 側欄的重啟按鈕停用並說明。Nuke 上游的機器清單按 Reboot 時，看到這個欄位就改提示到 Render Nodes 操作（上游 Nuke 沒有設定可用狀態的介面）。Suite 自己的管理密碼仍保留，給強制中斷、清除歷史等 Suite 自己的管理操作用。
- **`dist/`（N25）**：`tools/build_dist.py` 產生
  - `dist/render-node/NukomfyMS-Worker/`（Worker、`start_worker.bat`、`worker.example.yaml`）與 `dist/render-node/ComfyUI-Nukomfy-Suite/`
  - `dist/nuke/Nukomfy/`（Nuke 外掛）
  - `dist/dispatcher/`（Dispatcher 與設定範例）
  - `dist/README.md`：各自裝到哪裡、版本與 commit

#### 9.4.1 M4 實作紀錄（2026-12-04）

- **Dispatcher**：`scheduling.py` 的錯誤分類 `EXCLUDE_NOW`（oom、missing_node、missing_model 立刻排除這台）、`NOT_COUNTED`（preempted、missing_node、missing_model 不算次數）；task 回傳多 `last_worker`（從 task_attempts 取最後一次，不改資料表）。
- **Worker**：`task.py` 的 `classify_rejection`（prompt 驗證錯誤分成 missing_node／missing_model／invalid_input）與 `is_oom`；記憶體不足時先 `POST /free` 再回報；缺節點／模型後重新回報 inventory；managed 模式啟動 ComfyUI 時加 `NUKOMFYMS_WORKER`。
- **Suite**：`server/farm.py`、`routes.py`（ping 的 `farm_worker`、可用狀態與重啟回 409）、`web/modal.js`、`web/sidebar_tab.js`。
- **Nuke**：`farm/admin.py`（管理密碼記在記憶體）、`farm/api.py` 的管理 API、`gui/farm_nodes.py`（Render Nodes 子分頁、Pools 與 Launch config 對話框）、`gui/farm_queue.py`（`FarmTab` 子分頁、task 顯示最後在哪台算）、上游 `machines_panel.py` 的 Reboot 改提示。
- **啟動參數編輯**（N26）：`farm/launch_text.py` 把命令列文字與 `{args, env}` 互轉；「不用共用預設」存成單台覆寫把共用預設的每一項設 null，讀回時看到每一項都被拿掉或改掉就勾起來。單台時顯示合併後的命令列；介面文字照上游用英文。
- **Farm 與直送整合**（N28）：`gui/farm_submit.py` 的 `FarmNodeList`（送出面板的唯讀算圖機清單，跟 Target 列一起每 5 秒更新，依 Pool 篩選）；`gui/farm_queue.py` 的 `update_upstream_tab`（沒有機器或 `farm_only` 時隱藏上游分頁，Settings 關掉後跟著更新）；上游 `machines_panel.py` 加說明。Dispatcher 的 `GET /workers` 的 `task` 多帶 `job_name`、`submitted_by`、`frame_first`、`frame_last`。
- **新增 workflow 不需要 Machines 清單**（N27）：上游 `gui/add_workflow_parser.py` 的 `_find_online_servers` 多查 `farm/compat.object_info_source()`（Dispatcher 連得到且有 online 的算圖機時回傳 `<Dispatcher>/api/v1`）；都沒有時的錯誤訊息改成說明 Farm 也沒有在線的算圖機。

---

## 10. 待決定事項

| # | 議題 | 選項／說明 |
|---|---|---|
| Q1 | ~~直接送機器的原模式要不要保留~~ | 已決定，見 N16 |
| Q2 | ~~混合作業系統的路徑轉換~~ | 已決定，見 N8 |
| Q3 | ~~Dispatcher 技術堆疊與資料庫~~ | 已決定，見 N7 |
| Q4 | ~~身分驗證~~ | 已決定，見 N10 |
| Q5 | ~~Suite 既有功能與 Dispatcher 重疊~~ | 已決定，見 N24 |
| Q6 | ~~分段細節~~ | 已決定，見 N20 |
| Q7 | ~~第一版的排程功能範圍~~ | 已決定，見 N9 |
| Q8 | ~~Nuke 版本基準~~ | 已決定，見 N19 |
| Q9 | Dispatcher 部署位置 | 內部伺服器或其他 |
| Q10 | ~~重複送出檢查、輸出覆寫檢查~~ | 已決定，見 N18 |
| Q11 | 共享磁碟的清理 | 輸入快取與輸出會持續累積，上游不會自動清。由誰清、保留多久（不擋 M1） |
| Q12 | ~~優先權由誰設定~~ | 已決定，見 N11 |
| Q13 | ~~Pool 的意思~~ | 已決定，見 N12 |
| Q14 | ~~Nuke 怎麼拿即時狀態~~ | 已決定，見 N13 |
| Q15 | ~~一台算圖機幾個 slot~~ | 已決定，見 N14 |
| Q16 | 影片支援 | 上游只處理單張與序列圖檔：`NukomfyRead`／`NukomfyWrite` 用 OpenImageIO，只有靜態格式；Nuke 的 write template 擋影片格式；聲音（例如 LTX 2.5 產生的）不會帶回 Nuke。要支援到哪一步（輸出預覽 mp4、保留聲音、直接讀影片）之後再討論（2026-12-05 記下） |

---

## 11. 里程碑（建議）

| 里程碑 | 內容 | 完成的樣子 |
|---|---|---|
| M0 | Repo 骨架、上游匯入、設計文件 | 本文件 |
| M1 | Dispatcher + Worker 核心 | 用腳本送一個 API prompt 到 Dispatcher，Worker 在本機 ComfyUI 跑完並回報；Worker 失聯會重排 |
| M2 | Nuke 送出到 Farm（不分段）、Farm 佇列分頁 | 在 Nuke 選 Farm 送出，佇列看得到狀態，完成後 Read Output 可讀回 |
| M3 | 影格分段 | 可分段的 workflow 自動切段分給多台，結果是一條完整序列 |
| M4 | 算圖機管理、錯誤重試 | Nuke 機器面板可看狀態、停用／排空、重啟 ComfyUI；各類錯誤依規則重試 |
| M5 | 部署 | Dispatcher 與 Worker 在正式環境執行 |

### 11.1 進度

- **M1（2026-12-04）**：Dispatcher（`dispatcher/`）與 Worker（`worker/`）完成，涵蓋 §7.1–7.5、§8.1–8.4。驗證：Dispatcher 32 個自動測試；Worker 6 個整合測試（真的 Dispatcher ＋ 假 ComfyUI：完成、失敗重試與排除、取消、換啟動參數與失敗退回、失聯重排給另一台、ComfyUI 當掉重啟）；本機真的 ComfyUI 實跑（managed 模式、送 3 段 job 完成、`prompt_id` 與 `extra_data` 原封不動送進 ComfyUI、執行中砍掉 Worker 後 lease 過期重排、Worker 重啟後接手完成）。
  - 尚未做（依里程碑）：錯誤細分（`oom`、`missing_node`、`missing_model`，M4；`timeout` 延後，N23）、機器面板（M4）、Nuke 端（M2）、開機自動啟動與正式部署（M5）。
- **M2（2026-12-04，待驗收）**：Nuke 端送出到 Farm 與 Farm 佇列分頁（§9.2.1）。驗證：Dispatcher 35 個自動測試；Nuke 端 15 個自動測試（`nuke/tests`，真的 Dispatcher：送出、重複送出、進行中比對、取消並等待、優先權、本機紀錄同步、輸入快取判斷）；Nuke 16 的 Python／PySide6 實跑（載入所有改過的模組、Farm 列與 Farm 分頁對真的 Dispatcher ＋ ComfyUI 跑完一個 2 段 job）。從 gizmo 按 Submit 的完整流程待使用者在 Nuke 介面驗收。

- **M3（2026-12-04）**：影格分段（§6.1）。驗證：Nuke 端 22 個自動測試（新增 7 個分段測試）；Nuke 16 實跑：開使用者的測試 .nk，走真的送出面板流程送 124 格、段長 30，產生 5 個 task，兩台 Worker（本機兩個 ComfyUI）同時算，輸出 1–124 格完整、本機紀錄每段一筆且範圍正確；Add Workflow 的 Farm 區塊讀寫正確。多台實機測試待使用者有第二台算圖機時再驗。

- **M4（2026-12-04，待驗收）**：算圖機管理與錯誤細分（§9.4.1）。驗證：Dispatcher 39 個自動測試（新增記憶體不足換台、缺模型／節點不算次數且全部排除後失敗、最後在哪台算）；Worker 12 個（新增錯誤分類 4 個、假 ComfyUI 的記憶體不足與缺模型整合測試、managed 模式的環境變數）；Nuke 端 26 個（新增管理密碼與管理 API）；Nuke 16 實跑：Render Nodes 列出兩台、排空／恢復（密碼只問一次）、Free memory、Pool 指派、啟動參數預覽、Suite 對 Farm 機器拒絕重啟（409）、已結束的 task 顯示在哪台算。
  - 驗收回饋（2026-12-04）：啟動參數改成命令列寫法（N26）；Machines 清單空著也能新增 workflow（N27）；Farm 與直送整合（N28）。Dispatcher 40 個自動測試（新增算圖機清單帶 job 名稱）；Nuke 端自動測試 37 個；Nuke 16 實跑 N28：沒有機器時送出面板只剩 Farm、Farm 算圖機清單與 Pool 篩選、有機器時 Farm／指定機器切換表格、Render Manager 分頁隱藏與加機器後再出現、Settings 說明；Nuke 16 實跑：Machines 清單空著時從 Farm 取到節點資訊、Farm 連不到時的訊息、共用預設與單台（不用共用預設、`!--` 拿掉單一項）存檔後的合併命令列、錯誤寫法的提示。
  - 修正（2026-12-05）：送 Farm 時 widget 值放錯欄位、ComfyUI 驗證失敗（`Prompt outputs failed validation`）。原因是 Worker 上傳 `object_info` 時用 `sort_keys` 把輸入排成字母順序。Worker 改為保留原順序（hash 跟著變，會重新上傳一次）；Dispatcher 回傳時照 `input_order` 排序（舊版 Worker 也正確）；驗證失敗的訊息列出節點與錯誤值。以實際 workflow（SAM3＋LTX 2.5，59 個節點）和 Farm 的 `object_info` 轉換：修正前 21 個選單值不在選項內，修正後 0 個。
  - 修正（2026-12-05，#1-F2）：同一台機器收到相同 prompt 時 ComfyUI 用快取，`NukomfyWrite` 不執行，輸出刪掉後重送不會重寫。Suite 的 `NukomfyWrite` 加 `fingerprint_inputs` 每次都重跑；`NukomfyRead` 依要讀的檔案（路徑、修改時間、大小）決定要不要重讀，輸入沒變時後面的節點照樣用快取，Nuke 重寫輸入快取但路徑不變時會重讀。本機 ComfyUI 驗證：刪掉輸出原樣重送會重寫（Read 用快取）、同路徑換輸入內容會重讀。部署要更新各台算圖機的 Suite 並重啟 ComfyUI。
