"""Settings > Jobs 的 Farm 區塊：Dispatcher 網址、預設優先權、連線測試。"""

from Nukomfy.utils.qt_compat import QtWidgets, QtCore, QtGui
from Nukomfy.core.settings import settings
from Nukomfy.gui._fields import NukomfyLineEdit
from Nukomfy.gui import _dialogs


def add_farm_group(root, make_group, add_setting):
    """`make_group`、`add_setting` 是 _JobsTab._build 裡的兩個 helper。回傳 (url_edit, prio_edit)。"""
    grp, lay = make_group('Farm')

    url_edit = NukomfyLineEdit(settings.farm_dispatcher_url or '')
    url_edit.setPlaceholderText('http://dispatcher.example.local:8700')
    url_edit.setMinimumWidth(280)
    url_edit.setToolTip('Address of the NukomfyMS Dispatcher. Leave empty to hide the Farm.')

    def _commit_url():
        settings.farm_dispatcher_url = url_edit.text().strip()

    url_edit.editingFinished.connect(_commit_url)

    test_btn = QtWidgets.QPushButton('Test')
    test_btn.setFixedHeight(24)

    def _test():
        _commit_url()
        from Nukomfy.farm import target
        from Nukomfy.farm.compat import check_machine
        if not target.farm_enabled():
            _dialogs.warn(grp, 'Farm', 'Enter the Farm (Dispatcher) URL first.')
            return
        QtWidgets.QApplication.setOverrideCursor(QtCore.Qt.WaitCursor)
        try:
            reach = check_machine(None)
        finally:
            QtWidgets.QApplication.restoreOverrideCursor()
        if reach.get('online'):
            _dialogs.inform(
                grp, 'Farm',
                'Connected.\n\n{} render node(s) online, {} idle, {} task(s) queued.'.format(
                    reach['workers_online'], reach['workers_idle'], reach['tasks_queued']))
        else:
            _dialogs.warn(grp, 'Farm', 'Could not reach the Farm:\n\n{}'.format(
                reach.get('error', 'no response')))

    test_btn.clicked.connect(_test)

    url_box = QtWidgets.QWidget()
    ub = QtWidgets.QHBoxLayout(url_box)
    ub.setContentsMargins(0, 0, 0, 0)
    ub.setSpacing(6)
    ub.addWidget(url_edit)
    ub.addWidget(test_btn)
    add_setting(lay, 'Farm URL',
                'Address of the render farm Dispatcher. When set, Submit '
                'offers "Farm" as a target and Render Manager shows the Farm queue.',
                url_box, 'farm_dispatcher_url')
    if settings.is_locked('farm_dispatcher_url'):
        url_edit.setEnabled(False)
        test_btn.setEnabled(True)

    prio_edit = NukomfyLineEdit(str(settings.farm_default_priority))
    prio_edit.setFixedWidth(50)
    prio_edit.setAlignment(QtCore.Qt.AlignRight)
    prio_edit.setValidator(QtGui.QIntValidator(0, 100))

    def _commit_prio():
        try:
            settings.farm_default_priority = max(0, min(100, int(prio_edit.text())))
        except ValueError:
            prio_edit.setText(str(settings.farm_default_priority))

    prio_edit.editingFinished.connect(_commit_prio)
    add_setting(lay, 'Default priority',
                'Priority (0-100, higher runs first) pre-filled in Submit.',
                prio_edit, 'farm_default_priority')

    if settings.farm_only:
        note = QtWidgets.QLabel('Farm only: submitting to a specific machine is turned off by the admin.')
        note.setStyleSheet('color:#e0a030;font-size:11px;')
        lay.addWidget(note)

    root.addWidget(grp)
    return url_edit, prio_edit
