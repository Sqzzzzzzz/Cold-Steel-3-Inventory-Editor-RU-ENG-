"""Cold Steel III-inspired Qt window, separated from the save engine.

All widgets are real Qt controls. Background/glow effects are painted on panels;
mouse movement never causes catalog re-population or wallpaper rescaling.
"""
from __future__ import annotations

from collections import Counter
from datetime import datetime
from pathlib import Path
import sys

from PySide6.QtCore import (Qt, QTimer, QSize, QRect, QPoint, Signal, QObject, QThread,
                            QItemSelection, QItemSelectionModel, QSignalBlocker)
from PySide6.QtGui import QColor, QPainter, QPen, QFont, QFontMetrics, QIcon, QPainterPath, QLinearGradient, QBrush
from PySide6.QtWidgets import (
    QApplication, QMainWindow, QWidget, QFrame, QLabel, QLineEdit,
    QSpinBox, QComboBox, QCheckBox, QTreeWidget, QTreeWidgetItem, QTableWidget,
    QTableWidgetItem, QHeaderView, QAbstractItemView, QHBoxLayout, QVBoxLayout,
    QGridLayout, QStackedWidget, QMessageBox, QFileDialog, QScrollArea,
    QPlainTextEdit, QSizePolicy, QSizeGrip
)

from catalog_core import resource_path
from categories import GROUPS, CATEGORY_NAMES, category_of, item_in_category
from game_scan import find_game_install, scan_game_tables
from qt_backend import EditorCore
from edit_changes import EditChanges
from original_item_icons import original_icon_for_item
from qt_first_launch import FirstLaunchPage
from qt_errors import error_text
from catalog_visibility import NON_INVENTORY_ITEM_IDS
from app_info import VERSION, APP_NAME


from qt_hud_widgets import (hud_icon, HudButton, Backdrop, GlassPanel, AngularTab,
                            HudTableDelegate, HudTitleBar, ItemTitle, ElideLabel)


def glass_label(text='',role='default',font=10,parent=None):
    lab=QLabel(text,parent)
    lab.setProperty('role',role)
    f=lab.font();f.setPointSize(font)
    lab.setFont(f)
    return lab


def add_button(text,slot=None,role='normal'):
    btn=HudButton(text)
    btn.setProperty('role',role)
    btn.setCursor(Qt.CursorShape.PointingHandCursor)
    btn.setMinimumHeight(44)
    if slot:btn.clicked.connect(lambda _checked=False: slot())
    return btn


class HudSectionHeader(QWidget):
    """Compact angular HUD caption; native Qt painting, fully DPI-scalable."""
    def __init__(self, title='', serial='01', parent=None):
        super().__init__(parent)
        self.caption=title
        self.serial=serial
        self.setFixedHeight(34)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)

    def setCaption(self, title):
        self.caption=title
        self.update()

    def paintEvent(self, event):
        p=QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        width=self.width();height=self.height()
        if width < 80:
            p.end();return
        edge=QPainterPath()
        edge.moveTo(1,1);edge.lineTo(width-21,1)
        edge.lineTo(width-2,17);edge.lineTo(width-2,height-2)
        edge.lineTo(1,height-2);edge.closeSubpath()
        grad=QLinearGradient(0,0,width,0)
        grad.setColorAt(0,QColor(19,134,178,196))
        grad.setColorAt(.55,QColor(7,70,106,118))
        grad.setColorAt(1,QColor(4,31,55,28))
        p.fillPath(edge,QBrush(grad))
        p.setPen(QPen(QColor(112,222,244,188),1.2))
        p.drawPath(edge)
        p.setPen(QPen(QColor(176,246,255,175),2.4))
        p.drawLine(5,4,66,4)
        p.setFont(QFont('Segoe UI',9,QFont.Weight.Bold))
        p.setPen(QColor('#9CE9FF'))
        p.drawText(QRect(11,5,31,23),Qt.AlignmentFlag.AlignVCenter,self.serial)
        p.setPen(QColor('#F7FCFF'))
        label_area=QRect(46,5,max(8,width-68),23)
        text=p.fontMetrics().elidedText(self.caption,Qt.TextElideMode.ElideRight,label_area.width())
        p.drawText(label_area,Qt.AlignmentFlag.AlignVCenter,text)
        p.end()


class ScanWorker(QObject):
    stage=Signal(str)
    result=Signal(object)
    error=Signal(str)
    finished=Signal()
    def __init__(self,controller,path=None):
        super().__init__();self.controller=controller;self.path=path
    def run(self):
        try:
            self.stage.emit('locating')
            root=Path(self.path) if self.path is not None else find_game_install(self.controller.settings.get('game_root',''))
            if root is None: raise FileNotFoundError('Game directory not found')
            self.stage.emit('reading')
            self.result.emit(scan_game_tables(root))
        except Exception as exc:self.error.emit(str(exc))
        finally:self.finished.emit()


class MainWindow(QMainWindow):
    def __init__(self,core=None,*,enable_updates=False):
        super().__init__()
        self.core=core if core is not None else EditorCore()
        self.setWindowTitle(f'{APP_NAME} v{VERSION}')
        runtime_icon=resource_path('icons/app_icon.ico')
        if runtime_icon.is_file():
            self.setWindowIcon(QIcon(str(runtime_icon)))
        self.setWindowFlags(Qt.WindowType.Window | Qt.WindowType.FramelessWindowHint)
        self.resize(1536,864);self.setMinimumSize(1280,720)
        self.setAttribute(Qt.WidgetAttribute.WA_DontCreateNativeAncestors,True)
        self.active_item_id=None
        self.filter_group='all'
        self.inv_filter_group='all'
        self._table_sort={}
        self._rendered_rows={}
        self.scan_thread=None
        self.scan_worker=None
        self._startup_dismissed=False
        self._startup_forced=False
        self._scan_busy=False
        self._scan_stage=''
        self._scan_error=''
        self._scan_error_details=''
        self._scan_warning_count=0
        self._scan_succeeded=False
        self._scan_started_in_setup=False
        self._scan_silent=False
        self._icon_pixmaps={}
        self._icon_sources={}
        self.edit_changes=EditChanges()
        self.cat_favorites_only=False
        self.inv_favorites_only=False
        self._quantity_user_edited=False
        self._tab_drafts={}
        self._setting_quantity=False
        self.language=self.core.language
        self.updater=None
        if enable_updates:
            from qt_update import UpdateController
            self.updater=UpdateController(self)
        self._qt_setup()
        self.make_ui()
        self.retranslate()
        self.populate_categories()
        self.show_section('catalog')
        self.resize_grip=QSizeGrip(self);self.resize_grip.setFixedSize(16,16)
        self.resize_grip.setToolTip('Потяни для изменения размера / Drag to resize')
        QTimer.singleShot(360,self.initial_load)

    def fit_workspace(self,available):
        """Keep the editor reachable when display scaling leaves little desktop space."""
        minimum=self.minimumSize()
        if available.width()<minimum.width() or available.height()<minimum.height():
            canvas=self.takeCentralWidget()
            canvas.setMinimumSize(minimum)
            scroll=QScrollArea(self)
            scroll.setFrameShape(QFrame.Shape.NoFrame)
            scroll.setWidgetResizable(True)
            scroll.setWidget(canvas)
            self.setCentralWidget(scroll)
            self.setMinimumSize(minimum.boundedTo(available))
            self.resize_grip.hide()
        self.resize(self.size().boundedTo(available))

    def _qt_setup(self):
        from qt_hud_theme import HUD_STYLESHEET
        self.setStyleSheet(HUD_STYLESHEET)

    def _toolbar_icons(self):
        """Provide supported Qt icons instead of missing-font square glyphs."""
        icons=(
            (self.btn_latest,'latest'),(self.btn_open,'open'),
            (self.btn_compare,'compare'),(self.btn_overwrite,'backup'),
            (self.btn_savecopy,'save'),
        )
        for btn,kind in icons:
            btn.setIcon(hud_icon(kind,64))
            btn.setIconSize(QSize(31,31))


    def msg(self,ru,en):return ru if self.language=='ru' else en

    def make_ui(self):
        canvas=Backdrop(self);canvas.setObjectName('canvas');self.setCentralWidget(canvas)
        self.canvas=canvas
        entire=QVBoxLayout(canvas);entire.setContentsMargins(16,0,16,16);entire.setSpacing(0)
        self.header=HudTitleBar();self.header.setObjectName('titleBar');self.header.setFixedHeight(96)
        self.header.setAttribute(Qt.WidgetAttribute.WA_StyledBackground,True)
        hl=QHBoxLayout(self.header);hl.setContentsMargins(147,8,0,8)
        branding=QVBoxLayout();branding.setSpacing(0)
        self.title=glass_label('Редактор сохранений','title',30)
        self.title.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        self.subtitle=glass_label('COLD STEEL III · ИНВЕНТАРЬ','subtitle',12)
        self.subtitle.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        branding.addWidget(self.title);branding.addWidget(self.subtitle)
        hl.addLayout(branding,1)
        controls=QVBoxLayout();controls.setSpacing(6)
        window_controls=QHBoxLayout();window_controls.setSpacing(1)
        self.window_buttons={}
        for symbol,slot in [('minimize',self.showMinimized),('maximize',self.toggle_maximized),('close',self.close)]:
            b=add_button('',slot,'window');b.setProperty('symbol',symbol)
            b.setIcon(hud_icon(symbol,24));b.setFixedSize(46,30)
            b.setToolTip({'minimize':'Свернуть','maximize':'Развернуть','close':'Закрыть'}[symbol])
            window_controls.addWidget(b)
            self.window_buttons[symbol]=b
        controls.addLayout(window_controls)
        self.lang=QComboBox();self.lang.addItems(['Русский','English']);self.lang.setFixedSize(112,28)
        self.lang.setObjectName('languageSwitch')
        self.lang.setCurrentIndex(1 if self.language=='en' else 0)
        self.lang.currentIndexChanged.connect(lambda _i:self.switch_language())
        controls.addWidget(self.lang,0,Qt.AlignmentFlag.AlignRight)
        hl.addLayout(controls);entire.addWidget(self.header)
        # The toolbar and save path align with the catalog, as in the reference.
        self.actions=QWidget();self.actions.setFixedHeight(112)
        bar=QVBoxLayout(self.actions);bar.setContentsMargins(191,10,16,4);bar.setSpacing(4)
        self.actions_layout=bar
        buttons=QHBoxLayout();buttons.setSpacing(7)
        self.btn_latest=add_button('',lambda:self.load_latest(),'toolbarPrimary')
        self.btn_open=add_button('',self.open_save_dialog,'toolbar')
        self.btn_compare=add_button('',self.compare_dialog,'toolbar')
        self.btn_overwrite=add_button('',self.overwrite_dialog,'toolbar')
        self.btn_savecopy=add_button('',self.save_copy_dialog,'toolbar')
        for btn in (self.btn_latest,self.btn_open,self.btn_compare,self.btn_overwrite,self.btn_savecopy):
            btn.setFixedHeight(64);btn.setMinimumWidth(130)
        for btn in (self.btn_latest,self.btn_open,self.btn_compare):buttons.addWidget(btn)
        buttons.addStretch(1)
        for btn in (self.btn_overwrite,self.btn_savecopy):buttons.addWidget(btn)
        self._toolbar_icons();bar.addLayout(buttons)
        status=QHBoxLayout();status.setContentsMargins(8,0,4,0);status.setSpacing(8)
        self.save_line=ElideLabel();self.save_line.setProperty('role','muted')
        self.save_line.setSizePolicy(QSizePolicy.Policy.Ignored,QSizePolicy.Policy.Preferred)
        status.addWidget(self.save_line,1)
        self.dirty_chip=QLabel('');self.dirty_chip.setObjectName('saveStateChip')
        self.dirty_chip.setAlignment(Qt.AlignmentFlag.AlignCenter);self.dirty_chip.setFixedHeight(23)
        self.review_button=add_button('',self.show_changes,'filter')
        self.review_button.setFixedSize(122,27);self.review_button.hide()
        status.addWidget(self.review_button);status.addWidget(self.dirty_chip);bar.addLayout(status)
        entire.addWidget(self.actions)
        body=QHBoxLayout();body.setSpacing(8)
        rail=GlassPanel(kind='rail');rail.setFixedWidth(195);self.rail_panel=rail
        rl=QVBoxLayout(rail);rl.setContentsMargins(0,14,0,5);rl.setSpacing(1)
        self.rail_header=HudSectionHeader('НАВИГАЦИЯ','00',self);self.rail_header.hide()
        self.navigation={}
        for key in ('inventory','catalog','tools'):
            b=add_button('',role='nav');b.setCheckable(True);b.setFixedHeight(67)
            b.setIcon(hud_icon(key,38));b.setIconSize(QSize(38,38))
            b.clicked.connect(lambda checked=False,k=key:self.navigate_section(k))
            self.navigation[key]=b;rl.addWidget(b)
        rl.addStretch(1)
        self.rail_file=glass_label('saveXXX.dat','muted',10)
        self.rail_folder=glass_label('','muted',10)
        self.rail_folder.setSizePolicy(QSizePolicy.Policy.Ignored,QSizePolicy.Policy.Preferred)
        self.rail_date=glass_label('--.--.----','muted',10)
        self.rail_state=glass_label('','muted',10)
        for widget,icon in [(self.rail_file,'save'),(self.rail_folder,'open'),(self.rail_date,'clock'),(self.rail_state,'check')]:
            row=QHBoxLayout();row.setContentsMargins(12,0,0,0);row.setSpacing(10)
            pict=QLabel();pict.setPixmap(hud_icon(icon,22).pixmap(22,22));pict.setFixedSize(23,28)
            row.addWidget(pict);row.addWidget(widget,1);rl.addLayout(row)
        body.addWidget(rail)
        center=QWidget();self.center_shell=center;cl=QVBoxLayout(center)
        cl.setContentsMargins(0,0,0,0);cl.setSpacing(0)
        self.main_header=HudSectionHeader('КАТАЛОГ ПРЕДМЕТОВ','01',self);self.main_header.hide()
        self.tabs=QWidget();self.tabs.setFixedHeight(51)
        tabs=QHBoxLayout(self.tabs);tabs.setContentsMargins(0,0,0,0);tabs.setSpacing(-1)
        self.tabcat=AngularTab('Каталог предметов');self.tabinv=AngularTab('Мой инвентарь')
        self.tabcat.setFixedWidth(224);self.tabinv.setFixedWidth(202)
        self.tabcat.clicked.connect(lambda _checked=False:self.navigate_section('catalog'))
        self.tabinv.clicked.connect(lambda _checked=False:self.navigate_section('inventory'))
        tabs.addWidget(self.tabcat);tabs.addWidget(self.tabinv);tabs.addStretch(1);cl.addWidget(self.tabs)
        center_panel=GlassPanel();self.center_panel=center_panel
        pl=QVBoxLayout(center_panel);pl.setContentsMargins(14,18,13,16);pl.setSpacing(0)
        self.pages=QStackedWidget();pl.addWidget(self.pages,1);cl.addWidget(center_panel,1)
        self.catpage=self._make_catalog();self.invpage=self._make_inventory();self.toolspage=self._make_tools()
        for page in (self.catpage,self.invpage,self.toolspage):self.pages.addWidget(page)
        self.startup_page=FirstLaunchPage()
        self.startup_page.find_game.connect(lambda:self.scan_game(None))
        self.startup_page.choose_game.connect(self.choose_game)
        self.startup_page.open_save.connect(self.open_save_from_startup)
        self.startup_page.browse.connect(self.dismiss_startup)
        self.pages.addWidget(self.startup_page)
        body.addWidget(center,1)
        self.detail_shell=QWidget();dl=QVBoxLayout(self.detail_shell);dl.setContentsMargins(0,14,0,0);dl.setSpacing(0)
        self.detail=GlassPanel(kind='dark');self.detail.setFixedWidth(410);self._make_detail();dl.addWidget(self.detail,1)
        body.addWidget(self.detail_shell);entire.addLayout(body,1)
        self.footer_row=QWidget();self.footer_row.setObjectName('footerRow');self.footer_row.setFixedHeight(44)
        fl=QHBoxLayout(self.footer_row);fl.setContentsMargins(202,2,4,0);fl.setSpacing(12)
        self.footer=glass_label(f'CS3 v{VERSION}','muted',10)
        self.footer.setSizePolicy(QSizePolicy.Policy.Ignored,QSizePolicy.Policy.Preferred)
        self.footer_aux=glass_label('','muted',10)
        fl.addWidget(self.footer,1);fl.addWidget(self.footer_aux)
        self.help_button=add_button('',lambda:self.show_report(self.msg('Клавиши и работа с редактором','Editor help'),[
            'F5 — '+self.msg('последнее сохранение','latest save'),
            'Ctrl+O — '+self.msg('открыть файл','open file'),
            'Ctrl+S — '+self.msg('сохранить копию','save copy'),
            'Ctrl+Z — '+self.msg('отменить изменение','undo edit'),
            'Ctrl+F — '+self.msg('поиск в каталоге','catalog search'),
            self.msg('Правый клик по количеству — 1 / 10 / 50 / 99.','Right-click quantity for 1 / 10 / 50 / 99.'),
        ],count=False),'window')
        self.help_button.setIcon(hud_icon('help'));self.help_button.setFixedSize(32,32)
        self.help_button.setToolTip('Справка');fl.addWidget(self.help_button)
        entire.addWidget(self.footer_row)
        self.search_debounce=QTimer(self);self.search_debounce.setSingleShot(True);self.search_debounce.setInterval(140)
        self.search_debounce.timeout.connect(self.update_tables)
        self.notice=QLabel(canvas);self.notice.setObjectName('toastNotice')
        self.notice.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents,True)
        self.notice.setWordWrap(True);self.notice.hide()
        self.notice_timer=QTimer(self);self.notice_timer.setSingleShot(True)
        self.notice_timer.timeout.connect(self.notice.hide)
        self._notice_text=None

    def toggle_maximized(self):
        self.showNormal() if self.isMaximized() else self.showMaximized()

    def resizeEvent(self,event):
        super().resizeEvent(event)
        if hasattr(self,'cat_tree'):self.resizeEvent_as_layout()
        if hasattr(self,'notice') and self.notice.isVisible():self._position_notice()
        if hasattr(self,'resize_grip'):
            self.resize_grip.move(self.width()-18,self.height()-18);self.resize_grip.raise_()

    def _make_categories(self,kind='catalog'):
        tree=QTreeWidget();tree.setHeaderHidden(True);tree.setFixedWidth(240)
        tree.setColumnCount(2)
        # Native Windows styles can otherwise reserve most of a narrow tree for
        # the first section, pushing the count column outside the viewport.
        tree.header().setMinimumSectionSize(24)
        tree.header().setStretchLastSection(False)
        tree.header().setSectionResizeMode(0,QHeaderView.ResizeMode.Stretch)
        tree.header().setSectionResizeMode(1,QHeaderView.ResizeMode.ResizeToContents)
        tree.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        tree.setIndentation(10);tree.setRootIsDecorated(False)
        tree.setUniformRowHeights(False);tree.setIconSize(QSize(24,24))
        tree.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        tree.itemSelectionChanged.connect(lambda:self.on_category(tree,kind))
        if kind=='catalog':self.cat_tree=tree
        else:self.inv_tree=tree
        return tree

    def _make_table(self,kind):
        headers=['Предмет','ID','Категория','В инвентаре']
        table=QTableWidget(0,4)
        table.setHorizontalHeaderLabels(headers)
        table.setSortingEnabled(False)
        table.verticalHeader().hide()
        table.horizontalHeader().setStretchLastSection(False)
        table.horizontalHeader().setSectionResizeMode(0,QHeaderView.ResizeMode.Stretch)
        for c,w in [(1,64),(2,147 if kind=='catalog' else 65),(3,82)]:
            table.horizontalHeader().setSectionResizeMode(c,QHeaderView.ResizeMode.Fixed)
            table.setColumnWidth(c,w)
        table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        table.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
        table.setAlternatingRowColors(False)
        table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        table.verticalHeader().setDefaultSectionSize(37)
        table.setIconSize(QSize(25,25))
        table.setShowGrid(False)
        table.setItemDelegate(HudTableDelegate(table))
        table.horizontalHeader().setFixedHeight(38)
        table.horizontalHeader().setSortIndicatorShown(True)
        table.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOn)
        table.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        table.setWordWrap(False)
        table.itemSelectionChanged.connect(lambda:self.selection_changed(table))
        table.horizontalHeader().sectionClicked.connect(lambda col:self.sort_rows(kind,col))
        return table

    def _searchbar(self,placeholder):
        inp=QLineEdit();inp.setPlaceholderText(placeholder)
        inp.addAction(hud_icon('search',22),QLineEdit.ActionPosition.LeadingPosition)
        inp.setClearButtonEnabled(True)
        inp.setFixedHeight(37)
        inp.textChanged.connect(lambda _text:self.search_debounce.start())
        return inp

    def _make_catalog(self):
        page=QWidget();row=QHBoxLayout(page);row.setContentsMargins(0,0,0,0);row.setSpacing(10)
        row.addWidget(self._make_categories())
        content=QVBoxLayout();content.setSpacing(5)
        self.cat_search=self._searchbar('Поиск по названию, ID или описанию…')
        search_row=QHBoxLayout();search_row.setSpacing(5);search_row.addWidget(self.cat_search,1)
        self.cat_quick_favorite=add_button('★',lambda:self.toggle_quick_favorites('catalog'),'quick')
        self.cat_quick_favorite.setCheckable(True);self.cat_quick_favorite.setFixedSize(39,37)
        search_row.addWidget(self.cat_quick_favorite);content.addLayout(search_row)
        filters=QHBoxLayout();filters.setSpacing(8)
        self.missing=QCheckBox('Только отсутствующие')
        self.present=QCheckBox('Только имеющиеся',page);self.present.hide()
        self.missing.toggled.connect(self._only_missing);self.present.toggled.connect(self._only_present)
        filters.addWidget(self.missing);filters.addStretch(1)
        from PySide6.QtWidgets import QMenu
        self.filter_button=add_button('Фильтры ▾',role='filter');self.filter_button.setFixedSize(106,28)
        menu=QMenu(self.filter_button)
        owned=menu.addAction('Только имеющиеся');owned.setCheckable(True)
        self.owned_action=owned
        owned.toggled.connect(self.present.setChecked);self.present.toggled.connect(owned.setChecked)
        self.source=QComboBox(page);self.source.addItems(['Все источники','Основная игра','DLC']);self.source.hide()
        from PySide6.QtGui import QActionGroup
        source_group=QActionGroup(menu);source_group.setExclusive(True)
        self.source_actions=[]
        menu.addSeparator()
        for index,text in enumerate(['Все источники','Основная игра','DLC']):
            action=menu.addAction(text);action.setCheckable(True);source_group.addAction(action)
            self.source_actions.append(action)
            action.setChecked(index==0);action.triggered.connect(lambda checked=False,i=index:self.source.setCurrentIndex(i))
        self.source.currentIndexChanged.connect(lambda _i:self.update_tables())
        self.filter_button.setMenu(menu);filters.addWidget(self.filter_button);content.addLayout(filters)
        self.catalog_counter=glass_label('','muted',9,page);self.catalog_counter.setObjectName('catalogCounter');self.catalog_counter.hide()
        self.cat_table=self._make_table('catalog');content.addWidget(self.cat_table,1)
        self.bulk_bar=QWidget();bulk=QHBoxLayout(self.bulk_bar);bulk.setContentsMargins(0,1,0,0);bulk.setSpacing(5)
        self.selection_info=glass_label('Выбрано: 0','muted',10);bulk.addWidget(self.selection_info);bulk.addStretch(1)
        self.add_one=add_button('+1 каждому',lambda:self.apply_bulk(1))
        self.add_bulk=add_button('Добавить выбранные',lambda:self.apply_bulk(),'primary')
        self.add_one.setFixedHeight(39);self.add_bulk.setFixedHeight(39)
        bulk.addWidget(self.add_one);bulk.addWidget(self.add_bulk);self.bulk_bar.hide();content.addWidget(self.bulk_bar)
        row.addLayout(content,1);return page

    def _make_inventory(self):
        page=QWidget();row=QHBoxLayout(page);row.setContentsMargins(0,0,0,0);row.setSpacing(10)
        row.addWidget(self._make_categories('inventory'))
        l=QVBoxLayout();l.setContentsMargins(0,0,0,0);l.setSpacing(5)
        self.inv_search=self._searchbar('Поиск по названию, ID или описанию…')
        search_row=QHBoxLayout();search_row.setSpacing(5);search_row.addWidget(self.inv_search,1)
        self.inv_quick_favorite=add_button('★',lambda:self.toggle_quick_favorites('inventory'),'quick')
        self.inv_quick_favorite.setCheckable(True);self.inv_quick_favorite.setFixedSize(39,37)
        search_row.addWidget(self.inv_quick_favorite);l.addLayout(search_row)
        self.inventory_hint=glass_label('Предметы в загруженном сохранении','muted',10)
        self.inventory_hint.setFixedHeight(30)
        self.inventory_hint.setSizePolicy(QSizePolicy.Policy.Ignored,QSizePolicy.Policy.Fixed)
        l.addWidget(self.inventory_hint)
        self.inv_table=self._make_table('inventory');l.addWidget(self.inv_table,1)
        self.inv_bulk_bar=QWidget();bulk=QHBoxLayout(self.inv_bulk_bar);bulk.setContentsMargins(0,0,0,0)
        self.inv_selection_info=glass_label('','muted',10);bulk.addWidget(self.inv_selection_info,1)
        self.del_bulk=add_button('Удалить выбранные',self.delete_bulk,'danger');self.del_bulk.setFixedHeight(39)
        self.del_bulk.setIcon(hud_icon('remove',20));bulk.addWidget(self.del_bulk);l.addWidget(self.inv_bulk_bar)
        self.inv_bulk_bar.hide();row.addLayout(l,1);return page

    def _make_tools(self):
        scroll=QScrollArea();scroll.setWidgetResizable(True);scroll.setFrameShape(QFrame.Shape.NoFrame)
        scroll.setObjectName('toolsScroller');scroll.viewport().setAutoFillBackground(False)
        inside=QWidget();inside.setObjectName('toolsInner');grid=QGridLayout(inside);grid.setSpacing(12)
        specs=[
          ('Сохранения', [('Последнее сохранение',self.load_latest),('Открыть вручную',self.open_save_dialog),
             ('Папка сохранений',self.open_save_dir),('Просмотр правок',self.show_changes),('Сравнить два файла',self.compare_dialog)]),
          ('Игра и DLC',[('Сканировать папку игры',self.choose_game),('Автопоиск игры',lambda:self.scan_game(None)),('Начало работы',self.show_startup)]),
          ('Каталог и диагностика',[('Импорт английского каталога',self.import_english_dialog),('Отчёт: отсутствующие переводы',self.translation_report),
                                   ('Отчёт: отсутствующие иконки',self.icon_report),
                                   ('Экспорт инвентаря в CSV',self.export_csv)]),
          ('Настройки',[('Отменить изменение',self.undo),('Сбросить изменения',self.reset),
                        ('Избранное: выбранный предмет',self.favorite)])
        ]
        self.tools_title=glass_label('ИНСТРУМЕНТЫ И ДИАГНОСТИКА','section',14)
        grid.addWidget(self.tools_title,0,0,1,2)
        self.tool_groups=[]
        self.tool_btns=[]
        for i,(name,items) in enumerate(specs):
            pane=GlassPanel();pl=QVBoxLayout(pane);pl.setContentsMargins(15,12,15,14)
            lbl=glass_label(name,'section',12);pl.addWidget(lbl)
            for title,fn in items:
                b=add_button(title,fn)
                b.setMinimumHeight(40);b.setMaximumHeight(42)
                pl.addWidget(b)
                self.tool_btns.append((title,b))
            if i==3 and self.updater is not None:
                self.updater.button=add_button('',self.updater.check_manually)
                pl.addWidget(self.updater.button)
            pl.addStretch();grid.addWidget(pane,1+i//2,i%2)
            self.tool_groups.append((lbl,items))
        self.scan_state=glass_label('Сканирование ещё не выполнялось','muted',11)
        grid.addWidget(self.scan_state,3,0,1,2)
        scroll.setWidget(inside)
        inside.setAutoFillBackground(False)
        inside.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground,True)
        return scroll

    def _make_detail(self):
        l=QVBoxLayout(self.detail);l.setContentsMargins(22,15,22,25);l.setSpacing(7)
        self.detail_header=HudSectionHeader('ИНФОРМАЦИЯ О ПРЕДМЕТЕ','02',self.detail);self.detail_header.hide()
        heading=QHBoxLayout();heading.setSpacing(0)
        self.detail_title=glass_label('ВЫБРАННЫЙ ПРЕДМЕТ','section',12)
        heading.addWidget(self.detail_title,1)
        self.favorite_btn=add_button('☆',self.favorite,'window');self.favorite_btn.setFixedSize(26,28)
        self.favorite_btn.setToolTip('В избранное');heading.addWidget(self.favorite_btn)
        l.addLayout(heading)
        top=QHBoxLayout();top.setSpacing(14)
        self.big_icon=QLabel('◇');self.big_icon.setFixedSize(92,112)
        self.big_icon.setAlignment(Qt.AlignmentFlag.AlignCenter);self.big_icon.setObjectName('heroIcon');top.addWidget(self.big_icon)
        identity=QVBoxLayout();identity.setSpacing(2)
        self.item_name=ItemTitle();self.item_name.setProperty('role','itemName');self.item_name.setText('Выберите предмет')
        self.item_name.setSizePolicy(QSizePolicy.Policy.Ignored,QSizePolicy.Policy.Preferred)
        identity.addWidget(self.item_name,1)
        self.item_category=ElideLabel();self.item_category.setObjectName('itemCategoryBadge')
        self.item_category.setSizePolicy(QSizePolicy.Policy.Ignored,QSizePolicy.Policy.Fixed)
        self.item_category.setFixedHeight(19);identity.addWidget(self.item_category)
        self.owned_note=glass_label('','muted',10,self.detail);self.owned_note.hide()
        labels=QHBoxLayout();labels.setSpacing(8)
        self.id_caption=glass_label('ID предмета','muted',10);self.qty_caption=glass_label('Количество (0–99)','muted',10)
        self.id_caption.setObjectName('fieldCaption');self.qty_caption.setObjectName('fieldCaption')
        self.id_caption.setSizePolicy(QSizePolicy.Policy.Ignored,QSizePolicy.Policy.Preferred)
        self.qty_caption.setSizePolicy(QSizePolicy.Policy.Ignored,QSizePolicy.Policy.Preferred)
        labels.addWidget(self.id_caption,1);labels.addWidget(self.qty_caption,1);identity.addLayout(labels)
        nums=QHBoxLayout();nums.setSpacing(8)
        self.id_field=QLineEdit();self.id_field.setReadOnly(True);self.id_field.setFixedHeight(36)
        self.qty=QSpinBox();self.qty.setRange(0,99);self.qty.setFixedHeight(36)
        # Native spin-box size hints must not consume the adjacent ID field.
        for field in (self.id_field,self.qty):
            field.setSizePolicy(QSizePolicy.Policy.Ignored,QSizePolicy.Policy.Fixed)
        self.qty.valueChanged.connect(self._quantity_edited)
        nums.addWidget(self.id_field,1);nums.addWidget(self.qty,1);identity.addLayout(nums);top.addLayout(identity,1);l.addLayout(top)
        self.quantity_note=glass_label('','muted',10);self.quantity_note.setObjectName('quantityChange')
        self.quantity_note.setSizePolicy(QSizePolicy.Policy.Ignored,QSizePolicy.Policy.Fixed)
        self.quantity_note.setFixedHeight(21);l.addWidget(self.quantity_note)
        self.quantity_presets=QHBoxLayout();self.preset_buttons={}
        self.qty_preset_caption=glass_label('БЫСТРОЕ КОЛИЧЕСТВО','muted',9,self.detail);self.qty_preset_caption.hide()
        from PySide6.QtWidgets import QMenu
        self.qty.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.quantity_menu=QMenu(self.qty)
        for amount in (1,10,50,99):
            action=self.quantity_menu.addAction(str(amount))
            action.triggered.connect(lambda checked=False,v=amount:self.qty.setValue(v) if self.qty.isEnabled() else None)
        self.qty.customContextMenuRequested.connect(
            lambda pos:self.quantity_menu.popup(self.qty.mapToGlobal(pos)))
        for amount in (1,10,50,99):
            b=add_button(str(amount),lambda value=amount:self.qty.setValue(value),'preset');b.setParent(self.detail);b.hide()
            self.preset_buttons[amount]=b
        def separator():
            line=QFrame();line.setObjectName('hudSeparator');line.setFixedHeight(1);l.addWidget(line)
        separator()
        self.apply_btn=add_button('Применить количество',self.apply_single,'primary')
        self.delete_btn=add_button('Удалить предмет из сохранения',self.delete_single,'danger')
        self.apply_btn.setIcon(hud_icon('check'));self.delete_btn.setIcon(hud_icon('remove'))
        for b in (self.apply_btn,self.delete_btn):b.setFixedHeight(48);l.addWidget(b)
        secondary=QHBoxLayout();secondary.setSpacing(3)
        self.undo_btn=add_button('Отменить',self.undo);self.undo_btn.setIcon(hud_icon('undo'))
        self.reset_btn=add_button('Сбросить правки',self.reset);self.reset_btn.setIcon(hud_icon('reset'))
        for b in (self.undo_btn,self.reset_btn):b.setFixedHeight(48);secondary.addWidget(b)
        l.addLayout(secondary);separator()
        self.description_title=glass_label('Описание и характеристики','descriptionTitle',12);l.addWidget(self.description_title)
        self.description=QPlainTextEdit();self.description.setReadOnly(True);self.description.setObjectName('itemDescription')
        self.description.setMinimumHeight(110);l.addWidget(self.description,1)
        self.safe_note=glass_label('','muted',9,self.detail);self.safe_note.hide()

    def _only_missing(self,v):
        if v:self.present.setChecked(False)
        self.update_tables()
    def _only_present(self,v):
        if v:self.missing.setChecked(False)
        self.update_tables()

    def initial_load(self):
        # A manual open can finish before the delayed startup timer fires.
        if self.core.save is None and self.core.settings.get('auto_latest',True):
            self.load_latest(silent=True)
        if not self.core.catalog:
            self.scan_game(None,silent=True)

    def navigate_section(self,section):
        if section in ('catalog','inventory'):
            self._startup_dismissed=True;self._startup_forced=False
        self.show_section(section)

    def show_startup(self):
        self._startup_dismissed=False;self._startup_forced=True
        self.show_section('catalog')

    def dismiss_startup(self):
        self._startup_dismissed=True;self._startup_forced=False
        self.show_section('catalog')

    def open_save_from_startup(self):
        previous=self.core.save
        self.open_save_dialog()
        if self.core.save is not None and self.core.save is not previous:
            self._startup_forced=False;self._startup_dismissed=False
            self.show_section('inventory')

    def refresh_startup(self,catalog_count=None):
        if not hasattr(self,'startup_page'):return
        count=len(self.core.visible()) if catalog_count is None else catalog_count
        section=getattr(self,'current_section','catalog')
        needed=not count or self.core.save is None
        showing=section!='tools' and not self._startup_dismissed and (needed or self._startup_forced)
        self.startup_page.render_state(language=self.language,catalog_count=count,
            save_name=self.core.source.name if self.core.source else '',busy=self._scan_busy,
            stage=self._scan_stage,error=self._scan_error,error_details=error_text(self._scan_error_details,self.language),
            warning_count=self._scan_warning_count)
        self.pages.setCurrentWidget(self.startup_page if showing else {'catalog':self.catpage,'inventory':self.invpage,'tools':self.toolspage}[section])
        self.tabs.setVisible(section!='tools' and not showing)
        self.detail_shell.setVisible(section!='tools' and not showing)
        self.detail.setVisible(section!='tools' and not showing)
        if showing:
            self.footer.setText(self.msg('Начало работы · Каталог → Сохранение → Редактор',
                                         'Getting started · Catalog → Save file → Editor'))

    def show_section(self,section):
        leaving=self.active_item_id
        typed=self.qty.value() if self.has_pending_quantity() else None
        self.current_section=section
        self._refresh_section_headers()
        self.pages.setCurrentIndex({'catalog':0,'inventory':1,'tools':2}[section])
        self.detail_shell.setVisible(section!='tools')
        self.detail.setVisible(section!='tools')
        self.tabs.setVisible(section!='tools')
        self.tabcat.setVisible(section!='tools');self.tabinv.setVisible(section!='tools')
        self.tabcat.setChecked(section=='catalog');self.tabinv.setChecked(section=='inventory')
        for k,b in self.navigation.items():b.setChecked(k==section)
        self.update_tables()
        if section in ('catalog','inventory'):
            table=self.cat_table if section=='catalog' else self.inv_table
            selected=self.selected_ids(table)
            if self.active_item_id in selected:return
            if not selected and self.has_pending_quantity():
                # Preserve the typed amount only on its own visible item.
                for row,state in enumerate(self._rendered_rows.get(section,())):
                    if state[0]==self.active_item_id:
                        with QSignalBlocker(table):
                            table.selectRow(row)
                        self._refresh_selection_counts()
                        return
            self._show_selection(table, selected, leaving, typed)

    def switch_language(self):
        # UI translation must not discard a quantity typed but not yet applied.
        pending_quantity = self.qty.value()
        pending_item = self.active_item_id
        self.language='en' if self.lang.currentIndex()==1 else 'ru'
        self.core.set_language(self.language)
        self.retranslate();self.populate_categories();self.update_tables()
        self.show_item(self.active_item_id)
        if self.active_item_id is not None and self.active_item_id == pending_item:
            self.qty.setValue(pending_quantity)

    def retranslate(self):
        t=self.msg
        self.title.setText(t('Редактор сохранений','Save editor'))
        self.subtitle.setText(t('COLD STEEL III · ИНВЕНТАРЬ','COLD STEEL III · INVENTORY'))
        for key,ru,en in [('inventory','Инвентарь','Inventory'),
                          ('catalog','Каталог','Catalog'),('tools','Инструменты','Tools')]:
            self.navigation[key].setText(t(ru,en))
        self.btn_latest.setText(t('Последнее\nсохранение   F5','Latest\nsave   F5'))
        self.btn_open.setText(t('Открыть вручную\nCtrl+O','Open manually\nCtrl+O'))
        self.btn_compare.setText(t('Сравнить\nфайлы','Compare\nsaves'))
        self.btn_overwrite.setText(t('Записать с резервной\nкопией','Overwrite with\nbackup'))
        self.btn_savecopy.setText(t('Сохранить\nкопию…','Save a\ncopy…'))
        self.tabcat.setText(t('Каталог предметов','Item catalog'));self.tabinv.setText(t('Мой инвентарь','My inventory'))
        self.cat_search.setPlaceholderText(t('Поиск по названию, ID или описанию…','Search by name, ID or description…'))
        self.inv_search.setPlaceholderText(t('Поиск по названию, ID или описанию…','Search by name, ID or description…'))
        self.inventory_hint.setText(t('Предметы в загруженном сохранении','Items in the loaded save'))
        self.missing.setText(t('Показывать только отсутствующие','Show missing only'))
        self.present.setText(t('Только имеющиеся','Owned only'))
        self.filter_button.setText(t('Фильтры ▾','Filters ▾'))
        self.owned_action.setText(t('Только имеющиеся','Owned only'))
        for action,ru,en in zip(self.source_actions,['Все источники','Основная игра','DLC'],['All sources','Base game','DLC']):action.setText(t(ru,en))
        for symbol,ru,en in [('minimize','Свернуть','Minimize'),('maximize','Развернуть / восстановить','Maximize / restore'),('close','Закрыть','Close')]:
            self.window_buttons[symbol].setToolTip(t(ru,en))
            self.window_buttons[symbol].setAccessibleName(t(ru,en))
        self.help_button.setToolTip(t('Справка','Help'))
        self.help_button.setAccessibleName(self.help_button.toolTip())
        self.lang.setAccessibleName(t('Язык интерфейса','Interface language'))
        self.qty.setAccessibleName(t('Количество от 0 до 99','Quantity from 0 to 99'))
        self.id_field.setAccessibleName(t('ID предмета','Item ID'))
        for search,table,tree,favorites,section in (
            (self.cat_search,self.cat_table,self.cat_tree,self.cat_quick_favorite,self.tabcat.text()),
            (self.inv_search,self.inv_table,self.inv_tree,self.inv_quick_favorite,self.tabinv.text()),
        ):
            table.setAccessibleName(section)
            tree.setAccessibleName(section+' · '+t('Категории','Categories'))
            favorites.setAccessibleName(section+' · '+t('Только избранное','Favorites only'))
            search.setAccessibleName(section+' · '+search.placeholderText())
        selected_source=self.source.currentIndex()
        self.source.blockSignals(True);self.source.clear();self.source.addItems([
            t('Все источники','All sources'),t('Основная игра','Base game'),'DLC'])
        self.source.setCurrentIndex(max(0,selected_source));self.source.blockSignals(False)
        self.add_one.setText(t('По 1 каждому','Set 1 each'))
        self.add_bulk.setText(t('Добавить выбранные','Apply to selected'))
        self.del_bulk.setText(t('Удалить выбранные','Remove selected'))
        self.detail_title.setText(t('ВЫБРАННЫЙ ПРЕДМЕТ','SELECTED ITEM'))
        self.id_caption.setText(t('ID предмета','Item ID'))
        self.qty_caption.setText(t('Количество (0–99)','Quantity (0–99)'))
        self.apply_btn.setText(t('Применить количество','Apply quantity'))
        self.delete_btn.setText(t('Удалить предмет из сохранения','Delete from save'))
        self.undo_btn.setText(t('Отменить','Undo'))
        self.reset_btn.setText(t('Сбросить правки','Reset edits'))
        self.favorite_btn.setText('☆')
        self.favorite_btn.setToolTip(t('Добавить или убрать из избранного','Add or remove favorite'))
        self.favorite_btn.setAccessibleName(self.favorite_btn.toolTip())
        self.description_title.setText(t('Описание и характеристики','Description & details'))
        self.qty_preset_caption.setText(t('БЫСТРОЕ КОЛИЧЕСТВО','QUICK QUANTITY'))
        self.safe_note.setText(t('Изменения остаются в памяти до записи файла. Сначала сохраняй копию.','Edits stay in memory until saved. Save a copy first.'))
        self.tools_title.setText(t('ИНСТРУМЕНТЫ И ДИАГНОСТИКА','TOOLS & DIAGNOSTICS'))
        if self._scan_busy:
            self.scan_state.setText(t('Загрузка каталога…','Loading the catalog…'))
        elif self._scan_error:
            self.scan_state.setText(t('Каталог не удалось загрузить. Выберите папку игры.','The catalog could not be loaded. Choose the game folder.'))
        elif self.core.last_scan is not None:
            r=self.core.last_scan
            self.scan_state.setText(self.scan_summary(r))
        else:
            self.scan_state.setText(t('Сканирование ещё не выполнялось','Game has not been scanned yet'))
        for label,(ru,en) in zip([x[0] for x in self.tool_groups],[
             ('Сохранения','Saves'),('Игра и DLC','Game & DLC'),('Каталог и диагностика','Catalog & diagnostics'),('Настройки','Settings')]):
             label.setText(t(ru,en))
        for ru,btn in self.tool_btns:
            btn.setText(t(ru, TOOL_EN.get(ru,ru)))
        if self.updater is not None:
            self.updater.retranslate()
        self._refresh_section_headers()
        if getattr(self,'_notice_text',None):self.notice.setText(self.msg(*self._notice_text))
        self.resizeEvent_as_layout()
        self.refresh_save_labels()

    def resizeEvent_as_layout(self):
        if not hasattr(self,'cat_tree'):return
        width=self.width();compact=width<1460
        short=self.height()<800
        self.header.setFixedHeight(86 if short else 96)
        self.actions.setFixedHeight(102 if short else 112)
        self.footer_row.setFixedHeight(36 if short else 44)
        if width<1460:rail,detail,categories=177,326,205
        elif width<1600:rail,detail,categories=195,410,240
        else:rail,detail,categories=208,416,255
        self.rail_panel.setFixedWidth(rail);self.detail.setFixedWidth(detail)
        self.detail_shell.setFixedWidth(detail)
        self.cat_tree.setFixedWidth(categories)
        self.inv_tree.setFixedWidth(categories)
        self.actions_layout.setContentsMargins(rail-4,10,16,4)
        widths=(178,182,161,223,185) if compact else (211,219,211,274,223)
        pairs=(
          (self.btn_latest,('Последнее\nF5','Latest\nF5'),('Последнее\nсохранение   F5','Latest\nsave   F5')),
          (self.btn_open,('Открыть\nCtrl+O','Open\nCtrl+O'),('Открыть вручную\nCtrl+O','Open manually\nCtrl+O')),
          (self.btn_compare,('Сравнить','Compare'),('Сравнить файлы','Compare files')),
          (self.btn_overwrite,('Записать + копия','Backup + save'),('Записать с резервной копией','Save with backup')),
          (self.btn_savecopy,('Копия…','Save copy'),('Сохранить копию…','Save a copy…')),
        )
        for (btn,short,long),button_width in zip(pairs,widths):
            btn.setFixedWidth(button_width);btn.setText(self.msg(*(short if compact else long)))
        widths=(62,124,96) if compact else (70,133,130)
        for table in (self.cat_table,self.inv_table):
            owned=self.msg('В инвентаре','Owned')
            header=table.horizontalHeader()
            header.ensurePolished()
            if compact or header.fontMetrics().horizontalAdvance(owned)+30>widths[2]:
                owned=self.msg('Кол-во','Owned')
            table.setHorizontalHeaderLabels([self.msg('Предмет','Item'),'ID',self.msg('Категория','Category'),owned])
            table.horizontalHeaderItem(3).setToolTip(self.msg('Количество в инвентаре','Quantity owned'))
            for i,value in enumerate(widths,start=1):
                table.setColumnWidth(i,value)
            table.verticalHeader().setDefaultSectionSize(30)
        self.footer_row.layout().setContentsMargins(rail+8,2,4,0)
        self.qty_caption.setToolTip(self.msg('Допустимое количество: от 0 до 99','Allowed quantity: 0 to 99'))
        self.btn_latest.setToolTip(self.msg('Открыть последнее сохранение (F5)','Open latest save (F5)'))
        self.btn_open.setToolTip(self.msg('Открыть файл сохранения (Ctrl+O)','Open save file (Ctrl+O)'))
        self.btn_compare.setToolTip(self.msg('Сравнить сохранения','Compare saves'))
        self.btn_overwrite.setToolTip(self.msg('Записать с резервной копией','Save with a backup'))
        self.btn_savecopy.setToolTip(self.msg('Сохранить отдельную копию (Ctrl+S)','Save a separate copy (Ctrl+S)'))
        self.big_icon.setFixedSize(74 if compact else 92,104 if compact else 112)
        self.detail.layout().setSpacing(3 if self.height()<800 else 7)
        self.detail.layout().setContentsMargins(18 if self.height()<800 else 22,10 if self.height()<800 else 15,18 if self.height()<800 else 22,16 if self.height()<800 else 25)
        margins=self.detail.layout().contentsMargins()
        field_width=(detail-margins.left()-margins.right()-self.big_icon.width()-14-8)//2
        for field,text,padding in ((self.id_field,'65535',18),(self.qty,'99',36)):
            field.ensurePolished()
            field.setMinimumWidth(field.fontMetrics().horizontalAdvance(text)+padding)
        for caption,full,brief in (
                (self.id_caption,self.msg('ID предмета','Item ID'),'ID'),
                (self.qty_caption,self.msg('Количество (0–99)','Quantity (0–99)'),self.msg('Кол-во','Qty'))):
            caption.ensurePolished()
            caption.setText(brief if compact or caption.fontMetrics().horizontalAdvance(full)>field_width else full)
        for button in (self.apply_btn,self.delete_btn,self.undo_btn,self.reset_btn):
            button.setFixedHeight(40 if self.height()<800 else 48)
        self.reset_btn.setText(self.msg('Сбросить','Reset') if compact else self.msg('Сбросить правки','Reset edits'))
        self.delete_btn.setText(self.msg('Удалить из сохранения','Delete from save') if compact else self.msg('Удалить предмет из сохранения','Delete from save'))
        if self.active_item_id is not None:
            ico=self._icon(self.active_item_id,self.core.catalog.get(self.active_item_id,{}))
            self._set_big_icon(ico,72 if compact else 90)

    def _refresh_section_headers(self):
        self.rail_header.setCaption(self.msg('НАВИГАЦИЯ','NAVIGATION'))
        self.detail_header.setCaption(self.msg('ИНФОРМАЦИЯ О ПРЕДМЕТЕ','ITEM DETAILS'))
        sections={'catalog':self.msg('КАТАЛОГ ПРЕДМЕТОВ','ITEM CATALOG'),
                  'inventory':self.msg('ТЕКУЩИЙ ИНВЕНТАРЬ','CURRENT INVENTORY'),
                  'tools':self.msg('ИНСТРУМЕНТЫ И ДИАГНОСТИКА','TOOLS & DIAGNOSTICS')}
        current=getattr(self,'current_section','catalog')
        self.main_header.setCaption(sections[current])
        self.main_header.serial={'catalog':'01','inventory':'02','tools':'03'}[current]
        self.main_header.update()

    def populate_categories(self):
        previous=self.filter_group;self.cat_tree.blockSignals(True);self.cat_tree.clear()
        visible=self.core.visible();selection=None
        counts=Counter(map(category_of,visible.values()))
        def entry(key,title,count,parent=None):
            item=QTreeWidgetItem([title,str(count)])
            item.setTextAlignment(1,Qt.AlignmentFlag.AlignRight|Qt.AlignmentFlag.AlignVCenter)
            item.setData(0,Qt.ItemDataRole.UserRole,key)
            item.setIcon(0,hud_icon(key,25));item.setSizeHint(0,QSize(0,32 if parent else 39))
            for column in (0,1):item.setToolTip(column,f'{title} ({count})')
            if parent:parent.addChild(item)
            else:self.cat_tree.addTopLevelItem(item)
            return item
        all_items=entry('all',self.msg('Все предметы','All items'),len(visible))
        if previous=='all':selection=all_items
        for group,(ru,subs) in GROUPS.items():
            matched=sum(counts[k] for k,_ in subs)
            parent=entry(group,ru if self.language=='ru' else GROUP_EN.get(group,ru),matched)
            if group==previous:selection=parent
            for key,label in subs:
                count=counts[key]
                child=entry(key,label if self.language=='ru' else CATEGORY_EN.get(key,key.title()),count,parent)
                if key==previous:selection=child
            parent.setExpanded(True)
        for key,title,count in [
            ('favorites',self.msg('Избранное','Favorites'),len(self.core.favorites & visible.keys())),
            ('recent',self.msg('Недавно добавленные','Recently added'),sum(i in visible for i in self.core.recent))]:
            node=entry(key,title,count)
            if key==previous:selection=node
        if selection:self.cat_tree.setCurrentItem(selection)
        if self.cat_favorites_only:self.cat_tree.clearSelection()
        self.cat_tree.blockSignals(False)
        self.inv_tree.blockSignals(True);self.inv_tree.clear()
        quantities={entry.item_id:entry.quantity for entry in self.core.save.items()} if self.core.save else {}
        owned={i:self.core.catalog.get(i,{'id':i,'category':'other'}) for i in quantities}
        owned_counts=Counter(map(category_of,owned.values()))
        owned_counts['all']=len(owned)
        for group,(_,subs) in GROUPS.items():
            owned_counts[group]=sum(owned_counts[key] for key,_ in subs)
        def clone_owned(source,parent=None):
            key=source.data(0,Qt.ItemDataRole.UserRole)
            if key in ('favorites','recent'):return
            count=owned_counts[key]
            title=source.text(0)
            node=QTreeWidgetItem([title,str(count)])
            node.setTextAlignment(1,Qt.AlignmentFlag.AlignRight|Qt.AlignmentFlag.AlignVCenter)
            for column in (0,1):node.setToolTip(column,f'{title} ({count})')
            node.setData(0,Qt.ItemDataRole.UserRole,key);node.setIcon(0,source.icon(0));node.setSizeHint(0,source.sizeHint(0))
            if parent:parent.addChild(node)
            else:self.inv_tree.addTopLevelItem(node)
            for ix in range(source.childCount()):clone_owned(source.child(ix),node)
            node.setExpanded(True)
            if key==self.inv_filter_group:self.inv_tree.setCurrentItem(node)
        for ix in range(self.cat_tree.topLevelItemCount()):clone_owned(self.cat_tree.topLevelItem(ix))
        if self.inv_favorites_only:self.inv_tree.clearSelection()
        self.inv_tree.blockSignals(False)

    def on_category(self,tree=None,kind='catalog'):
        tree=tree or self.cat_tree;item=tree.currentItem()
        if item is not None:
            value=item.data(0,Qt.ItemDataRole.UserRole)
            if kind=='catalog':
                self.filter_group=value;self.cat_favorites_only=False;self.cat_quick_favorite.setChecked(False)
            else:
                self.inv_filter_group=value;self.inv_favorites_only=False;self.inv_quick_favorite.setChecked(False)
            self.update_tables()

    def sort_rows(self, kind, column):
        last_column, descending = self._table_sort.get(kind, (None, False))
        self._table_sort[kind] = (column, column == last_column and not descending)
        self.update_tables()

    def _icon(self,item_id,record):
        if item_id in self._icon_pixmaps:return self._icon_pixmaps[item_id]
        found=original_icon_for_item(item_id,record)
        self._icon_sources[item_id]=found
        icon=QIcon(str(found.path)) if found else QIcon()
        self._icon_pixmaps[item_id]=icon
        return icon

    def _set_big_icon(self,icon,side):
        dpr=max(2.0,self.devicePixelRatioF())
        px=icon.pixmap(QSize(side,side),dpr)
        if px.isNull():
            self.big_icon.clear();self.big_icon.setText(self.msg('Нет иконки','No icon'))
        else:
            if max(px.width(),px.height())<round(side*dpr):
                px=px.scaled(round(side*dpr),round(side*dpr),Qt.AspectRatioMode.KeepAspectRatio,Qt.TransformationMode.SmoothTransformation)
                px.setDevicePixelRatio(dpr)
            self.big_icon.setPixmap(px)

    def toggle_quick_favorites(self,kind):
        if kind=='catalog':
            self.cat_favorites_only=self.cat_quick_favorite.isChecked();tree=self.cat_tree
        else:
            self.inv_favorites_only=self.inv_quick_favorite.isChecked();tree=self.inv_tree
        active=self.cat_favorites_only if kind=='catalog' else self.inv_favorites_only
        tree.blockSignals(True)
        if active:tree.clearSelection()
        elif tree.currentItem():tree.setCurrentItem(tree.currentItem())
        tree.blockSignals(False);self.update_tables()
        if active and not self.core.favorites:
            self.show_toast('В избранном пока пусто. Добавь предмет звездочкой в карточке.',
                            'No favorites yet. Use the star on an item card to add one.')

    def _rows_for(self,kind,*,visible=None,quantities=None):
        if quantities is None:
            quantities={e.item_id:e.quantity for e in self.core.save.items()} if self.core.save else {}
        if kind=='inventory':
            rows=[]
            needle=self.inv_search.text().casefold().strip()
            for slot,(iid,qty) in enumerate(quantities.items(),1):
                record=self.core.catalog.get(iid)
                if record is None:
                    record={'id':iid,'name':f'ID {iid}','description':'','category':'other'}
                if self.inv_favorites_only:
                    if iid not in self.core.favorites:continue
                elif not item_in_category(record,self.inv_filter_group):continue
                name=self.core.item_name(iid)
                if needle and needle not in name.casefold() and needle not in str(iid) and needle not in self.core.details_text(iid).casefold():continue
                rows.append((iid,name,slot,qty,record))
            return rows
        if visible is None:visible=self.core.visible()
        rows=[]
        needle=self.cat_search.text().strip().casefold()
        missing, present, source_index=self.missing.isChecked(),self.present.isChecked(),self.source.currentIndex()
        for i,record in visible.items():
            if self.cat_favorites_only:
                if i not in self.core.favorites:continue
            elif self.filter_group=='favorites' and i not in self.core.favorites:continue
            elif self.filter_group=='recent' and i not in self.core.recent:continue
            elif not self.cat_favorites_only and self.filter_group not in ('favorites','recent') and not item_in_category(record,self.filter_group):continue
            qty=quantities.get(i,0)
            if missing and qty:continue
            if present and not qty:continue
            source=record.get('_source','base')
            if source_index==1 and source=='dlc':continue
            if source_index==2 and source!='dlc':continue
            name=self.core.item_name(i)
            if needle and needle not in str(i) and needle not in name.casefold() and needle not in self.core.details_text(i).casefold():continue
            rows.append((i,name,category_of(record),qty,record))
        return rows

    def update_tables(self):
        self.edit_changes.refresh(self.core.save)
        visible=self.core.visible()
        for kind,table in [('catalog',self.cat_table),('inventory',self.inv_table)]:
            rows = self._rows_for(kind,visible=visible,quantities=self.edit_changes.current)
            column, descending = self._table_sort.get(kind, (1, False))

            def sort_key(row,column=column):
                if column == 0:
                    return row[1].casefold()
                if column == 1:
                    return row[0]
                if column == 2:
                    return category_of(row[4])
                return row[3]

            rows.sort(key=sort_key, reverse=descending)
            direction = Qt.SortOrder.DescendingOrder if descending else Qt.SortOrder.AscendingOrder
            table.horizontalHeader().setSortIndicator(column, direction)
            # Compare immutable display values, never mutable catalog records.
            # Refreshing one quantity shouldn't recreate thousands of Qt items.
            old=self._rendered_rows.get(kind,[])
            rendered=[(iid,name,self.category_label(category_of(rec)),qty,
                       self.edit_changes.changes.get(iid),self.language)
                      for iid,name,_,qty,rec in rows]
            if kind=='catalog':
                self.catalog_counter.setText(self.msg(f'НАЙДЕНО ПРЕДМЕТОВ: {len(rows)}',f'ITEMS FOUND: {len(rows)}'))
            if rendered==old and table.rowCount()==len(rows):continue
            previous=set(self.selected_ids(table))
            current=table.item(table.currentRow(),0)
            current_id=current.data(Qt.ItemDataRole.UserRole) if current else None
            self._render_table(table,rows,rendered,old,previous,current_id)
            self._rendered_rows[kind]=rendered
            if kind==self.current_section and self.active_item_id is not None:
                remaining=self.selected_ids(table)
                if self.active_item_id not in remaining and (
                        self.active_item_id in previous or
                        not any(state[0]==self.active_item_id for state in rendered)):
                    self._show_selection(table,remaining,self.active_item_id,
                                         self.qty.value() if self.has_pending_quantity() else None)
        self._refresh_selection_counts()
        self.refresh_save_labels(catalog_count=len(visible))

    def _render_table(self,table,rows,rendered,old,previous,current_id):
        table.setUpdatesEnabled(False)
        try:
            with QSignalBlocker(table):
                self._fill_table(table,rows,rendered,old,previous,current_id)
        finally:
            table.setUpdatesEnabled(True)

    def _fill_table(self,table,rows,rendered,old,previous,current_id):
        selection=QItemSelection()
        model=table.model()
        sel=table.selectionModel()
        reorder=table.rowCount()!=len(rows) or len(old)!=len(rows) or any(
            row[0]!=prior[0] for row,prior in zip(rows,old,strict=True))
        if reorder:
            table.clearSelection();table.setCurrentItem(None)
            table.setRowCount(len(rows))
        for ix,state in enumerate(rendered):
            iid,name,category,qty,change,_=state
            if reorder and iid in previous:
                selection.select(model.index(ix,0),model.index(ix,3))
                if iid==current_id:sel.setCurrentIndex(model.index(ix,0),QItemSelectionModel.SelectionFlag.NoUpdate)
            if ix<len(old) and state==old[ix]:continue
            tip=name
            if change:tip+=self.msg(f'\nИзменено: {change.before} → {change.after}',f'\nChanged: {change.before} → {change.after}')
            for col,value in enumerate((name,str(iid),category,str(qty))):
                cell=QTableWidgetItem(value)
                cell.setToolTip(tip if col in (0,3) and change else value)
                if change:cell.setData(Qt.ItemDataRole.UserRole+1,(change.before,change.after))
                if col==0:
                    cell.setData(Qt.ItemDataRole.UserRole,iid)
                    cell.setIcon(self._icon(iid,rows[ix][4]))
                else:cell.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
                table.setItem(ix,col,cell)
        if not selection.isEmpty():sel.select(selection,QItemSelectionModel.SelectionFlag.Select)

    def category_label(self,key):
        if self.language=='ru':return CATEGORY_NAMES.get(key,key)
        return CATEGORY_EN.get(key,key.title())

    def selected_ids(self,table):
        ids=[]
        for idx in table.selectionModel().selectedRows():
            item=table.item(idx.row(),0)
            if item:ids.append(int(item.data(Qt.ItemDataRole.UserRole)))
        return list(dict.fromkeys(ids))

    def selection_changed(self,table):
        ids=self.selected_ids(table)
        active_table=self.cat_table if getattr(self,'current_section','catalog')=='catalog' else self.inv_table
        if table is active_table:
            self._show_selection(table,ids,self.active_item_id,
                                 self.qty.value() if self.has_pending_quantity() else None)
        self._refresh_selection_counts()

    def _show_selection(self,table,ids,leaving,typed):
        target=ids[-1] if ids else None
        other=self.inv_table if table is self.cat_table else self.cat_table
        if target!=leaving and typed is not None and leaving in self.selected_ids(other):
            self._tab_drafts[leaving]=typed
        if target is None or target!=self.active_item_id:self.show_item(target)

    def _refresh_selection_counts(self):
        if self._tab_drafts:
            retained=set(self.selected_ids(self.cat_table)) | set(self.selected_ids(self.inv_table))
            self._tab_drafts={i:q for i,q in self._tab_drafts.items() if i in retained}
        for table,label,bar in ((self.cat_table,self.selection_info,self.bulk_bar),
                                (self.inv_table,self.inv_selection_info,self.inv_bulk_bar)):
            count=len(table.selectionModel().selectedRows())
            label.setText(self.msg('Выделено: ','Selected: ')+str(count))
            bar.setVisible(count>1)

    def show_item(self,iid):
        if iid!=self.active_item_id:self.quantity_menu.hide()
        self.active_item_id=iid
        self._quantity_user_edited=False
        self.apply_btn.setEnabled(self.core.save is not None and iid is not None and iid not in NON_INVENTORY_ITEM_IDS)
        self.qty.setEnabled(iid is not None and iid not in NON_INVENTORY_ITEM_IDS)
        self.delete_btn.setEnabled(self.core.save is not None and iid is not None)
        if iid is None:
            self.item_name.setText(self.msg('Выберите предмет','Select an item'))
            self.item_category.setText('');self.owned_note.setText('');self.id_field.clear();self.qty.setValue(1)
            self._quantity_user_edited=False
            self.big_icon.setToolTip('');self.quantity_note.setToolTip('')
            self.description.clear();self.big_icon.clear();self.big_icon.setText('');self.favorite_btn.setText('☆');self.quantity_note.clear();return
        record=self.core.catalog.get(iid,{})
        self.item_name.setText(self.core.item_name(iid))
        source=self.msg('DLC','DLC') if record.get('_source')=='dlc' else self.msg('Основная игра','Base game')
        self.item_category.setText(self.category_label(category_of(record))+' · '+source)
        self.item_category.setToolTip(self.category_label(category_of(record))+' · '+source)
        self.id_field.setText(str(iid))
        owned=self.core.quantity(iid)
        self._setting_quantity=True
        self.qty.setValue(owned if owned else 1)
        change=self.edit_changes.changes.get(iid)
        if change and change.after==0:self.qty.setValue(0)
        self._setting_quantity=False
        if iid in self._tab_drafts:
            self.qty.setValue(self._tab_drafts.pop(iid))
            self._quantity_user_edited=True
        self.owned_note.setText(self.msg(f'В сумке: {owned}',f'Owned: {owned}'))
        self.description.setPlainText(self.core.details_text(iid))
        self.favorite_btn.setText('★' if iid in self.core.favorites else '☆')
        ico=self._icon(iid,record);self._set_big_icon(ico,72 if self.width()<1460 else 90)
        found=self._icon_sources.get(iid)
        if found:
            if not found.verified:label=self.msg('Пользовательская иконка; соответствие игре не проверено','User-provided icon; game match not verified')
            else:label=self.msg('Оригинальная иконка предмета CS3','Original CS3 item icon') if found.match=='item' else self.msg('Оригинальная иконка типа предметов CS3','Original CS3 icon for this item type')
            self.big_icon.setToolTip(label+': '+found.path.name)
        else:self.big_icon.setToolTip(self.msg('Оригинальная иконка недоступна','Original icon unavailable'))
        self.refresh_quantity_note()

    def _quantity_edited(self,_value):
        if not self._setting_quantity:self._quantity_user_edited=True
        self.refresh_quantity_note()

    def has_pending_quantity(self):
        return bool(self.core.save and self._quantity_user_edited and self.active_item_id is not None and self.qty.value()!=self.core.quantity(self.active_item_id))

    def pending_quantity_ids(self):
        ids=list(self._tab_drafts)
        if self.has_pending_quantity():ids.append(self.active_item_id)
        return ids

    def refresh_quantity_note(self):
        if not hasattr(self,'quantity_note'):return
        iid=self.active_item_id
        if iid is None:self.quantity_note.clear();return
        self.edit_changes.refresh(self.core.save)
        current=self.core.quantity(iid);before=self.edit_changes.before.get(iid,0);pending=self.qty.value()
        if pending!=current:
            text=self.msg(f'Сейчас: {current}  →  После применения: {pending}',f'Current: {current}  →  After applying: {pending}')
        elif before!=current:
            text=self.msg(f'В файле: {before}  →  После записи: {current}',f'Original: {before}  →  To save: {current}')
        else:text=self.msg(f'В файле и редакторе: {current}',f'Original and current: {current}')
        self.quantity_note.setText(text);self.quantity_note.setToolTip(text)
        self.quantity_note.setProperty('changed',before!=current or pending!=current)

    def show_changes(self,save_mode=None):
        from qt_changes_dialog import ChangesDialog
        from PySide6.QtWidgets import QDialog
        dialog=ChangesDialog(self,save_mode)
        return dialog.exec()==QDialog.DialogCode.Accepted

    def _position_notice(self):
        width=min(600,max(250,self.center_shell.width()-40))
        self.notice.setFixedWidth(width);self.notice.adjustSize()
        pos=self.center_shell.mapTo(self.canvas,QPoint(20,0))
        y=self.canvas.height()-self.footer_row.height()-self.notice.height()-23
        if self.centralWidget() is not self.canvas:
            visible=self.centralWidget().viewport()
            top=self.canvas.mapFrom(visible,QPoint())
            width=min(width,max(1,visible.width()-32))
            self.notice.setFixedWidth(width);self.notice.adjustSize()
            pos.setX(max(top.x()+16,min(pos.x(),top.x()+visible.width()-width-16)))
            y=min(y,top.y()+visible.height()-self.notice.height()-16)
        self.notice.move(pos.x(),y)

    def show_toast(self,ru,en):
        self.notice.setToolTip('')
        self._notice_text=(ru,en);self.notice.setText(self.msg(ru,en))
        self._position_notice();self.notice.show();self.notice.raise_();self.notice_timer.start(3600)

    def _handle(self,action):
        try:
            result=action()
            if getattr(self.core,'persistence_warning',''):
                self.show_toast('Действие выполнено. Настройки не удалось сохранить для следующего запуска.',
                                'Action completed. Preferences could not be saved for the next session.')
                self.notice.setToolTip(error_text(self.core.persistence_warning,self.language))
            return result
        except Exception as exc:
            QMessageBox.warning(self,self.msg('Ошибка','Error'),error_text(exc,self.language))
            return None

    def _apply(self,changes):
        def run():
            before=self.edit_changes.current
            self.core.change(changes)
            self._quantity_user_edited=False
            for iid in changes:self._tab_drafts.pop(iid,None)
            self.populate_categories();self.update_tables();self.show_item(self.active_item_id)
            if self.edit_changes.current!=before:
                self.show_toast('Изменения применены. Можно проверить их перед записью.', 'Changes applied. Review them before saving.')
        return self._handle(run)

    def apply_single(self):
        if self.active_item_id is None:return
        self._apply({self.active_item_id:self.qty.value()})

    def apply_bulk(self,qty=None):
        ids=self.selected_ids(self.cat_table)
        if not ids:
            QMessageBox.information(self,'CS3',self.msg('Выбери предметы в каталоге','Select items in the catalog'));return
        amount=self.qty.value() if qty is None else qty
        self._apply({i:amount for i in ids})

    def delete_single(self):
        if self.active_item_id is not None:self._apply({self.active_item_id:0})

    def delete_bulk(self):
        ids=self.selected_ids(self.inv_table)
        if ids and QMessageBox.question(self,'CS3',self.msg(f'Удалить выбранные предметы: {len(ids)}?',f'Remove {len(ids)} selected items?'))==QMessageBox.StandardButton.Yes:
            self._apply({i:0 for i in ids})

    def undo(self):
        changed=self._handle(lambda:self.core.undo())
        self.populate_categories();self.update_tables();self.show_item(self.active_item_id)
        if changed:self.show_toast('Последнее изменение отменено','Last change undone')

    def reset(self):
        if self.core.save and QMessageBox.question(self,'CS3',self.msg('Сбросить несохранённые изменения?', 'Discard unsaved changes?'))==QMessageBox.StandardButton.Yes:
            self._tab_drafts.clear()
            self.core.reset();self.populate_categories();self.update_tables();self.show_item(self.active_item_id)
            self.show_toast('Правки сброшены к исходному файлу','Edits reset to the original file')

    def favorite(self):
        if self.active_item_id is None:return
        self._handle(lambda:self.core.toggle_favorite(self.active_item_id))
        self.populate_categories();self.update_tables()
        if self.active_item_id is not None:
            self.favorite_btn.setText('★' if self.active_item_id in self.core.favorites else '☆')
            if self.active_item_id in self.core.favorites:self.show_toast('Предмет добавлен в избранное','Item added to favorites')
            else:self.show_toast('Предмет удалён из избранного','Item removed from favorites')

    def confirm_dirty(self):
        if (self.core.save and self.core.save.changed) or self.pending_quantity_ids():
            return QMessageBox.question(self,'CS3',self.msg('Несохранённые изменения будут потеряны. Продолжить?',
                'Unsaved changes will be lost. Continue?')) == QMessageBox.StandardButton.Yes
        return True

    def _clear_file_selection(self):
        # A new slot can contain the same IDs. Never carry a bulk action over.
        self._tab_drafts.clear()
        for table in (self.cat_table,self.inv_table):
            with QSignalBlocker(table):
                table.clearSelection()
                table.setCurrentItem(None)

    def open_save_dialog(self):
        if not self.confirm_dirty():return
        filename,_=QFileDialog.getOpenFileName(self,self.msg('Открыть сохранение','Open save'),
                           self.core.settings.get('save_directory',''), 'Cold Steel III saves (save*.dat);;Data files (*.dat)')
        if filename:
            if self._handle(lambda:self.core.open_file(filename)):
                self._clear_file_selection()
                self.active_item_id=None
                self.populate_categories();self.update_tables()
                self.show_item(None)

    def load_latest(self,silent=False):
        if not self.confirm_dirty():return
        if silent:
            try:
                self.core.latest()
                self._clear_file_selection()
                self.active_item_id=None
                self.populate_categories();self.update_tables()
                self.show_item(None)
            except (OSError,ValueError):return
        else:
            if self._handle(self.core.latest):
                self._clear_file_selection()
                self.active_item_id=None
                self.populate_categories();self.update_tables()
                self.show_item(None)

    def save_copy_dialog(self):
        if not self.core.save:return self._handle(lambda:self.core.save_copy(''))
        if (self.core.save.changed or self.pending_quantity_ids()) and not self.show_changes('copy'):return
        preferred=self.core.source.with_name(self.core.source.stem+'_edited.dat')
        path,_=QFileDialog.getSaveFileName(self,self.msg('Сохранить копию','Save edited copy'),str(preferred),'Data (*.dat)')
        if not path:return
        dest=Path(path)
        if self._handle(lambda:self.core.save_copy(dest)):
            self.show_toast('Копия сохранена: '+dest.name,'Copy saved: '+dest.name)

    def overwrite_dialog(self):
        if not self.core.save:return self._handle(self.core.overwrite_with_backup)
        if not self.core.save.changed:
            self.show_toast('Несохранённых изменений нет','No unsaved changes');return
        if not self.show_changes('overwrite'):return
        backup=self._handle(self.core.overwrite_with_backup)
        if backup:
            self.update_tables();self.show_item(self.active_item_id)
            self.show_toast('Сохранено с резервной копией','Saved with a backup')
            self.notice.setToolTip(str(backup))

    def compare_dialog(self):
        if not self.core.save:
            return QMessageBox.information(self,'CS3',self.msg('Сначала открой сохранение','Open a save first'))
        path,_=QFileDialog.getOpenFileName(self,self.msg('Сравнить с файлом','Compare with save'),
                               str(self.core.source.parent),'Data (*.dat)')
        if not path:return
        def run():
            diff=self.core.compare(path)
            msg=self.msg(f"Добавлено: {len(diff['added'])}\nУдалено: {len(diff['removed'])}\nИзменено: {len(diff['modified'])}\nИзменений за пределами инвентаря (байт): {diff['other_changed_bytes']}",
                         f"Added: {len(diff['added'])}\nRemoved: {len(diff['removed'])}\nModified: {len(diff['modified'])}\nChanged bytes outside inventory: {diff['other_changed_bytes']}")
            QMessageBox.information(self,self.msg('Сравнение сохранений','Save comparison'),msg)
        self._handle(run)

    def choose_game(self):
        folder=QFileDialog.getExistingDirectory(self,self.msg('Папка игры','Game directory'),self.core.settings.get('game_root',''))
        if folder:self.scan_game(Path(folder))

    def scan_game(self,path=None,silent=False):
        if self.scan_thread is not None:return
        self._scan_started_in_setup=self.pages.currentWidget() is self.startup_page
        self._scan_busy=True;self._scan_stage='locating';self._scan_error='';self._scan_error_details=''
        self._scan_warning_count=0;self._scan_succeeded=False;self._scan_silent=silent
        self.scan_state.setText(self.msg('Ищем игру и загружаем каталог…','Locating the game and loading the catalog…'))
        self.refresh_startup()
        self.scan_thread=QThread(self)
        self.scan_worker=ScanWorker(self.core,path)
        self.scan_worker.moveToThread(self.scan_thread)
        self.scan_thread.started.connect(self.scan_worker.run)
        self.scan_worker.stage.connect(self.on_scan_stage)
        self.scan_worker.result.connect(self.on_scan_result)
        self.scan_worker.error.connect(self.on_scan_error)
        self.scan_worker.finished.connect(self.scan_thread.quit)
        self.scan_worker.finished.connect(self.scan_worker.deleteLater)
        self.scan_thread.finished.connect(self.scan_thread.deleteLater)
        self.scan_thread.finished.connect(self.on_scan_finished)
        self.scan_thread.start()

    def on_scan_stage(self,stage):
        self._scan_stage=stage;self.refresh_startup()

    def on_scan_result(self,result):
        self._scan_stage='saving';self.refresh_startup()
        try:self.core.apply_scan_result(result)
        except Exception as exc:
            self.on_scan_error(str(exc),self._scan_silent);return
        self._scan_succeeded=True;self._scan_error=''
        self._scan_warning_count=len(result.errors)
        self._scan_error_details='\n'.join(result.errors[:6])
        self.refresh_catalog()
        self.scan_state.setText(self.scan_summary(result))
        if result.errors and not self._scan_started_in_setup and not self._scan_silent:
            QMessageBox.warning(self,'TBL',error_text('\n'.join(result.errors[:6]),self.language))

    def scan_summary(self,result):
        n=len(result.files);m=len(result.items)
        summary=self.msg(f'Сканировано таблиц: {n}, предметов: {m}',
                         f'Scanned {n} '+('table' if n==1 else 'tables')+f'; {m} '+('item' if m==1 else 'items'))
        if getattr(self.core,'scan_cache_warning',''):
            summary+=self.msg(' · Кэш сохранён не полностью',' · Cache not fully saved')
        return summary

    def on_scan_error(self,error,silent=False):
        silent=silent or self._scan_silent
        self._scan_succeeded=False
        self._scan_error='not_found' if error=='Game directory not found' else 'unreadable'
        self._scan_error_details=error
        self.scan_state.setText(self.msg('Каталог не удалось загрузить. Выберите папку игры.',
                                        'The catalog could not be loaded. Choose the game folder.'))
        self.refresh_startup()
        if not silent and not self._scan_started_in_setup and self.pages.currentWidget() is not self.startup_page:
            QMessageBox.warning(self,'TBL',error_text(error,self.language))

    def on_scan_finished(self):
        self.scan_thread=None;self.scan_worker=None;self._scan_busy=False
        self.refresh_startup()
        if self._scan_succeeded:
            count=len(self.core.visible())
            warning=getattr(self.core,'scan_cache_warning','')
            if warning:
                self.show_toast('Каталог загружен. Не все данные удалось сохранить для следующего запуска.',
                                'Catalog loaded. Some data could not be saved for the next launch.')
                self.notice.setToolTip(error_text(warning,self.language))
            else:
                self.show_toast(f'Каталог загружен. Предметов: {count}',f'Catalog loaded. Items: {count}')

    def open_save_dir(self):
        from PySide6.QtGui import QDesktopServices
        from PySide6.QtCore import QUrl
        from save_scan import save_directories
        preferred=self.core.source.parent if self.core.source else self.core.settings.get('save_directory')
        directories=save_directories(preferred)
        folder=Path(preferred) if preferred else None
        if folder not in directories:
            folder=directories[0] if directories else None
        if folder is None or not QDesktopServices.openUrl(QUrl.fromLocalFile(str(folder.absolute()))):
            self.show_toast('Не удалось открыть папку сохранений.', 'Could not open the save folder.')

    def translation_report(self):
        prefix='[EN]' if self.language=='ru' else ('[RU]','[FR]')
        missing=[f'{i}: {self.core.item_name(i)}' for i in self.core.visible()
                 if self.core.item_name(i).startswith(prefix) or (self.language=='en' and
                    (not self.core.english.get(i,{}).get('name') or
                     (self.core.catalog[i].get('description') and not self.core.english.get(i,{}).get('description'))))]
        self.show_report(self.msg('Непереведённые записи','Untranslated records'),missing)

    def import_english_dialog(self):
        path,_=QFileDialog.getOpenFileName(self,self.msg('Импорт оригинального английского каталога','Import an original English catalog'),'',
                                          'English catalog (*.tbl *.json)')
        if not path:return
        count=self._handle(lambda:self.core.import_english_catalog(path))
        if count:
            self.refresh_catalog()
            self.show_toast(f'Английский каталог загружен: {count} предметов',f'English catalog loaded: {count} items')

    def refresh_catalog(self):
        pending=self.qty.value();edited=self._quantity_user_edited;active=self.active_item_id
        self._icon_pixmaps.clear();self._icon_sources.clear()
        self._rendered_rows.clear()
        self.populate_categories();self.update_tables()
        self.show_item(self.active_item_id)
        if edited and active is not None and active==self.active_item_id:
            self.qty.setValue(pending);self._quantity_user_edited=True

    def icon_report(self):
        missing=[]
        for i,record in self.core.visible().items():
            if original_icon_for_item(i,record) is None:missing.append(f'{i}: {self.core.item_name(i)}')
        self.show_report(self.msg('Отсутствующие оригинальные иконки','Missing original icons'),missing)

    def show_report(self,title,lines,count=True):
        from qt_changes_dialog import ReportDialog
        prefix=(self.msg('Найдено: ','Found: ')+str(len(lines))+'\n') if count else ''
        dialog=ReportDialog(self,title,prefix+'\n'.join(lines))
        dialog.exec()

    def export_csv(self):
        if not self.core.save:return
        filename,_=QFileDialog.getSaveFileName(self,'CSV','CS3_inventory.csv','CSV (*.csv)')
        if not filename:return
        destination=self._handle(lambda:self.core.export_csv(filename))
        if destination:self.show_toast('CSV сохранён: '+destination.name,'CSV exported: '+destination.name)

    def refresh_save_labels(self,*,catalog_count=None):
        if catalog_count is None:
            self.edit_changes.refresh(self.core.save)
            catalog_count=len(self.core.visible())
        source=self.core.source
        if source:
            self.rail_file.setText(source.name)
            self.rail_folder.setText(QFontMetrics(self.rail_folder.font()).elidedText(str(source.parent),Qt.TextElideMode.ElideMiddle,max(90,self.rail_panel.width()-52)))
            self.rail_folder.setToolTip(str(source.parent))
            try:self.rail_date.setText(datetime.fromtimestamp(source.stat().st_mtime).strftime('%d.%m.%Y %H:%M'))
            except (OSError,ValueError,OverflowError):self.rail_date.setText('?')
            self.rail_state.setText(self.msg('Файл загружен','File loaded'))
            self.save_line.setText(self.msg(f'Открыт файл: {source.name}  •  {self.rail_date.text()}  •  {source.parent}',f'Loaded: {source.name}  •  {self.rail_date.text()}  •  {source.parent}'))
        else:
            self.rail_file.setText('saveXXX.dat')
            self.rail_folder.setText(self.msg('Папка ещё не выбрана','No folder selected'))
            self.rail_date.setText('--.--.---- --:--')
            self.rail_state.setText(self.msg('Файл не загружен','No save loaded'))
            self.save_line.setText(self.msg('Сохранение не открыто. Выбери файл вручную.',
                                    'No save opened. Choose a file manually.'))
        if self.core.save and self.core.save.changed:
            state='dirty'
            status=self.msg('● ЕСТЬ ПРАВКИ','● UNSAVED EDITS')
        elif self.core.save:
            state='clean'
            status=self.msg('✓ БЕЗ ИЗМЕНЕНИЙ','✓ NO CHANGES')
        else:
            state='empty'
            status=self.msg('○ НЕТ ФАЙЛА','○ NO SAVE')
        self.dirty_chip.setText(status)
        if self.dirty_chip.property('state')!=state:
            self.dirty_chip.setProperty('state',state)
            self.dirty_chip.style().unpolish(self.dirty_chip)
            self.dirty_chip.style().polish(self.dirty_chip)
        self.dirty_chip.setToolTip(self.msg('Сначала сохраните копию перед перезаписью оригинала.',
                'Save a separate copy before overwriting your original.'))
        n=len(self.edit_changes.current)
        rows=self.cat_table.rowCount() if getattr(self,'current_section','catalog')=='catalog' else self.inv_table.rowCount()
        favorite_view=self.cat_favorites_only if getattr(self,'current_section','catalog')=='catalog' else self.inv_favorites_only
        caption=self.msg('Избранное','Favorites') if favorite_view else self.msg('В выбранной группе','In this view')
        self.footer.setText(self.msg(f'Каталог: {catalog_count} предметов',f'Catalog: {catalog_count} items')+f'   |   {caption}: {rows}')
        self.footer_aux.setText(self.msg(f'Инвентарь: {n}   ·   Правок: {len(self.edit_changes.changes)}',f'Inventory: {n}   ·   Edits: {len(self.edit_changes.changes)}'))
        self.review_button.setText(self.msg(f'Правки: {len(self.edit_changes.changes)}',f'Edits: {len(self.edit_changes.changes)}'))
        self.review_button.setVisible(bool(self.core.save and self.core.save.changed))
        self.review_button.setToolTip(self.msg('Просмотреть все изменения перед записью','Review every change before saving'))
        for button in (self.cat_quick_favorite,self.inv_quick_favorite):
            button.setToolTip(self.msg(f'Избранное: {len(self.core.favorites)} · нажми для фильтра',f'Favorites: {len(self.core.favorites)} · click to filter'))
        self.refresh_quantity_note()
        if getattr(self.core,'demo_mode',False):
            self.save_line.setText(self.msg('Демонстрационный просмотр: save016.dat · тестовые данные', 'Interface demo: save016.dat · sample data') if self.core.source else self.msg('Демонстрация первого запуска · тестовые данные','First-launch demonstration · sample data'))
            self.rail_folder.setText(self.msg('Тестовые данные','Sample data'))
            self.dirty_chip.setText(self.msg('ДЕМО · ТЕСТОВЫЕ ДАННЫЕ','DEMO · SAMPLE DATA'))
        self.apply_btn.setEnabled(self.core.save is not None and self.active_item_id is not None and self.active_item_id not in NON_INVENTORY_ITEM_IDS)
        self.delete_btn.setEnabled(self.core.save is not None and self.active_item_id is not None)
        self.undo_btn.setEnabled(bool(self.core.undo_stack))
        self.reset_btn.setEnabled(bool(self.core.save and self.core.save.changed))
        self.btn_compare.setEnabled(self.core.save is not None)
        self.btn_savecopy.setEnabled(self.core.save is not None)
        self.btn_overwrite.setEnabled(bool(self.core.save and self.core.save.changed))
        self.refresh_startup(catalog_count)

    def keyPressEvent(self,event):
        k=event.key();mods=event.modifiers()
        if k==Qt.Key.Key_F5:self.load_latest()
        elif mods & Qt.KeyboardModifier.ControlModifier and k==Qt.Key.Key_O:self.open_save_dialog()
        elif mods & Qt.KeyboardModifier.ControlModifier and k==Qt.Key.Key_S:self.save_copy_dialog()
        elif mods & Qt.KeyboardModifier.ControlModifier and k==Qt.Key.Key_Z:self.undo()
        elif mods & Qt.KeyboardModifier.ControlModifier and k==Qt.Key.Key_F:
            self.navigate_section('catalog');self.cat_search.setFocus()
        else:super().keyPressEvent(event)

    def closeEvent(self,event):
        if self.updater is not None and not self.updater.check_close():event.ignore();return
        if not self.confirm_dirty():event.ignore();return
        if self.scan_thread and self.scan_thread.isRunning():
            QMessageBox.information(self,'CS3',self.msg('Дождись завершения сканирования игры.',
                                                   'Please wait until game scanning finishes.'))
            event.ignore();return
        if self.updater is not None and not self.updater.install_on_close():event.ignore();return
        super().closeEvent(event)


TOOL_EN={
 'Последнее сохранение':'Latest save', 'Открыть вручную':'Open manually',
 'Просмотр правок':'Review changes','Папка сохранений':'Save directory','Резервная копия':'Create backup',
 'Сравнить два файла':'Compare saves','Сканировать папку игры':'Scan game folder',
 'Автопоиск игры':'Detect game automatically','Начало работы':'Getting started',
 'Отчёт: отсутствующие переводы':'Report: missing translations',
 'Импорт английского каталога':'Import English catalog',
 'Отчёт: отсутствующие иконки':'Report: missing icons',
 'Экспорт инвентаря в CSV':'Export inventory to CSV',
 'Отменить изменение':'Undo edit','Сбросить изменения':'Reset edits',
 'Избранное: выбранный предмет':'Favorite selected item'}

GROUP_EN={'quartz':'Quartz','equipment':'Equipment','consumables':'Consumables',
 'library':'Books & recipes','cosmetics':'Cosmetics','fishing':'Fishing','special':'Other items'}
CATEGORY_EN={'quartz_normal':'Standard quartz','quartz_master':'Master quartz',
 'weapon':'Weapons','armor':'Armor','shoes':'Footwear','accessory':'Accessories',
 'consumable':'Healing & combat','food':'Prepared dishes','ingredient':'Ingredients',
 'recipe':'Recipes','book':'Books & magazines','costume':'Outfits','face':'Cosmetic accessories',
 'hair':'Hairstyles','decoration':'Decorations','fish':'Fish','fishing_gear':'Fishing gear',
 'quest':'Quest & key items','material':'Materials & sepith','card':'Cards & minigames',
 'orbment':'EX Orbs & upgrades','other':'Other'}


def main():
    from update_install import (
        apply_update_from_cli, can_install_update, cleanup_failed_updates, mark_update_ready,
    )
    if sys.argv[1:2]==['--apply-update']:
        return apply_update_from_cli(sys.argv[2:])
    update_directory = Path(sys.argv[2]) if sys.argv[1:2]==['--cleanup-update'] and len(sys.argv)==3 else None
    app=QApplication(sys.argv)
    app.setApplicationName(APP_NAME)
    app.setApplicationVersion(VERSION)
    app.setStyle('Fusion')
    if '--self-test' in sys.argv:
        from release_self_test import run
        report=None
        if '--self-test-report' in sys.argv:
            index=sys.argv.index('--self-test-report')+1
            if index>=len(sys.argv):return 2
            report=Path(sys.argv[index])
            if report.suffix.lower()!='.json' or report.is_dir() or report.is_symlink():return 2
        return run(app,report)
    if '--demo' in sys.argv:
        from preview_demo import create_demo_window
        window=create_demo_window()
    else:
        enable_updates=can_install_update()
        if enable_updates:
            cleanup_failed_updates()
        window=MainWindow(enable_updates=enable_updates)
    screen=app.primaryScreen()
    if screen:
        window.fit_workspace(screen.availableGeometry().size())
    window.show()
    if update_directory is not None:
        QTimer.singleShot(0, lambda: mark_update_ready(update_directory))
    if window.updater is not None:
        window.updater.schedule_check()
    if '--smoke-test' in sys.argv and '--demo' in sys.argv:
        # Packaging check: render real widgets and exit without profile IO.
        def verify_package():
            ready=(not window.canvas._scaled_wall.isNull() and
                   not window._icon(3207,window.core.catalog[3207]).isNull() and
                   window.cat_table.rowCount()==38)
            app.exit(0 if ready else 2)
        QTimer.singleShot(500,verify_package)
    return app.exec()


if __name__=='__main__':raise SystemExit(main())
