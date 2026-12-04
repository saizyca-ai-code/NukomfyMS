# NukomfyMS 設計規格

| 項目 | 內容 |
|---|---|
| 版本 | v0.1（草案） |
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

## 6. 影格分段（草案）

- `metadata.json` 新增 Farm 設定：`farm.chunkable`（bool，預設 false）、`farm.chunk_size`（預設段長）；gizmo 上可覆寫段長。由 TD 在 Add Workflow 時設定。
- 可以分段的條件：所有影像輸入都是 `NukomfyRead` 序列、所有輸出都是 `NukomfyWrite` 序列。Single 模式輸出、影片輸出、跨影格模型不可分段。
- 第 i 段：`NukomfyRead` 的 `first_frame`／`last_frame` 設成該段範圍；`NukomfyWrite` 的 `frame_start` 設成該段對應的輸出起始格（上游 `inject_output_params` 已支援逐輸出的 `frame_start`）。
- 各段用同一個 seed（結果一致）；是否需要前後重疊的影格（handles）待討論。
- Job 狀態由各 Task 彙整；單段失敗只重試那一段。

---

## 7. Dispatcher（草案）

職責：Job／Task 佇列、排程、Worker 登錄與心跳、管理指令、給 Nuke 的查詢與即時狀態。

- **資料模型**：Job 1:n Task。Task 狀態參考 ComfyFarm：`queued → assigned → running → completed`，另有 `failed`、`canceled`、`suspended`；沒有上傳階段。
- **排程**（參考 ComfyFarm 的 lease 設計）：Worker 有空 slot 時 `lease`，Dispatcher 在交易中挑第一個符合條件的 task（節點相容、未被排除、Worker 為 active），lease 60 秒，心跳延長，過期收回重排。排序：pool 順序 → 優先權 → 排隊先後（範圍見 N9）。
- **錯誤分類與重試**（參考 ComfyFarm）：`oom` 釋放記憶體後換台重試、`missing_node`／`missing_model` 標記不相容換台、`timeout` 中斷後重試一次、`worker_lost`／`comfy_crash` 重排、同一 task 在同一台失敗 2 次就排除該台、`preempted`（管理者強制中斷）重排且不算次數。
- **API 草稿**：
  - Nuke：建立 Job、列出／查詢 Job 與 Task、取消、重試、暫停／恢復、取得 `object_info`、即時事件（WebSocket 或 long-poll）。
  - Worker：`register`、`heartbeat`、`inventory`、`lease`、task 進度、完成、失敗。
  - 管理：列出 Worker、設定模式（active／draining／disabled）、管理 ComfyUI（start／stop／restart／free）、調整優先權。
- 技術堆疊與資料庫見 N7；身分驗證見 N10。

> 參考：ComfyFarm 設計文件的 §8（Job 生命週期、錯誤分類）、§9（排程、lease）、§10（Worker Agent）。路徑由交接說明提供，不寫進這個公開 repo。

---

## 8. Worker（草案）

做法照 ComfyFarm Worker，去掉檔案上傳下載：

1. 啟動：`managed` 模式先啟動 ComfyUI（一律加 `--disable-assets`），`attach` 模式連既有的 ComfyUI；等 `/system_stats` 有回應。
2. 收集 inventory：`/object_info`（節點類別）、模型清單、`/system_stats`（作業系統、GPU、VRAM）→ `register`。
3. 每 5 秒 `heartbeat`：ComfyUI 狀態、GPU 使用率、執行中 task 的進度；回應帶指令（`cancel`、`drain`、`restart_comfyui`、`stop_comfyui`、`free_memory`、`refresh_inventory`）。
4. 有空 slot 就 `lease`；拿到 task 後連 ComfyUI WebSocket，`POST /prompt`（帶 Nuke 產生的 `prompt_id` 與 `extra_data`），聽 `progress`／`executing`／`execution_error`／`execution_success`，回報進度與結果。
5. ComfyUI 掛掉或連續健康檢查失敗就重啟，執行中的 task 回報 `comfy_crash`。

- 用 ComfyUI 的 `python_embeded` 執行，只依賴 aiohttp、pyyaml。連 Dispatcher 與 ComfyUI 一律不走系統 proxy。
- 設定檔 `worker.yaml`：Dispatcher URL、Worker token、ComfyUI 模式與啟動指令。
- 算圖機仍要裝 `comfyui_suite`（提供 `NukomfyRead`／`NukomfyWrite`、進度轉送、任務歷史）。

---

## 9. Nuke 端改動（草案）

- **設定**：Dispatcher URL、token；可用 `settings_overrides` 由管理者統一鎖定。
- **送出面板**：Farm 目標、分段設定（§5、§6）。
- **Render Manager**：新增「Farm 佇列」分頁，列出 Job／Task（含尚未派出的），可取消、重試；task 開始執行後可連到原本的機器視圖。
- **機器面板**：從 Dispatcher 讀 Worker 清單與狀態；管理者可停用、排空、重啟 ComfyUI。
- **My Jobs**：本機 SQLite 記錄 Farm job。

上游檔案只做接線修改，新功能寫在新模組（例如 `client/farm_api.py`、`gui/farm_*.py`），見 AGENTS.md「修改上游程式」。

---

## 10. 待決定事項

| # | 議題 | 選項／說明 |
|---|---|---|
| Q1 | 直接送機器的原模式要不要保留 | 保留（Farm 是多一個選項）或只留 Farm |
| Q2 | ~~混合作業系統的路徑轉換~~ | 已決定，見 N8 |
| Q3 | ~~Dispatcher 技術堆疊與資料庫~~ | 已決定，見 N7 |
| Q4 | ~~身分驗證~~ | 已決定，見 N10 |
| Q5 | Suite 既有功能與 Dispatcher 重疊 | 可用狀態、重啟、每台的管理密碼：保留、改由 Dispatcher 統一，或停用 |
| Q6 | 分段細節 | 預設段長、是否要重疊影格、seed 規則 |
| Q7 | ~~第一版的排程功能範圍~~ | 已決定，見 N9 |
| Q8 | Nuke 版本基準 | 上游支援 14.1+；是否以 Nuke 16（Python 3.11、PySide6）為主要測試版本 |
| Q9 | Dispatcher 部署位置 | 內部伺服器或其他 |
| Q10 | 重複送出檢查、輸出覆寫檢查 | 上游依「目標機器的佇列」檢查，Farm 模式要改成查 Dispatcher |
| Q11 | 共享磁碟的清理 | 輸入快取與輸出會持續累積，上游不會自動清。由誰清、保留多久（不擋 M1） |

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
