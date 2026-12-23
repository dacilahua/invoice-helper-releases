"""Media reimbursement tab — unified one-click export with optional detail editor."""
import logging
from copy import deepcopy
from datetime import date
from decimal import Decimal, InvalidOperation
from pathlib import Path

from PyQt6.QtCore import Qt, QThread, QTimer, QUrl
from PyQt6.QtGui import QColor, QDesktopServices
from PyQt6.QtWidgets import (
    QCheckBox, QComboBox, QDialog, QFileDialog, QFormLayout, QFrame,
    QGridLayout, QHBoxLayout, QHeaderView, QLabel, QLineEdit, QMessageBox,
    QPushButton, QStyledItemDelegate, QTableWidget, QTableWidgetItem,
    QVBoxLayout, QWidget,
)

from core.feishu_sync import build_media_feishu_rows
from core.media_reimbursement import (
    CATEGORIES, export_media_prints, scan_media, write_media_excel,
)
from core.settings import load_settings
from gui.feishu_dialog import FeishuSyncDialog
from gui.money_hero import FeeChip, MoneyHero
from gui.result_dialog import ScrollableResultDialog, show_export_result

logger = logging.getLogger(__name__)

# 向后兼容别名（方便测试 patch）
GlassHero = MoneyHero


class CategoryDelegate(QStyledItemDelegate):
    def createEditor(self, parent, option, index):
        editor = QComboBox(parent)
        editor.addItems(CATEGORIES)
        return editor

    def setEditorData(self, editor, index):
        editor.setCurrentText(index.data())

    def setModelData(self, editor, model, index):
        model.setData(index, editor.currentText())


class MediaTask(QThread):
    def __init__(self, task, on_success, parent):
        super().__init__(parent)
        self.task = task
        self.on_success = on_success
        self.value = None
        self.error = None

    def run(self):
        try:
            self.value = self.task()
        except Exception as exc:
            logger.exception('Media reimbursement task failed')
            self.error = str(exc) or '处理失败，请重试。'


class MediaDetailDialog(QDialog):
    """按需打开的媒体报销明细与项目信息编辑弹窗，不影响主页面极简一键导出。"""

    def __init__(self, data: dict, project: dict, parent=None):
        super().__init__(parent)
        self.setWindowTitle('媒体报销明细与项目信息')
        self.setMinimumSize(780, 560)
        self.data = data
        self.project = dict(project)
        self.changed = False
        self._build_ui()
        self.refresh_table()

    def _build_ui(self):
        layout = QVBoxLayout(self)
        layout.setContentsMargins(20, 18, 20, 16)
        layout.setSpacing(12)

        # 项目基础信息（紧凑两列）
        form_grid = QGridLayout()
        form_grid.setHorizontalSpacing(12)
        form_grid.setVerticalSpacing(6)
        self.fields = {}
        specs = (
            ('name', '项目名称', 0, 0),
            ('location', '项目地点', 0, 2),
            ('date', '执行时间', 1, 0),
            ('contact', '媒介联系人', 1, 2),
            ('standard', '对客结算标准', 2, 0),
        )
        for key, label, r, c in specs:
            lbl = QLabel(label)
            lbl.setObjectName('MediaMuted')
            edit = QLineEdit(self.project.get(key, ''))
            edit.textEdited.connect(self._on_project_edited)
            self.fields[key] = edit
            form_grid.addWidget(lbl, r, c)
            if key == 'standard':
                form_grid.addWidget(edit, r, c + 1, 1, 3)
            else:
                form_grid.addWidget(edit, r, c + 1)
        layout.addLayout(form_grid)

        tools = QHBoxLayout()
        self.review = QCheckBox('只看待核对')
        self.review.toggled.connect(self.refresh_table)
        tools.addWidget(self.review)
        tools.addStretch()
        self.open_pdf = QPushButton('打开原票')
        self.open_pdf.setObjectName('MediaQuietAction')
        self.open_pdf.clicked.connect(self.open_source)
        self.open_pdf.setEnabled(False)
        tools.addWidget(self.open_pdf)
        layout.addLayout(tools)

        self.table = QTableWidget(0, 7)
        self.table.setObjectName('MediaInvoiceTable')
        self.table.setShowGrid(False)
        self.table.setHorizontalHeaderLabels(['日期', '媒体名称', '出席人', '费用类别', '实际报销', '媒介联系人', '状态'])
        self.table.verticalHeader().setVisible(False)
        self.table.verticalHeader().setDefaultSectionSize(34)
        self.table.setSelectionBehavior(QTableWidget.SelectionBehavior.SelectRows)
        self.table.setAlternatingRowColors(True)
        self.table.setItemDelegateForColumn(3, CategoryDelegate(self.table))
        self.table.horizontalHeader().setDefaultAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)
        self.table.horizontalHeaderItem(4).setTextAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        self.table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Stretch)
        for col, width in ((0, 80), (3, 84), (4, 92), (5, 88), (6, 68)):
            self.table.horizontalHeader().setSectionResizeMode(col, QHeaderView.ResizeMode.Fixed)
            self.table.setColumnWidth(col, width)
        self.table.itemChanged.connect(self.edit_value)
        self.table.itemSelectionChanged.connect(
            lambda: self.open_pdf.setEnabled(self.table.currentItem() is not None)
        )
        layout.addWidget(self.table, stretch=1)

        # 扫描级提醒（如重复发票/疑似放错文件、未配对行程单）在弹窗底部直观展示
        extra_notes = [
            *self.data.get('warnings', []),
            *(f'{Path(p).name}：行程单未匹配到发票' for p in self.data.get('unmatched_trips', [])),
        ]
        if extra_notes:
            warn_label = QLabel(f'文件提醒（{len(extra_notes)} 条）：')
            warn_label.setStyleSheet('font-size: 12px; font-weight: 600; color: #8A510B;')
            layout.addWidget(warn_label)
            warn_view = QLabel('\n'.join(extra_notes[:6]) + (f'\n…另有 {len(extra_notes) - 6} 条' if len(extra_notes) > 6 else ''))
            warn_view.setWordWrap(True)
            warn_view.setTextFormat(Qt.TextFormat.PlainText)
            warn_view.setStyleSheet(
                'background: #FFF9EC; border: 1px solid #EBD7A7; border-radius: 8px;'
                ' padding: 8px 10px; font-size: 12px; color: #6E470D;'
            )
            layout.addWidget(warn_view)

        footer = QHBoxLayout()
        self.summary_label = QLabel()
        self.summary_label.setObjectName('MediaMuted')
        footer.addWidget(self.summary_label, stretch=1)
        done_btn = QPushButton('完成')
        done_btn.setObjectName('MediaExport')
        done_btn.clicked.connect(self.accept)
        footer.addWidget(done_btn)
        layout.addLayout(footer)

    def _on_project_edited(self):
        for key, edit in self.fields.items():
            self.project[key] = edit.text().strip()
        self.changed = True

    def refresh_table(self):
        rows = self.data['rows']
        issue_count = sum(bool(r['issues']) for r in rows)
        self.review.setText(f'只看待核对（{issue_count}）')
        self.summary_label.setText(
            f"共 {len(rows)} 张发票 · 实报合计 ¥{sum(r['actual'] or 0 for r in rows):,.2f}"
        )

        selected = self.table.currentRow()
        self.table.blockSignals(True)
        shown = [(index, row) for index, row in enumerate(rows) if not self.review.isChecked() or row['issues']]
        self.table.setRowCount(len(shown))
        for line, (index, row) in enumerate(shown):
            try:
                issued = date.fromisoformat(row['date'])
                displayed_date = f'{issued.month}月{issued.day}日'
            except ValueError:
                displayed_date = row['date']
            values = (
                displayed_date, row['media'], row['person'], row['category'],
                '' if row['actual'] is None else f"{row['actual']:.2f}",
                row.get('contact') or self.project.get('contact', ''),
                '待核对' if row['issues'] else '已识别',
            )
            for col, value in enumerate(values):
                item = QTableWidgetItem(value)
                item.setData(Qt.ItemDataRole.UserRole, index)
                if col == 4:
                    item.setTextAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
                if col in (0, 6):
                    item.setFlags(item.flags() & ~Qt.ItemFlag.ItemIsEditable)
                item.setToolTip('\n'.join(filter(None, (value, Path(row['source_pdf']).name, *row['issues']))))
                if col == 6 and row['issues']:
                    item.setForeground(QColor('#8A510B'))
                self.table.setItem(line, col, item)
        self.table.blockSignals(False)
        if 0 <= selected < len(shown):
            self.table.selectRow(selected)
        self.open_pdf.setEnabled(self.table.currentItem() is not None)

    def edit_value(self, item):
        row = self.data['rows'][item.data(Qt.ItemDataRole.UserRole)]
        col, value = item.column(), item.text().strip()
        before = dict(row, issues=list(row['issues']))
        if col in (1, 2):
            row['media' if col == 1 else 'person'] = value
            row['issues'] = [issue for issue in row['issues'] if issue != '媒体或出席人待补充']
            if not (row['media'] and row['person']):
                row['issues'].append('媒体或出席人待补充')
        elif col == 3:
            if value not in CATEGORIES:
                QMessageBox.warning(self, '费用类别', '、'.join(CATEGORIES))
            else:
                row['category'] = value
                row['issues'] = [issue for issue in row['issues'] if issue not in
                                 ('费用类别待核对', '文件名与汇总表的费用类别不一致', '未能唯一配对行程单')]
                if value == '打车费' and not row['trip_pdf']:
                    row['issues'].append('未能唯一配对行程单')
        elif col == 4:
            try:
                amount = Decimal(value)
                if not amount.is_finite() or not 0 <= amount <= 9999999 or amount != amount.quantize(Decimal('0.01')):
                    raise InvalidOperation
                if row['amount'] is not None and amount > Decimal(str(row['amount'])):
                    raise InvalidOperation
                row['actual'] = float(amount)
            except InvalidOperation:
                QMessageBox.warning(self, '实际报销金额', '请填写非负金额，最多两位小数，且不能超过票面金额。')
        elif col == 5:
            row['contact'] = value
        if row != before:
            self.changed = True
        QTimer.singleShot(0, self.refresh_table)

    def open_source(self):
        item = self.table.currentItem()
        if item is not None:
            row = self.data['rows'][item.data(Qt.ItemDataRole.UserRole)]
            QDesktopServices.openUrl(QUrl.fromLocalFile(row['source_pdf']))


class MediaWindow(QWidget):
    """媒体报销极简一键导出工作台（与个人报销保持完全一致的交互与视觉）。"""

    def __init__(self):
        super().__init__()
        self.setAcceptDrops(True)
        self.setObjectName('GlassRoot')
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground)

        self.folder = None
        self.data = None
        self.worker = None
        self.project = {}
        self.dirty = False
        self.last_export = None
        self.last_print_folder = None
        self.print_warnings = []

        layout = QVBoxLayout(self)
        layout.setContentsMargins(32, 16, 32, 16)
        layout.setSpacing(12)

        self.panel = QFrame()
        self.panel.setObjectName('GlassPanel')
        panel_layout = QVBoxLayout(self.panel)
        panel_layout.setContentsMargins(24, 20, 24, 20)
        panel_layout.setSpacing(14)

        self.hero = GlassHero()
        self.hero.clicked.connect(self.choose_folder)
        panel_layout.addWidget(self.hero, stretch=1)

        self.chips_layout = QGridLayout()
        self.chips_layout.setHorizontalSpacing(10)
        self.chips_layout.setVerticalSpacing(8)
        self.fee_chips = {category: FeeChip(category) for category in CATEGORIES}
        for index, chip in enumerate(self.fee_chips.values()):
            self.chips_layout.addWidget(chip, index // 3, index % 3)
            chip.hide()
        panel_layout.addLayout(self.chips_layout)

        actions = QHBoxLayout()
        actions.setSpacing(10)
        actions.addStretch()

        self.detail_btn = QPushButton('核对明细')
        self.detail_btn.setObjectName('GlassSecondaryButton')
        self.detail_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.detail_btn.clicked.connect(self.open_detail_dialog)
        self.detail_btn.hide()
        actions.addWidget(self.detail_btn)

        self.feishu_btn = QPushButton('同步到飞书')
        self.feishu_btn.setObjectName('GlassSecondaryButton')
        self.feishu_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.feishu_btn.clicked.connect(self.sync_to_feishu)
        self.feishu_btn.hide()
        actions.addWidget(self.feishu_btn)

        self.export = QPushButton('生成报销 Excel')
        self.export.setObjectName('GlassPrimaryButton')
        self.export.setCursor(Qt.CursorShape.PointingHandCursor)
        self.export.setEnabled(False)
        self.export.clicked.connect(self.choose_export)
        self.export.hide()
        actions.addWidget(self.export)

        actions.addStretch()
        panel_layout.addLayout(actions)

        layout.addWidget(self.panel, stretch=1)

    def busy(self) -> bool:
        return self.worker is not None

    def on_settings_changed(self):
        """将设置中的默认媒介联系人与对客结算标准同步到未手动覆盖的当前项目。"""
        if not self.folder:
            return
        cfg = load_settings()
        if not self.project.get('contact') and cfg.get('media_contact'):
            self.project['contact'] = cfg['media_contact']
        if not self.project.get('standard') and cfg.get('media_standard'):
            self.project['standard'] = cfg['media_standard']

    def _run(self, function, callback):
        worker = self.worker = MediaTask(function, callback, self)
        self._update_actions()
        worker.finished.connect(self.task_finished)
        worker.start()

    def task_finished(self):
        worker = self.worker
        self.worker = None
        self._update_actions()
        try:
            if worker.error is not None:
                if self.data is None:
                    self.hero.reset_idle()
                QMessageBox.warning(self, '媒体报销', worker.error)
            else:
                worker.on_success(worker.value)
        finally:
            worker.deleteLater()

    def _update_actions(self):
        busy = self.busy()
        has_rows = bool(self.data and self.data['rows'])
        self.hero.setEnabled(not busy)
        self.export.setEnabled(not busy and has_rows)
        self.detail_btn.setEnabled(not busy and has_rows)
        self.feishu_btn.setEnabled(not busy and has_rows)
        if not busy:
            self.export.setText('生成报销 Excel')

    def choose_folder(self):
        if not self.busy():
            start = str(self.folder.parent) if self.folder else ''
            folder = QFileDialog.getExistingDirectory(self, '选择媒体报销文件夹', start)
            if folder:
                self.start_scan(folder)

    @staticmethod
    def _dropped_folder(event):
        for url in event.mimeData().urls():
            if url.isLocalFile() and Path(url.toLocalFile()).is_dir():
                return url.toLocalFile()
        return None

    def dragEnterEvent(self, event):
        if not self.busy() and self._dropped_folder(event):
            event.acceptProposedAction()

    def dragMoveEvent(self, event):
        if not self.busy() and self._dropped_folder(event):
            event.acceptProposedAction()

    def dropEvent(self, event):
        folder = self._dropped_folder(event)
        if folder and not self.busy():
            event.acceptProposedAction()
            self.start_scan(folder)

    def start_scan(self, folder):
        if self.busy():
            return
        if self.dirty and QMessageBox.question(
            self, '切换项目', '当前项目有尚未导出的修改。是否切换？',
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        ) != QMessageBox.StandardButton.Yes:
            return
        folder = Path(folder)
        if self.data is None:
            self.hero.set_loading()
        else:
            self.hero.set_loading()
            for chip in self.fee_chips.values():
                chip.hide()
            self.detail_btn.hide()
            self.feishu_btn.hide()
            self.export.hide()
        self._run(lambda: scan_media(folder), lambda data: self.loaded(folder, data))

    def loaded(self, folder: Path, data: dict):
        if self.data is not None and not data['rows']:
            # 恢复之前已加载的项目展示
            self.refresh(replay_confetti=False)
            box = QMessageBox(QMessageBox.Icon.Information, '未识别到发票',
                              '新文件夹未识别到发票，已保留当前项目。', parent=self)
            if data['warnings']:
                box.setDetailedText('\n'.join(data['warnings']))
            box.exec()
            return

        if not data['rows']:
            self.hero.reset_idle()
            box = QMessageBox(QMessageBox.Icon.Information, '未识别到发票',
                              '该文件夹下未识别到有效发票。', parent=self)
            if data['warnings']:
                box.setDetailedText('\n'.join(data['warnings']))
            box.exec()
            return

        cfg = load_settings()
        self.folder = folder
        self.project = {
            'name': folder.name.removesuffix('【媒体报销】').strip(),
            'location': '',
            'date': '',
            'standard': cfg.get('media_standard', ''),
            'contact': cfg.get('media_contact', ''),
        }
        self.dirty = False
        self.last_export = None
        self.last_print_folder = None
        self.print_warnings = []
        self.data = data
        self.refresh(replay_confetti=True)

    def refresh(self, replay_confetti: bool = False):
        if not self.data or not self.data['rows']:
            return
        rows = self.data['rows']
        total = round(sum(row['actual'] or 0 for row in rows), 2)

        summaries = []
        for category in CATEGORIES:
            matched = [row for row in rows if row['category'] == category]
            if matched:
                cat_total = sum(row['actual'] or 0 for row in matched)
                summaries.append((category, len(matched), cat_total, '张'))

        columns = 2 if len(summaries) == 4 else 3
        for chip in self.fee_chips.values():
            chip.hide()
        for index, (category, count, amount, unit) in enumerate(summaries):
            chip = self.fee_chips[category]
            chip.set_summary(count, amount, unit)
            self.chips_layout.addWidget(chip, index // columns, index % columns)
            chip.show()

        issues = self.issue_lines()
        if issues:
            self.detail_btn.setText(f'核对明细（{len(issues)}）')
            self.detail_btn.setObjectName('GlassWarnButton')
        else:
            self.detail_btn.setText('核对明细')
            self.detail_btn.setObjectName('GlassSecondaryButton')
        self.detail_btn.style().unpolish(self.detail_btn)
        self.detail_btn.style().polish(self.detail_btn)
        self.detail_btn.show()
        self.feishu_btn.show()
        self.export.show()

        project_name = self.project.get('name') or (self.folder.name if self.folder else '')
        if replay_confetti or self.hero._mode != 'result':
            self.hero.set_result(total, project_name, caption='预计媒体报销')
        else:
            self.hero._amount = total
            self.hero._folder_name = project_name
            self.hero.update()
        self._update_actions()

    def issue_lines(self):
        if not self.data:
            return []
        return [
            *self.data['warnings'],
            *(f"{Path(row['source_pdf']).name}：{'；'.join(row['issues'])}"
              for row in self.data['rows'] if row['issues']),
            *(f'{Path(path).name}：行程单未匹配' for path in self.data['unmatched_trips']),
        ]

    def open_detail_dialog(self):
        if self.busy() or not self.data or not self.data['rows']:
            return
        dialog = MediaDetailDialog(self.data, self.project, self)
        dialog.exec()
        if dialog.changed:
            self.project = dialog.project
            self.dirty = True
            self.refresh(replay_confetti=False)

    def sync_to_feishu(self):
        if self.busy() or not self.data or not self.data['rows']:
            return
        rows = build_media_feishu_rows(self.data, self.project)
        if not rows:
            QMessageBox.information(self, '无可上传发票', '当前文件夹没有可同步到飞书的发票记录。')
            return
        dialog = FeishuSyncDialog('media', rows, self)
        dialog.exec()

    def choose_export(self):
        if self.busy() or not self.data or not self.data['rows']:
            return

        issues = self.issue_lines()
        if issues:
            confirm = ScrollableResultDialog(
                title='存在待核对项',
                summary=f'当前有 {len(issues)} 条待核对项（如缺媒体/出席人、重复发票或行程单未匹配），建议先点「核对明细」查看。是否仍继续导出？',
                details=issues,
                details_label='待核对明细（可滚动查看）：',
                buttons=(('先去核对', 'review', True), ('继续导出', 'continue', False)),
                parent=self,
            )
            confirm.exec()
            if confirm.choice == 'review':
                self.open_detail_dialog()
                return
            if confirm.choice != 'continue':
                return

        stem = self.folder.name + '_媒体报销明细'
        path = self.folder / f'{stem}.xlsx'
        suffix = 2
        while path.exists():
            path = self.folder / f'{stem}_{suffix}.xlsx'
            suffix += 1
        destination, _ = QFileDialog.getSaveFileName(
            self, '保存媒体报销明细', str(path), 'Excel 文件 (*.xlsx)'
        )
        if not destination:
            return
        path = Path(destination)
        if path.suffix.lower() != '.xlsx':
            path = path.with_suffix('.xlsx')
        if path.exists():
            QMessageBox.warning(self, '请选择新文件', '为保留原表，请换一个文件名。')
            return

        rows, project = deepcopy(self.data['rows']), dict(self.project)
        unmatched = list(self.data['unmatched_trips'])
        self.export.setText('生成中…')

        def generate():
            write_media_excel(rows, project, path)
            try:
                printing = export_media_prints(rows, project, path, unmatched)
            except Exception as exc:
                logger.exception('Media print export failed')
                printing = {'warnings': [f'打印文件未生成：{exc}']}
            return path, printing

        self._run(generate, self.exported)

    def exported(self, result):
        path, printing = result
        self.dirty = False
        self.last_export = path
        self.last_print_folder = printing.get('folder')
        self.print_warnings = printing.get('warnings', [])
        total = round(sum(row['actual'] or 0 for row in self.data['rows']), 2)
        choice = show_export_result(
            self,
            output_path=str(path),
            total_actual=total,
            printing=printing,
            extra_warnings=self.data.get('warnings', []),
        )
        if choice == 'open_print' and self.last_print_folder:
            QDesktopServices.openUrl(QUrl.fromLocalFile(self.last_print_folder))
        elif choice == 'open_folder':
            QDesktopServices.openUrl(QUrl.fromLocalFile(str(path.parent)))
