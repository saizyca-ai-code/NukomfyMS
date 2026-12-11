"""Add Workflow 的 Farm 區塊：可不可以分段、預設段長（docs/DESIGN.md §6、N20）。

存進 workflow 的 `metadata.json`：`{"farm": {"chunkable": bool, "chunk_size": int}}`。
上游 `add_workflow.py` 只呼叫 `build()`、`prefill()`、`value()`。
"""

from Nukomfy.utils.qt_compat import QtWidgets
from Nukomfy.farm import chunks as farm_chunks

_LABEL_STYLE = 'color:#aaa;font-size:11px;'
_CHECKBOX_STYLE = 'color:#bbb;font-size:11px;'


def build(dialog):
    """建立 Farm 區塊，掛在 `dialog._farm_wf` 上，回傳 QGroupBox。"""
    grp = QtWidgets.QGroupBox('Farm')
    lay = QtWidgets.QHBoxLayout(grp)
    lay.setSpacing(8)
    lay.setContentsMargins(10, 10, 10, 10)

    cb = QtWidgets.QCheckBox('Split frames into chunks')
    cb.setStyleSheet(_CHECKBOX_STYLE)
    cb.setToolTip(
        'When sent to the Farm, the frame range is split into chunks and\n'
        'several render nodes work on it at once.\n\n'
        'Turn on only when every output frame depends on the matching input\n'
        'frame alone (per-frame models). Leave off for video models,\n'
        'frame interpolation, or anything that needs neighbouring frames.')
    lay.addWidget(cb)

    lbl = QtWidgets.QLabel('Default chunk size')
    lbl.setStyleSheet(_LABEL_STYLE)
    lay.addSpacing(12)
    lay.addWidget(lbl)
    spin = QtWidgets.QSpinBox()
    spin.setRange(1, farm_chunks.MAX_CHUNK_SIZE)
    spin.setValue(farm_chunks.DEFAULT_CHUNK_SIZE)
    spin.setSuffix(' frames')
    spin.setToolTip('Frames per chunk. Artists can change it when submitting.')
    spin.setFixedWidth(100)
    lay.addWidget(spin)
    lay.addStretch()

    def _sync(_on=None):
        spin.setEnabled(cb.isChecked())
        lbl.setEnabled(cb.isChecked())

    cb.toggled.connect(_sync)
    _sync()
    dialog._farm_wf = (cb, spin)
    return grp


def prefill(dialog, meta):
    cb, spin = dialog._farm_wf
    cfg = farm_chunks.normalize((meta or {}).get('farm'))
    cb.setChecked(cfg['chunkable'])
    spin.setValue(cfg['chunk_size'])


def value(dialog):
    cb, spin = dialog._farm_wf
    return {'chunkable': cb.isChecked(), 'chunk_size': int(spin.value())}
