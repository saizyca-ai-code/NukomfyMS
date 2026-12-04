# Worker

每台算圖機上的常駐程式：向 Dispatcher 領任務、送進本機 ComfyUI、回報進度，並管理 ComfyUI 程序。設計見 `docs/DESIGN.md` §8。

只用 ComfyUI 本身已有的套件（aiohttp、pyyaml），直接用 ComfyUI 的 `python_embeded` 執行，不會動到 ComfyUI 的套件。一個 Worker 管一個 ComfyUI（N14）；多張顯卡的機器開多個 Worker，各自不同的 `name`。

## 安裝到算圖機

1. 把 `worker/` 資料夾複製到 ComfyUI 攜帶版的根目錄，改名 `NukomfyMS-Worker`，和 `python_embeded`、`ComfyUI` 同一層：

   ```
   ComfyUI_windows_portable\
     python_embeded\
     ComfyUI\
     NukomfyMS-Worker\     ← 這裡
   ```

   `tests/`、`pyproject.toml` 可以不複製。

2. 算圖機的 ComfyUI 要裝 `comfyui_suite`（提供 NukomfyRead／NukomfyWrite、進度轉送、任務歷史）。

3. 把 `worker.example.yaml` 複製成 `worker.yaml`，填 `dispatcher_url`、`worker_token`（管理者用 `nms-dispatcher new-worker-token` 產生）。

4. 檢查（不註冊，只確認路徑與 Dispatcher 連線）：

   ```bat
   ..\python_embeded\python.exe -s run_worker.py check -c worker.yaml
   ```

5. 啟動：執行 `start_worker.bat`。managed 模式由 Worker 啟動 ComfyUI，**不要再另外用 `run_nvidia_gpu.bat` 開 ComfyUI**（同一個 port 只能有一個）。

Log：`data\logs\worker.log`（Worker）、`data\logs\comfyui.log`（ComfyUI 的輸出）。

## ComfyUI 的啟動參數

port、`--output-directory`、`--input-directory` 等參數**不寫在 `worker.yaml`**，由管理者在 Dispatcher 設定（共用預設＋單台覆寫，§8.4）。Worker 一律加上 `--listen --disable-auto-launch --disable-assets`。

- 參數改了之後，Worker 等手上的工作做完再重啟 ComfyUI 套用；管理者可以要求立刻套用。
- 新參數讓 ComfyUI 啟動失敗時，Worker 退回上一組能用的參數，並把錯誤與 log 最後幾行回報給 Dispatcher。
- 最後一次成功的參數存在 `data\launch_config.json`，Dispatcher 連不上時開機照這份啟動。

## 自動處理

- **managed**：ComfyUI 程序結束或連續 3 次健康檢查失敗就重啟，執行中的 task 以 `comfy_crash` 重新排隊。
- **attach**：ComfyUI 沒有回應時等它自己恢復；不能啟動、停止或改參數。
- 連 Dispatcher 與 ComfyUI 不使用 `HTTP_PROXY` 等環境變數（都在內網）。
- 按 Ctrl+C 或關掉視窗時，執行中的 task 以 `preempted` 重新排隊（不算失敗），它啟動的 ComfyUI 也一起停止。

## 開發與測試

```powershell
cd dispatcher; uv sync; cd ..\worker; uv sync
uv run pytest
```

整合測試會在子程序啟動真的 Dispatcher（用 `dispatcher/.venv`）、Worker，以及假的 ComfyUI（`tests/fake_comfy.py`）。
