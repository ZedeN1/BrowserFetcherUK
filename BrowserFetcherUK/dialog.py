from qgis.PyQt.QtCore import Qt, QRect, QTimer, pyqtSignal
from qgis.PyQt.QtGui import QBrush, QColor
from qgis.PyQt.QtWidgets import (QApplication, QDialog, QDialogButtonBox, QVBoxLayout, QHBoxLayout,
                                 QGridLayout, QGroupBox, QLabel, QPushButton, QCheckBox, QComboBox,
                                 QLineEdit, QSpinBox, QTreeWidget, QTreeWidgetItem, QHeaderView,
                                 QProgressBar, QTextBrowser, QMessageBox, QFileDialog, QWidget,
                                 QInputDialog, QStyle, QStyleOptionButton, QToolButton, QMenu,
                                 QFormLayout)
from qgis.core import QgsApplication
from qgis.gui import QgsFileWidget

from . import changes, connections, ngdstyles, oskeys, sources, store
from .editors import CustomConnectionsDialog, OsKeysDialog, SourcesDialog
from .fetch import SourceTask, StatusTask, merge, source_changes

TITLE = "Browser Fetcher UK"
EVY_TOOLTIP = ("For Edenvale Young staff: add the Ordnance Survey and LIDAR connections that go\n"
               "through the Niagara proxy (these only work on the EVY VPN), and use the shared\n"
               "folder on the O: drive (ticking or unticking this sets Shared folder to match).\n"
               "Not EVY staff? Untick it; the choice is remembered.")
UPDATES = {"Updated", "Renamed", "Retired", "Reinstated"}
GREEN, RED, AMBER = (46, 125, 50), (198, 40, 40), (214, 160, 0)
# Changes table: text colour of the Change column, and the row tint (readable on light and dark themes).
CHANGE_COLOURS = {"New": "#2e7d32", "Removed": "#c62828", **{k: "#b36b00" for k in UPDATES}}
ROW_TINTS = {"New": GREEN, "Removed": RED, **{k: AMBER for k in UPDATES}}
WARN = "#b36b00"
ERROR = "#c62828"
# Changes list choices besides the history files.
PENDING, LAST_APPLIED = "pending", "applied"
# Changes table: a tick column, then the change columns.
COL_CHECK = 0
TABLE_COLUMNS = [""] + changes.COLUMNS
SETTINGS_WIDTH = 340
REFRESH_MS = 60 * 1000  # re-read the folders while the window is open (ages, colleagues' fetches)

_CHECK_STYLE = {Qt.CheckState.Checked: QStyle.StateFlag.State_On,
                Qt.CheckState.Unchecked: QStyle.StateFlag.State_Off,
                Qt.CheckState.PartiallyChecked: QStyle.StateFlag.State_NoChange}


def _rgba(rgb, alpha):
    return f"rgba({rgb[0]}, {rgb[1]}, {rgb[2]}, {alpha})"


def _primary(button, on):
    """Show a button as the next thing to press (the theme's highlight colour), or plain."""
    if not (on and button.isEnabled()):
        button.setStyleSheet("")
        return
    pal = QApplication.palette()
    hl, text = pal.color(pal.ColorRole.Highlight), pal.color(pal.ColorRole.HighlightedText)
    button.setStyleSheet(
        f"QPushButton {{ background-color: {hl.name()}; color: {text.name()}; font-weight: bold;"
        f" border: 1px solid {hl.darker(130).name()}; border-radius: 3px; padding: 4px 14px; }}"
        f"QPushButton:hover {{ background-color: {hl.lighter(112).name()}; }}")


def _bar_style(bar, state):
    """state: ok, due (out of date), failed or busy (being fetched)."""
    pal = QApplication.palette()
    hl = pal.color(pal.ColorRole.Highlight)
    bg = {"due": _rgba(AMBER, 70), "failed": _rgba(RED, 60)}.get(state, "palette(base)")
    weight = "font-weight: bold;" if state in ("due", "failed") else ""
    bar.setStyleSheet(
        f"QProgressBar {{ border: 1px solid palette(mid); border-radius: 3px; text-align: center;"
        f" background-color: {bg}; color: palette(text); min-height: 20px; {weight} }}"
        f"QProgressBar::chunk {{ background-color: {_rgba((hl.red(), hl.green(), hl.blue()), 110)};"
        f" border-radius: 2px; }}")


def _ago(iso):
    minutes = store.age_minutes(iso)
    if minutes < 1:
        return "just now"
    if minutes < 60:
        return f"{int(minutes)} min ago"
    if minutes < 48 * 60:
        return f"{int(minutes // 60)} h ago"
    return f"{int(minutes // 1440)} days ago"


def _summary_html(rows):
    """'12 new, 3 updated' with each kind in its table colour (a legend for the row colours)."""
    if not rows:
        return "no changes"
    c = changes.counts(rows)
    return ", ".join(f"<span style='color:{CHANGE_COLOURS.get(k, 'palette(text)')}'><b>{c[k]:,}</b> "
                     f"{k.lower()}</span>" for k in changes.CHANGE_ORDER if k in c)


class _CheckHeader(QHeaderView):
    """Horizontal header whose first section is a select-all tick box (as in LiDAR Fetcher UK).

    Clicking that section emits toggled instead of sorting; set_state shows whether none,
    some or all rows are ticked.
    """

    toggled = pyqtSignal(bool)

    def __init__(self, parent=None):
        super().__init__(Qt.Orientation.Horizontal, parent)
        self.state = Qt.CheckState.Unchecked
        self.show_box = True
        self.setSectionsClickable(True)

    def set_state(self, state):
        self.state = state
        self.viewport().update()

    def paintSection(self, painter, rect, index):
        painter.save()
        super().paintSection(painter, rect, index)
        painter.restore()
        if index != COL_CHECK or not self.show_box:
            return
        size = self.style().pixelMetric(QStyle.PixelMetric.PM_IndicatorWidth)
        opt = QStyleOptionButton()
        opt.rect = QRect(rect.x() + (rect.width() - size) // 2,
                         rect.y() + (rect.height() - size) // 2, size, size)
        opt.state = QStyle.StateFlag.State_Enabled | _CHECK_STYLE[self.state]
        self.style().drawPrimitive(QStyle.PrimitiveElement.PE_IndicatorCheckBox, opt, painter)

    def _on_check(self, event):
        pos = event.position().toPoint() if hasattr(event, "position") else event.pos()
        return self.show_box and self.logicalIndexAt(pos) == COL_CHECK

    def mousePressEvent(self, event):
        if self._on_check(event):
            self.toggled.emit(self.state != Qt.CheckState.Checked)
        else:
            super().mousePressEvent(event)

    def mouseReleaseEvent(self, event):
        if not self._on_check(event):
            super().mouseReleaseEvent(event)


class _CatalogueRow:
    """One catalogue in the Catalogues box: name, bar (age, or progress while fetching), Fetch, Stop."""

    def __init__(self, src):
        self.src = src
        self.task = None
        self.label = QLabel(src.LABEL)
        self.bar = QProgressBar()
        self.bar.setTextVisible(True)
        self.bar.setRange(0, 1)
        self.bar.setValue(0)
        self.fetch_btn = QPushButton("Fetch")
        self.fetch_btn.setToolTip(f"Fetch {src.LABEL} now, whatever its age. An unfinished fetch "
                                  f"carries on where it stopped.")
        self.stop_btn = QPushButton("Stop")
        self.stop_btn.setToolTip("Stop fetching this catalogue. Pages fetched so far are kept: its "
                                 "next fetch carries on from there.")
        for b in (self.fetch_btn, self.stop_btn):
            b.setAutoDefault(False)


class BrowserFetcherDialog(QDialog):
    def __init__(self, iface, parent=None):
        super().__init__(parent)
        self.iface = iface
        self.status_task = None   # running StatusTask
        self.status = None        # last finished StatusTask
        self.auto_fetch = False   # run Fetch updates once the folders have been read (window opened)
        self.refresh_again = False
        self.merged = None        # every catalogue's cache merged: what Apply writes
        self.data_sig = None      # what the Changes list was built from
        self.rows = []            # rows shown in the Changes table
        self.pending = []         # what Apply would change
        self.catalogues = {}      # source key -> _CatalogueRow
        self.choices = store.read_json(store.CHOICES_PATH) or {}  # row key -> ticked, as changed by the user
        self.defaults = {}        # row key -> ticked by default
        self.target = []          # connections the fetched catalogues would give
        self.setWindowTitle(TITLE)
        # A normal window: minimise, maximise and close buttons (a dialog only has close).
        self.setWindowFlags(Qt.WindowType.Window | Qt.WindowType.WindowMinimizeButtonHint
                            | Qt.WindowType.WindowMaximizeButtonHint | Qt.WindowType.WindowCloseButtonHint)
        self.resize(940, 780)

        outer = QHBoxLayout(self)
        main = QWidget()
        layout = QVBoxLayout(main)
        layout.setContentsMargins(0, 0, 0, 0)
        outer.addWidget(main, 1)

        # --- Top: the user's Browser, Settings ---
        top = QHBoxLayout()
        self.browser_label = QLabel()
        self.browser_label.setWordWrap(True)
        top.addWidget(self.browser_label, 1)
        self.settings_btn = QPushButton("Settings  »")
        self.settings_btn.setCheckable(True)
        self.settings_btn.setToolTip("Folders, refetch ages, custom connections, catalogues, OS keys, "
                                     "backups and the log")
        self.settings_btn.toggled.connect(self._toggle_settings)
        top.addWidget(self.settings_btn, 0, Qt.AlignmentFlag.AlignTop)
        layout.addLayout(top)
        self.notice_label = QLabel()
        self.notice_label.setWordWrap(True)
        self.notice_label.linkActivated.connect(self._notice_link)
        self.notice_label.hide()
        layout.addWidget(self.notice_label)

        # --- Catalogues: one row each, fetched on their own or all out-of-date ones at once ---
        cat = QGroupBox("1. Fetch the catalogues")
        cl = QVBoxLayout(cat)
        self.catalogue_grid = QGridLayout()
        self.catalogue_grid.setColumnStretch(1, 1)
        cl.addLayout(self.catalogue_grid)
        crow = QHBoxLayout()
        self.fetch_hint = QLabel()
        self.fetch_hint.setStyleSheet("color: gray;")
        self.fetch_hint.setWordWrap(True)
        crow.addWidget(self.fetch_hint, 1)
        self.share_btn = QPushButton("Copy to shared folder...")
        self.share_btn.setToolTip("Your own fetch of an optional catalogue is newer than the shared one:\n"
                                  "share it with everyone instead of fetching it again.")
        self.share_btn.clicked.connect(self.copy_to_shared)
        self.share_btn.hide()
        crow.addWidget(self.share_btn)
        self.update_btn = QPushButton("Fetch updates")
        self.update_btn.clicked.connect(self.fetch_updates)
        crow.addWidget(self.update_btn)
        cl.addLayout(crow)
        layout.addWidget(cat)

        # --- Changes ---
        chg = QGroupBox("2. Tick the changes to apply to your QGIS Browser")
        gl = QVBoxLayout(chg)
        show = QHBoxLayout()
        show.addWidget(QLabel("Show"))
        self.view_combo = QComboBox()
        self.view_combo.currentIndexChanged.connect(self._show_changes)
        show.addWidget(self.view_combo, 1)
        self.filter_edit = QLineEdit()
        self.filter_edit.setPlaceholderText("Filter...")
        self.filter_edit.setClearButtonEnabled(True)
        self.filter_edit.textChanged.connect(self._filter_rows)
        show.addWidget(self.filter_edit, 1)
        gl.addLayout(show)
        self.table = QTreeWidget()
        header = _CheckHeader(self.table)
        self.table.setHeader(header)
        self.table.setHeaderLabels(TABLE_COLUMNS)
        self.table.setRootIsDecorated(False)
        self.table.setSortingEnabled(True)
        header.setSectionResizeMode(QHeaderView.ResizeMode.Interactive)
        header.setSectionResizeMode(COL_CHECK, QHeaderView.ResizeMode.Fixed)
        header.setMinimumSectionSize(24)
        header.resizeSection(COL_CHECK, 28)
        header.setStretchLastSection(True)
        header.toggled.connect(self._tick_visible)
        self.table.headerItem().setToolTip(COL_CHECK, "Tick or untick all listed changes")
        self.table.itemChanged.connect(self._tick_changed)
        self.table.setMinimumHeight(200)
        gl.addWidget(self.table, 1)
        bottom = QHBoxLayout()
        self.counts_label = QLabel()
        bottom.addWidget(self.counts_label, 1)
        # Everything starts ticked as Default ticks would, so most people never need this.
        self.tick_btn = QToolButton()
        self.tick_btn.setText("Tick")
        self.tick_btn.setToolTip("Tick or untick groups of the listed changes")
        self.tick_btn.setPopupMode(QToolButton.ToolButtonPopupMode.InstantPopup)
        menu = QMenu(self.tick_btn)
        for text, slot, tip in (
                ("Default ticks", self._select_default,
                 "Everything except connections that look like your own (old-script style names "
                 "whose URLs come from no catalogue the plugin knows); forgets your ticks"),
                ("Untick all", lambda: self._select(lambda r: False), "Untick every listed change"),
                ("Tick all new", lambda: self._select(lambda r: r["Change"] == "New", add=True),
                 "Also tick every new dataset"),
                ("Tick all updated", lambda: self._select(lambda r: r["Change"] in UPDATES, add=True),
                 "Also tick every updated, renamed, retired or reinstated dataset"),
                ("Tick all removed", lambda: self._select(lambda r: r["Change"] == "Removed", add=True),
                 "Also tick every removed dataset")):
            action = menu.addAction(text)
            action.setToolTip(tip)
            action.triggered.connect(slot)
        menu.setToolTipsVisible(True)
        self.tick_btn.setMenu(menu)
        bottom.addWidget(self.tick_btn)
        self.save_csv_btn = QPushButton("Save CSV...")
        self.save_csv_btn.setToolTip("Save the listed changes as a CSV file")
        self.save_csv_btn.clicked.connect(self.save_csv)
        bottom.addWidget(self.save_csv_btn)
        gl.addLayout(bottom)
        layout.addWidget(chg, 1)

        # --- OK / Cancel / Apply ---
        end = QHBoxLayout()
        self.message_label = QLabel()
        self.message_label.setWordWrap(True)
        self.message_label.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        end.addWidget(self.message_label, 1)
        self.buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok
                                        | QDialogButtonBox.StandardButton.Cancel
                                        | QDialogButtonBox.StandardButton.Apply)
        self.ok_btn = self.buttons.button(QDialogButtonBox.StandardButton.Ok)
        self.apply_btn = self.buttons.button(QDialogButtonBox.StandardButton.Apply)
        cancel_btn = self.buttons.button(QDialogButtonBox.StandardButton.Cancel)
        apply_tip = ("Make the ticked changes in your QGIS Browser (nothing is downloaded).\n"
                     "A backup of all your connections is saved first (Settings > Restore backup).\n"
                     "Connections you added yourself are never touched unless they are ticked.")
        self.apply_btn.setToolTip(apply_tip + "\nThe window stays open; unticked changes stay listed.")
        self.ok_btn.setToolTip("Apply the ticked changes and close the window.")
        cancel_btn.setToolTip("Close without applying. Fetches carry on in the background.")
        self.buttons.accepted.connect(self.ok)
        self.buttons.rejected.connect(self.reject)
        self.apply_btn.clicked.connect(self.apply)
        end.addWidget(self.buttons)
        layout.addLayout(end)

        # --- Settings panel (opens to the right) ---
        self.settings_panel = self._settings_panel()
        self.settings_panel.hide()
        outer.addWidget(self.settings_panel)

        self._load_settings()
        self.evy_cb.toggled.connect(self._evy_changed)
        self.shared_cb.toggled.connect(self._settings_changed)
        self.shared_widget.fileChanged.connect(self._settings_changed)
        self.local_widget.fileChanged.connect(self._settings_changed)
        self.fast_spin.valueChanged.connect(lambda v: self._age_changed("refetch_fast_hours", v))
        self.auto_cb.toggled.connect(lambda on: store.set_setting("auto_fetch", on))
        # Enter in the filter box must not press OK (apply and close).
        for b in self.findChildren(QPushButton):
            b.setAutoDefault(False)
            b.setDefault(False)
        self.timer = QTimer(self)
        self.timer.setInterval(REFRESH_MS)
        self.timer.timeout.connect(self.refresh_status)
        self._build_catalogues()
        self._show_browser()
        self._update_buttons()

    def _settings_panel(self):
        panel = QWidget()
        panel.setFixedWidth(SETTINGS_WIDTH)
        pl = QVBoxLayout(panel)
        pl.setContentsMargins(0, 0, 0, 0)

        def button(box, text, slot, tip):
            b = QPushButton(text)
            b.setToolTip(tip)
            b.clicked.connect(slot)
            box.addWidget(b)

        general = QGroupBox("Data folders")
        fl = QFormLayout(general)
        self.evy_cb = QCheckBox("EVY staff")
        self.evy_cb.setToolTip(EVY_TOOLTIP)
        fl.addRow(self.evy_cb)
        self.shared_cb = QCheckBox("Shared folder")
        self.shared_cb.setToolTip("Fetch into, and apply from, a folder shared with your team (one person\n"
                                  "fetches, everyone applies). Off: everything stays in your local folder.")
        self.shared_widget = QgsFileWidget()
        self.shared_widget.setStorageMode(QgsFileWidget.StorageMode.GetDirectory)
        self.shared_widget.setToolTip("Holds the fetched catalogues shared by everyone")
        self.shared_cb.toggled.connect(self.shared_widget.setEnabled)
        fl.addRow(self.shared_cb, self.shared_widget)
        self.local_widget = QgsFileWidget()
        self.local_widget.setStorageMode(QgsFileWidget.StorageMode.GetDirectory)
        self.local_widget.setToolTip("Holds your own fetched catalogues (used when Shared folder is not "
                                     "ticked, or the shared folder cannot be reached)")
        fl.addRow("Local folder", self.local_widget)
        reset = QPushButton("Reset folders")
        reset.setToolTip("Back to the default folders")
        reset.clicked.connect(self._reset_folders)
        fl.addRow(reset)
        pl.addWidget(general)

        ages = QGroupBox("Out of date after")
        al = QGridLayout(ages)
        al.setColumnStretch(1, 1)
        self.fast_spin = QSpinBox()
        self.fast_spin.setRange(0, 24 * 30)
        self.fast_spin.setSuffix(" h")
        self.fast_spin.setSpecialValueText("never (own Fetch only)")
        self.fast_spin.setToolTip("Catalogues fetched longer ago than this are fetched again by Fetch "
                                  "updates;\nnever: only with their own Fetch button. Optional catalogues "
                                  "(Catalogues...)\nare never fetched by Fetch updates.")
        al.addWidget(QLabel("Catalogues"), 0, 0)
        al.addWidget(self.fast_spin, 0, 1)
        self.auto_cb = QCheckBox("Fetch updates when the window opens")
        self.auto_cb.setToolTip("Each time you open this window, fetch the out-of-date catalogues in the\n"
                                "background (not when the shared folder cannot be reached)")
        al.addWidget(self.auto_cb, 1, 0, 1, 2)
        pl.addWidget(ages)

        conns = QGroupBox("Connections")
        cl = QVBoxLayout(conns)
        button(cl, "Custom connections...", self.edit_custom,
               "Built-in and your own connections: tick which to use, import, export")
        button(cl, "OS Data Hub keys...", self.edit_os_keys,
               "Your own Ordnance Survey API keys (Open and Premium): adds the OS Data Hub connections")
        button(cl, "Catalogues...", self.edit_sources,
               "Which catalogues are fetched: URLs, naming, import / export")
        button(cl, "Export XML...", self.export_xml,
               "Save the connections as QGIS XML files, for Settings > Options > Import connections")
        pl.addWidget(conns)

        undo = QGroupBox("Backups and removal")
        ul = QVBoxLayout(undo)
        button(ul, "Restore backup...", self.restore_backup,
               "Put the Browser connections back as they were before an Apply or removal")
        button(ul, "Remove old script connections...", self.remove_legacy,
               "Remove connections added by the old AddConnectionsToQGIS.py script\n"
               "(names like 'WMS UK EA: ...' that this plugin did not add)")
        button(ul, "Remove plugin connections...", self.remove_owned,
               "Remove every connection this plugin added")
        pl.addWidget(undo)

        log = QGroupBox("Log")
        ll = QVBoxLayout(log)
        self.log_box = QTextBrowser()
        ll.addWidget(self.log_box)
        pl.addWidget(log, 1)
        return panel

    def _toggle_settings(self, on):
        self.settings_btn.setText("Settings  «" if on else "Settings  »")
        grow = SETTINGS_WIDTH + self.layout().spacing()
        width = self.width()
        self.settings_panel.setVisible(on)
        self.layout().activate()
        if not (self.isMaximized() or self.isFullScreen()):
            self.resize(width + (grow if on else -grow), self.height())

    def keyPressEvent(self, event):
        # Enter (e.g. in the filter box) must not press OK, which applies and closes.
        if event.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter):
            return
        super().keyPressEvent(event)

    def showEvent(self, event):
        super().showEvent(event)
        self.timer.start()

    def hideEvent(self, event):
        self.timer.stop()
        super().hideEvent(event)

    # ------------------------------------------------------------------ settings
    def _load_settings(self):
        s = store.settings()
        self.evy_cb.setChecked(s["evy"])
        self.shared_cb.setChecked(s["use_shared"])
        self.shared_widget.setEnabled(s["use_shared"])
        self.shared_widget.setFilePath(s["shared"])
        self.local_widget.setFilePath(s["local"])
        self.fast_spin.setValue(s["fast_hours"])
        self.auto_cb.setChecked(s["auto_fetch"])

    def _settings_changed(self, *args):
        store.save_settings(self.evy_cb.isChecked(), self.shared_widget.filePath() or store.SHARED_DEFAULT,
                            self.local_widget.filePath() or store.LOCAL_DEFAULT, self.shared_cb.isChecked())
        self.refresh_status()

    def _age_changed(self, key, value):
        store.set_setting(key, value)
        self._show_catalogues()
        self._update_buttons()

    def _evy_changed(self, on):
        """EVY staff use the shared folder on O:, others normally do not: follow, still changeable."""
        self.shared_cb.blockSignals(True)
        self.shared_cb.setChecked(on)
        self.shared_widget.setEnabled(on)
        self.shared_cb.blockSignals(False)
        self._settings_changed()

    def _reset_folders(self):
        self.shared_widget.setFilePath(store.SHARED_DEFAULT)
        self.local_widget.setFilePath(store.LOCAL_DEFAULT)

    def _notice_link(self, link):
        if link == "not-evy":
            self.evy_cb.setChecked(False)
        elif link == "no-shared":
            self.shared_cb.setChecked(False)

    # -------------------------------------------------------------------- status
    def opened(self):
        """The window was opened (toolbar / menu): read the folders, then Fetch updates if on."""
        self.auto_fetch = store.settings()["auto_fetch"]
        self.refresh_status()

    def refresh_status(self):
        """Read the folders in the background (an unreachable network drive can take a while)."""
        if self.status_task is not None:
            # Settings changed while reading: read again once this one is done.
            self.refresh_again = True
            return
        self.refresh_again = False
        self.status_task = StatusTask(store.settings(), self._status_finished)
        QgsApplication.taskManager().addTask(self.status_task)

    def _status_finished(self, task, ok):
        self.status_task = None
        if self.refresh_again:
            self.refresh_status()
            return
        if not ok:
            self._message(f"Could not read the data folder: {task.error}", ERROR)
            return
        self.status = task
        self.merged = merge(task.caches, sources.enabled())
        # Rebuild the Changes list only when what it is built from changed (keeps scroll and ticks).
        sig = (self.evy_cb.isChecked(), tuple(sorted(
            (k, (c or {}).get("fetched"), task.origins.get(k)) for k, c in task.caches.items())))
        if sig != self.data_sig:
            self.data_sig = sig
            self._fill_view_combo()
        self._show_notice()
        self._show_catalogues()
        self._update_buttons()
        if self.auto_fetch:
            self.auto_fetch = False
            # Off the VPN, fetching would go into the local folder, to be copied to the shared one.
            if not task.fell_back and any(self._due(r) for r in self.catalogues.values()):
                self.log("Window opened: fetching the out-of-date catalogues")
                self.fetch_updates()

    def _show_browser(self):
        applied = store.read_applied()
        if applied and applied.get("applied"):
            text = (f"<b>Your QGIS Browser</b>: last applied {store.describe(applied['applied'])}, "
                    f"{len(applied.get('connections', [])):,} connections from this plugin")
        else:
            text = "<b>Your QGIS Browser</b>: nothing applied by this plugin yet."
        self.browser_label.setText(text)

    def _show_notice(self):
        st = self.status
        lines = []
        if st.fell_back and st.evy:
            lines.append(f"The shared folder cannot be reached (are you on the EVY VPN?): using your "
                         f"local folder. <a href='not-evy'>Not EVY staff?</a>")
        elif st.fell_back:
            lines.append(f"The shared folder {st.shared_folder} cannot be reached: using your local "
                         f"folder. <a href='no-shared'>Stop using a shared folder</a>")
        lock = st.legacy_lock
        if lock and not lock["stale"]:
            lines.append(f"An older version of the plugin on {lock.get('host', '?')} "
                         f"({lock.get('user', '?')}) is fetching into this folder since "
                         f"{store.hhmm(lock['started'])}: fetching waits until it has finished.")
        self.notice_label.setText(f"<span style='color:{WARN}'>" + "<br>".join(lines) + "</span>")
        self.notice_label.setVisible(bool(lines))
        self.notice_label.setToolTip("\n".join(
            ([f"Shared folder: {st.shared_folder}"] if st.use_shared else []) + [f"Local folder: {st.local_folder}"]))

    # ---------------------------------------------------------------- catalogues
    def _build_catalogues(self):
        """One row per switched-on catalogue (again after the catalogues are edited)."""
        running = {k: r.task for k, r in self.catalogues.items() if r.task}
        while self.catalogue_grid.count():
            w = self.catalogue_grid.takeAt(0).widget()
            if w:
                w.deleteLater()
        self.catalogues = {}
        for i, src in enumerate(sources.enabled()):
            row = _CatalogueRow(src)
            row.task = running.pop(src.KEY, None)
            row.fetch_btn.clicked.connect(lambda _=False, r=row: self.fetch_catalogue(r))
            row.stop_btn.clicked.connect(lambda _=False, r=row: r.task and r.task.cancel())
            self.catalogue_grid.addWidget(row.label, i, 0)
            self.catalogue_grid.addWidget(row.bar, i, 1)
            self.catalogue_grid.addWidget(row.fetch_btn, i, 2)
            self.catalogue_grid.addWidget(row.stop_btn, i, 3)
            self.catalogues[src.KEY] = row
            if row.task:
                _bar_style(row.bar, "busy")
            else:
                row.bar.setFormat("Reading the data folder...")
                _bar_style(row.bar, "ok")
        if not self.catalogues:
            label = QLabel("No catalogues are switched on (Settings > Catalogues).")
            self.catalogue_grid.addWidget(label, 0, 0, 1, 4)
        self._show_catalogues()

    def _fetch_folder(self, key):
        """Where a catalogue's fetch goes: the shared folder when reachable, except that a fetch
        left unfinished in the local folder (e.g. off the VPN) carries on there."""
        st = self.status
        if st.shared_ok and key in st.local_work and key not in st.work:
            return st.local_folder
        return st.folder

    def _work(self, key):
        """(records fetched, total) of the catalogue's unfinished fetch, or None."""
        st = self.status
        return (st.local_work if self._fetch_folder(key) == st.local_folder else st.work).get(key)

    def _failure(self, key):
        """(when, error) of the catalogue's last failed fetch, if after its last completed one."""
        st = self.status
        fetched = (st.caches.get(key) or {}).get("fetched") or ""
        tries = [(c["tried"], c.get("error") or "failed")
                 for c in (st.shared_caches.get(key), st.local_caches.get(key))
                 if c and c.get("tried") and c["tried"] > fetched]
        return max(tries) if tries else None

    def _busy_elsewhere(self, key):
        """Lock info when someone else (or another QGIS) is fetching this catalogue right now."""
        st = self.status
        lock = st.locks.get(key) if st else None
        row = self.catalogues.get(key)
        if lock and not lock["stale"] and not (row and row.task and lock.get("token") == row.task.lock.token):
            return lock
        return None

    def _due(self, row):
        """Fetch updates would fetch this catalogue: not optional, never fetched or older than the
        refetch age, and not being fetched or recently failed."""
        st = self.status
        if not st or row.src.optional or row.task or self._busy_elsewhere(row.src.KEY):
            return False
        failure = self._failure(row.src.KEY)
        if failure and store.age_minutes(failure[0]) < store.RETRY_HOURS * 60:
            return False
        fetched = (st.caches.get(row.src.KEY) or {}).get("fetched")
        if not fetched:
            return True
        limit = store.settings()["fast_hours"]
        return bool(limit) and store.age_minutes(fetched) >= limit * 60

    def _show_catalogues(self):
        """Each idle bar shows the catalogue's age (amber: out of date, red: last fetch failed)."""
        st = self.status
        for key, row in self.catalogues.items():
            if row.task:
                continue
            row.bar.setRange(0, 1)
            row.bar.setValue(0)
            if not st:
                continue
            text, state, tip = self._catalogue_text(row)
            row.bar.setFormat(text.replace("%", "%%"))
            row.bar.setToolTip(tip)
            _bar_style(row.bar, state)

    def _catalogue_text(self, row):
        st, src, key = self.status, row.src, row.src.KEY
        cache = st.caches.get(key) or {}
        fetched = cache.get("fetched")
        info = (self.merged or {}).get("sources", {}).get(key, {})
        tip = [src.LABEL + (" (optional)" if src.optional else "")]
        lock = self._busy_elsewhere(key)
        if lock:
            tip.append(f"Lock: {store.lock_path(st.folder, key)}")
            return (f"Being fetched by {lock.get('user', '?')} on {lock.get('host', '?')} since "
                    f"{store.hhmm(lock['started'])}", "ok", "\n".join(tip))
        if fetched:
            total, used = info.get("total", 0), info.get("datasets", 0)
            count = f"{total:,} dataset" + ("" if total == 1 else "s")
            if info.get("dropped"):
                count += f", {used:,} only here"
            parts = [f"Fetched {_ago(fetched)}", count]
            tip.append(f"Fetched {store.describe(fetched)}" +
                       (f" by {cache['fetched_by']}" if cache.get("fetched_by") else ""))
            if cache.get("records"):
                tip.append(f"{cache['records']:,} catalogue records, {len(cache.get('datasets', [])):,} "
                           f"with map services")
            for other, n in (info.get("also_in") or {}).items():
                tip.append(f"{n:,} also in {other}, so taken from there")
            if info.get("dropped"):
                tip.append(f"{used:,} only here, added from this catalogue")
            origin = st.origins.get(key)
            if key in st.local_newer:
                parts.append("your own fetch, newer than the shared one")
            tip.append(f"From the {origin} folder: "
                       f"{st.shared_folder if origin == 'shared' else st.local_folder}")
            if cache.get("changes"):
                tip.append(f"Compared with its previous fetch: {cache['changes']}")
        else:
            parts = ["Optional, not fetched" if src.optional else "Not fetched yet"]
        mine = [r for r in self.pending if r.get("Source") == src.LABEL]
        ticked = [r for r in mine if self._ticked(r)]
        if ticked:
            parts.append(f"{len(ticked):,} change" + ("" if len(ticked) == 1 else "s") + " to apply")
        if mine:
            tip.append(f"In the Changes list: {changes.summary(mine)}"
                       + (f" ({len(mine) - len(ticked):,} unticked)" if len(ticked) < len(mine) else ""))
        state = "ok"
        failure = self._failure(key)
        work = self._work(key)
        if failure:
            state = "failed"
            parts.append(f"last fetch failed {_ago(failure[0])}")
            tip.append(f"Last fetch failed {store.describe(failure[0])}: {failure[1]}")
            if store.age_minutes(failure[0]) < store.RETRY_HOURS * 60:
                tip.append(f"Fetch updates tries again {store.RETRY_HOURS} h after a failure; "
                           f"Fetch tries now.")
        if work:
            done, total = work
            parts.append(f"unfinished {done:,}" + (f" / {total:,}" if total else "") + ", Fetch carries on")
        if self._due(row):
            state = "due"
            if fetched:
                parts.append("out of date")
        limit = store.settings()["fast_hours"]
        tip.append("Optional: Fetch updates leaves it alone, use its Fetch button (Settings > Catalogues)"
                   if src.optional else f"Fetch updates fetches it once it is {limit} h old" if limit
                   else "Fetch updates leaves it alone: use its Fetch button (Settings)")
        return " · ".join(parts), state, "\n".join(tip)

    def _shareable(self):
        """Optional catalogues whose own complete fetch is newer than the shared one (the others are
        fetched into the shared folder by whoever opens the window next)."""
        st = self.status
        if not st or not st.shared_ok:
            return []
        return [k for k, r in self.catalogues.items()
                if r.src.optional and k in st.local_newer and not r.task
                and (st.local_caches.get(k) or {}).get("complete")]

    def _update_buttons(self):
        st = self.status
        for key, row in self.catalogues.items():
            row.fetch_btn.setEnabled(st is not None and row.task is None and not self._busy_elsewhere(key))
            row.stop_btn.setEnabled(row.task is not None)
        due = [r for r in self.catalogues.values() if self._due(r)]
        self.update_btn.setEnabled(st is not None and any(r.task is None for r in self.catalogues.values()))
        _primary(self.update_btn, bool(due))
        if due:
            self.update_btn.setToolTip("Fetch the out-of-date catalogues (amber): "
                                       + ", ".join(r.src.LABEL for r in due))
        else:
            self.update_btn.setToolTip("Fetch every catalogue that is out of date (Settings: refetch "
                                       "ages). Everything is up to date now.")
        running = [r for r in self.catalogues.values() if r.task]
        if running:
            hint = "Fetching " + ", ".join(r.src.LABEL for r in running) + ": you can keep working."
        elif due:
            hint = f"{len(due)} out of date: click Fetch updates."
        elif st:
            hint = "Everything is up to date."
        else:
            hint = ""
        self.fetch_hint.setText(hint)
        self.share_btn.setVisible(bool(self._shareable()))
        ticked = bool(st and self.merged and self.merged.get("created") and self._ticked_rows())
        self.apply_btn.setEnabled(ticked)
        _primary(self.apply_btn, ticked)
        _primary(self.ok_btn, ticked)

    # ------------------------------------------------------------------- changes
    @staticmethod
    def _browser_now(conns):
        """The real Browser for these connections (it may have been changed outside the plugin),
        labelled with the sources recorded at the last Apply."""
        labels = {(c["kind"], c["name"]): c.get("source", "")
                  for c in (store.read_applied() or {}).get("connections", [])}
        current = connections.read_browser(conns)
        for c in current:
            c["source"] = c["source"] or labels.get((c["kind"], c["name"]), "")
        return current

    def _pending_rows(self):
        """What Apply would change: the fetched catalogues compared with the real Browser. Also
        sets each row's default tick (off for rows that look like the user's own connections)."""
        self.defaults = {}
        if not self.merged or not self.merged.get("created"):
            return []
        new = connections.build(self.merged, self.evy_cb.isChecked())
        self.target = new
        rows = changes.diff(self._browser_now(new), new)
        hosts = connections.known_hosts(new)
        for r in rows:
            r["own"] = connections.looks_own(r, hosts)
            self.defaults[r["key"]] = not r["own"]
        return rows

    def _ticked(self, row):
        return self.choices.get(row["key"], self.defaults.get(row["key"], True))

    def _history_label(self, path):
        key = store.history_source(path)
        when = store.history_label(path)
        if key is None:
            return f"Fetch of every catalogue, {when}"
        labels = {c["key"]: c.get("label", c["key"]) for c in sources.load_config()}
        return f"Fetch of {labels.get(key, key)}, {when}"

    def _fill_view_combo(self, select=None):
        self.pending = self._pending_rows()
        current = select or self.view_combo.currentData()
        self.view_combo.blockSignals(True)
        self.view_combo.clear()
        self.view_combo.addItem("Changes to apply: the fetched catalogues compared with your Browser", PENDING)
        applied = store.read_applied()
        if applied and applied.get("changes") is not None:
            self.view_combo.addItem(f"Your last Apply, {store.describe(applied['applied'])}",
                                    LAST_APPLIED)
        if self.status and self.status.reachable:
            for path in store.change_files(self.status.folder):
                self.view_combo.addItem(self._history_label(path), path)
        index = self.view_combo.findData(current) if current else 0
        self.view_combo.setCurrentIndex(max(index, 0))
        self.view_combo.blockSignals(False)
        self._show_changes()
        self._show_catalogues()
        self._update_buttons()

    def _show_changes(self, *args):
        choice = self.view_combo.currentData()
        if choice == PENDING:
            rows = self.pending
        elif choice == LAST_APPLIED:
            rows = (store.read_applied() or {}).get("changes") or []
        elif choice:
            try:
                rows = changes.read_csv(choice)
            except OSError as e:
                self.log(f"Could not read {choice}: {e}")
                rows = []
        else:
            rows = []
        self.rows = rows
        pending = choice == PENDING
        scroll = self.table.verticalScrollBar().value()
        self.table.blockSignals(True)
        self.table.setSortingEnabled(False)
        self.table.clear()
        items = []
        for i, r in enumerate(rows):
            item = QTreeWidgetItem([""] + [r.get(c, "") for c in changes.COLUMNS])
            item.setData(COL_CHECK, Qt.ItemDataRole.UserRole, i)
            colour = CHANGE_COLOURS.get(r.get("Change"))
            if colour:
                item.setForeground(1, QBrush(QColor(colour)))
            tint = ROW_TINTS.get(r.get("Change"))
            if tint:
                brush = QBrush(QColor(*tint, 45))
                for col in range(len(TABLE_COLUMNS)):
                    item.setBackground(col, brush)
            if pending:
                item.setFlags(item.flags() | Qt.ItemFlag.ItemIsUserCheckable)
                item.setCheckState(COL_CHECK, Qt.CheckState.Checked if self._ticked(r)
                                   else Qt.CheckState.Unchecked)
            self._style_item(item, r)
            items.append(item)
        self.table.addTopLevelItems(items)
        self.table.setSortingEnabled(True)
        self.table.blockSignals(False)
        self.table.setColumnHidden(COL_CHECK, not pending)
        self.table.header().show_box = pending
        self.tick_btn.setVisible(pending)
        for col in range(1, len(TABLE_COLUMNS) - 1):
            self.table.resizeColumnToContents(col)
        self.table.setColumnWidth(4, min(self.table.columnWidth(4), 420))
        self._filter_rows()
        self.table.verticalScrollBar().setValue(scroll)

    def _style_item(self, item, row):
        """Remembered unticks (ignored) in grey italics; rows that look like the user's own
        connections explained in the tooltip."""
        pending = self.view_combo.currentData() == PENDING
        ignored = pending and self.choices.get(row["key"]) is False
        tip = row.get("details", "")
        if pending and ignored:
            tip = ("Ignored: you unticked this change, so it stays unticked on later runs until "
                   "you tick it again.\n\n" + tip)
        elif pending and row.get("own"):
            tip = ("Looks like your own connection (an old-script style name, but its URL is from no "
                   "catalogue the plugin knows), so it is not ticked by default.\n\n" + tip)
        grey = QBrush(self.palette().color(self.palette().ColorRole.PlaceholderText))
        for col in range(len(TABLE_COLUMNS)):
            font = item.font(col)
            font.setItalic(ignored)
            item.setFont(col, font)
            if col > 1:
                item.setForeground(col, grey if ignored else QBrush())
            item.setToolTip(col, tip.strip())

    # ------------------------------------------------------------------- ticks
    def _items(self, visible=True):
        items = [self.table.topLevelItem(i) for i in range(self.table.topLevelItemCount())]
        return [i for i in items if not (visible and i.isHidden())]

    def _row_of(self, item):
        return self.rows[item.data(COL_CHECK, Qt.ItemDataRole.UserRole)]

    def _set_tick(self, item, ticked):
        """Tick or untick one row and remember it when it differs from the default."""
        row = self._row_of(item)
        item.setCheckState(COL_CHECK, Qt.CheckState.Checked if ticked else Qt.CheckState.Unchecked)
        if ticked == self.defaults.get(row["key"], True):
            self.choices.pop(row["key"], None)
        else:
            self.choices[row["key"]] = ticked
        self._style_item(item, row)

    def _save_choices(self):
        try:
            store.write_json(store.CHOICES_PATH, self.choices)
        except OSError as e:
            self.log(f"Could not save your ticks: {e}")
        self._filter_rows()
        self._show_catalogues()
        self._update_buttons()

    def _tick_changed(self, item, column):
        if column != COL_CHECK or self.view_combo.currentData() != PENDING:
            return
        self.table.blockSignals(True)
        self._set_tick(item, item.checkState(COL_CHECK) == Qt.CheckState.Checked)
        self.table.blockSignals(False)
        self._save_choices()

    def _tick_visible(self, ticked):
        self._select(lambda r: ticked)

    def _select(self, rule, add=False):
        """Tick the listed rows that match rule (add: leave the others as they are)."""
        if self.view_combo.currentData() != PENDING:
            return
        self.table.blockSignals(True)
        for item in self._items():
            wanted = rule(self._row_of(item))
            if wanted or not add:
                self._set_tick(item, wanted)
        self.table.blockSignals(False)
        self._save_choices()

    def _select_default(self):
        if self.view_combo.currentData() != PENDING:
            return
        self.table.blockSignals(True)
        for item in self._items():
            row = self._row_of(item)
            self.choices.pop(row["key"], None)
            self._set_tick(item, self.defaults.get(row["key"], True))
        self.table.blockSignals(False)
        self._save_choices()

    def _ticked_rows(self):
        if self.view_combo.currentData() != PENDING:
            return [r for r in self.pending if self._ticked(r)]
        return [self._row_of(i) for i in self._items(visible=False)
                if i.checkState(COL_CHECK) == Qt.CheckState.Checked]

    def _filter_rows(self, *args):
        text = self.filter_edit.text().casefold()
        shown = 0
        for i in range(self.table.topLevelItemCount()):
            item = self.table.topLevelItem(i)
            hide = bool(text) and not any(text in item.text(c).casefold()
                                          for c in range(1, len(TABLE_COLUMNS)))
            item.setHidden(hide)
            shown += not hide
        summary = _summary_html(self.rows)
        pending = self.view_combo.currentData() == PENDING
        if pending and self.status:
            if not self.merged or not self.merged.get("created"):
                summary = "Nothing fetched yet: click <b>Fetch updates</b>."
            elif not self.rows:
                summary = "Your Browser is up to date: nothing to apply."
            else:
                ticked = len(self._ticked_rows())
                ignored = sum(self.choices.get(r["key"]) is False for r in self.rows)
                summary = f"{summary}; <b>{ticked:,}</b> ticked" + (f", {ignored:,} ignored" if ignored else "")
        if text:
            summary += f" ({shown:,} shown)"
        self.counts_label.setText(summary)
        visible = self._items() if pending else []
        ticks = sum(i.checkState(COL_CHECK) == Qt.CheckState.Checked for i in visible)
        state = (Qt.CheckState.Checked if visible and ticks == len(visible)
                 else Qt.CheckState.PartiallyChecked if ticks else Qt.CheckState.Unchecked)
        self.table.header().set_state(state)

    def save_csv(self):
        if not self.rows:
            QMessageBox.information(self, TITLE, "There are no changes to save.")
            return
        path, _ = QFileDialog.getSaveFileName(self, "Save changes", "changes.csv", "CSV files (*.csv)")
        if path:
            changes.write_csv(path, self.rows, store.now())
            self.log(f"Saved {path}")

    # --------------------------------------------------------------------- apply
    def _ngd_styles(self):
        """With an OS Data Hub key or the EVY connections: fetch and patch OS's NGD style sheets
        when missing or old."""
        if not (oskeys.available() or self.evy_cb.isChecked()):
            return
        QApplication.setOverrideCursor(Qt.CursorShape.WaitCursor)
        try:
            error = ngdstyles.ensure()
        finally:
            QApplication.restoreOverrideCursor()
        if error:
            self.log(f"<span style='color:{WARN}'>OS NGD Tile API: {error}. "
                     + ("Older copies are kept." if not ngdstyles.missing() else
                        "Those connections show without OS styling until the next Apply.") + "</span>")

    def ok(self):
        """Apply the ticked changes (if any) and close."""
        if self.apply_btn.isEnabled() and not self.apply():
            return
        self.accept()

    def apply(self):
        """Write the ticked changes to the QGIS Browser; the list then shows what is left (the
        unticked ones). The catalogues are already on disk; the network is only used for the OS
        NGD style sheets (missing or more than 30 days old). Returns True when applied."""
        st = self.status
        rows = self._ticked_rows()
        if not st or not self.merged or not rows:
            return False
        evy = self.evy_cb.isChecked()
        snapshot = self.merged
        self._ngd_styles()
        QApplication.setOverrideCursor(Qt.CursorShape.WaitCursor)
        try:
            folder = connections.backup(f"before applying {changes.summary(rows)}")
            written, removed, skipped = connections.apply_rows(rows, self.log)
            self.iface.reloadConnections()
            # Record what the Browser now holds of the plugin's, with source labels.
            owned = connections.load_owned()
            is_owned = lambda c: c["name"] in owned.get(connections.KINDS[c["kind"]][0], ())
            before = (store.read_applied() or {}).get("connections", [])
            kept = {(c["kind"], c["name"]) for c in self.target}
            conns = [c for c in self.target if is_owned(c)]
            conns += [c for c in before if is_owned(c) and (c["kind"], c["name"]) not in kept]
            origin = "shared" if "shared" in st.origins.values() else "local"
            store.write_applied(snapshot, origin, evy, conns)
            applied = store.read_applied()
            applied["changes"] = [{k: r[k] for k in changes.COLUMNS} for r in rows]
            store.write_json(store.APPLIED_PATH, applied)
            self._mirror_locally()
        except Exception as e:
            self._message(f"Applying to the Browser failed: {e}", ERROR)
            self.log(f"<span style='color:{ERROR}'>Applying to the Browser failed: {e}</span>")
            raise
        finally:
            QApplication.restoreOverrideCursor()
        left = len(self.pending) - len(rows)
        self._message(f"<b>Applied</b>: {_summary_html(rows)} ({written:,} connections written, "
                      f"{removed:,} removed)." + (f" {left:,} unticked changes left." if left else ""))
        self.log(f"<b>Applied to the QGIS Browser</b>: {changes.summary(rows)} ({written:,} connections "
                 f"written, {removed:,} removed)" + (f"; {left:,} unticked changes left as they are" if left else "")
                 + f". Backup: {folder}")
        self._show_browser()
        self._fill_view_combo(select=PENDING)
        return True

    def _mirror_locally(self):
        """Keep local copies of the shared catalogues, used when the O: drive cannot be reached."""
        st = self.status
        for key, origin in st.origins.items():
            cache = st.caches.get(key)
            local = st.local_caches.get(key) or {}
            if origin != "shared" or not cache or not cache.get("fetched"):
                continue
            if (local.get("fetched") or "") < cache["fetched"]:
                try:
                    store.write_cache(st.local_folder, {k: v for k, v in cache.items() if k != "legacy"})
                except OSError as e:
                    self.log(f"Could not keep a local copy in {st.local_folder}: {e}")
                    return

    def _ask_remove_legacy(self, found):
        examples = "\n".join(f"  {name}" for _, name in found[:5])
        reply = QMessageBox.question(
            self, TITLE,
            f"Found {len(found):,} connections that look like they were added by the old "
            f"AddConnectionsToQGIS.py script, for example:\n\n{examples}\n\n"
            f"Remove them? The plugin adds its own up-to-date versions. Connections with "
            f"other names are not touched.")
        if reply == QMessageBox.StandardButton.Yes:
            connections.backup("before removing old script connections")
            count = connections.remove_legacy(found)
            self.iface.reloadConnections()
            self._message(f"Removed {count:,} connections added by the old script.")
            self.log(f"Removed {count:,} connections added by the old script.")

    def remove_legacy(self):
        found = connections.find_legacy()
        if not found:
            QMessageBox.information(self, TITLE, "No connections from the old script found.")
            return
        self._ask_remove_legacy(found)
        self._fill_view_combo()

    def remove_owned(self):
        reply = QMessageBox.question(self, TITLE, "Remove every connection this plugin added "
                                                  "to the QGIS Browser?")
        if reply != QMessageBox.StandardButton.Yes:
            return
        connections.backup("before removing plugin connections")
        count = connections.remove_owned()
        self.iface.reloadConnections()
        applied = store.read_applied()
        if applied:
            applied.update(connections=[], created=None, changes=None)
            store.write_json(store.APPLIED_PATH, applied)
        self._message(f"Removed {count:,} connections.")
        self.log(f"Removed {count:,} connections.")
        self._show_browser()
        self._fill_view_combo()

    def restore_backup(self):
        backups = connections.list_backups()
        if not backups:
            QMessageBox.information(self, TITLE, "No backups yet: one is saved before every Apply.")
            return
        labels = [f"{store.describe(b['made'])}: {b.get('reason', '')} ({b.get('connections', 0):,} connections)"
                  for b in backups]
        label, ok = QInputDialog.getItem(self, TITLE, "Put the Browser connections back as they were:",
                                         labels, 0, False)
        if not ok:
            return
        chosen = backups[labels.index(label)]
        reply = QMessageBox.question(
            self, TITLE,
            f"Replace every WMS, WFS, WCS, XYZ, vector tile and ArcGIS connection in the Browser with "
            f"the {chosen.get('connections', 0):,} in the backup of {store.describe(chosen['made'])}?\n\n"
            f"Connections added since then are removed too. Your current connections are backed up "
            f"first, so this can be undone the same way.")
        if reply != QMessageBox.StandardButton.Yes:
            return
        QApplication.setOverrideCursor(Qt.CursorShape.WaitCursor)
        try:
            connections.backup(f"before restoring the backup of {store.describe(chosen['made'])}")
            count = connections.restore(chosen["folder"])
            self.iface.reloadConnections()
        finally:
            QApplication.restoreOverrideCursor()
        text = f"Restored {count:,} connections from the backup of {store.describe(chosen['made'])}."
        self._message(text)
        self.log(text)
        self._show_browser()
        self._fill_view_combo(select=PENDING)

    def export_xml(self):
        folder = QFileDialog.getExistingDirectory(self, "Export connections as QGIS XML")
        if not folder:
            return
        conns = connections.build(self.merged, self.evy_cb.isChecked())
        paths = connections.export_xml(conns, folder)
        self.log(f"Exported {len(conns):,} connections to {len(paths)} XML files in {folder}")
        self._message(f"Exported {len(conns):,} connections to {folder}.")

    # ------------------------------------------------------------------ editors
    def edit_custom(self):
        if CustomConnectionsDialog(self.evy_cb.isChecked(), self).exec():
            self._message("Custom connections saved: their changes are in the list, ready to Apply.")
            self._fill_view_combo(select=PENDING)

    def edit_os_keys(self):
        dlg = OsKeysDialog(self)
        dlg.exec()
        if dlg.changed:
            self._ngd_styles()
            n = len(connections.os_connections())
            self._message(f"OS Data Hub keys saved ({n} OS Data Hub connections): their changes are in "
                          f"the list, ready to Apply.")
            self._fill_view_combo(select=PENDING)

    def edit_sources(self):
        if SourcesDialog(self).exec():
            self._message("Catalogues saved.")
            self.data_sig = None
            self._build_catalogues()
            self.refresh_status()

    # --------------------------------------------------------------------- fetch
    def fetch_updates(self):
        """Fetch every out-of-date catalogue (each on its own, in parallel)."""
        due = [r for r in self.catalogues.values() if self._due(r)]
        if not due:
            self._message("Everything is up to date: nothing to fetch. A catalogue's own Fetch "
                          "button fetches it anyway.")
            return
        for row in due:
            self.fetch_catalogue(row)

    def fetch_catalogue(self, row):
        st = self.status
        if st is None or row.task is not None:
            return
        src = row.src
        legacy = st.legacy_lock
        if legacy and not legacy["stale"]:
            QMessageBox.warning(self, TITLE, f"An older version of the plugin on {legacy.get('host', '?')} "
                                             f"is fetching into this folder: try again when it has finished.")
            return
        folder = self._fetch_folder(src.KEY)
        try:
            lock = store.Lock(folder, src.KEY).acquire()
        except store.LockBusy as e:
            info = e.info
            self._message(f"{info.get('user', 'Someone')} on {info.get('host', '?')} is fetching "
                          f"{src.LABEL} right now.", WARN)
            self.refresh_status()
            return
        except OSError as e:
            QMessageBox.warning(self, TITLE, f"Cannot write to {folder}:\n{e}")
            return
        where = "the shared folder" if folder == st.shared_folder and st.shared_ok else "your local folder"
        self.log(f"Fetching {src.LABEL} into {where} ({folder})")
        row.task = SourceTask(src, folder, lock, self._fetch_finished)
        row.task.message.connect(self.log)
        row.task.counted.connect(self._counted)
        row.bar.setRange(0, 0)  # busy until the record count is known
        row.bar.setFormat("Starting...")
        row.bar.setToolTip(f"Fetching into {folder}")
        _bar_style(row.bar, "busy")
        self._update_buttons()
        QgsApplication.taskManager().addTask(row.task)

    def _counted(self, key, done, total):
        row = self.catalogues.get(key)
        if row is None or row.task is None or not total:
            return
        row.bar.setRange(0, total)
        row.bar.setValue(done)
        row.bar.setFormat(f"Fetching {done:,} / {total:,}")

    def _fetch_finished(self, task, ok):
        key, label = task.source.KEY, task.source.LABEL
        row = self.catalogues.get(key)
        if row and row.task is task:
            row.task = None
        still = [r.src.LABEL for r in self.catalogues.values() if r.task]
        if ok:
            self._message(f"<b>{label}</b>: fetched, {changes.summary(task.rows)}. "
                          + (f"Still fetching {', '.join(still)}." if still
                             else "Check the list, then Apply."))
        elif task.lost_lock:
            self._message(f"{label}: stopped, {task.error}.", ERROR)
        elif task.error:
            self._message(f"{label}: the fetch failed ({task.error.splitlines()[0]}). Its datasets "
                          f"from the last fetch are kept; details in Settings > Log.", ERROR)
            QgsApplication.messageLog().logMessage(task.error, TITLE)
        else:
            self._message(f"{label}: stopped. Pages fetched so far are kept: its next fetch carries "
                          f"on from there.")
            self.log(f"{label}: stopped")
        self._update_buttons()
        self.refresh_status()

    def copy_to_shared(self):
        """Share newer own fetches of optional catalogues in the shared folder, after a preview."""
        st = self.status
        keys = self._shareable()
        if not keys:
            return
        locks = []
        try:
            for key in keys:
                try:
                    locks.append(store.Lock(st.shared_folder, key).acquire())
                except store.LockBusy as e:
                    QMessageBox.warning(self, TITLE, f"{e.info.get('user', 'Someone')} is fetching "
                                                     f"{self.catalogues[key].src.LABEL} into the shared "
                                                     f"folder right now; try again when they have finished.")
                    return
                except OSError as e:
                    QMessageBox.warning(self, TITLE, f"Cannot write to {st.shared_folder}:\n{e}")
                    return
            shared = store.read_caches(st.shared_folder)
            fetched = lambda c: (c or {}).get("fetched") or ""
            keys = [k for k in keys if fetched(st.local_caches[k]) > fetched(shared.get(k))]
            if not keys:
                QMessageBox.information(self, TITLE, "The shared folder has been updated in the meantime "
                                                     "and is now as new as yours; nothing to copy.")
                return
            srcs = sources.enabled()
            before = merge(shared, srcs)
            after = merge(dict(shared, **{k: st.local_caches[k] for k in keys}), srcs)
            rows = changes.diff(connections.dataset_connections(before["datasets"], before["sources"]),
                                connections.dataset_connections(after["datasets"], after["sources"]))
            names = ", ".join(f"{self.catalogues[k].src.LABEL} ({store.describe(st.local_caches[k]['fetched'])})"
                              for k in keys)
            reply = QMessageBox.question(
                self, TITLE, f"Copy your fetch of {names} to the shared folder?\n\nEveryone gets these "
                             f"changes the next time they apply: {changes.summary(rows)}.")
            if reply != QMessageBox.StandardButton.Yes:
                return
            for k in keys:
                cache = {f: v for f, v in st.local_caches[k].items() if f != "legacy"}
                label = self.catalogues[k].src.LABEL
                store.write_cache(st.shared_folder, dict(cache, copied_by=store.who(), copied=store.now()),
                                  source_changes(shared.get(k), cache, k, label))
                store.append_log(st.shared_folder, f"copied the fetch of {label} of {cache['fetched']} "
                                                   f"from {st.local_folder}")
            self._message(f"<b>Copied to the shared folder</b>: {names}.")
        finally:
            for lock in locks:
                lock.release()
        self.refresh_status()

    def cleanup(self):
        self.timer.stop()
        for row in self.catalogues.values():
            if row.task is not None:
                row.task.cancel()
                row.task.lock.release()

    # ----------------------------------------------------------------- messages
    def _message(self, text, colour=None):
        """The latest outcome, next to the OK / Cancel / Apply buttons."""
        self.message_label.setText(f"<span style='color:{colour}'>{text}</span>" if colour else text)

    def log(self, text):
        self.log_box.append(text)
