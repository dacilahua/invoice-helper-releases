"""Scrollable result & warning dialogs that never overflow screen bounds."""
from typing import Iterable, Optional, Sequence, Tuple

from PyQt6.QtCore import Qt
from PyQt6.QtWidgets import (
    QDialog, QHBoxLayout, QLabel, QPlainTextEdit, QPushButton, QVBoxLayout,
)


class ScrollableResultDialog(QDialog):
    """固定最大高度的通用结果/提醒对话框，告警再多也能滚动查看且按钮永不出屏。"""

    def __init__(
        self,
        title: str,
        summary: str,
        details: Sequence[str] = (),
        *,
        details_label: str = '',
        buttons: Sequence[Tuple[str, str, bool]] = (('确定', 'ok', True),),
        parent=None,
    ):
        super().__init__(parent)
        self.setWindowTitle(title)
        self.setMinimumWidth(480)
        self.setMaximumWidth(620)
        self.setMaximumHeight(540)
        self.choice: Optional[str] = None

        layout = QVBoxLayout(self)
        layout.setContentsMargins(24, 20, 24, 18)
        layout.setSpacing(12)

        heading = QLabel(title)
        heading.setStyleSheet('font-size: 16px; font-weight: 700; color: #231F18;')
        layout.addWidget(heading)

        summary_label = QLabel(summary)
        summary_label.setTextFormat(Qt.TextFormat.PlainText)
        summary_label.setWordWrap(True)
        summary_label.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        summary_label.setStyleSheet('font-size: 13px; color: #3D362B; line-height: 1.45;')
        layout.addWidget(summary_label)

        lines = [line for line in details if line]
        if lines:
            if details_label:
                sub = QLabel(details_label)
                sub.setStyleSheet('font-size: 12px; font-weight: 600; color: #8A510B;')
                layout.addWidget(sub)

            box = QPlainTextEdit()
            box.setReadOnly(True)
            box.setPlainText('\n'.join(lines))
            box.setMinimumHeight(min(220, max(96, len(lines) * 22 + 24)))
            box.setMaximumHeight(240)
            box.setStyleSheet(
                'QPlainTextEdit { background: #FFFDF8; border: 1px solid #DDD3C0;'
                ' border-radius: 8px; padding: 8px 10px; font-size: 12px; color: #3D362B; }'
            )
            layout.addWidget(box)

        btn_row = QHBoxLayout()
        btn_row.setSpacing(8)
        btn_row.addStretch()
        for label, key, is_primary in buttons:
            btn = QPushButton(label)
            btn.setObjectName('MediaExport' if is_primary else 'MediaQuietAction')
            btn.setCursor(Qt.CursorShape.PointingHandCursor)
            if is_primary:
                btn.setDefault(True)
            btn.clicked.connect(lambda _checked=False, k=key: self._pick(k))
            btn_row.addWidget(btn)
        layout.addLayout(btn_row)
        self.adjustSize()

    def _pick(self, key: str):
        self.choice = key
        self.accept()


def show_export_result(
    parent,
    *,
    output_path: str,
    total_actual: float,
    printing: dict,
    extra_warnings: Iterable[str] = (),
) -> Optional[str]:
    """显示导出完成结果（支持无限条滚动告警），返回用户点击的动作键。"""
    jobs = printing.get('jobs', [])
    warnings = [*printing.get('warnings', []), *extra_warnings]
    summary_lines = [
        f'Excel 已生成：{output_path}',
        f'实际报销：¥{total_actual:,.2f}',
    ]
    for job in jobs:
        summary_lines.append(f"{job['mode']}打印：{job['pages']} 页")

    title = 'Excel 已生成，以下事项需核对' if warnings else '生成成功'
    buttons = [('关闭', 'close', False), ('打开文件夹', 'open_folder', not bool(printing.get('folder')))]
    if printing.get('folder'):
        buttons.append(('打开打印文件夹', 'open_print', True))

    dialog = ScrollableResultDialog(
        title=title,
        summary='\n'.join(summary_lines),
        details=warnings,
        details_label=f'需核对（共 {len(warnings)} 条，可上下滚动查看）：' if warnings else '',
        buttons=buttons,
        parent=parent,
    )
    dialog.exec()
    return dialog.choice
