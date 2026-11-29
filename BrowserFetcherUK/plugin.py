import os
from qgis.PyQt.QtWidgets import QAction
from qgis.PyQt.QtGui import QIcon


class BrowserFetcherPlugin:
    def __init__(self, iface):
        self.iface = iface
        self.plugin_dir = os.path.dirname(__file__)
        self.action = None
        self.dialog = None
        self.added_web_menu = False

    def initGui(self):
        icon_path = os.path.join(self.plugin_dir, 'icon.png')
        self.action = QAction(QIcon(icon_path), 'Browser Fetcher UK', self.iface.mainWindow())
        self.action.triggered.connect(self.run)
        self.iface.addToolBarIcon(self.action)
        # Straight in the Web menu, not in a submenu of its own (addPluginToWebMenu makes one).
        web = self.iface.webMenu()
        web.addAction(self.action)
        # QGIS shows the Web menu only once a plugin uses addPluginToWebMenu: put it in the
        # menu bar (before Help) if no other plugin has.
        bar = self.iface.mainWindow().menuBar()
        if web.menuAction() not in bar.actions():
            bar.insertMenu(self.iface.helpMenu().menuAction(), web)
            self.added_web_menu = True

    def unload(self):
        if self.dialog is not None:
            self.dialog.cleanup()
            self.dialog.close()
            self.dialog.deleteLater()
            self.dialog = None
        self.iface.removeToolBarIcon(self.action)
        web = self.iface.webMenu()
        web.removeAction(self.action)
        if self.added_web_menu and web.isEmpty():
            self.iface.mainWindow().menuBar().removeAction(web.menuAction())

    def run(self):
        if self.dialog is None:
            from .dialog import BrowserFetcherDialog
            # No parent: a window of its own (taskbar entry, minimise, can go behind QGIS),
            # not one held on top of the QGIS window.
            self.dialog = BrowserFetcherDialog(self.iface)
            self.dialog.setWindowIcon(QIcon(os.path.join(self.plugin_dir, 'icon.png')))
        if self.dialog.isMinimized():
            self.dialog.showNormal()
        self.dialog.show()
        self.dialog.raise_()
        self.dialog.activateWindow()
        self.dialog.opened()
