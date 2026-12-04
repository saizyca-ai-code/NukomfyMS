"""送出面板的 Farm 選項（docs/DESIGN.md §9.1、N16）。

在機器清單上方加一列：選「Farm」或「指定機器」，Farm 時可設優先權與 Pool。
管理者用 settings_overrides 鎖 `farm_only` 時，只剩 Farm，機器清單隱藏。
上游 `submit_panel.py` 只呼叫 `attach()`／`detach()` 與幾個查詢函式。
"""

import logging

from Nukomfy.utils.qt_compat import QtWidgets, QtCore
from Nukomfy.gui import _dialogs
from Nukomfy.gui._theme import apply_window_chrome
from Nukomfy.gui.ui_state import center_on_screen
from Nukomfy.farm import target

_log = logging.getLogger(__name__)

_GROUP_STYLE = (
    'QGroupBox{border:1px solid #3a3a3a;'
    'border-radius:3px;margin-top:6px;padding-top:10px;}'
    'QGroupBox::title{subcontrol-origin:margin;left:8px;'
    'padding:0 4px;color:#eee;font-weight:bold;}')
_DIM = 'color:#888;'
_OK = 'color:#8bc34a;'
_WARN = 'color:#e0a030;'
_ERR = 'color:#e05050;'


class _CallThread(QtCore.QThread):
    """在背景執行 `fn()`，結果用 `done(ok, value)` 送回 UI 執行緒。"""
    done = QtCore.Signal(bool, object)

    def __init__(self, fn, parent=None):
        super().__init__(parent)
        self._fn = fn
        self._cancelled = False

    def cancel(self):
        self._cancelled = True

    def run(self):
        try:
            value = self._fn()
            ok = True
        except Exception as e:  # 傳回 UI 顯示
            value, ok = e, False
        if not self._cancelled:
            self.done.emit(ok, value)


def _stop(thread):
    if thread is None:
        return None
    try:
        thread.done.disconnect()
    except (RuntimeError, TypeError):
        pass
    thread.cancel()
    if thread.isRunning():
        # 跟上游 stop_worker 一樣：不等、不刪，讓它自己跑完（避免關視窗時卡住 Nuke）
        thread.setParent(None)
        _orphans.append(thread)
        thread.finished.connect(lambda t=thread: _orphans.remove(t) if t in _orphans else None)
    return None


_orphans = []


class FarmTargetBar(QtWidgets.QGroupBox):
    modeChanged = QtCore.Signal(bool)  # True = Farm

    def __init__(self, farm_only=False, parent=None):
        super().__init__('Target', parent)
        self.setStyleSheet(_GROUP_STYLE)
        self._farm_only = farm_only
        self._thread = None
        self.last_status = None

        lay = QtWidgets.QHBoxLayout(self)
        lay.setContentsMargins(10, 0, 10, 8)
        lay.setSpacing(10)

        self._rb_farm = QtWidgets.QRadioButton('Farm')
        self._rb_farm.setStyleSheet('font-weight:bold;')
        self._rb_farm.setToolTip(
            'Send the job to the render farm queue.\n'
            'The Dispatcher hands each batch to a free render node.')
        lay.addWidget(self._rb_farm)

        self._status = QtWidgets.QLabel('Checking…')
        self._status.setStyleSheet(_DIM)
        lay.addWidget(self._status)
        lay.addSpacing(16)

        lay.addWidget(QtWidgets.QLabel('Priority'))
        self._priority = QtWidgets.QSpinBox()
        self._priority.setRange(0, 100)
        self._priority.setValue(target.default_priority())
        self._priority.setToolTip(
            '0-100, higher runs first. Anyone can change it later\n'
            'in Render Manager > Farm.')
        self._priority.setFixedWidth(60)
        lay.addWidget(self._priority)

        lay.addWidget(QtWidgets.QLabel('Pool'))
        self._pool = QtWidgets.QComboBox()
        self._pool.addItem('Any', '')
        self._pool.setToolTip(
            'Only render nodes in this pool take the job.\n'
            '"Any" lets every node take it.')
        self._pool.setMinimumWidth(120)
        lay.addWidget(self._pool)

        # 影格分段（§6、N20）：workflow 標成可分段才顯示
        self._chunk_lbl = QtWidgets.QLabel('Chunk')
        lay.addWidget(self._chunk_lbl)
        self._chunk = QtWidgets.QSpinBox()
        self._chunk.setRange(0, 100000)
        self._chunk.setSpecialValueText('Off')
        self._chunk.setSuffix(' fr')
        self._chunk.setFixedWidth(80)
        self._chunk.setToolTip(
            'Frames per chunk. Each chunk is a separate task, so several\n'
            'render nodes can work on the same shot. 0 = do not split.')
        lay.addWidget(self._chunk)
        self._chunk_info = QtWidgets.QLabel('')
        self._chunk_info.setStyleSheet(_DIM)
        lay.addWidget(self._chunk_info)
        self._chunkable = False
        self.set_chunkable(False)

        lay.addStretch(1)

        self._rb_machine = QtWidgets.QRadioButton('Specific machine (below)')
        lay.addWidget(self._rb_machine)
        if farm_only:
            self._rb_machine.hide()
            self._rb_farm.setEnabled(False)

        self._group = QtWidgets.QButtonGroup(self)
        self._group.addButton(self._rb_farm)
        self._group.addButton(self._rb_machine)
        self._rb_farm.setChecked(True)
        self._rb_farm.toggled.connect(self._on_toggled)

    # ------------------------------------------------------------------
    def farm_selected(self):
        return self._farm_only or self._rb_farm.isChecked()

    def priority(self):
        return int(self._priority.value())

    def pool_ids(self):
        pid = self._pool.currentData()
        return [pid] if pid else []

    def chunk_size(self):
        return int(self._chunk.value()) if self._chunkable else 0

    def set_chunkable(self, chunkable, default_size=0):
        self._chunkable = bool(chunkable)
        if chunkable:
            self._chunk.setValue(int(default_size))
        for w in (self._chunk_lbl, self._chunk, self._chunk_info):
            w.setVisible(self._chunkable)

    def set_chunk_info(self, text, warn=False):
        self._chunk_info.setText(text)
        self._chunk_info.setStyleSheet(_WARN if warn else _DIM)

    def set_farm_selected(self, on):
        if self._farm_only:
            return
        (self._rb_farm if on else self._rb_machine).setChecked(True)

    def _on_toggled(self, _checked):
        on = self.farm_selected()
        for w in (self._priority, self._pool, self._chunk):
            w.setEnabled(on)
        self.modeChanged.emit(on)

    # ------------------------------------------------------------------
    def refresh(self):
        self._thread = _stop(self._thread)
        c = target.client(timeout=5.0)

        def _fetch():
            from Nukomfy.farm.compat import check_machine
            reach = check_machine(None, client=c)
            pools = c.list_pools() if reach.get('online') else []
            return reach, pools

        self._thread = _CallThread(_fetch, self)
        self._thread.done.connect(self._on_fetched)
        self._thread.start()

    def _on_fetched(self, ok, value):
        self._thread = None
        if not ok:
            value = ({'online': False, 'error': str(value)}, [])
        reach, pools = value
        self.last_status = reach
        if not reach.get('online'):
            self._status.setText('Farm unreachable')
            self._status.setStyleSheet(_ERR)
            self._status.setToolTip(str(reach.get('error', '')))
            return
        n, idle, q = reach['workers_online'], reach['workers_idle'], reach['tasks_queued']
        self._status.setText('{} node{} online · {} idle · {} queued'.format(
            n, '' if n == 1 else 's', idle, q))
        self._status.setStyleSheet(_OK if n else _WARN)
        self._status.setToolTip('' if n else 'No render node is online right now.')
        current = self._pool.currentData()
        self._pool.blockSignals(True)
        self._pool.clear()
        self._pool.addItem('Any', '')
        for p in pools:
            self._pool.addItem(p.get('name') or p.get('id'), p.get('id'))
        idx = self._pool.findData(current)
        self._pool.setCurrentIndex(idx if idx >= 0 else 0)
        self._pool.blockSignals(False)

    def stop(self):
        self._thread = _stop(self._thread)
        timer = getattr(self, '_chunk_timer', None)
        if timer is not None:
            timer.stop()


# ----------------------------------------------------------------------
# submit_panel 接線用
# ----------------------------------------------------------------------
def attach(panel, top_lay, machines_grp, refresh_btn=None):
    """在機器清單上方插入 Farm 選項列。沒設定 Dispatcher 時什麼都不做。"""
    panel._farm_bar = None
    if not target.farm_enabled():
        return None
    only = target.farm_only()
    bar = FarmTargetBar(farm_only=only, parent=panel)
    top_lay.insertWidget(0, bar)

    def _apply(on):
        machines_grp.setEnabled(not on)

    bar.modeChanged.connect(_apply)
    if only:
        machines_grp.hide()
    _apply(bar.farm_selected())
    panel._farm_bar = bar
    bar.refresh()
    QtCore.QTimer.singleShot(0, lambda: _init_chunking(panel, bar))
    return bar


# ----------------------------------------------------------------------
# 影格分段（§6、N20）
# ----------------------------------------------------------------------
def _init_chunking(panel, bar):
    """讀 workflow 的 Farm 設定；可分段時顯示 Chunk 欄並定時更新預估段數。"""
    from Nukomfy.farm import chunks as farm_chunks
    try:
        from Nukomfy.gui.submit_panel import _resolve_workflow_path
        path = _resolve_workflow_path(panel._workflow_id, panel._workflow_path)
    except Exception:
        _log.exception('Farm chunk settings lookup failed')
        path = None
    cfg = farm_chunks.read_settings(path)
    try:
        bar.set_chunkable(cfg['chunkable'], cfg['chunk_size'])
    except RuntimeError:  # 面板已關
        return
    if not cfg['chunkable']:
        return

    def _tick():
        try:
            chunks, reason = chunk_plan(panel)
            bar.set_chunk_info(farm_chunks.describe(chunks, reason, True),
                               warn=bool(reason))
        except RuntimeError:  # 面板已關，timer 跟著 bar 一起刪
            return
        except Exception:
            _log.debug('chunk preview failed', exc_info=True)

    bar._chunk_timer = QtCore.QTimer(bar)
    bar._chunk_timer.setInterval(700)
    bar._chunk_timer.timeout.connect(_tick)
    bar._chunk_timer.start()
    bar._chunk.valueChanged.connect(lambda _v: _tick())
    _tick()


def chunk_plan(panel, input_ranges=None, output_params=None, batch_count=None):
    """依送出面板目前的設定算分段。沒選 Farm 或不可分段時回傳 (None, '')。

    `input_ranges` 是上游的 [(param, (first, last))]；送出流程傳入它實際用的，
    預覽時省略就從面板現在的值算。
    """
    from Nukomfy.farm import chunks as farm_chunks
    bar = getattr(panel, '_farm_bar', None)
    if bar is None or not bar.farm_selected() or not bar.chunk_size():
        return None, ''
    if input_ranges is None:
        input_params = [p for p in panel._gizmo_params
                        if p.get('role') == 'input' and p.get('enabled', True)]
        input_ranges = panel._build_full_input_ranges(input_params)
    if output_params is None:
        output_params = [p for p in panel._gizmo_params
                         if p.get('role') == 'output' and p.get('enabled', True)]
    return farm_chunks.plan(
        True, bar.chunk_size(),
        [(p.get('io_mode'), fr[0], fr[1]) for p, fr in input_ranges],
        [p.get('io_mode') for p in output_params],
        panel._batch_value() if batch_count is None else batch_count)


def detach(panel):
    bar = getattr(panel, '_farm_bar', None)
    if bar is not None:
        bar.stop()


def farm_selected(panel):
    bar = getattr(panel, '_farm_bar', None)
    return bar is not None and bar.farm_selected()


def target_machine(machine_id):
    """上游 `machine_manager.get(mid)` 的替代：Farm 的 id 回傳 FarmMachine。"""
    if machine_id == target.FARM_MACHINE_ID:
        return target.FarmMachine()
    from Nukomfy.client.machines import machine_manager
    return machine_manager.get(machine_id)


def warn_unreachable(parent, reach):
    _dialogs.warn(
        parent, 'Farm unreachable',
        'Could not reach the Farm (Dispatcher).\n\n'
        'Details: {}\n\n'
        'Check the Farm URL in Settings > Jobs, or ask the farm admin.'.format(
            reach.get('error', 'no response')))


def warn_no_nodes(parent):
    _dialogs.warn(
        parent, 'No render node online',
        'No render node is online, so the workflow cannot be checked '
        'against the Farm.\n\nTry again when a render node is back online.')


def make_batch(panel, nk_path, node_name, workflow_name, output_paths,
               batch_count, submitted_by, submitter_host):
    from Nukomfy.farm import jobs as farm_jobs
    bar = panel._farm_bar
    return farm_jobs.FarmBatch(
        name=farm_jobs.job_name(nk_path, node_name),
        submitted_by=submitted_by,
        submitter_host=submitter_host,
        priority=bar.priority() if bar else target.default_priority(),
        pool_ids=bar.pool_ids() if bar else [],
        metadata=farm_jobs.build_metadata(
            nk_path, node_name, workflow_name, output_paths, batch_count))


def show_success_dialog(job):
    """Farm 版的「Job sent」：顯示 job 名稱、task 數與警告。"""
    dlg = QtWidgets.QDialog()
    dlg.setWindowTitle('Job sent to Farm')
    dlg.setMinimumWidth(360)
    dlg.setWindowFlags(dlg.windowFlags() | QtCore.Qt.Window)
    apply_window_chrome(dlg)
    lay = QtWidgets.QVBoxLayout(dlg)
    lay.setContentsMargins(20, 20, 20, 16)
    lay.setSpacing(12)

    n = len(job.get('tasks') or [])
    msg = QtWidgets.QLabel('Job sent to the Farm queue.\n{} ({} task{}, priority {})'.format(
        job.get('name', ''), n, '' if n == 1 else 's', job.get('priority', '')))
    msg.setStyleSheet('color:#ccc;font-size:13px;')
    msg.setAlignment(QtCore.Qt.AlignCenter)
    lay.addWidget(msg)
    for w in job.get('warnings') or []:
        lbl = QtWidgets.QLabel(w.get('message') or w.get('code') or '')
        lbl.setWordWrap(True)
        lbl.setStyleSheet(_WARN)
        lay.addWidget(lbl)

    row = QtWidgets.QHBoxLayout()
    row.addStretch()
    open_btn = QtWidgets.QPushButton('Farm Queue')
    open_btn.setFixedHeight(28)
    open_btn.setStyleSheet('QPushButton{font-weight:bold;}')
    open_btn.setAutoDefault(False)

    def _open():
        dlg.accept()
        from Nukomfy.gui.render_queue_panel import show_render_queue
        QtCore.QTimer.singleShot(
            0, lambda: show_render_queue(expand_machine_id=target.FARM_MACHINE_ID))

    open_btn.clicked.connect(_open)
    row.addWidget(open_btn)
    close_btn = QtWidgets.QPushButton('Close')
    close_btn.setFixedHeight(28)
    close_btn.setDefault(True)
    close_btn.clicked.connect(dlg.accept)
    row.addWidget(close_btn)
    row.addStretch()
    lay.addLayout(row)
    dlg.adjustSize()
    center_on_screen(dlg)
    dlg.exec_()
