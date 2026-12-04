# Worker

每台算圖機上的程式：向 Dispatcher 領任務、送進本機 ComfyUI、回報進度，並管理 ComfyUI 程序。

尚未實作。設計見 `docs/DESIGN.md` §8。用 ComfyUI 的 `python_embeded` 執行，只依賴 aiohttp、pyyaml。
