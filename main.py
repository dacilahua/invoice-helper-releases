"""Invoice Helper - Main Entry."""
import logging
import os
import sys
from pathlib import Path
from PyQt6.QtCore import Qt
from PyQt6.QtGui import QColor, QFont, QPalette
from PyQt6.QtWidgets import QApplication, QMessageBox

logging.basicConfig(
    level=logging.INFO,
    format='%(asctime)s [%(levelname)s] %(name)s: %(message)s',
)
logger = logging.getLogger(__name__)


def setup_macos_app():
    if sys.platform != "darwin":
        return
    logger.info(f"macOS {os.uname().release} detected")


def load_version() -> str:
    try:
        base = Path(getattr(sys, "_MEIPASS", Path(__file__).resolve().parent))
        return (base / "VERSION.txt").read_text(encoding="utf-8").strip()
    except Exception:
        return "1.13.0"


def main():
    version = load_version()
    logger.info(f"=== Invoice Helper V{version} starting ===")
    setup_macos_app()

    QApplication.setHighDpiScaleFactorRoundingPolicy(
        Qt.HighDpiScaleFactorRoundingPolicy.PassThrough
    )

    app = QApplication(sys.argv)
    app.setApplicationName("报销助手")
    app.setApplicationVersion(version)
    app.setOrganizationName("InvoiceHelper")

    if sys.platform == "darwin":
        app.setFont(QFont(".AppleSystemUIFont", 13))

    # 强制应用级浅色模式与调色板，避免 macOS 深色模式下原生下拉框/弹窗底色变黑导致文字看不清
    try:
        hints = app.styleHints()
        if hasattr(hints, 'setColorScheme') and hasattr(Qt, 'ColorScheme'):
            hints.setColorScheme(Qt.ColorScheme.Light)
    except Exception:
        pass
    palette = app.palette()
    palette.setColor(QPalette.ColorRole.Window, QColor('#F4F8FA'))
    palette.setColor(QPalette.ColorRole.WindowText, QColor('#15282C'))
    palette.setColor(QPalette.ColorRole.Base, QColor('#FFFFFF'))
    palette.setColor(QPalette.ColorRole.AlternateBase, QColor('#F7FAFB'))
    palette.setColor(QPalette.ColorRole.Text, QColor('#15282C'))
    palette.setColor(QPalette.ColorRole.Button, QColor('#FFFFFF'))
    palette.setColor(QPalette.ColorRole.ButtonText, QColor('#15282C'))
    palette.setColor(QPalette.ColorRole.Highlight, QColor('#E3F2F3'))
    palette.setColor(QPalette.ColorRole.HighlightedText, QColor('#0A5E61'))
    app.setPalette(palette)

    from gui.main_window import MainWindow
    window = MainWindow(version=version)
    window.show()
    sys.exit(app.exec())


if __name__ == '__main__':
    try:
        main()
    except Exception as exc:
        logger.exception("Fatal error")
        try:
            app = QApplication.instance() or QApplication(sys.argv)
            QMessageBox.critical(None, "启动错误", f"程序启动失败：\n{exc}")
        except Exception:
            print(f"FATAL: {exc}", file=sys.stderr)
        sys.exit(1)
