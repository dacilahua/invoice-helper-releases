"""Unified light glassmorphism QSS stylesheet for Invoice Helper."""

COLOR_ACCENT = '#0E7477'
COLOR_ACCENT_HOVER = '#0A5E61'
COLOR_TEXT_PRIMARY = '#15282C'
COLOR_TEXT_SECONDARY = '#526A70'
COLOR_BG_WINDOW = '#F4F8FA'

STYLESHEET = f"""
/* ===== 全局 ===== */
QWidget {{
    font-family: ".AppleSystemUIFont", "PingFang SC", "Microsoft YaHei";
    font-size: 13px;
    color: {COLOR_TEXT_PRIMARY};
    background: transparent;
}}

QMainWindow, QDialog {{
    background: {COLOR_BG_WINDOW};
}}

/* ===== 清透暖杏毛玻璃背景与卡片 ===== */
#GlassRoot {{
    background: qlineargradient(
        x1:0, y1:0, x2:1, y2:1,
        stop:0 #F6F1E7,
        stop:0.55 #F8F4EC,
        stop:1 #EFE9DC
    );
}}

#GlassPanel {{
    background: rgba(255, 253, 249, 0.80);
    border: 1px solid rgba(255, 255, 255, 0.94);
    border-radius: 26px;
}}

/* ===== 费用汇总芯片 ===== */
#FeeChip {{
    background: rgba(255, 253, 248, 0.92);
    border: 1px solid rgba(138, 112, 66, 0.14);
    border-radius: 14px;
}}

#FeeChipTitle {{
    color: #7A6B55;
    font-size: 11px;
    font-weight: 600;
}}

#FeeChipValue {{
    color: #231F18;
    font-size: 14px;
    font-weight: 700;
}}

/* ===== 主操作与次要操作按钮 ===== */
QPushButton#GlassPrimaryButton {{
    background: #231F18;
    color: #FFFDF8;
    border: none;
    border-radius: 22px;
    padding: 0 28px;
    min-width: 196px;
    min-height: 44px;
    font-size: 14px;
    font-weight: 700;
}}

QPushButton#GlassPrimaryButton:hover {{
    background: #7D5E2A;
}}

QPushButton#GlassPrimaryButton:pressed {{
    background: #5E461E;
}}

QPushButton#GlassPrimaryButton:disabled {{
    background: rgba(35, 31, 24, 0.24);
    color: rgba(255, 253, 248, 0.85);
}}

QPushButton#GlassSecondaryButton {{
    background: rgba(255, 253, 249, 0.92);
    color: #4A3E2B;
    border: 1px solid rgba(138, 112, 66, 0.24);
    border-radius: 22px;
    padding: 0 20px;
    min-height: 44px;
    font-size: 13px;
    font-weight: 600;
}}

QPushButton#GlassSecondaryButton:hover {{
    background: #F4EDE0;
    border-color: rgba(138, 112, 66, 0.42);
}}

QPushButton#GlassSecondaryButton:disabled {{
    color: #A29785;
    background: rgba(255, 253, 249, 0.5);
}}

QPushButton#GlassWarnButton {{
    background: #FFF7E4;
    color: #8A510B;
    border: 1px solid #DFB565;
    border-radius: 22px;
    padding: 0 20px;
    min-height: 44px;
    font-size: 13px;
    font-weight: 700;
}}

QPushButton#GlassWarnButton:hover {{
    background: #FDEFD0;
    border-color: #C9963A;
}}

/* ===== 顶部居中分段胶囊切换器 ===== */
#ModeSwitcher {{
    background: rgba(226, 218, 202, 0.72);
    border: 1px solid rgba(255, 255, 255, 0.85);
    border-radius: 14px;
}}

QPushButton#ModeSwitchButton {{
    background: transparent;
    color: #6B5F4C;
    border: none;
    border-radius: 10px;
    padding: 7px 26px;
    min-width: 82px;
    font-size: 13px;
    font-weight: 600;
}}

QPushButton#ModeSwitchButton:hover {{
    color: #231F18;
    background: rgba(255, 255, 255, 0.45);
}}

QPushButton#ModeSwitchButton:checked {{
    background: #FFFDF9;
    color: #7D5E2A;
    border: 1px solid rgba(138, 112, 66, 0.18);
}}

/* ===== 底部统一状态栏 ===== */
#FooterHint {{
    color: #7A9096;
    font-size: 12px;
}}

QPushButton#FooterAction {{
    background: transparent;
    border: none;
    color: #526A70;
    font-size: 12px;
    padding: 3px 8px;
    border-radius: 6px;
}}

QPushButton#FooterAction:hover {{
    color: #0E7477;
    background: rgba(14, 116, 119, 0.08);
}}

/* ===== 弹窗表单与表格 ===== */
QLineEdit, QDoubleSpinBox, QComboBox {{
    background: #FFFFFF;
    color: {COLOR_TEXT_PRIMARY};
    border: 1px solid #D3E1E5;
    border-radius: 7px;
    padding: 5px 9px;
    min-height: 22px;
}}

QLineEdit:focus, QDoubleSpinBox:focus, QComboBox:focus {{
    border-color: #0E7477;
}}

/* 显式浅色下拉菜单与标签页样式，防止 macOS 深色模式下深底配深字看不清 */
QComboBox QAbstractItemView {{
    background: #FFFFFF;
    color: {COLOR_TEXT_PRIMARY};
    border: 1px solid #C8D9DE;
    border-radius: 6px;
    padding: 4px 0;
    outline: none;
    selection-background-color: #E3F2F3;
    selection-color: #0A5E61;
}}

QComboBox QAbstractItemView::item {{
    min-height: 28px;
    padding: 4px 12px;
    color: {COLOR_TEXT_PRIMARY};
    background: #FFFFFF;
}}

QComboBox QAbstractItemView::item:hover,
QComboBox QAbstractItemView::item:selected {{
    background: #E3F2F3;
    color: #0A5E61;
}}

QTabWidget::pane {{
    background: #FFFFFF;
    border: 1px solid #D7E3E7;
    border-radius: 10px;
    top: -1px;
}}

QTabBar::tab {{
    background: #EAF1F4;
    color: #405B64;
    border: 1px solid #D7E3E7;
    border-bottom: none;
    border-top-left-radius: 8px;
    border-top-right-radius: 8px;
    padding: 7px 18px;
    margin-right: 4px;
    font-weight: 600;
}}

QTabBar::tab:selected {{
    background: #FFFFFF;
    color: #0E7477;
}}

QMenu {{
    background: #FFFFFF;
    color: {COLOR_TEXT_PRIMARY};
    border: 1px solid #C8D9DE;
}}

QMenu::item:selected {{
    background: #E3F2F3;
    color: #0A5E61;
}}

#MediaMuted {{
    font-size: 12px;
    color: #526A70;
}}

QPushButton#MediaExport {{
    background: #0E7477;
    color: #FFFFFF;
    border: 1px solid #0E7477;
    border-radius: 8px;
    min-height: 34px;
    min-width: 96px;
    font-weight: 700;
    padding: 0 14px;
}}

QPushButton#MediaExport:hover {{
    background: #0A5E61;
}}

QPushButton#MediaQuietAction {{
    background: #FFFFFF;
    border: 1px solid #D3E1E5;
    border-radius: 8px;
    color: #2A5258;
    min-height: 32px;
    padding: 0 12px;
}}

QPushButton#MediaQuietAction:hover {{
    background: #EEF6F7;
}}

QPushButton#MediaQuietAction:disabled {{
    color: #8BA0A6;
    background: #F4F8FA;
}}

#MediaInvoiceTable {{
    background: #FFFFFF;
    alternate-background-color: #F7FAFB;
    border: 1px solid #D7E3E7;
    border-radius: 8px;
}}

#MediaInvoiceTable::item {{
    padding: 5px 9px;
}}

#MediaInvoiceTable::item:selected {{
    background: #DAEDF0;
    color: #15282C;
}}

#MediaInvoiceTable QHeaderView::section {{
    background: #EAF1F4;
    color: #405B64;
    border: none;
    border-bottom: 1px solid #D7E3E7;
    padding: 7px 9px;
    font-weight: 600;
}}
"""


def get_stylesheet() -> str:
    return STYLESHEET


def get_macos_font():
    from PyQt6.QtGui import QFont
    font = QFont()
    font.setFamily(".AppleSystemUIFont")
    font.setPointSize(13)
    return font
