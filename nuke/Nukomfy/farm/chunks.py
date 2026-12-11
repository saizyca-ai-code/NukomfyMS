"""影格分段的純邏輯（docs/DESIGN.md §6、N20）。

不 import nuke，可以直接跑自動測試（nuke/tests/test_farm_chunks.py）。

- 段長、可不可分段由 TD 存在 workflow 的 `metadata.json`（`farm.chunkable`、
  `farm.chunk_size`），送出面板可改段長，0 = 不切。
- 只有「所有輸出都是序列、所有序列輸入影格數相同」才切；不符合就整段一個
  task，`plan()` 回傳原因給送出面板顯示。
- 假設輸出第 i 格對應輸入第 i 格；第 k 段的輸入、輸出起始格都位移 k·段長。
"""

import json
import os

DEFAULT_CHUNK_SIZE = 10
MAX_CHUNK_SIZE = 100000


def read_settings(workflow_path):
    """讀 workflow 資料夾裡 `metadata.json` 的 Farm 設定。讀不到就當不可分段。

    回傳 `{'chunkable': bool, 'chunk_size': int}`。
    """
    out = {'chunkable': False, 'chunk_size': DEFAULT_CHUNK_SIZE}
    if not workflow_path:
        return out
    meta_path = os.path.join(os.path.dirname(workflow_path), 'metadata.json')
    try:
        with open(meta_path, 'r', encoding='utf-8') as f:
            meta = json.load(f) or {}
    except (OSError, ValueError):
        return out
    return normalize(meta.get('farm'))


def normalize(farm):
    """`metadata.json` 的 `farm` 欄位 -> 合法的設定（欄位缺漏或型別錯都有預設）。"""
    farm = farm if isinstance(farm, dict) else {}
    try:
        size = int(farm.get('chunk_size', DEFAULT_CHUNK_SIZE))
    except (TypeError, ValueError):
        size = DEFAULT_CHUNK_SIZE
    return {
        'chunkable': bool(farm.get('chunkable', False)),
        'chunk_size': max(1, min(MAX_CHUNK_SIZE, size)),
    }


def plan(chunkable, chunk_size, input_ranges, output_modes, batch_count=1):
    """決定要不要切、怎麼切。

    - `input_ranges`：每條輸入 `(io_mode, first, last)`，io_mode 是上游的
      'Sequence' 或 'Single'。
    - `output_modes`：每個輸出的 io_mode（'Single' = 單張）。

    回傳 `(chunks, reason)`：
    - `chunks` 是 None（不切，整段一個 task）或 list of
      `{'index', 'offset', 'count'}`（offset 從 0 起，相對各輸入／輸出的起始格）。
    - `reason`：不切的原因（給送出面板顯示）；TD 沒開分段、段長 0、或影格數
      不超過一段時是空字串。
    """
    if not chunkable:
        return None, ''
    try:
        n = int(chunk_size)
    except (TypeError, ValueError):
        n = 0
    if n <= 0:
        return None, ''
    if int(batch_count or 1) > 1:
        return None, 'Batch count is more than 1.'
    if any(m == 'Single' for m in output_modes):
        return None, 'An output writes a single frame.'
    seq = [(first, last) for mode, first, last in input_ranges if mode == 'Sequence']
    if not seq:
        return None, 'No sequence input to split.'
    lengths = {last - first + 1 for first, last in seq}
    if len(lengths) > 1:
        return None, 'Sequence inputs have different frame counts.'
    total = lengths.pop()
    if total <= n:
        return None, ''
    chunks = []
    off = 0
    while off < total:
        chunks.append({'index': len(chunks), 'offset': off, 'count': min(n, total - off)})
        off += n
    return chunks, ''


def describe(chunks, reason, chunkable):
    """送出面板 Chunk 列的說明文字。"""
    if not chunkable:
        return ''
    if chunks:
        return '{} chunks'.format(len(chunks))
    return reason or 'One chunk'


def apply(prompt, chunk, input_params, input_ranges, output_params, output_starts):
    """把第 k 段套到一份 API prompt（就地修改）。

    - 序列輸入的 `NukomfyRead`：`first_frame`／`last_frame` 改成該段範圍。
    - `NukomfyWrite`：`frame_start` = 該輸出起始格 + offset。

    `input_ranges` 對齊 `input_params`，每項 `(first, last)`。
    回傳 `(frame_first, frame_last)`：該段在第一條序列輸入上的範圍（Dispatcher task 顯示用）。
    """
    off, cnt = chunk['offset'], chunk['count']
    seg = None
    for p, (first, _last) in zip(input_params, input_ranges):
        if p.get('io_mode') != 'Sequence':
            continue
        a, b = first + off, first + off + cnt - 1
        if seg is None:
            seg = (a, b)
        nid = str(p.get('target_node_id', ''))
        node = prompt.get(nid)
        if node and node.get('class_type') == 'NukomfyRead':
            node['inputs']['first_frame'] = a
            node['inputs']['last_frame'] = b
    for i, p in enumerate(output_params):
        nid = str(p.get('target_node_id', ''))
        node = prompt.get(nid)
        if node and node.get('class_type') == 'NukomfyWrite':
            start = output_starts[i] if i < len(output_starts) else 1
            node['inputs']['frame_start'] = start + off
    return seg or (None, None)


def output_entries(entries, chunk):
    """本機紀錄的 `nfy_output_ranges`：每段記自己的範圍（序列輸出的結尾已知）。"""
    off, cnt = chunk['offset'], chunk['count']
    out = []
    for e in entries:
        start = e['start'] + off
        out.append(dict(e, start=start, end=start + cnt - 1))
    return out


def input_entries(entries, chunk):
    """本機紀錄的 `nfy_input_ranges`：序列輸入改成該段範圍，單張不變。"""
    off, cnt = chunk['offset'], chunk['count']
    out = []
    for e in entries:
        if e.get('io_mode') == 'Sequence':
            start = e['start'] + off
            out.append(dict(e, start=start, end=start + cnt - 1))
        else:
            out.append(dict(e))
    return out


def iterations(batch_count, chunks):
    """上游 batch 迴圈改成走 (batch_idx, chunk)：不分段時 chunk 是 None。"""
    if chunks:
        return [(0, c) for c in chunks]
    return [(i, None) for i in range(int(batch_count or 1))]
