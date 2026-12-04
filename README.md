# NukomfyMS

以 [Nukomfy](https://github.com/francescolorussi/Nukomfy) 與 [ComfyUI-Nukomfy-Suite](https://github.com/francescolorussi/ComfyUI-Nukomfy-Suite) 為基礎的 fork，在 Nuke 送 ComfyUI 算圖的流程上加入**任務排程**與**算圖機管理**。

> 開發中。目前只有上游原始碼與設計文件，Dispatcher 與 Worker 尚未實作。

| 資料夾 | 內容 |
|---|---|
| `nuke/` | Nuke 外掛（fork 自 Nukomfy v0.1.1） |
| `comfyui_suite/` | ComfyUI 外掛（fork 自 ComfyUI-Nukomfy-Suite 0.1.0） |
| `dispatcher/` | 中央排程服務（規劃中） |
| `worker/` | 算圖機上的 Worker（規劃中） |
| `docs/` | 設計文件 `DESIGN.md`、上游來源 `upstream.md`、上游手冊 |

## 授權

Apache License 2.0。上游版權與修改說明見 `NOTICE` 與 `docs/upstream.md`。
