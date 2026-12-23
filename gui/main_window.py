"""Unified main window hosting Personal and Media reimbursement modes."""
import logging
import sys
from pathlib import Path

from PyQt6.QtCore import QEvent, Qt
from PyQt6.QtWidgets import (
    QButtonGroup, QFrame, QHBoxLayout, QLabel, QMainWindow,
    QPushButton, QStackedWidget, QVBoxLayout, QWidget,
)

from gui.media_window import MediaWindow
from gui.styles import STYLESHEET, get_macos_font
from gui.travel_window import TravelMainWindow

logger = logging.getLogger(__name__)


def _load_version() -> str:
    try:
        base = Path(getattr(sys, "_MEIPASS", Path(__file__).resolve().parents[1]))
        return (base / "VERSION.txt").read_text(encoding="utf-8").strip()
    except Exception:
        return "1.13.0"


VERSION = _load_version()


class MainWindow(QMainWindow):
    """个人与媒体报销共用一个主窗口，顶部居中切换，底部统一提供设置与更新。"""

    WINDOW_WIDTH = 780
    WINDOW_HEIGHT = 650

    def __init__(self, version=VERSION):
        super().__init__()
        self.version = version or VERSION
        self.update_dialog = None
        self._modal_open = False
        self.setWindowTitle("报销助手")
        self.setMinimumSize(740, 620)
        self.resize(self.WINDOW_WIDTH, self.WINDOW_HEIGHT)

        if sys.platform == "darwin":
            self.setFont(get_macos_font())

        self.setStyleSheet(STYLESHEET)
        self.setup_ui()

    def setup_ui(self):
        root = QWidget()
        root.setObjectName("GlassRoot")
        layout = QVBoxLayout(root)
        layout.setContentsMargins(0, 14, 0, 10)
        layout.setSpacing(2)

        # 顶部严格居中的分段胶囊切换器
        switcher_row = QHBoxLayout()
        switcher_row.setContentsMargins(0, 0, 0, 2)
        switcher_row.addStretch()

        switcher = QFrame()
        switcher.setObjectName("ModeSwitcher")
        switcher_layout = QHBoxLayout(switcher)
        switcher_layout.setContentsMargins(4, 4, 4, 4)
        switcher_layout.setSpacing(4)

        self._mode_group = QButtonGroup(self)
        self._mode_group.setExclusive(True)
        self.mode_buttons = []
        for index, label in enumerate(("个人报销", "媒体报销")):
            btn = QPushButton(label)
            btn.setObjectName("ModeSwitchButton")
            btn.setCheckable(True)
            btn.setCursor(Qt.CursorShape.PointingHandCursor)
            self._mode_group.addButton(btn, index)
            switcher_layout.addWidget(btn)
            self.mode_buttons.append(btn)
        self.mode_buttons[0].setChecked(True)
        self._mode_group.idClicked.connect(self._switch_tab)

        switcher_row.addWidget(switcher)
        switcher_row.addStretch()
        layout.addLayout(switcher_row)

        self.travel_widget = TravelMainWindow(version=self.version, embed=True)
        self.media_widget = MediaWindow()
        self.stack = QStackedWidget()
        self.stack.addWidget(self.travel_widget)
        self.stack.addWidget(self.media_widget)
        self._active_tab = 0
        layout.addWidget(self.stack, stretch=1)

        # 两个页面共享的轻量底部栏（设置 + 检查更新）
        footer = QHBoxLayout()
        footer.setContentsMargins(34, 0, 34, 2)
        footer.setSpacing(12)

        tip = QLabel("拖入或点击金币即可一键整理报销表与打印文件")
        tip.setObjectName("FooterHint")
        footer.addWidget(tip)
        footer.addStretch()

        self.settings_button = QPushButton("设置")
        self.settings_button.setObjectName("FooterAction")
        self.settings_button.setCursor(Qt.CursorShape.PointingHandCursor)
        self.settings_button.setToolTip("配置默认报销规则、飞书表格同步等")
        self.settings_button.clicked.connect(self.show_settings)
        footer.addWidget(self.settings_button)

        self.version_button = QPushButton(f"V{self.version}")
        self.version_button.setObjectName("FooterAction")
        self.version_button.setCursor(Qt.CursorShape.PointingHandCursor)
        self.version_button.setToolTip("版本与更新")
        self.version_button.clicked.connect(self.show_updates)
        footer.addWidget(self.version_button)

        layout.addLayout(footer)
        self.setCentralWidget(root)

        # 启动时仅激活当前可见页的动画，隐藏页零 CPU 占用
        self.travel_widget.hero.set_active(True)
        self.media_widget.hero.set_active(False)

    def _working(self) -> bool:
        return self.travel_widget.busy() or self.media_widget.busy()

    def _sync_hero_active(self):
        """仅在主窗口处于前台且无弹窗遮挡时运行动画，避免切桌面/开设置弹窗时底层闪烁。"""
        allow = self.isActiveWindow() and not self._modal_open and not self.isMinimized()
        self.travel_widget.hero.set_active(allow and self._active_tab == 0)
        self.media_widget.hero.set_active(allow and self._active_tab == 1)

    def changeEvent(self, event):
        super().changeEvent(event)
        if event.type() in (
            QEvent.Type.ActivationChange,
            QEvent.Type.WindowStateChange,
            QEvent.Type.ApplicationDeactivate,
            QEvent.Type.ApplicationActivate,
        ):
            self._sync_hero_active()

    def _switch_tab(self, index: int):
        # PDFium calls from the two scanning workflows must not overlap.
        if self._working():
            self.mode_buttons[self._active_tab].setChecked(True)
            return
        self._active_tab = index
        self.stack.setCurrentIndex(index)
        self.mode_buttons[index].setChecked(True)
        self._sync_hero_active()

    def show_settings(self):
        if self._working():
            return
        from gui.settings_dialog import SettingsDialog
        self._modal_open = True
        self._sync_hero_active()
        try:
            dialog = SettingsDialog(self)
            dialog.settings_saved.connect(self._on_settings_saved)
            dialog.exec()
        finally:
            self._modal_open = False
            self._sync_hero_active()

    def _on_settings_saved(self, _settings: dict):
        self.travel_widget.on_settings_changed()
        self.media_widget.on_settings_changed()

    def show_updates(self):
        from gui.update_dialog import UpdateDialog
        if self.update_dialog is None:
            self.update_dialog = UpdateDialog(self.version, self)
        self.update_dialog.show()
        self.update_dialog.raise_()
        self.update_dialog.activateWindow()

    def closeEvent(self, event):
        if self._working():
            event.ignore()
        else:
            self.travel_widget.hero.set_active(False)
            self.media_widget.hero.set_active(False)
            super().closeEvent(event)
