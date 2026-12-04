"""NukomfyMS Worker：向 Dispatcher 領任務、送進本機 ComfyUI、回報進度，並管理 ComfyUI 程序（docs/DESIGN.md §8）。

只依賴 aiohttp、pyyaml（ComfyUI 本身就有），用 ComfyUI 的 python_embeded 執行。
"""

__version__ = "0.1.0"
