# 上游來源

| 資料夾 | 上游 | 版本 | 授權 |
|---|---|---|---|
| `nuke/Nukomfy/` | <https://github.com/francescolorussi/Nukomfy> | v0.1.1（發布包，非 git） | Apache-2.0，Copyright 2026 Francesco Lorussi |
| `comfyui_suite/` | <https://github.com/francescolorussi/ComfyUI-Nukomfy-Suite> | 0.1.0，commit `34dbdf165f9a94c44c979e995000353d5e04e844`（2026-07-06） | Apache-2.0，Copyright 2026 Francesco Lorussi |

- `main` 分支的第一個 commit（`匯入上游原始碼（未修改）`）是兩者的原樣，要看改了什麼用 `git diff <該 commit> -- nuke comfyui_suite`。
- Nukomfy 另外內附 Material Icons 字型（Apache-2.0，Copyright Google LLC），見 `nuke/Nukomfy/resources/icons/LICENSE`。
- 上游發布包的說明與手冊：`nuke/UPSTREAM_README.txt`、`docs/upstream/Nukomfy-User-Guide.pdf`。

## 合併上游更新

1. 另開分支，把新版上游原樣覆蓋到 `nuke/Nukomfy/` 或 `comfyui_suite/`，commit 成「匯入上游 vX（未修改）」。
2. 依下方修改清單把我們的修改接回去，衝突逐一處理。
3. 更新本頁的版本表。

## 修改清單

改了上游檔案就在這裡補一行（檔案、目的、相關 issue）。新增的檔案不用列。

| 檔案 | 修改目的 | issue |
|---|---|---|
| `nuke/Nukomfy/core/settings.py` | 新增 Farm 設定鍵（`farm_dispatcher_url`、`farm_only`、`farm_default_priority`） | M2 |
| `nuke/Nukomfy/gui/submit_panel.py` | 送出目標可選 Farm：Target 列、Farm 虛擬機器、進行中比對／取消改問 Dispatcher、batch 收集後一次送出 | M2 |
| `nuke/Nukomfy/gui/render_queue_panel.py` | 加 Farm 分頁；送出後切到 Farm 分頁 | M2 |
| `nuke/Nukomfy/gui/settings_panel.py` | Jobs 分頁加 Farm 區塊 | M2 |
| `nuke/Nukomfy/data/input_cache_writer.py` | Farm job 的輸入快取是否還在用改問 Dispatcher | M2 |
| `nuke/Nukomfy/gui/submit_panel.py` | 影格分段：batch 迴圈改走 (batch, 段)，每段套輸入／輸出影格、本機紀錄記該段範圍；seed 只照 batch 數前進 | M3 |
| `nuke/Nukomfy/gui/add_workflow.py` | 加 Farm 區塊（可分段、預設段長），存進 `metadata.json` 的 `farm` | M3 |
| `nuke/Nukomfy/gui/machines_panel.py` | Farm 管理的機器按 Reboot 時改提示到 Render Nodes；有 Farm 時說明算圖機在 Render Nodes 看 | M4 |
| `nuke/Nukomfy/gui/add_workflow_parser.py` | 有 Farm 時也從 Dispatcher 取節點資訊，Machines 清單空著也能新增 workflow | M4 |
| `comfyui_suite/server/routes.py` | Worker 管的機器：ping 帶 `farm_worker`、可用狀態固定可用、設定可用狀態與重啟回 409 | M4 |
| `comfyui_suite/web/modal.js` | 顯示 409 `farm_managed` 的說明 | M4 |
| `comfyui_suite/web/sidebar_tab.js` | Farm 管理的機器停用重啟按鈕 | M4 |
| `comfyui_suite/nodes/io_write.py` | `fingerprint_inputs`：每次都重新寫檔，不用 ComfyUI 的快取（#1-F2） | M2 |
| `comfyui_suite/nodes/io_read.py` | `fingerprint_inputs`：依要讀的檔案的修改時間與大小決定要不要重讀（#1-F2） | M2 |
