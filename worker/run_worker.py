"""用 ComfyUI 的 python_embeded 執行 Worker：python -s run_worker.py run -c worker.yaml

python_embeded 的 ._pth 不會把腳本所在資料夾加進 sys.path，這裡自己加。
"""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from nms_worker.cli import main  # noqa: E402

main()
