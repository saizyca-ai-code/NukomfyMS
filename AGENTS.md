# NukomfyMS 協作守則

給接手這個 repo 的 agent（Claude Code、Codex、Cursor…）與新的對話。這份只寫**怎麼合作**和**去哪裡找什麼**，不重複設計內容。

## 這是什麼

以 [Nukomfy](https://github.com/francescolorussi/Nukomfy)（Nuke 外掛）與 [ComfyUI-Nukomfy-Suite](https://github.com/francescolorussi/ComfyUI-Nukomfy-Suite)（ComfyUI 外掛）為基礎的 fork，加上**任務排程**（Dispatcher）與**算圖機管理**（Worker）。細節見 `docs/DESIGN.md`。

## 先看哪裡

| 要找 | 位置 |
|---|---|
| 架構、決策（編號 N…）、待決定事項、里程碑 | `docs/DESIGN.md` |
| 上游版本、來源、修改紀錄規則 | `docs/upstream.md` |
| 上游使用手冊 | `docs/upstream/Nukomfy-User-Guide.pdf`（可用 `pdftotext` 讀） |
| 待辦、驗收、決策討論 | GitHub issues：<https://github.com/saizyca-ai-code/NukomfyMS/issues> |
| 各元件怎麼跑 | 各資料夾的 `README.md` |

## 基本原則

- 用**繁體中文**溝通，文件、註解、commit 訊息、issue 也是。上游原本的英文註解不用翻譯；新寫的程式與修改處的註解用繁中。
- **先討論再實作**：實作前先讀 DESIGN.md；遇到文件沒涵蓋的取捨，列出選項讓使用者決定，不要自己選了就做。
- 設計結論寫回 DESIGN.md，不要只留在對話或 issue 裡。

## 這個 repo 是公開的

- **不要**寫進任何內部資訊：內網 IP、主機名稱、帳號、token、公司內部系統名稱、本機路徑（例如 `I:\...`）。範例一律用 `example.local`、`192.0.2.x` 之類的保留位址。
- 這台開發機的路徑、算圖機位址等放在 agent 自己的記憶或本機設定檔（已列入 `.gitignore`），不進 repo。

## 分支

- 開發的 commit 與 push 一律在 `dev`，**不要推 `main`**。
- `main` 的第一個 commit 是未修改的上游原始碼，用來比對；要 merge 到 `main` 或開 PR 前先問使用者。

## 修改上游程式（Apache-2.0）

- 保留 `LICENSE`、`NOTICE` 與上游的版權註記。
- 改過的上游檔案，在檔頭既有註解下方加一行：`# Modified by NukomfyMS: <一句話說明>`（JS 用 `//`）。
- 盡量把新功能寫在新模組，上游檔案只做最小的接線修改，之後比較好合併上游更新。
- 改動上游檔案時，在 `docs/upstream.md` 的「修改清單」補一行。

## Issue 協作（GitHub，用 `gh`）

- `gh` 已登入；寫入動作（開 issue、建 label、留言）前先跟使用者確認內容。
- 要給使用者測的 checklist 開成驗收 issue，使用者在網頁上打勾，agent 用 `gh issue view --json body` 讀勾選狀態。
- 使用者回報要改的地方或 bug 時，**先判斷、規劃，不直接改程式**。每項回饋在對應 issue 留一則留言，編號 `#<issue>-F<n>`，內容分四段：**回饋**／**判斷**（含程式位置）／**方案**／**狀態**（`可直接修`，或 `需要你決定` 加上選項）。
- **選了方案不等於開工**：要等使用者明確說開工才改程式。修好後 commit 訊息帶 `#<issue>`，並在該項下面留言寫改了什麼、怎麼重測。
- **不覆寫 issue 內文**（checklist 是使用者在勾），更新一律用留言。
- 標籤：`元件:nuke`／`元件:suite`／`元件:dispatcher`／`元件:worker`（改哪一塊）；`驗收`、`待決定`、`上游`（issue 類型）；另保留 GitHub 預設的 bug、enhancement、documentation、question。新增標籤先跟使用者確認。
- Milestone 對應 DESIGN.md §11 的 M1～M5，issue 掛在所屬里程碑。

## 測試與交接

- 使用者不手動跑 API 測試。**做到有介面可以看時**（Nuke 面板）才請使用者測；在那之前自己驗證（自動測試、模擬 Worker、本機實跑），完成時說明驗了什麼。
- 對話 context 快滿、需要換新 chat 時，**主動提供一段交接 prompt**：目前里程碑、已完成／未完成、已做的決策、下一步、注意事項。

## 程式慣例

- **Nuke 端（`nuke/`）**：維持上游的做法，只用 Nuke 內建的 Python 與 Qt（`utils/qt_compat.py` 同時支援 PySide2／PySide6），網路用 urllib；`websocket-client` 是選用。不要加新的相依套件，需要時先停下來說明並取得同意。
- **ComfyUI 端（`comfyui_suite/`）**：盡量只用 ComfyUI 已有的套件；上游已依賴 OpenImageIO、fileseq。
- **Worker（`worker/`）**：用 ComfyUI 的 `python_embeded` 執行，只依賴 aiohttp、pyyaml。
- **Dispatcher（`dispatcher/`）**：技術堆疊尚未決定（見 DESIGN.md 待決定事項）。
- 其他元件加新相依也先問。

## Windows 開發環境的地雷

- **不要用 Docker**（開發機會當機）。
- 公司有 HTTP proxy：連內網服務（Dispatcher、算圖機的 ComfyUI）時要略過 proxy（curl `--noproxy '*'`、aiohttp `trust_env=False`、urllib 用空的 `ProxyHandler({})`）。
- 中文 JSON：Windows 的 curl 和 shell pipe 會把中文轉成 cp950。先存成 UTF-8 檔，再用 `curl --data-binary @檔`；回應用 `-o 檔` 存下來再讀。用 Python 寫檔時用 `write_bytes`，`write_text` 會變 CRLF。
- 同一台機器開第二個 ComfyUI 要加 `--disable-assets`，否則會和第一個搶 `user/comfyui.db`。測試用的 ComfyUI 一律加 `--disable-assets`。
- PowerShell 要用 `pwsh`（7）；設定檔若會被 Windows 以 cp950 讀取，內容保持純 ASCII。
