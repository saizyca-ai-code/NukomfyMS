"""NukomfyMS：送出到 Farm（Dispatcher）的 Nuke 端模組（docs/DESIGN.md §9）。

- `api`：Dispatcher HTTP client（urllib，不走 proxy）
- `target`：Farm 虛擬機器物件、設定判斷
- `jobs`：組 Farm job、重複送出比對、狀態對應（純邏輯，不需要 Nuke）
- `sync`：把 Farm 上的結果寫回本機送出紀錄
"""
