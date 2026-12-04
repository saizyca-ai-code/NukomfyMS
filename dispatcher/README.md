# Dispatcher

中央排程服務：Job／Task 佇列、排程、Worker 登錄與心跳、管理指令。設計見 `docs/DESIGN.md` §7（N7：FastAPI + SQLAlchemy 2 + SQLite）。

## 安裝與啟動

需要 [uv](https://docs.astral.sh/uv/)。

```powershell
cd dispatcher
uv sync
```

1. 產生 worker token 與管理密碼：

   ```powershell
   uv run nms-dispatcher new-worker-token
   uv run nms-dispatcher hash-password
   ```

   token 填進各台算圖機的 `worker.yaml`；兩個 hash 填進設定檔。

2. 設定檔 `dispatcher.toml`（放在 `dispatcher/`，已列入 `.gitignore`；或用環境變數 `NMS_DISPATCHER_CONFIG` 指定路徑）：

   ```toml
   database_url = "sqlite:///./data/dispatcher.db"
   host = "0.0.0.0"
   port = 8700
   worker_token_hash = "..."
   admin_password_hash = "scrypt$..."
   ```

   其他可調整的值（lease 秒數、心跳間隔、離線判定、最多嘗試次數、只派給哪些作業系統）見 `nms_dispatcher/config.py`。每個欄位也可以用環境變數 `NMS_<欄位名稱大寫>` 覆寫。

3. 啟動：

   ```powershell
   uv run nms-dispatcher serve
   ```

   API 文件：`http://<host>:8700/docs`。

4. 設定 ComfyUI 的共用啟動參數（§8.4），例如：

   ```powershell
   # body 先存成 UTF-8 檔再送（中文與反斜線比較不會出錯）
   curl.exe --noproxy '*' -X PUT -H "X-NMS-Admin-Password: <密碼>" -H "Content-Type: application/json" `
     --data-binary "@launch.json" http://127.0.0.1:8700/api/v1/admin/launch_config/default
   ```

   `launch.json`：`{"args": {"--port": "8188", "--output-directory": "\\\\server\\share\\out", "--windows-standalone-build": true}, "env": {}}`

## API 摘要

| 對象 | 前綴 | 驗證 |
|---|---|---|
| Nuke | `/api/v1`（jobs、tasks、workers、pools、object_info） | 不需要（N10） |
| 管理 | `/api/v1/admin` | header `X-NMS-Admin-Password` |
| Worker | `/worker/v1` | `Authorization: Bearer <worker token>` |

## 測試

```powershell
uv run pytest
```
