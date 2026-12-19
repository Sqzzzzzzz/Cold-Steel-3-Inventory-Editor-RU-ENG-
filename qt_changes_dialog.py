"""Read-only dialogs for pending save changes, diagnostics and help."""
from PySide6.QtCore import Qt, QSize
from PySide6.QtGui import QColor
from PySide6.QtWidgets import (
    QDialog, QVBoxLayout, QHBoxLayout, QLabel, QTableWidget,
    QTableWidgetItem, QHeaderView, QAbstractItemView, QPlainTextEdit, QSizePolicy,
)
from qt_hud_widgets import ElideLabel, HudButton, hud_icon


class ReportDialog(QDialog):
    """Make every line available, including reports larger than the screen."""
    def __init__(self,window,title,report):
        super().__init__(window)
        self.setObjectName('reportDialog')
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground,True)
        self.setWindowTitle(title)
        available=self.screen().availableGeometry()
        self.resize(min(760,available.width()-40),min(500,available.height()-80))
        layout=QVBoxLayout(self)
        layout.setContentsMargins(20,18,20,16)
        heading=QLabel(title);heading.setObjectName('reviewHeading');heading.setWordWrap(True)
        layout.addWidget(heading)
        self.body=QPlainTextEdit()
        self.body.setReadOnly(True)
        self.body.setPlainText(report)
        self.body.setAccessibleName(title)
        layout.addWidget(self.body,1)
        self.back=HudButton(window.msg('Закрыть','Close'))
        self.back.setFixedSize(150,44)
        self.back.clicked.connect(self.accept)
        layout.addWidget(self.back,0,Qt.AlignmentFlag.AlignRight)


class ChangesDialog(QDialog):
    def __init__(self,window,save_mode=None):
        super().__init__(window)
        self.setObjectName('changesDialog');self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground,True);self.setWindowTitle(window.msg('Просмотр изменений','Review changes'))
        self.setModal(True)
        self.setMinimumSize(650,380)
        available=self.screen().availableGeometry().size().boundedTo(window.size())
        self.resize(min(860,available.width()-40),min(520,available.height()-60))
        self.setStyleSheet(window.styleSheet())
        self.window_editor=window
        t=window.msg;window.edit_changes.refresh(window.core.save)
        data=window.edit_changes;counts=data.counts()
        layout=QVBoxLayout(self);layout.setContentsMargins(22,20,22,18);layout.setSpacing(12)
        self.heading=QLabel(t('ИЗМЕНЕНИЯ ПЕРЕД ЗАПИСЬЮ','CHANGES BEFORE SAVING'))
        self.heading.setObjectName('reviewHeading');layout.addWidget(self.heading)
        self.summary=QLabel(t(
            f'Добавлено: {counts["added"]}   ·   Удалено: {counts["removed"]}   ·   Изменено: {counts["modified"]}',
            f'Added: {counts["added"]}   ·   Removed: {counts["removed"]}   ·   Modified: {counts["modified"]}'))
        layout.addWidget(self.summary)
        if save_mode:
            action=t('Отдельная копия исходного файла','Separate copy of the source file') if save_mode=='copy' else t('Перезапись с резервной копией','Overwrite with a backup')
            self.destination=ElideLabel(action+' · '+window.core.source.name,mode=Qt.TextElideMode.ElideMiddle)
            self.destination.setSizePolicy(QSizePolicy.Policy.Ignored,QSizePolicy.Policy.Preferred)
            self.destination.setObjectName('reviewDestination');layout.addWidget(self.destination)
        self.table=QTableWidget(len(data.changes),5);self.table.setObjectName('reviewTable')
        self.table.setHorizontalHeaderLabels([t('Предмет','Item'),'ID',t('В файле','Original'),t('После записи','To save'),t('Действие','Action')])
        self.table.verticalHeader().hide();self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.table.setIconSize(QSize(28,28));self.table.verticalHeader().setDefaultSectionSize(38)
        self.table.setShowGrid(False);self.table.setWordWrap(False)
        self.table.horizontalHeader().setSectionResizeMode(0,QHeaderView.ResizeMode.Stretch)
        for col,width in [(1,65),(2,85),(3,125),(4,110)]:self.table.setColumnWidth(col,width)
        for row,change in enumerate(data.changes.values()):
            name=window.core.item_name(change.item_id)
            item=QTableWidgetItem(name);item.setToolTip(name)
            item.setData(Qt.ItemDataRole.UserRole,change.item_id)
            item.setIcon(window._icon(change.item_id,window.core.catalog.get(change.item_id,{})))
            self.table.setItem(row,0,item)
            action={'added':t('Добавление','Add'),'removed':t('Удаление','Remove'),'modified':t('Количество','Quantity')}[change.kind]
            for col,text in enumerate((str(change.item_id),str(change.before),str(change.after),action),1):
                cell=QTableWidgetItem(text);cell.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
                if col in (3,4):cell.setForeground(QColor('#F5A8B5') if change.kind=='removed' else QColor('#89DDEE'))
                self.table.setItem(row,col,cell)
        layout.addWidget(self.table,1)
        if data.reordered:note=t('Также изменён порядок предметов в слотах.','The item order in the save slots also changed.')
        elif not data.changes:note=t('Несохранённых изменений нет.','No unsaved changes.')
        else:note=t('Показаны все правки, включая предметы за пределами текущего фильтра.','All changes are shown, including items outside the current filter.')
        pending=window.pending_quantity_ids()
        if pending:
            iid=', '.join(map(str,pending))
            note+='\n'+t(f'Ввод количества для ID {iid} ещё не применён и не будет записан.',
                         f'The typed quantity for ID {iid} has not been applied and will not be saved.')
        self.note=QLabel(note);self.note.setTextFormat(Qt.TextFormat.PlainText)
        self.note.setWordWrap(True);self.note.setObjectName('reviewNote');layout.addWidget(self.note)
        buttons=QHBoxLayout();buttons.addStretch(1)
        self.back=HudButton(t('Вернуться','Back'));self.back.setFixedSize(150,46)
        self.back.clicked.connect(self.reject);buttons.addWidget(self.back)
        self.proceed=None
        if save_mode:
            self.proceed=HudButton(t('Сохранить копию…','Save a copy…') if save_mode=='copy' else t('Записать с копией','Save with a backup'))
            self.proceed.setProperty('role','primary');self.proceed.setIcon(hud_icon('check'))
            self.proceed.setFixedSize(240,46);self.proceed.clicked.connect(self.accept);buttons.addWidget(self.proceed)
        layout.addLayout(buttons)
