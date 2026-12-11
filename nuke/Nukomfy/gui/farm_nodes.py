"""Farm 分頁的「Render Nodes」子分頁：算圖機狀態與管理（docs/DESIGN.md §9.4、N21、N22）。

- 誰都看得到各台 Worker 的狀態；管理操作要 Dispatcher 的管理密碼（第一次操作時問，
  記到關 Nuke）。
- 模式（Activate／Drain／Disable）、ComfyUI（Start／Stop／Restart／Free memory）、
  移除離線的 Worker、Pool、ComfyUI 啟動參數（§8.4）。
"""

import datetime
import logging

from Nukomfy.utils.qt_compat import QtWidgets, QtCore, QtGui
from Nukomfy.gui import _dialogs
from Nukomfy.gui._theme import apply_window_chrome
from Nukomfy.gui.farm_submit import _CallThread, _stop
from Nukomfy.farm import admin as farm_admin
from Nukomfy.farm import launch_text
from Nukomfy.farm import target
from Nukomfy.farm.api import FarmError

_log = logging.getLogger(__name__)

POLL_MS = 5000

_COLS = ('Name', 'Status', 'Mode', 'ComfyUI', 'Task', 'GPU', 'VRAM free', 'Pools',
         'Version', 'Launch config')
(C_NAME, C_STATUS, C_MODE, C_COMFY, C_TASK, C_GPU, C_VRAM, C_POOLS, C_VER, C_LAUNCH) = range(len(_COLS))
_WIDTHS = (150, 70, 80, 110, 120, 190, 90, 140, 110, 150)

_COLOR = {
    'online': '#8bc34a', 'offline': '#e05050',
    'active': '#8bc34a', 'draining': '#e0a030', 'disabled': '#888888',
    'running': '#8bc34a', 'starting': '#4fc3f7', 'stopping': '#e0a030',
    'stopped': '#888888', 'unreachable': '#e05050',
}

_TREE_STYLE = (
    'QTreeWidget{background:#252525;color:#ccc;border:1px solid #3a3a3a;'
    'alternate-background-color:#2a2a2a;}'
    'QTreeWidget::item{color:#ccc;padding:2px 0;}'
    'QTreeWidget::item:selected{background:#4a4a2a;color:#fff;}'
    'QHeaderView::section{background:#1e1e1e;color:#aaa;padding:4px;'
    'font-weight:bold;border:none;border-right:1px solid #333;}')

_ROLE_ID = QtCore.Qt.UserRole


# ----------------------------------------------------------------------
# 管理密碼
# ----------------------------------------------------------------------
def ask_password(parent):
    pw, ok = QtWidgets.QInputDialog.getText(
        parent, 'Farm admin password',
        'Admin password of the Farm (Dispatcher).\n'
        'It is kept until Nuke closes and never saved to disk.',
        QtWidgets.QLineEdit.Password)
    return pw if ok else None


def run_admin(parent, fn):
    """執行管理操作；取消回傳 None，錯誤顯示對話框後回傳 None。"""
    try:
        return farm_admin.run(fn, lambda: ask_password(parent))
    except FarmError as e:
        _dialogs.warn(parent, 'Farm', str(e))
        return None


def _gpu_text(w):
    gpus = w.get('gpus') or []
    if not gpus:
        return '', ''
    names = ', '.join(g.get('name', '') for g in gpus)
    vram = ', '.join('{:.1f} / {:.1f} GB'.format(
        (g.get('vram_free_mb') or 0) / 1024.0, (g.get('vram_total_mb') or 0) / 1024.0) for g in gpus)
    return names, vram


def _launch_text(w):
    err = w.get('launch_error')
    if err:
        return 'error (v{})'.format(err.get('version', '?')), True
    if w.get('comfyui_mode') != 'managed':
        return 'attach', False
    v, applied = w.get('launch_version'), w.get('launch_applied_version')
    if applied is not None and v != applied:
        return 'pending v{} (now v{})'.format(v, applied), False
    return 'v{}'.format(v), False


class FarmNodesWidget(QtWidgets.QWidget):
    def __init__(self, parent=None):
        super().__init__(parent)
        self._workers = []
        self._pools = []
        self._thread = None
        self._build()
        self._timer = QtCore.QTimer(self)
        self._timer.setInterval(POLL_MS)
        self._timer.timeout.connect(self._poll)

    # ------------------------------------------------------------------
    def _build(self):
        lay = QtWidgets.QVBoxLayout(self)
        lay.setContentsMargins(10, 10, 10, 10)
        lay.setSpacing(8)

        tb = QtWidgets.QHBoxLayout()
        self._status = QtWidgets.QLabel('')
        self._status.setStyleSheet('color:#888;')
        tb.addWidget(self._status)
        tb.addStretch(1)
        self._logout = QtWidgets.QPushButton('Forget password')
        self._logout.setFixedHeight(24)
        self._logout.setToolTip('Ask for the admin password again next time.')
        self._logout.clicked.connect(self._forget)
        tb.addWidget(self._logout)
        rb = QtWidgets.QPushButton('Refresh')
        rb.setFixedHeight(24)
        rb.clicked.connect(lambda: self._poll(force=True))
        tb.addWidget(rb)
        lay.addLayout(tb)

        self._tree = QtWidgets.QTreeWidget()
        self._tree.setColumnCount(len(_COLS))
        self._tree.setHeaderLabels(list(_COLS))
        self._tree.setRootIsDecorated(False)
        self._tree.setAlternatingRowColors(True)
        self._tree.setUniformRowHeights(True)
        self._tree.setSelectionMode(QtWidgets.QAbstractItemView.ExtendedSelection)
        self._tree.setStyleSheet(_TREE_STYLE)
        for i, wd in enumerate(_WIDTHS):
            self._tree.setColumnWidth(i, wd)
        self._tree.itemSelectionChanged.connect(self._update_buttons)
        self._tree.setContextMenuPolicy(QtCore.Qt.CustomContextMenu)
        self._tree.customContextMenuRequested.connect(self._on_context_menu)
        lay.addWidget(self._tree, 1)

        bb = QtWidgets.QHBoxLayout()
        self._btns = {}

        def _add(key, label, tip):
            b = QtWidgets.QPushButton(label)
            b.setFixedHeight(24)
            b.setToolTip(tip)
            b.clicked.connect(lambda _c=False, k=key: self._do(k))
            bb.addWidget(b)
            self._btns[key] = b

        _add('active', 'Activate', 'Take new tasks again')
        _add('draining', 'Drain', 'Finish the current task, then stop taking new ones')
        _add('disabled', 'Disable', 'Stop taking tasks (the current task keeps running)')
        bb.addSpacing(16)
        _add('start', 'Start ComfyUI', 'Start ComfyUI (managed nodes only)')
        _add('stop', 'Stop ComfyUI', 'Stop ComfyUI (managed nodes only)')
        _add('restart', 'Restart ComfyUI', 'Restart ComfyUI (managed nodes only)')
        _add('free', 'Free memory', 'Unload models and free GPU memory')
        bb.addSpacing(16)
        _add('pools', 'Pools…', 'Manage pools and which pools these nodes serve')
        _add('launch', 'Launch config…', 'ComfyUI launch arguments (shared default and per node)')
        _add('remove', 'Remove', 'Remove an offline node from the list')
        bb.addStretch(1)
        lay.addLayout(bb)
        self._update_buttons()

    # ------------------------------------------------------------------
    # 輪詢
    # ------------------------------------------------------------------
    def showEvent(self, event):
        super().showEvent(event)
        if not self._timer.isActive():
            self._timer.start()
        self._poll()

    def hideEvent(self, event):
        self._timer.stop()
        super().hideEvent(event)

    def stop(self):
        self._timer.stop()
        self._thread = _stop(self._thread)

    def _poll(self, force=False):
        if self._thread is not None and not force:
            return
        self._thread = _stop(self._thread)
        c = target.client(timeout=8.0)
        self._thread = _CallThread(lambda: (c.list_workers(), c.list_pools()), self)
        self._thread.done.connect(self._on_fetched)
        self._thread.start()

    def _on_fetched(self, ok, value):
        self._thread = None
        if not ok:
            self._status.setText('Farm unreachable')
            self._status.setStyleSheet('color:#e05050;')
            self._status.setToolTip(str(value))
            return
        self._workers, self._pools = value
        online = sum(1 for w in self._workers if w.get('status') == 'online')
        self._status.setText('{} node{} · {} online · updated {}'.format(
            len(self._workers), '' if len(self._workers) == 1 else 's', online,
            datetime.datetime.now().strftime('%H:%M:%S')))
        self._status.setStyleSheet('color:#888;')
        self._status.setToolTip('')
        self._render()

    def _render(self):
        sel = set(self._selected_ids())
        tree = self._tree
        tree.blockSignals(True)
        tree.clear()
        for w in self._workers:
            it = QtWidgets.QTreeWidgetItem()
            it.setData(0, _ROLE_ID, w['id'])
            it.setText(C_NAME, w.get('name', ''))
            it.setToolTip(C_NAME, '{}\nComfyUI: {}'.format(w.get('id', ''), w.get('comfyui_url') or ''))
            for col, key in ((C_STATUS, 'status'), (C_MODE, 'mode')):
                it.setText(col, w.get(key, ''))
                it.setForeground(col, QtGui.QBrush(QtGui.QColor(_COLOR.get(w.get(key), '#ccc'))))
            cs = w.get('comfyui_state') or ''
            it.setText(C_COMFY, '{} ({})'.format(cs, w.get('comfyui_mode', '')) if cs else '')
            it.setForeground(C_COMFY, QtGui.QBrush(QtGui.QColor(_COLOR.get(cs, '#ccc'))))
            t = w.get('task')
            it.setText(C_TASK, '{} {:d}%'.format(t.get('status', ''), int(round((t.get('progress') or 0) * 100)))
                       if t else '')
            gpu, vram = _gpu_text(w)
            it.setText(C_GPU, gpu)
            it.setText(C_VRAM, vram)
            it.setText(C_POOLS, ', '.join(p.get('name') or p.get('id') for p in w.get('pools') or []))
            it.setText(C_VER, 'Worker {} · ComfyUI {}'.format(
                w.get('agent_version') or '?', w.get('comfyui_version') or '?'))
            text, bad = _launch_text(w)
            it.setText(C_LAUNCH, text)
            if bad:
                it.setForeground(C_LAUNCH, QtGui.QBrush(QtGui.QColor('#e05050')))
                err = w.get('launch_error') or {}
                it.setToolTip(C_LAUNCH, '{}\n\n{}'.format(err.get('message', ''), err.get('log_tail', '')))
            tree.addTopLevelItem(it)
            if w['id'] in sel:
                it.setSelected(True)
        tree.blockSignals(False)
        self._update_buttons()

    # ------------------------------------------------------------------
    # 選取與按鈕
    # ------------------------------------------------------------------
    def _selected_ids(self):
        return [it.data(0, _ROLE_ID) for it in self._tree.selectedItems()]

    def _selected(self):
        ids = set(self._selected_ids())
        return [w for w in self._workers if w['id'] in ids]

    def _update_buttons(self):
        sel = self._selected()
        managed = bool(sel) and all(w.get('comfyui_mode') == 'managed' for w in sel)
        for k, b in self._btns.items():
            if k in ('start', 'stop', 'restart'):
                b.setEnabled(managed)
            elif k == 'remove':
                b.setEnabled(bool(sel) and all(w.get('status') != 'online' for w in sel))
            elif k in ('pools', 'launch'):
                b.setEnabled(True)
            else:
                b.setEnabled(bool(sel))
        self._logout.setEnabled(farm_admin.has_password())

    def _forget(self):
        farm_admin.clear()
        self._update_buttons()

    def _on_context_menu(self, pos):
        if not self._tree.itemAt(pos):
            return
        self._update_buttons()
        menu = QtWidgets.QMenu(self)
        for k, b in self._btns.items():
            a = menu.addAction(b.text())
            a.setEnabled(b.isEnabled())
            a.triggered.connect(lambda _c=False, key=k: self._do(key))
        menu.exec_(self._tree.viewport().mapToGlobal(pos))

    # ------------------------------------------------------------------
    # 操作
    # ------------------------------------------------------------------
    def _do(self, action):
        sel = self._selected()
        c = target.client(timeout=10.0)
        if action == 'pools':
            PoolsDialog(c, self._pools, sel, self).exec_()
            self._poll(force=True)
            return
        if action == 'launch':
            LaunchConfigDialog(c, self._workers, sel[0] if len(sel) == 1 else None, self).exec_()
            self._poll(force=True)
            return
        if not sel:
            return
        names = ', '.join(w.get('name', '') for w in sel)
        force = False
        if action in ('stop', 'restart'):
            busy = [w for w in sel if w.get('task')]
            if busy:
                choice = _ask_busy(self, action, busy)
                if choice is None:
                    return
                force = choice
        elif action == 'remove':
            if _dialogs.ask(self, 'Remove', 'Remove {} from the list?\n\n'
                            'A node that comes back online registers again.'.format(names),
                            QtWidgets.QMessageBox.Yes | QtWidgets.QMessageBox.No) != QtWidgets.QMessageBox.Yes:
                return

        def _run(pw):
            errors = []
            for w in sel:
                try:
                    if action in ('active', 'draining', 'disabled'):
                        c.set_worker_mode(pw, w['id'], action)
                    elif action == 'remove':
                        c.delete_worker(pw, w['id'])
                    else:
                        c.comfyui_action(pw, w['id'], action, force=force)
                except FarmError as e:
                    if e.status == 401:
                        raise
                    errors.append('{}: {}'.format(w.get('name', ''), e))
            return errors

        QtWidgets.QApplication.setOverrideCursor(QtCore.Qt.WaitCursor)
        try:
            errors = run_admin(self, _run)
        finally:
            QtWidgets.QApplication.restoreOverrideCursor()
        if errors:
            _dialogs.warn(self, 'Farm', '\n'.join(errors[:8]))
        self._update_buttons()
        self._poll(force=True)


def _ask_busy(parent, action, busy):
    """有 task 在跑時：等做完（False）、立刻中斷（True）或取消（None）。"""
    box = QtWidgets.QMessageBox(parent)
    box.setWindowTitle('{} ComfyUI'.format(action.capitalize()))
    box.setText('{} {} running a task.'.format(
        ', '.join(w.get('name', '') for w in busy), 'is' if len(busy) == 1 else 'are'))
    box.setInformativeText(
        'Wait: {} after the current task finishes.\n'
        'Interrupt now: the task goes back to the queue and runs again later.'.format(action))
    wait = box.addButton('Wait for the task', QtWidgets.QMessageBox.AcceptRole)
    now = box.addButton('Interrupt now', QtWidgets.QMessageBox.DestructiveRole)
    box.addButton(QtWidgets.QMessageBox.Cancel)
    box.setDefaultButton(wait)
    box.exec_()
    if box.clickedButton() is wait:
        return False
    if box.clickedButton() is now:
        return True
    return None


# ----------------------------------------------------------------------
# Pool
# ----------------------------------------------------------------------
class PoolsDialog(QtWidgets.QDialog):
    """左邊管理 pool（新增／改名／刪除）；有選 node 時右邊勾選它們服務的 pool 與順序。"""

    def __init__(self, client, pools, workers, parent=None):
        super().__init__(parent)
        self.setWindowTitle('Pools')
        self.setMinimumSize(560, 360)
        apply_window_chrome(self)
        self._c = client
        self._pools = list(pools or [])
        self._workers = list(workers or [])
        lay = QtWidgets.QHBoxLayout(self)

        left = QtWidgets.QVBoxLayout()
        left.addWidget(QtWidgets.QLabel('All pools'))
        self._list = QtWidgets.QListWidget()
        left.addWidget(self._list, 1)
        row = QtWidgets.QHBoxLayout()
        for label, fn in (('Add…', self._add), ('Rename…', self._rename), ('Delete', self._delete)):
            b = QtWidgets.QPushButton(label)
            b.clicked.connect(fn)
            row.addWidget(b)
        left.addLayout(row)
        lay.addLayout(left, 1)

        self._assign = None
        if self._workers:
            right = QtWidgets.QVBoxLayout()
            names = ', '.join(w.get('name', '') for w in self._workers)
            lbl = QtWidgets.QLabel('Pools served by {}\n(top = first priority)'.format(names))
            lbl.setWordWrap(True)
            right.addWidget(lbl)
            self._assign = QtWidgets.QListWidget()
            right.addWidget(self._assign, 1)
            row2 = QtWidgets.QHBoxLayout()
            for label, d in (('Up', -1), ('Down', 1)):
                b = QtWidgets.QPushButton(label)
                b.clicked.connect(lambda _c=False, dd=d: self._move(dd))
                row2.addWidget(b)
            save = QtWidgets.QPushButton('Save for these nodes')
            save.clicked.connect(self._save_assign)
            row2.addWidget(save)
            right.addLayout(row2)
            lay.addLayout(right, 1)
        self._fill()

    def _fill(self):
        self._list.clear()
        for p in self._pools:
            it = QtWidgets.QListWidgetItem(p.get('name') or p['id'])
            it.setData(_ROLE_ID, p['id'])
            self._list.addItem(it)
        if self._assign is None:
            return
        first = (self._workers[0].get('pools') or []) if self._workers else []
        order = [p['id'] for p in first]
        ordered = sorted(self._pools, key=lambda p: order.index(p['id']) if p['id'] in order else len(order))
        self._assign.clear()
        for p in ordered:
            it = QtWidgets.QListWidgetItem(p.get('name') or p['id'])
            it.setData(_ROLE_ID, p['id'])
            it.setFlags(it.flags() | QtCore.Qt.ItemIsUserCheckable)
            it.setCheckState(QtCore.Qt.Checked if p['id'] in order else QtCore.Qt.Unchecked)
            self._assign.addItem(it)

    def _reload(self):
        try:
            self._pools = self._c.list_pools()
        except FarmError as e:
            _dialogs.warn(self, 'Pools', str(e))
        self._fill()

    def _current(self):
        it = self._list.currentItem()
        return it.data(_ROLE_ID) if it else None

    def _add(self):
        name, ok = QtWidgets.QInputDialog.getText(self, 'Add pool', 'Pool name:')
        if ok and name.strip():
            run_admin(self, lambda pw: self._c.create_pool(pw, name.strip()))
            self._reload()

    def _rename(self):
        pid = self._current()
        if not pid:
            return
        old = self._list.currentItem().text()
        name, ok = QtWidgets.QInputDialog.getText(self, 'Rename pool', 'Pool name:', text=old)
        if ok and name.strip() and name.strip() != old:
            run_admin(self, lambda pw: self._c.update_pool(pw, pid, name.strip()))
            self._reload()

    def _delete(self):
        pid = self._current()
        if not pid:
            return
        if _dialogs.ask(self, 'Delete pool',
                        'Delete pool "{}"?\n\nQueued jobs that asked for it can then run on any node.'.format(
                            self._list.currentItem().text()),
                        QtWidgets.QMessageBox.Yes | QtWidgets.QMessageBox.No) != QtWidgets.QMessageBox.Yes:
            return
        run_admin(self, lambda pw: self._c.delete_pool(pw, pid))
        self._reload()

    def _move(self, d):
        row = self._assign.currentRow()
        new = row + d
        if row < 0 or not (0 <= new < self._assign.count()):
            return
        it = self._assign.takeItem(row)
        self._assign.insertItem(new, it)
        self._assign.setCurrentRow(new)

    def _save_assign(self):
        ids = [self._assign.item(i).data(_ROLE_ID) for i in range(self._assign.count())
               if self._assign.item(i).checkState() == QtCore.Qt.Checked]

        def _run(pw):
            for w in self._workers:
                self._c.set_worker_pools(pw, w['id'], ids)
            return True

        if run_admin(self, _run):
            _dialogs.inform(self, 'Pools', 'Saved.')


# ----------------------------------------------------------------------
# 啟動參數（§8.4）
# ----------------------------------------------------------------------
_ARGS_HELP = (
    'Write the ComfyUI options the same way as after main.py in a .bat file, e.g.\n'
    '    --lowvram --cuda-device 0 --port 8199\n'
    'Put a value with spaces in double quotes. --listen, --disable-auto-launch and\n'
    '--disable-assets are always added; --port defaults to 8188.')
_ARGS_HELP_NODE = (
    'Options for this node only. They are added to the shared default; the same\n'
    'option here wins. Write !--option to drop one shared option on this node.')
_ENV_HELP = 'One NAME=VALUE per line (optional).'


class LaunchConfigDialog(QtWidgets.QDialog):
    """選範圍（共用預設或單台），參數照命令列寫；單台時預覽合併後的命令列、可立刻套用。"""

    def __init__(self, client, workers, selected=None, parent=None):
        super().__init__(parent)
        self.setWindowTitle('ComfyUI launch options')
        self.setMinimumSize(680, 560)
        apply_window_chrome(self)
        self._c = client
        self._default = {'args': {}, 'env': {}}
        self._workers = [w for w in workers if w.get('comfyui_mode') == 'managed']
        lay = QtWidgets.QVBoxLayout(self)
        mono = QtGui.QFont('Consolas', 10)

        row = QtWidgets.QHBoxLayout()
        row.addWidget(QtWidgets.QLabel('Apply to'))
        self._scope = QtWidgets.QComboBox()
        self._scope.addItem('All render nodes (shared default)', '')
        for w in self._workers:
            self._scope.addItem('Only {}'.format(w.get('name', '')), w['id'])
        if selected and selected.get('comfyui_mode') == 'managed':
            self._scope.setCurrentIndex(max(0, self._scope.findData(selected['id'])))
        self._scope.currentIndexChanged.connect(self._load)
        row.addWidget(self._scope, 1)
        lay.addLayout(row)

        # 單台時：共用預設（唯讀）與「不用共用預設」
        self._shared_box = QtWidgets.QWidget()
        sb = QtWidgets.QVBoxLayout(self._shared_box)
        sb.setContentsMargins(0, 4, 0, 0)
        self._shared_lbl = QtWidgets.QLabel()
        self._shared_lbl.setWordWrap(True)
        self._shared_lbl.setTextInteractionFlags(QtCore.Qt.TextSelectableByMouse)
        self._shared_lbl.setStyleSheet('color:#aaa;')
        sb.addWidget(self._shared_lbl)
        self._ignore = QtWidgets.QCheckBox('Do not use the shared default on this node')
        sb.addWidget(self._ignore)
        lay.addWidget(self._shared_box)

        lay.addWidget(QtWidgets.QLabel('ComfyUI options'))
        self._help = QtWidgets.QLabel()
        self._help.setStyleSheet('color:#888;font-size:11px;')
        lay.addWidget(self._help)
        self._args = QtWidgets.QPlainTextEdit()
        self._args.setFont(mono)
        self._args.setPlaceholderText('--lowvram --cuda-device 0')
        lay.addWidget(self._args, 2)

        lay.addWidget(QtWidgets.QLabel('Environment variables'))
        env_help = QtWidgets.QLabel(_ENV_HELP)
        env_help.setStyleSheet('color:#888;font-size:11px;')
        lay.addWidget(env_help)
        self._env = QtWidgets.QPlainTextEdit()
        self._env.setFont(mono)
        self._env.setPlaceholderText('CUDA_VISIBLE_DEVICES=0')
        self._env.setMaximumHeight(80)
        lay.addWidget(self._env, 1)

        self._preview_lbl = QtWidgets.QLabel('Command line on this node (after saving)')
        lay.addWidget(self._preview_lbl)
        self._preview = QtWidgets.QPlainTextEdit()
        self._preview.setReadOnly(True)
        self._preview.setFont(QtGui.QFont('Consolas', 9))
        self._preview.setMaximumHeight(100)
        lay.addWidget(self._preview, 1)

        bb = QtWidgets.QHBoxLayout()
        self._save_btn = QtWidgets.QPushButton('Save')
        self._save_btn.setToolTip('Nodes restart ComfyUI with the new options once their current task is done.')
        self._save_btn.clicked.connect(self._save)
        bb.addWidget(self._save_btn)
        self._apply_btn = QtWidgets.QPushButton('Apply now')
        self._apply_btn.setToolTip('Restart ComfyUI on this node right away; a running task goes back to the queue.')
        self._apply_btn.clicked.connect(self._apply_now)
        bb.addWidget(self._apply_btn)
        bb.addStretch(1)
        close = QtWidgets.QPushButton('Close')
        close.clicked.connect(self.reject)
        bb.addWidget(close)
        lay.addLayout(bb)
        QtCore.QTimer.singleShot(0, self._load)

    def _wid(self):
        return self._scope.currentData() or None

    def _set_enabled(self, on):
        for w in (self._args, self._env, self._ignore, self._save_btn):
            w.setEnabled(on)

    def _load(self, *_a):
        wid = self._wid()

        def _run(pw):
            default = self._c.get_launch(pw, None)
            cfg = self._c.get_launch(pw, wid) if wid else default
            eff = self._c.effective_launch(pw, wid) if wid else None
            return default, cfg, eff

        r = run_admin(self, _run)
        if r is None:
            self._args.setPlainText('')
            self._env.setPlainText('')
            self._set_enabled(False)
            return
        default, cfg, eff = r
        self._default = {'args': default.get('args') or {}, 'env': default.get('env') or {}}
        cfg = {'args': cfg.get('args') or {}, 'env': cfg.get('env') or {}}
        self._set_enabled(True)
        self._shared_box.setVisible(bool(wid))
        self._preview_lbl.setVisible(bool(wid))
        self._preview.setVisible(bool(wid))
        self._apply_btn.setEnabled(bool(wid))
        self._help.setText(_ARGS_HELP_NODE if wid else _ARGS_HELP)
        if wid:
            shared = launch_text.format_args(self._default['args']) or '(none)'
            env = launch_text.format_env(self._default['env']).replace('\n', ', ')
            self._shared_lbl.setText('Shared default: {}{}'.format(shared, '   env: ' + env if env else ''))
            ignore = launch_text.ignores_shared(self._default, cfg)
            self._ignore.setChecked(ignore)
            if ignore:
                cfg = launch_text.strip_shared_removals(self._default, cfg)
        else:
            self._ignore.setChecked(False)
        self._args.setPlainText(launch_text.format_args(cfg['args']))
        self._env.setPlainText(launch_text.format_env(cfg['env']))
        self._show_effective(eff)

    def _show_effective(self, eff):
        if not eff:
            self._preview.setPlainText('')
            return
        lines = ['main.py ' + ' '.join(eff.get('argv') or [])]
        if eff.get('env'):
            lines.append('env: ' + ', '.join('{}={}'.format(k, v) for k, v in eff['env'].items()))
        lines.append('version {} · applied {}'.format(eff.get('version'), eff.get('applied_version')))
        err = eff.get('launch_error')
        if err:
            lines.append('last error: {}'.format(err.get('message', '')))
        self._preview.setPlainText('\n'.join(lines))

    def _parse(self):
        try:
            data = {'args': launch_text.parse_args(self._args.toPlainText()),
                    'env': launch_text.parse_env(self._env.toPlainText())}
        except launch_text.LaunchTextError as e:
            _dialogs.warn(self, 'Launch options', str(e))
            return None
        if self._wid() and self._ignore.isChecked():
            data = launch_text.with_shared_removed(self._default, data)
        return data

    def _save(self):
        data = self._parse()
        if data is None:
            return
        wid = self._wid()

        def _run(pw):
            self._c.put_launch(pw, data, wid)
            return self._c.effective_launch(pw, wid) if wid else True

        r = run_admin(self, _run)
        if r is not None:
            if isinstance(r, dict):
                self._show_effective(r)
            _dialogs.inform(self, 'Launch options',
                            'Saved. Nodes restart ComfyUI with it after their current task.')

    def _apply_now(self):
        wid = self._wid()
        if not wid:
            return
        if _dialogs.ask(self, 'Apply now', 'Restart ComfyUI on this node now?\n\n'
                        'A running task is interrupted and goes back to the queue.',
                        QtWidgets.QMessageBox.Yes | QtWidgets.QMessageBox.No) != QtWidgets.QMessageBox.Yes:
            return
        if run_admin(self, lambda pw: self._c.apply_launch(pw, wid, now=True)) is not None:
            _dialogs.inform(self, 'Launch options', 'The node is restarting ComfyUI.')
