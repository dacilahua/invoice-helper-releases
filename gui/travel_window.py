"""Personal travel reimbursement tab — one-click scan and export."""
import logging
from pathlib import Path

from PyQt6.QtCore import Qt, QThread, QUrl, pyqtSignal
from PyQt6.QtGui import QDesktopServices
from PyQt6.QtWidgets import (
    QFileDialog, QFrame, QGridLayout, QHBoxLayout, QLabel, QMainWindow,
    QMessageBox, QPushButton, QVBoxLayout, QWidget,
)

from core.excel_generator import (
    MEAL_ALLOWANCE_PER_DAY, PROJECT_EXPENSE_TYPE_ORDER,
    _collect_travel_invoices, generate_travel_excel,
)
from core.feishu_client import load_feishu_auth
from core.feishu_sync import build_personal_feishu_rows
from core.print_export import generate_print_bundle
from core.settings import load_settings
from gui.feishu_dialog import FeishuSyncDialog
from gui.money_hero import FeeChip, MoneyHero
from gui.result_dialog import ScrollableResultDialog, show_export_result

logger = logging.getLogger(__name__)

# 向后兼容别名
GlassHero = MoneyHero


class TravelScanner(QThread):
    """后台扫描个人报销发票及付款凭证。"""
    finished_signal = pyqtSignal(str, object)
    error = pyqtSignal(str)

    def __init__(self, parent_dir: str):
        super().__init__()
        self.parent_dir = parent_dir

    def run(self):
        try:
            data = _collect_travel_invoices(Path(self.parent_dir))
            self.finished_signal.emit(self.parent_dir, data)
        except Exception as exc:
            logger.exception("Travel scan failed")
            self.error.emit(str(exc))


class TravelGenerator(QThread):
    """后台生成个人报销 Excel 与打印文件包。"""
    finished_signal = pyqtSignal(dict)
    error = pyqtSignal(str)

    def __init__(self, parent_dir: str, output_path: str, data=None):
        super().__init__()
        self.parent_dir = parent_dir
        self.output_path = output_path
        self.data = data

    def run(self):
        try:
            settings = load_settings()
            data = self.data if self.data is not None else _collect_travel_invoices(
                Path(self.parent_dir), settings=settings
            )
            result = generate_travel_excel(
                self.parent_dir, self.output_path, data=data, settings=settings
            )
            try:
                printing = generate_print_bundle(data, self.output_path)
            except Exception as exc:
                logger.exception("Print export failed")
                printing = {'jobs': [], 'warnings': [f'打印文件未生成：{exc}']}
            self.finished_signal.emit({
                'success': True,
                'output_path': self.output_path,
                'result': result,
                'printing': printing,
            })
        except Exception as exc:
            logger.exception("Travel generate failed")
            self.error.emit(str(exc))


class TravelMainWindow(QMainWindow):
    """个人报销极简一键导出工作台。"""

    def __init__(self, version="1.13.0", embed=False):
        super().__init__()
        self.setAcceptDrops(True)
        self.version = version
        self.embed = embed
        self.parent_dir = None
        self.scanner = None
        self.generator = None
        self.data = None
        self.actual_total = 0.0
        self._warnings = []
        self.update_dialog = None

        if not embed:
            self.setWindowTitle(f"报销助手 · V{version}")
            self.setMinimumSize(760, 640)
            from gui.styles import STYLESHEET
            self.setStyleSheet(STYLESHEET)

        self.setup_ui()

    def setup_ui(self):
        central = QWidget()
        central.setObjectName("GlassRoot")
        self.setCentralWidget(central)

        layout = QVBoxLayout(central)
        layout.setContentsMargins(32, 16, 32, 16)
        layout.setSpacing(12)

        self.panel = QFrame()
        self.panel.setObjectName("GlassPanel")
        panel_layout = QVBoxLayout(self.panel)
        panel_layout.setContentsMargins(24, 20, 24, 20)
        panel_layout.setSpacing(14)

        self.hero = MoneyHero()
        self.hero.clicked.connect(self.select_folder)
        panel_layout.addWidget(self.hero, stretch=1)

        self.chips_layout = QGridLayout()
        self.chips_layout.setHorizontalSpacing(10)
        self.chips_layout.setVerticalSpacing(8)
        fee_types = ('交通费', '餐补', *PROJECT_EXPENSE_TYPE_ORDER)
        self.fee_chips = {fee_type: FeeChip(fee_type) for fee_type in fee_types}
        for index, chip in enumerate(self.fee_chips.values()):
            self.chips_layout.addWidget(chip, index // 3, index % 3)
            chip.hide()
        panel_layout.addLayout(self.chips_layout)

        actions = QHBoxLayout()
        actions.setSpacing(10)
        actions.addStretch()

        self.warnings_btn = QPushButton("查看提醒")
        self.warnings_btn.setObjectName("GlassSecondaryButton")
        self.warnings_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.warnings_btn.clicked.connect(self.show_warnings)
        self.warnings_btn.hide()
        actions.addWidget(self.warnings_btn)

        self.feishu_btn = QPushButton("同步到飞书")
        self.feishu_btn.setObjectName("GlassSecondaryButton")
        self.feishu_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.feishu_btn.clicked.connect(self.sync_to_feishu)
        self.feishu_btn.hide()
        actions.addWidget(self.feishu_btn)

        self.generate_btn = QPushButton("生成报销 Excel")
        self.generate_btn.setObjectName("GlassPrimaryButton")
        self.generate_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.generate_btn.setEnabled(False)
        self.generate_btn.clicked.connect(self.generate_excel)
        self.generate_btn.hide()
        actions.addWidget(self.generate_btn)

        actions.addStretch()
        panel_layout.addLayout(actions)

        layout.addWidget(self.panel, stretch=1)

    def busy(self) -> bool:
        return bool(
            (self.scanner and self.scanner.isRunning())
            or (self.generator and self.generator.isRunning())
        )

    def on_settings_changed(self):
        """设置变更后，如果已经加载过文件夹，重新扫描以应用新餐补/办公城市规则。"""
        if self.parent_dir and not self.busy():
            self._start_folder_scan(self.parent_dir)

    @staticmethod
    def _folder_from_mime_data(mime_data):
        if not mime_data.hasUrls():
            return None
        for url in mime_data.urls():
            if not url.isLocalFile():
                continue
            path = Path(url.toLocalFile())
            if path.is_dir():
                return str(path)
        return None

    def dragEnterEvent(self, event):
        if not self.busy() and self._folder_from_mime_data(event.mimeData()):
            event.acceptProposedAction()
        else:
            event.ignore()

    def dragMoveEvent(self, event):
        if not self.busy() and self._folder_from_mime_data(event.mimeData()):
            event.acceptProposedAction()
        else:
            event.ignore()

    def dropEvent(self, event):
        folder = self._folder_from_mime_data(event.mimeData())
        if folder and self._start_folder_scan(folder):
            event.acceptProposedAction()
        else:
            event.ignore()

    def select_folder(self):
        if self.busy():
            return
        start = str(Path(self.parent_dir).parent) if self.parent_dir else ""
        folder = QFileDialog.getExistingDirectory(self, "选择个人报销文件夹", start)
        if folder:
            self._start_folder_scan(folder)

    def _start_folder_scan(self, folder: str) -> bool:
        if self.busy():
            return False

        self.parent_dir = folder
        self.data = None
        self.actual_total = 0.0
        self._warnings = []
        for chip in self.fee_chips.values():
            chip.hide()
        self.warnings_btn.hide()
        self.feishu_btn.hide()
        self.generate_btn.hide()
        self.generate_btn.setEnabled(False)
        self.hero.set_loading()
        self.hero.setEnabled(False)

        self.scanner = TravelScanner(folder)
        self.scanner.finished_signal.connect(self._on_scan_finished)
        self.scanner.error.connect(self._on_scan_error)
        self.scanner.start()
        return True

    def _on_scan_finished(self, folder: str, data: dict):
        self.hero.setEnabled(True)
        self.data = data
        self._apply_data(folder, data)

    def _on_scan_error(self, error: str):
        self.hero.setEnabled(True)
        self.hero.reset_idle()
        QMessageBox.critical(self, "扫描失败", error)

    def _apply_data(self, folder: str, data: dict):
        traffic_total = sum(inv['amount'] for inv in data['traffic_invoices'])
        meal_total = sum(inv['amount'] for inv in data['meal_invoices'])
        projects = data.get('projects', [])
        project_summaries = {}
        for inv in data['entertainment_invoices']:
            fee_type = inv.get('expense_type', '其他')
            if fee_type not in PROJECT_EXPENSE_TYPE_ORDER:
                fee_type = '其他'
            summary = project_summaries.setdefault(fee_type, {'count': 0, 'amount': 0.0})
            summary['count'] += 1
            summary['amount'] += inv.get('actual_amount', inv['amount'])
        project_total = sum(summary['amount'] for summary in project_summaries.values())

        meal_rate = float(data.get('settings', {}).get('meal_allowance_per_day', MEAL_ALLOWANCE_PER_DAY))
        if projects:
            actual_meal = sum(
                project['meal_allowance']
                for project in projects
                if project.get('meal_allowance') is not None
            )
            meal_count = sum(
                1 for p in projects
                if (p.get('meal_allowance') or 0) > 0 or p.get('meal_invoices')
            )
        else:
            meal_cap = meal_rate * max(data.get('days', 0) - 1, 0)
            actual_meal = min(meal_total, meal_cap) if data['meal_invoices'] else 0.0
            meal_count = len(data['meal_invoices'])
        self.actual_total = round(traffic_total + actual_meal + project_total, 2)

        summaries = []
        if data['traffic_invoices']:
            summaries.append(('交通费', len(data['traffic_invoices']), traffic_total, '张'))
        if meal_count:
            summaries.append(('餐补', meal_count, actual_meal, '项'))
        for fee_type in PROJECT_EXPENSE_TYPE_ORDER:
            if fee_type in project_summaries:
                summary = project_summaries[fee_type]
                summaries.append((fee_type, summary['count'], summary['amount'], '张'))

        columns = 2 if len(summaries) == 4 else 3
        for chip in self.fee_chips.values():
            chip.hide()
        for index, (fee_type, count, amount, unit) in enumerate(summaries):
            chip = self.fee_chips[fee_type]
            chip.set_summary(count, amount, unit)
            self.chips_layout.addWidget(chip, index // columns, index % columns)
            chip.show()

        # 收集非阻塞提醒，避免弹窗打断钞票动效
        warnings = []
        for inv in data['entertainment_invoices']:
            if inv.get('payment_ocr_failed'):
                label = inv.get('description') or Path(inv.get('source_pdf', '')).name
                warnings.append(f"付款凭证未完整识别（暂按票面金额）：{label}")
        for project in projects:
            allowance = project.get('meal_allowance')
            missing = project.get('meal_invoice_missing')
            if allowance is None and (project.get('meal_invoices') or project.get('expense_invoices')):
                warnings.append(f"{project['name']}：未识别到滴滴行程，餐补及缺票金额需手填")
            elif missing and missing > 0:
                warnings.append(f"{project['name']}：餐补 ¥{allowance:.2f}，缺餐费发票 ¥{missing:.2f}")
        for trip in data.get('unmatched_didi_trips', []):
            warnings.append(f"未配对滴滴行程单：{Path(trip).name}")
        warnings.extend(data.get('segment_warnings', []))

        self._warnings = warnings
        if warnings:
            self.warnings_btn.setText(f"提醒（{len(warnings)}）")
            self.warnings_btn.show()
        else:
            self.warnings_btn.hide()

        self.hero.set_result(self.actual_total, Path(folder).name, caption="预计个人报销")
        self.feishu_btn.show()
        self.feishu_btn.setEnabled(True)
        self.generate_btn.show()
        self.generate_btn.setEnabled(True)

    def sync_to_feishu(self):
        if not self.data or self.busy():
            return
        cfg = load_settings()
        auth = load_feishu_auth()
        rows = build_personal_feishu_rows(
            self.data,
            project_name=cfg.get('last_personal_project') or self.data.get('project_name', ''),
            reporter=cfg.get('reporter', ''),
            feishu_user_name=auth.get('user_name', ''),
        )
        if not rows:
            QMessageBox.information(self, '无可上传发票', '当前文件夹没有可同步到飞书的发票记录。')
            return
        dialog = FeishuSyncDialog('personal', rows, self)
        dialog.exec()

    def show_warnings(self):
        if not self._warnings:
            return
        dialog = ScrollableResultDialog(
            title='报销核对提醒',
            summary='以下项目建议在导出前或导出后核对：',
            details=self._warnings,
            details_label=f'共 {len(self._warnings)} 条提醒（可滚动查看）：',
            buttons=(('知道了', 'ok', True),),
            parent=self,
        )
        dialog.exec()

    def generate_excel(self):
        if not self.parent_dir or self.busy():
            return

        parent = Path(self.parent_dir)
        default_path = parent / f"{parent.name}_报销.xlsx"
        n = 1
        while default_path.exists():
            n += 1
            default_path = parent / f"{parent.name}_报销_V{n}.xlsx"

        output_path, _ = QFileDialog.getSaveFileName(
            self, "保存报销 Excel", str(default_path), "Excel 文件 (*.xlsx)"
        )
        if not output_path:
            return
        if not output_path.lower().endswith('.xlsx'):
            output_path += '.xlsx'

        self.generate_btn.setEnabled(False)
        self.generate_btn.setText("生成中…")

        self.generator = TravelGenerator(self.parent_dir, output_path, self.data)
        self.generator.finished_signal.connect(self._on_generate_finished)
        self.generator.error.connect(self._on_generate_error)
        self.generator.start()

    def _on_generate_finished(self, result: dict):
        self.generate_btn.setEnabled(True)
        self.generate_btn.setText("生成报销 Excel")

        if result.get('success'):
            output_path = result['output_path']
            res = result.get('result', {})
            printing = result.get('printing', {})
            choice = show_export_result(
                self,
                output_path=output_path,
                total_actual=res.get('total_actual', 0.0),
                printing=printing,
            )
            if choice == 'open_print' and printing.get('folder'):
                QDesktopServices.openUrl(QUrl.fromLocalFile(printing['folder']))
            elif choice == 'open_folder':
                QDesktopServices.openUrl(QUrl.fromLocalFile(str(Path(output_path).parent)))

    def _on_generate_error(self, error: str):
        self.generate_btn.setEnabled(True)
        self.generate_btn.setText("生成报销 Excel")
        QMessageBox.critical(self, "生成失败", error)
