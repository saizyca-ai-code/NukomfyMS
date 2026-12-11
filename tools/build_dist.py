"""組出要安裝的版本到 dist/（docs/DESIGN.md N25）。

用法（repo 根目錄）：

    python tools/build_dist.py

只用標準函式庫。dist/ 每次重建，不進 git。
"""

import datetime
import pathlib
import re
import shutil
import subprocess
import sys

ROOT = pathlib.Path(__file__).resolve().parent.parent
DIST = ROOT / 'dist'

IGNORE = shutil.ignore_patterns(
    '__pycache__', '*.pyc', '*.pyo', '.pytest_cache', '.venv', 'tests',
    '*.db', '*.db-wal', '*.db-shm', 'worker.yaml', 'dispatcher.toml',
    '.git', '.gitignore')

DISPATCHER_EXAMPLE = '''# Dispatcher 設定範例。複製成 dispatcher.toml 後填入。
# worker_token_hash、admin_password_hash 用下列指令產生：
#   uv run nms-dispatcher new-worker-token
#   uv run nms-dispatcher hash-password
database_url = "sqlite:///./data/dispatcher.db"
host = "0.0.0.0"
port = 8700
worker_token_hash = ""
admin_password_hash = ""
'''


def _version(path, pattern=r'__version__\s*=\s*[\'"]([^\'"]+)'):
    m = re.search(pattern, path.read_text(encoding='utf-8'))
    return m.group(1) if m else '?'


def _git(*args):
    try:
        return subprocess.check_output(['git', *args], cwd=ROOT, text=True).strip()
    except (OSError, subprocess.CalledProcessError):
        return ''


def _copy(src, dst):
    shutil.copytree(src, dst, ignore=IGNORE)


def _copy_files(names, src_dir, dst_dir):
    dst_dir.mkdir(parents=True, exist_ok=True)
    for n in names:
        shutil.copy2(src_dir / n, dst_dir / n)


def build():
    if DIST.exists():
        shutil.rmtree(DIST)
    DIST.mkdir()

    # 算圖機：Worker ＋ Suite
    rn = DIST / 'render-node'
    w = rn / 'NukomfyMS-Worker'
    _copy(ROOT / 'worker' / 'nms_worker', w / 'nms_worker')
    _copy_files(['run_worker.py', 'start_worker.bat', 'worker.example.yaml', 'README.md'],
                ROOT / 'worker', w)
    _copy_files(['LICENSE'], ROOT, w)
    _copy(ROOT / 'comfyui_suite', rn / 'ComfyUI-Nukomfy-Suite')

    # 合成師：Nuke 外掛
    nk = DIST / 'nuke'
    _copy(ROOT / 'nuke' / 'Nukomfy', nk / 'Nukomfy')
    _copy_files(['LICENSE', 'NOTICE'], ROOT / 'nuke', nk)

    # Dispatcher
    dp = DIST / 'dispatcher'
    _copy(ROOT / 'dispatcher' / 'nms_dispatcher', dp / 'nms_dispatcher')
    _copy_files(['pyproject.toml', 'uv.lock', 'README.md'], ROOT / 'dispatcher', dp)
    _copy_files(['LICENSE'], ROOT, dp)
    (dp / 'dispatcher.example.toml').write_bytes(DISPATCHER_EXAMPLE.encode('utf-8'))

    versions = {
        'Worker': _version(ROOT / 'worker' / 'nms_worker' / '__init__.py'),
        'ComfyUI-Nukomfy-Suite': _version(ROOT / 'comfyui_suite' / 'version.py'),
        'Nukomfy（Nuke）': _version(ROOT / 'nuke' / 'Nukomfy' / 'version.py'),
        'Dispatcher': _version(ROOT / 'dispatcher' / 'nms_dispatcher' / '__init__.py'),
    }
    commit = _git('rev-parse', '--short', 'HEAD') or '?'
    dirty = ' （有未 commit 的修改）' if _git('status', '--porcelain') else ''
    lines = [
        '# NukomfyMS 安裝用版本',
        '',
        '由 `tools/build_dist.py` 產生，不要直接改這裡的檔案（下次產生會被覆蓋）。',
        '',
        '- 產生時間：{}'.format(datetime.datetime.now().strftime('%Y-%m-%d %H:%M')),
        '- commit：`{}`{}'.format(commit, dirty),
        '',
        '| 元件 | 版本 |',
        '|---|---|',
    ] + ['| {} | {} |'.format(k, v) for k, v in versions.items()] + [
        '',
        '## 裝到哪裡',
        '',
        '### `render-node/`：每台算圖機',
        '',
        '1. `ComfyUI-Nukomfy-Suite/` 複製到 ComfyUI 的 `custom_nodes/`（取代原本的 Nukomfy Suite）。',
        '   需要的套件見裡面的 `requirements.txt`（OpenImageIO、fileseq）。',
        '2. `NukomfyMS-Worker/` 複製到 ComfyUI 攜帶版的根目錄（和 `python_embeded`、`ComfyUI` 同一層），',
        '   照裡面的 `README.md` 建 `worker.yaml`，執行 `start_worker.bat`。',
        '',
        '### `nuke/`：每台合成師的電腦',
        '',
        '1. `Nukomfy/` 複製到 `~/.nuke/`（取代原本的 Nukomfy）。',
        '2. `~/.nuke/menu.py` 加一行 `import Nukomfy`。',
        '3. Nukomfy > Settings > Jobs > Farm URL 填 Dispatcher 的網址（可由管理者用 settings_overrides 統一設定）。',
        '',
        '### `dispatcher/`：一台內部伺服器',
        '',
        '照裡面的 `README.md` 安裝；設定檔從 `dispatcher.example.toml` 複製成 `dispatcher.toml`。',
        '',
    ]
    (DIST / 'README.md').write_bytes('\n'.join(lines).encode('utf-8'))
    return DIST


if __name__ == '__main__':
    out = build()
    print('dist 已產生：{}'.format(out))
    sys.exit(0)
