"""Render Manager 的 Farm 分頁（docs/DESIGN.md §9.2、§9.4）。

分成「Jobs」（這個檔案）與「Render Nodes」（`farm_nodes.py`）兩個子分頁（N21）。

- 每 2.5 秒用 `updated_since` 輪詢 Dispatcher（N13），只在分頁看得到時輪詢。
- 預設顯示全部人的 job，可切換「只看我的」（N17）。
- 取消、重試、暫停／恢復、調整優先權：誰都能操作（N10、N11）。
- 順便把 Farm task 的結果寫回本機送出紀錄（My Jobs 的 History）。
"""

import datetime
import logging

from Nukomfy.utils.qt_compat import QtWidgets, QtCore, QtGui
from Nukomfy.gui import _dialogs
from Nukomfy.gui.farm_submit import _CallThread, _stop
from Nukomfy.farm import jobs as farm_jobs
from Nukomfy.farm import target

_log = logging.getLogger(__name__)

POLL_MS = 2500
SYNC_EVERY = 4  # 每 4 次輪詢（約 10 秒）同步一次本機紀錄
POOLS_EVERY = 24

_COLS = ('Name', 'Submitted by', 'Status', 'Progress', 'Priority', 'Pool',
         'Render node', 'Submitted')
(C_NAME, C_USER, C_STATUS, C_PROG, C_PRIO, C_POOL, C_NODE, C_TIME) = range(len(_COLS))
_WIDTHS = (300, 100, 90, 80, 60, 90, 140, 110)

_STATUS_COLOR = {
    'queued': '#aaaaaa',
    'assigned': '#4fc3f7',
    'running': '#4fc3f7',
    'completed': '#8bc34a',
    'failed': '#e05050',
    'canceled': '#888888',
    'suspended': '#e0a030',
}

_TREE_STYLE = (
    'QTreeWidget{background:#252525;color:#ccc;border:1px solid #3a3a3a;'
    'alternate-background-color:#2a2a2a;}'
    'QTreeWidget::item{color:#ccc;padding:2px 0;}'
    'QTreeWidget::item:selected{background:#4a4a2a;color:#fff;}'
    'QHeaderView::section{background:#1e1e1e;color:#aaa;padding:4px;'
    'font-weight:bold;border:none;border-right:1px solid #333;}')

_ROLE_KIND = QtCore.Qt.UserRole
_ROLE_ID = QtCore.Qt.UserRole + 1


def _local_time(iso_s):
    d = farm_jobs.parse_iso(iso_s)
    if d is None:
        return ''
    if d.tzinfo is not None:
        d = d.astimezone()
    return d.strftime('%m-%d %H:%M')


def _pct(v):
    try:
        return '{:d}%'.format(int(round(float(v) * 100)))
    except (TypeError, ValueError):
        return ''


class FarmQueueWidget(QtWidgets.QWidget):
    def __init__(self, panel=None, parent=None):
        super().__init__(parent)
        self._panel = panel
        self._jobs = {}        # job id -> job dict（含 tasks）
        self._items = {}       # job id -> QTreeWidgetItem
        self._pools = {}       # pool id -> name
        self._cursor = None    # server_time，下一次的 updated_since
        self._thread = None
        self._sync_thread = None
        self._tick = 0
        from Nukomfy.core.identity import current_user
        self._me = current_user()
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
        self._mine = QtWidgets.QCheckBox('Only my jobs')
        self._mine.toggled.connect(self._apply_filter)
        tb.addWidget(self._mine)
        tb.addSpacing(16)
        self._status = QtWidgets.QLabel('')
        self._status.setStyleSheet('color:#888;')
        tb.addWidget(self._status)
        tb.addStretch(1)
        self._refresh_btn = QtWidgets.QPushButton('Refresh')
        self._refresh_btn.setFixedHeight(24)
        self._refresh_btn.clicked.connect(self.reload)
        tb.addWidget(self._refresh_btn)
        lay.addLayout(tb)

        self._tree = QtWidgets.QTreeWidget()
        self._tree.setColumnCount(len(_COLS))
        self._tree.setHeaderLabels(list(_COLS))
        self._tree.setAlternatingRowColors(True)
        self._tree.setRootIsDecorated(True)
        self._tree.setUniformRowHeights(True)
        self._tree.setSelectionMode(QtWidgets.QAbstractItemView.ExtendedSelection)
        self._tree.setStyleSheet(_TREE_STYLE)
        for i, w in enumerate(_WIDTHS):
            self._tree.setColumnWidth(i, w)
        self._tree.itemSelectionChanged.connect(self._update_buttons)
        self._tree.itemDoubleClicked.connect(self._on_double_click)
        self._tree.setContextMenuPolicy(QtCore.Qt.CustomContextMenu)
        self._tree.customContextMenuRequested.connect(self._on_context_menu)
        lay.addWidget(self._tree, 1)

        bb = QtWidgets.QHBoxLayout()
        self._btns = {}
        for key, label, tip in (
                ('cancel', 'Cancel', 'Cancel the selected jobs / tasks'),
                ('retry', 'Retry', 'Re-queue failed or cancelled tasks'),
                ('suspend', 'Suspend', 'Hold queued tasks (running ones finish)'),
                ('resume', 'Resume', 'Put suspended tasks back in the queue'),
                ('priority', 'Priority…', 'Change the priority (anyone can)')):
            b = QtWidgets.QPushButton(label)
            b.setFixedHeight(24)
            b.setToolTip(tip)
            b.clicked.connect(lambda _c=False, k=key: self._do(k))
            bb.addWidget(b)
            self._btns[key] = b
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
        self._sync_thread = _stop(self._sync_thread)

    def reload(self):
        """整份重抓（Refresh 按鈕、動作之後）。"""
        self._cursor = None
        self._poll(force=True)

    def _poll(self, force=False):
        if self._thread is not None and not force:
            return
        self._thread = _stop(self._thread)
        c = target.client(timeout=8.0)
        cursor = self._cursor
        want_pools = not self._pools or self._tick % POOLS_EVERY == 0

        def _fetch():
            r = c.list_jobs(updated_since=cursor, limit=300, with_tasks=True)
            pools = c.list_pools() if want_pools else None
            return cursor, r, pools

        self._thread = _CallThread(_fetch, self)
        self._thread.done.connect(self._on_fetched)
        self._thread.start()
        self._tick += 1
        if self._tick % SYNC_EVERY == 1:
            self._sync_local()

    def _on_fetched(self, ok, value):
        self._thread = None
        if not ok:
            self._status.setText('Farm unreachable')
            self._status.setStyleSheet('color:#e05050;')
            self._status.setToolTip(str(value))
            return
        cursor, r, pools = value
        r = r or {}
        if pools is not None:
            self._pools = {p.get('id'): p.get('name') or p.get('id') for p in pools}
        if cursor is None:
            self._jobs = {}
        self._jobs = farm_jobs.merge_jobs(self._jobs, r.get('jobs'))
        self._cursor = r.get('server_time') or self._cursor
        self._status.setStyleSheet('color:#888;')
        self._status.setToolTip('')
        active = sum(1 for j in self._jobs.values() if j.get('status') in farm_jobs.ACTIVE_JOB_STATES)
        self._status.setText('{} job{} · {} active · updated {}'.format(
            len(self._jobs), '' if len(self._jobs) == 1 else 's', active,
            datetime.datetime.now().strftime('%H:%M:%S')))
        self._render(full=cursor is None, changed=r.get('jobs') or [])

    def _sync_local(self):
        if self._sync_thread is not None:
            return

        def _run():
            from Nukomfy.farm.sync import sync_local_history
            return sync_local_history()

        self._sync_thread = _CallThread(_run, self)
        self._sync_thread.done.connect(self._on_synced)
        self._sync_thread.start()

    def _on_synced(self, ok, value):
        self._sync_thread = None
        if ok and value and self._panel is not None:
            # 有 Farm job 結束 -> 讓 My Jobs 重新讀本機紀錄
            try:
                self._panel._store.load_local_history()
                self._panel._my_jobs_widget._reload()
            except Exception:
                _log.debug('My Jobs reload after Farm sync failed', exc_info=True)

    # ------------------------------------------------------------------
    # 畫面
    # ------------------------------------------------------------------
    def _render(self, full, changed):
        tree = self._tree
        sel = {(it.data(0, _ROLE_KIND), it.data(0, _ROLE_ID)) for it in tree.selectedItems()}
        if full:
            expanded = {jid for jid, it in self._items.items() if it.isExpanded()}
            tree.clear()
            self._items = {}
            ordered = sorted(self._jobs.values(), key=lambda j: j.get('created_at') or '', reverse=True)
            for j in ordered:
                it = self._make_job_item(j)
                tree.addTopLevelItem(it)
                self._items[j['id']] = it
                if j['id'] in expanded:
                    it.setExpanded(True)
        else:
            for j in sorted(changed, key=lambda j: j.get('created_at') or ''):
                j = self._jobs.get(j.get('id')) or j
                it = self._items.get(j['id'])
                if it is None:
                    it = self._make_job_item(j)
                    tree.insertTopLevelItem(0, it)
                    self._items[j['id']] = it
                else:
                    self._fill_job_item(it, j)
        # 還原選取
        if sel:
            tree.blockSignals(True)
            for i in range(tree.topLevelItemCount()):
                top = tree.topLevelItem(i)
                if ('job', top.data(0, _ROLE_ID)) in sel:
                    top.setSelected(True)
                for k in range(top.childCount()):
                    ch = top.child(k)
                    if ('task', ch.data(0, _ROLE_ID)) in sel:
                        ch.setSelected(True)
            tree.blockSignals(False)
        self._apply_filter()
        self._update_buttons()

    def _make_job_item(self, j):
        it = QtWidgets.QTreeWidgetItem()
        it.setData(0, _ROLE_KIND, 'job')
        it.setData(0, _ROLE_ID, j['id'])
        self._fill_job_item(it, j)
        return it

    def _fill_job_item(self, it, j):
        meta = j.get('metadata') or {}
        tasks = j.get('tasks') or []
        done = sum(1 for t in tasks if t.get('status') == 'completed')
        name = j.get('name') or meta.get('node_name') or j['id']
        if len(tasks) > 1:
            name = '{}  [{}/{}]'.format(name, done, len(tasks))
        it.setText(C_NAME, name)
        it.setToolTip(C_NAME, '{}\n{}\nWorkflow: {}'.format(
            meta.get('nk_file', ''), meta.get('node_name', ''), meta.get('workflow_name', '')))
        it.setText(C_USER, j.get('submitted_by', ''))
        it.setToolTip(C_USER, j.get('submitter_host', ''))
        st = j.get('status', '')
        it.setText(C_STATUS, st)
        it.setForeground(C_STATUS, QtGui.QBrush(QtGui.QColor(_STATUS_COLOR.get(st, '#ccc'))))
        it.setText(C_PROG, _pct(farm_jobs.job_progress(j)))
        it.setText(C_PRIO, str(j.get('priority', '')))
        it.setText(C_POOL, ', '.join(self._pools.get(p, p) for p in j.get('pool_ids') or []) or 'Any')
        running = farm_jobs.worker_names(j)
        it.setText(C_NODE, ', '.join(running or farm_jobs.last_worker_names(j)))
        it.setForeground(C_NODE, QtGui.QBrush(QtGui.QColor('#ccc' if running else '#888')))
        it.setText(C_TIME, _local_time(j.get('created_at')))
        for col in (C_PROG, C_PRIO):
            it.setTextAlignment(col, QtCore.Qt.AlignCenter)
        # task 子項目
        existing = {it.child(i).data(0, _ROLE_ID): it.child(i) for i in range(it.childCount())}
        for t in tasks:
            ch = existing.get(t['id'])
            if ch is None:
                ch = QtWidgets.QTreeWidgetItem()
                ch.setData(0, _ROLE_KIND, 'task')
                ch.setData(0, _ROLE_ID, t['id'])
                ch.setData(0, _ROLE_ID + 1, j['id'])
                it.addChild(ch)
            self._fill_task_item(ch, t)

    def _fill_task_item(self, ch, t):
        if t.get('frame_first') is not None:  # 分段的 task（§6）
            label = 'Frames {}-{}'.format(t['frame_first'], t.get('frame_last', t['frame_first']))
        else:
            label = 'Batch {}'.format((t.get('index') or 0) + 1)
        if t.get('attempt_count', 0) > 1:
            label += '  (attempt {}/{})'.format(t['attempt_count'], t.get('max_attempts', ''))
        err = t.get('error') or {}
        if err:
            label += '  - ' + (err.get('message') or err.get('code') or '')
        ch.setText(C_NAME, label)
        ch.setToolTip(C_NAME, '\n'.join(filter(None, [
            'prompt_id: ' + (t.get('prompt_id') or ''),
            err.get('message') if err else '',
            str(err.get('detail')) if err and err.get('detail') else ''])))
        st = t.get('status', '')
        if t.get('cancel_requested') and st in ('assigned', 'running'):
            st = 'canceling'
        ch.setText(C_STATUS, st)
        ch.setForeground(C_STATUS, QtGui.QBrush(QtGui.QColor(_STATUS_COLOR.get(t.get('status'), '#ccc'))))
        ch.setText(C_PROG, _pct(t.get('progress')))
        ch.setTextAlignment(C_PROG, QtCore.Qt.AlignCenter)
        w = t.get('worker') or {}
        last = t.get('last_worker') or {}
        if t.get('status') in ('assigned', 'running') and w:
            ch.setText(C_NODE, w.get('name', ''))
            ch.setForeground(C_NODE, QtGui.QBrush(QtGui.QColor('#ccc')))
        else:  # 已結束或重新排隊：最後一次在哪台算（灰色）
            ch.setText(C_NODE, last.get('name', ''))
            ch.setForeground(C_NODE, QtGui.QBrush(QtGui.QColor('#888')))
        ch.setText(C_TIME, _local_time(t.get('started_at')))

    def _apply_filter(self, *_a):
        mine = self._mine.isChecked()
        for jid, it in self._items.items():
            j = self._jobs.get(jid) or {}
            it.setHidden(mine and j.get('submitted_by') != self._me)

    # ------------------------------------------------------------------
    # 操作
    # ------------------------------------------------------------------
    def _selection(self):
        """回傳 (job_ids, task_ids)。選了 job 就不再重複算它底下的 task。"""
        jobs, tasks = [], []
        for it in self._tree.selectedItems():
            kind, iid = it.data(0, _ROLE_KIND), it.data(0, _ROLE_ID)
            if kind == 'job':
                jobs.append(iid)
        for it in self._tree.selectedItems():
            if it.data(0, _ROLE_KIND) == 'task' and it.data(0, _ROLE_ID + 1) not in jobs:
                tasks.append(it.data(0, _ROLE_ID))
        return jobs, tasks

    def _update_buttons(self):
        jobs, tasks = self._selection()
        any_sel = bool(jobs or tasks)
        for k, b in self._btns.items():
            if k == 'priority':
                b.setEnabled(bool(jobs) and not tasks)
            elif k in ('suspend', 'resume'):
                b.setEnabled(bool(jobs))
            else:
                b.setEnabled(any_sel)

    def _do(self, action):
        jobs, tasks = self._selection()
        if not (jobs or tasks):
            return
        c = target.client(timeout=10.0)
        if action == 'priority':
            cur = (self._jobs.get(jobs[0]) or {}).get('priority', 50)
            val, ok = QtWidgets.QInputDialog.getInt(
                self, 'Priority', 'Priority (0-100, higher runs first):', int(cur), 0, 100)
            if not ok:
                return
        if action == 'cancel':
            n = len(jobs) + len(tasks)
            if _dialogs.ask(self, 'Cancel', 'Cancel {} selected item{}?'.format(
                    n, '' if n == 1 else 's'),
                    QtWidgets.QMessageBox.Yes | QtWidgets.QMessageBox.No) != QtWidgets.QMessageBox.Yes:
                return
        errors = []
        QtWidgets.QApplication.setOverrideCursor(QtCore.Qt.WaitCursor)
        try:
            for jid in jobs:
                try:
                    if action == 'priority':
                        c.set_priority(jid, val)
                    else:
                        c.job_action(jid, action)
                except Exception as e:
                    errors.append(str(e))
            for tid in tasks:
                if action not in ('cancel', 'retry'):
                    continue
                try:
                    c.task_action(tid, action)
                except Exception as e:
                    errors.append(str(e))
        finally:
            QtWidgets.QApplication.restoreOverrideCursor()
        if errors:
            _dialogs.warn(self, 'Farm', '\n'.join(sorted(set(errors))[:5]))
        self._poll(force=True)

    def _on_double_click(self, item, col):
        if item.data(0, _ROLE_KIND) == 'job' and col == C_PRIO:
            self._tree.clearSelection()
            item.setSelected(True)
            self._do('priority')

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


# ----------------------------------------------------------------------
# render_queue_panel 接線用
# ----------------------------------------------------------------------
class FarmTab(QtWidgets.QTabWidget):
    """Farm 分頁：Jobs ／ Render Nodes 兩個子分頁（N21）。"""

    def __init__(self, panel=None, parent=None):
        super().__init__(parent)
        from Nukomfy.gui.farm_nodes import FarmNodesWidget
        self.jobs = FarmQueueWidget(panel=panel)
        self.nodes = FarmNodesWidget()
        self.addTab(self.jobs, 'Jobs')
        self.addTab(self.nodes, 'Render Nodes')

    def stop(self):
        self.jobs.stop()
        self.nodes.stop()


def attach(panel, tabs):
    """有設定 Dispatcher 才加 Farm 分頁。"""
    panel._farm_queue = None
    panel._farm_tab = None
    if not target.farm_enabled():
        return None
    tab = FarmTab(panel=panel)
    tabs.addTab(tab, 'Farm')
    panel._farm_tab = tab
    panel._farm_queue = tab.jobs
    update_upstream_tab(panel)
    # Settings 關掉後上游會呼叫 reconcile_machines；加了或拿掉機器時跟著顯示／隱藏
    orig = getattr(panel, 'reconcile_machines', None)
    if orig is not None:
        def _reconcile(*a, **k):
            r = orig(*a, **k)
            update_upstream_tab(panel)
            return r
        panel.reconcile_machines = _reconcile
    return tab.jobs


def upstream_tab_needed():
    """上游的 Render Manager 分頁（直送機器的清單）要不要顯示（N28）。"""
    if target.farm_only():
        return False
    from Nukomfy.client.machines import machine_manager
    return bool(machine_manager.enabled_machines)


def update_upstream_tab(panel):
    """Machines 清單沒有機器、或只能送 Farm 時，隱藏上游的 Render Manager 分頁並切到 Farm。"""
    tabs = getattr(panel, '_main_tabs', None)
    tab = getattr(panel, '_farm_tab', None)
    if tabs is None or tab is None or not hasattr(tabs, 'setTabVisible'):
        return
    show = upstream_tab_needed()
    try:
        was_current = tabs.currentIndex() == 0
        tabs.setTabVisible(0, show)
        if not show and was_current:  # 隱藏目前分頁時 Qt 會跳到下一個，改成跳到 Farm
            tabs.setCurrentWidget(tab)
    except RuntimeError:
        pass


def focus(panel, machine_id):
    """送出成功後打開 Render Manager：Farm 的 id 就切到 Farm 分頁。回傳是否處理了。"""
    if machine_id != target.FARM_MACHINE_ID:
        return False
    tab = getattr(panel, '_farm_tab', None)
    if tab is None:
        return True
    try:
        panel._main_tabs.setCurrentWidget(tab)
        tab.setCurrentWidget(tab.jobs)
        tab.jobs.reload()
    except RuntimeError:
        pass
    return True


def detach(panel):
    w = getattr(panel, '_farm_tab', None)
    if w is not None:
        try:
            w.stop()
        except RuntimeError:
            pass
