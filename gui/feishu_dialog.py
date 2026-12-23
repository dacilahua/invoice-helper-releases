"""Feishu OAuth worker and pre-upload review/sync dialog."""
import logging
import subprocess
import sys
import time
from copy import deepcopy
from pathlib import Path
from typing import Any, Dict, List, Optional

from PyQt6.QtCore import Qt, QThread, QUrl, pyqtSignal
from PyQt6.QtGui import QColor, QDesktopServices
from PyQt6.QtWidgets import (
    QApplication, QComboBox, QDialog, QHBoxLayout, QHeaderView, QLabel, QLineEdit,
    QMessageBox, QProgressBar, QPushButton, QStyledItemDelegate,
    QTableWidget, QTableWidgetItem, QVBoxLayout,
)

from core.feishu_client import (
    FeishuError,
    get_valid_access_token,
    is_feishu_ready,
    list_sheets,
    load_feishu_auth,
    persist_token_response,
    poll_device_token,
    read_all_sheet_rows,
    resolve_spreadsheet,
    start_device_auth,
)
from core.feishu_sync import (
    MEDIA_FEISHU_CATEGORIES,
    PERSONAL_CATEGORIES,
    check_duplicates_against_sheet,
    format_rows_as_tsv,
    sync_rows_to_feishu,
)
from core.settings import load_settings, save_settings
from gui.result_dialog import ScrollableResultDialog

logger = logging.getLogger(__name__)


class FeishuAuthWorker(QThread):
    """后台执行飞书 Device Flow 登录：发起授权并轮询结果。"""
    auth_url_ready = pyqtSignal(str, str)  # (verification_uri_complete, user_code)
    login_succeeded = pyqtSignal(dict)
    login_failed = pyqtSignal(str)

    def __init__(self, app_id: str, app_secret: str, parent=None):
        super().__init__(parent)
        self.app_id = app_id.strip()
        self.app_secret = app_secret.strip()
        self._cancelled = False

    def cancel(self):
        self._cancelled = True

    def run(self):
        try:
            init = start_device_auth(self.app_id, self.app_secret)
            self.auth_url_ready.emit(init['verification_uri_complete'], init['user_code'])

            deadline = time.time() + init['expires_in']
            interval = init['interval']
            while not self._cancelled and time.time() < deadline:
                for _ in range(interval * 4):
                    if self._cancelled:
                        return
                    time.sleep(0.25)
                if self._cancelled:
                    return
                state, payload = poll_device_token(self.app_id, self.app_secret, init['device_code'])
                if state == 'ok':
                    auth = persist_token_response(self.app_id, payload)
                    self.login_succeeded.emit(auth)
                    return
                if state == 'slow_down':
                    interval = min(15, interval + 5)
            if not self._cancelled:
                self.login_failed.emit('飞书授权超时，请重新点击登录。')
        except Exception as exc:
            if not self._cancelled:
                logger.exception('Feishu device login failed')
                self.login_failed.emit(str(exc))


class FeishuPrepareWorker(QThread):
    """后台解析飞书表格并拉取现有数据完成查重。"""
    prepared = pyqtSignal(dict)
    failed = pyqtSignal(str)

    def __init__(self, mode: str, rows: List[Dict[str, Any]], settings: Dict[str, Any], parent=None):
        super().__init__(parent)
        self.mode = mode
        self.rows = deepcopy(rows)
        self.settings = dict(settings)

    def run(self):
        try:
            token, auth = get_valid_access_token(self.settings)
            url = self.settings.get('feishu_url', '').strip()
            resolved = resolve_spreadsheet(url, token)
            spreadsheet_token = resolved['spreadsheet_token']
            sheets = list_sheets(spreadsheet_token, token, include_hidden=False)
            if not sheets:
                raise FeishuError('该飞书表格中没有可见的工作表。')

            sheet_key = 'feishu_media_sheet_id' if self.mode == 'media' else 'feishu_personal_sheet_id'
            target_id = (self.settings.get(sheet_key) or '').strip()
            target_sheet = next((s for s in sheets if s['sheet_id'] == target_id), None)
            if target_sheet is None:
                # 兜底尝试按 URL ?sheet= 或关键词匹配
                url_sid = resolved.get('url_sheet_id', '')
                if self.mode == 'personal' and url_sid:
                    target_sheet = next((s for s in sheets if s['sheet_id'] == url_sid), None)
                if target_sheet is None:
                    kw = '媒体' if self.mode == 'media' else '员工'
                    target_sheet = next((s for s in sheets if kw in s['title']), sheets[0])

            # 分页拉取整表用于写前查重（覆盖全部数据行与中间空行）
            col_end = 'M' if self.mode == 'media' else 'I'
            existing = read_all_sheet_rows(
                spreadsheet_token,
                target_sheet['sheet_id'],
                col_end,
                token,
                row_count=target_sheet.get('row_count') or None,
            )
            dup_count = check_duplicates_against_sheet(self.mode, self.rows, existing)

            self.prepared.emit({
                'spreadsheet_token': spreadsheet_token,
                'spreadsheet_title': resolved.get('title', ''),
                'sheet_id': target_sheet['sheet_id'],
                'sheet_name': target_sheet['title'],
                'user_name': auth.get('user_name', ''),
                'auth_mode': auth.get('mode', 'user'),
                'rows': self.rows,
                'duplicate_count': dup_count,
            })
        except Exception as exc:
            logger.exception('Feishu prepare failed')
            self.failed.emit(str(exc))


class FeishuUploadWorker(QThread):
    """后台执行原子上传 + 原生附件绑定 + 回读校验。"""
    progress = pyqtSignal(int, int, str)
    succeeded = pyqtSignal(dict)
    failed = pyqtSignal(str)

    def __init__(
        self,
        mode: str,
        rows: List[Dict[str, Any]],
        spreadsheet_token: str,
        sheet_id: str,
        settings: Dict[str, Any],
        parent=None,
    ):
        super().__init__(parent)
        self.mode = mode
        self.rows = deepcopy(rows)
        self.spreadsheet_token = spreadsheet_token
        self.sheet_id = sheet_id
        self.settings = dict(settings)

    def run(self):
        try:
            token, _ = get_valid_access_token(self.settings)
            result = sync_rows_to_feishu(
                self.mode,
                self.rows,
                self.spreadsheet_token,
                self.sheet_id,
                token,
                progress_cb=lambda cur, total, msg: self.progress.emit(cur, total, msg),
            )
            self.succeeded.emit(result)
        except Exception as exc:
            logger.exception('Feishu upload failed')
            self.failed.emit(str(exc))


class EditableComboDelegate(QStyledItemDelegate):
    def __init__(self, items, parent=None):
        super().__init__(parent)
        self.items = list(items)

    def createEditor(self, parent, option, index):
        combo = QComboBox(parent)
        combo.setEditable(True)
        combo.addItems(self.items)
        return combo

    def setEditorData(self, editor, index):
        editor.setCurrentText(str(index.data() or ''))

    def setModelData(self, editor, model, index):
        model.setData(index, editor.currentText().strip())


class FeishuSyncDialog(QDialog):
    """飞书上传前核对、查重与一键原子同步弹窗。"""

    def __init__(self, mode: str, rows: List[Dict[str, Any]], parent=None):
        super().__init__(parent)
        self.mode = mode
        self.rows = deepcopy(rows)
        self.settings = load_settings()
        self.spreadsheet_token = ''
        self.sheet_id = ''
        self.sheet_name = ''
        self.duplicate_count = 0
        self._prepare_worker: Optional[FeishuPrepareWorker] = None
        self._upload_worker: Optional[FeishuUploadWorker] = None

        title_mode = '媒体报销' if mode == 'media' else '个人报销'
        self.setWindowTitle(f'同步到飞书表格 · {title_mode}')
        self.setMinimumSize(940, 600)
        self._build_ui()
        self._populate_table()
        self._start_prepare()

    def _build_ui(self):
        layout = QVBoxLayout(self)
        layout.setContentsMargins(20, 18, 20, 16)
        layout.setSpacing(12)

        # 顶部目标与状态栏
        header_row = QHBoxLayout()
        header_row.setSpacing(10)
        self.target_label = QLabel('准备就绪')
        self.target_label.setStyleSheet('font-size: 14px; font-weight: 700; color: #15282C;')
        header_row.addWidget(self.target_label, stretch=1)

        self.config_btn = QPushButton('飞书直传设置')
        self.config_btn.setObjectName('MediaQuietAction')
        self.config_btn.clicked.connect(self._open_feishu_settings)
        header_row.addWidget(self.config_btn)

        self.open_sheet_btn = QPushButton('打开飞书表')
        self.open_sheet_btn.setObjectName('MediaQuietAction')
        self.open_sheet_btn.clicked.connect(self._open_feishu_url)
        header_row.addWidget(self.open_sheet_btn)
        layout.addLayout(header_row)

        # 个人模式提供一键统一填写项目名/报销人（方便整批套用）
        if self.mode == 'personal':
            batch_row = QHBoxLayout()
            batch_row.setSpacing(8)
            batch_row.addWidget(QLabel('统一项目名'))
            self.batch_project = QLineEdit(
                self.settings.get('last_personal_project')
                or (self.rows[0].get('project', '') if self.rows else '')
            )
            self.batch_project.setPlaceholderText('例如：日常驻场、品牌活动、项目差旅')
            self.batch_project.setMaximumWidth(220)
            batch_row.addWidget(self.batch_project)

            apply_proj_btn = QPushButton('应用到全部行')
            apply_proj_btn.setObjectName('MediaQuietAction')
            apply_proj_btn.clicked.connect(self._apply_batch_project)
            batch_row.addWidget(apply_proj_btn)

            batch_row.addSpacing(14)
            batch_row.addWidget(QLabel('报销人'))
            auth = load_feishu_auth()
            default_person = (
                self.settings.get('reporter')
                or auth.get('user_name')
                or (self.rows[0].get('person', '') if self.rows else '')
            )
            self.batch_person = QLineEdit(default_person)
            self.batch_person.setPlaceholderText('姓名')
            self.batch_person.setMaximumWidth(120)
            batch_row.addWidget(self.batch_person)

            apply_person_btn = QPushButton('应用')
            apply_person_btn.setObjectName('MediaQuietAction')
            apply_person_btn.clicked.connect(self._apply_batch_person)
            batch_row.addWidget(apply_person_btn)
            batch_row.addStretch()
            layout.addLayout(batch_row)

        # 提示栏
        paste_col = 'C 列（项目）' if self.mode == 'media' else 'A 列（项目）'
        att_col = 'L 列' if self.mode == 'media' else 'H 列'
        self.hint_label = QLabel(
            f'免审批快捷用法：核对后点「复制表格行」→ 切到飞书表尾 {paste_col} 按 Cmd+V 粘贴，再把原票拖入 {att_col}。若已配置飞书直传也可一键上传。'
        )
        self.hint_label.setObjectName('MediaMuted')
        self.hint_label.setWordWrap(True)
        layout.addWidget(self.hint_label)

        # 表格
        if self.mode == 'media':
            headers = ['上传', '项目', '日期', '发票号码', '媒体', '人员', '金额', '类别', '开票地区', '媒介联系人', '附件', '状态']
            cat_col = 7
            cat_items = MEDIA_FEISHU_CATEGORIES
        else:
            headers = ['上传', '项目', '日期', '人员', '金额', '发票类别', '开票地区', '附件', '备注', '状态']
            cat_col = 5
            cat_items = PERSONAL_CATEGORIES

        self.table = QTableWidget(0, len(headers))
        self.table.setObjectName('MediaInvoiceTable')
        self.table.setShowGrid(False)
        self.table.setHorizontalHeaderLabels(headers)
        self.table.verticalHeader().setVisible(False)
        self.table.verticalHeader().setDefaultSectionSize(34)
        self.table.setSelectionBehavior(QTableWidget.SelectionBehavior.SelectRows)
        self.table.setAlternatingRowColors(True)
        self.table.setItemDelegateForColumn(cat_col, EditableComboDelegate(cat_items, self.table))
        self.table.horizontalHeader().setDefaultAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)
        self.table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Stretch)

        fixed_widths = (
            ((0, 48), (2, 74), (3, 136), (6, 82), (7, 86), (8, 76), (9, 76), (10, 62), (11, 96))
            if self.mode == 'media'
            else ((0, 48), (2, 82), (3, 76), (4, 84), (5, 86), (6, 78), (7, 64), (9, 102))
        )
        for col, width in fixed_widths:
            self.table.horizontalHeader().setSectionResizeMode(col, QHeaderView.ResizeMode.Fixed)
            self.table.setColumnWidth(col, width)

        self.table.itemChanged.connect(self._on_item_changed)
        layout.addWidget(self.table, stretch=1)

        # 进度条（上传中显示）
        self.progress_bar = QProgressBar()
        self.progress_bar.setTextVisible(True)
        self.progress_bar.setMaximumHeight(20)
        self.progress_bar.hide()
        layout.addWidget(self.progress_bar)

        # 底部操作栏
        footer = QHBoxLayout()
        footer.setSpacing(10)

        self.summary_label = QLabel()
        self.summary_label.setObjectName('MediaMuted')
        footer.addWidget(self.summary_label, stretch=1)

        self.open_pdf_btn = QPushButton('打开原票')
        self.open_pdf_btn.setObjectName('MediaQuietAction')
        self.open_pdf_btn.clicked.connect(self._open_selected_pdf)
        footer.addWidget(self.open_pdf_btn)

        self.reveal_btn = QPushButton('定位原票')
        self.reveal_btn.setObjectName('MediaQuietAction')
        self.reveal_btn.setToolTip('在访达中定位选中行的原始发票文件，方便直接拖进飞书表格附件格')
        self.reveal_btn.clicked.connect(self._reveal_selected_pdf)
        footer.addWidget(self.reveal_btn)

        self.cancel_btn = QPushButton('关闭')
        self.cancel_btn.setObjectName('MediaQuietAction')
        self.cancel_btn.clicked.connect(self.reject)
        footer.addWidget(self.cancel_btn)

        self.copy_tsv_btn = QPushButton('复制表格行（粘贴到飞书）')
        self.copy_tsv_btn.setObjectName('MediaExport')
        self.copy_tsv_btn.clicked.connect(self._copy_rows_for_feishu)
        footer.addWidget(self.copy_tsv_btn)

        self.upload_btn = QPushButton('直传到飞书')
        self.upload_btn.setObjectName('MediaQuietAction')
        self.upload_btn.setEnabled(False)
        self.upload_btn.clicked.connect(self._start_upload)
        footer.addWidget(self.upload_btn)

        layout.addLayout(footer)

    def _apply_batch_project(self):
        value = self.batch_project.text().strip()
        for row in self.rows:
            row['project'] = value
        self._populate_table()

    def _apply_batch_person(self):
        value = self.batch_person.text().strip()
        for row in self.rows:
            row['person'] = value
        self._populate_table()

    def _populate_table(self):
        self.table.blockSignals(True)
        self.table.setRowCount(len(self.rows))
        amber_bg = QColor('#FFF6DF')
        rose_bg = QColor('#FDECEC')
        amber_fg = QColor('#8A510B')
        rose_fg = QColor('#A82424')

        for r_idx, row in enumerate(self.rows):
            chk = QTableWidgetItem()
            chk.setFlags(Qt.ItemFlag.ItemIsUserCheckable | Qt.ItemFlag.ItemIsEnabled | Qt.ItemFlag.ItemIsSelectable)
            chk.setCheckState(Qt.CheckState.Checked if row.get('selected', True) else Qt.CheckState.Unchecked)
            self.table.setItem(r_idx, 0, chk)

            files = row.get('files') or []
            att_text = f'{len(files)} 个'
            att_tip = '\n'.join(Path(f).name for f in files) if files else '无附件'

            status_parts = []
            if row.get('duplicate'):
                status_parts.append('疑似已上传')
            if not (row.get('city') or '').strip():
                status_parts.append('缺地区')
            if row.get('warnings'):
                status_parts.append('待核对')
            status_text = ' / '.join(status_parts) if status_parts else '就绪'

            if self.mode == 'media':
                cells = [
                    row.get('project', ''),
                    row.get('date', ''),
                    row.get('number', ''),
                    row.get('media', ''),
                    row.get('person', ''),
                    f"{float(row.get('amount') or 0.0):.2f}",
                    row.get('category', ''),
                    row.get('city', ''),
                    row.get('remark', ''),
                    att_text,
                    status_text,
                ]
                readonly_cols = {10, 11}
                city_col = 8
                amt_col = 6
                status_col = 11
            else:
                cells = [
                    row.get('project', ''),
                    row.get('date', ''),
                    row.get('person', ''),
                    f"{float(row.get('amount') or 0.0):.2f}",
                    row.get('category', ''),
                    row.get('city', ''),
                    att_text,
                    row.get('remark', ''),
                    status_text,
                ]
                readonly_cols = {7, 9}
                city_col = 6
                amt_col = 4
                status_col = 9

            for offset, text in enumerate(cells, 1):
                item = QTableWidgetItem(str(text))
                if offset == amt_col:
                    item.setTextAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
                if offset in readonly_cols:
                    item.setFlags(item.flags() & ~Qt.ItemFlag.ItemIsEditable)
                if row.get('duplicate'):
                    item.setBackground(rose_bg)
                    if offset == status_col:
                        item.setForeground(rose_fg)
                elif offset == city_col and not (row.get('city') or '').strip():
                    item.setBackground(amber_bg)
                    item.setToolTip('未识别出开票地区，可双击手动补充，也可留空')
                elif offset == status_col and status_text != '就绪':
                    item.setForeground(amber_fg)

                if offset == (10 if self.mode == 'media' else 7):
                    item.setToolTip(att_tip)
                elif offset == status_col:
                    tips = [row.get('duplicate_reason', ''), *(row.get('warnings') or [])]
                    tip_str = '\n'.join(t for t in tips if t)
                    if tip_str:
                        item.setToolTip(tip_str)
                self.table.setItem(r_idx, offset, item)

        self.table.blockSignals(False)
        self._update_summary()

    def _on_item_changed(self, item: QTableWidgetItem):
        r_idx = item.row()
        col = item.column()
        if not (0 <= r_idx < len(self.rows)):
            return
        row = self.rows[r_idx]
        if col == 0:
            row['selected'] = item.checkState() == Qt.CheckState.Checked
            self._update_summary()
            return

        val = item.text().strip()
        if self.mode == 'media':
            field_map = {1: 'project', 2: 'date', 3: 'number', 4: 'media', 5: 'person',
                         6: 'amount', 7: 'category', 8: 'city', 9: 'remark'}
        else:
            field_map = {1: 'project', 2: 'date', 3: 'person', 4: 'amount',
                         5: 'category', 6: 'city', 8: 'remark'}
        key = field_map.get(col)
        if not key:
            return
        if key == 'amount':
            try:
                num = round(float(val), 2)
                if num < 0:
                    raise ValueError
                row['amount'] = num
            except ValueError:
                self._populate_table()
                return
        else:
            row[key] = val
            if key == 'city':
                self._populate_table()
                return
        self._update_summary()

    def _update_summary(self):
        selected = [r for r in self.rows if r.get('selected', True)]
        total = sum(float(r.get('amount') or 0.0) for r in selected)
        att_files = {f for r in selected for f in (r.get('files') or [])}
        empty_city = sum(1 for r in selected if not (r.get('city') or '').strip())
        parts = [f'已勾选 {len(selected)}/{len(self.rows)} 条', f'合计 ¥{total:,.2f}', f'附件 {len(att_files)} 个']
        if self.duplicate_count:
            parts.append(f'已自动排除疑似重复 {self.duplicate_count} 条')
        if empty_city:
            parts.append(f'{empty_city} 条缺地区（可手动补或留空）')
        self.summary_label.setText(' · '.join(parts))

        ready = bool(self.spreadsheet_token and self.sheet_id and selected and self._upload_worker is None)
        self.upload_btn.setEnabled(ready)
        self.copy_tsv_btn.setEnabled(bool(selected and self._upload_worker is None))
        self.open_sheet_btn.setVisible(bool((self.settings.get('feishu_url') or '').strip()))

    def _start_prepare(self):
        self.upload_btn.setEnabled(False)
        self.settings = load_settings()
        auth = load_feishu_auth()
        if not is_feishu_ready(self.settings, auth):
            self.spreadsheet_token = ''
            self.sheet_id = ''
            self.target_label.setText('飞书粘贴模式（免配置、免管理员审批）')
            self._update_summary()
            return

        self.target_label.setText('正在连接飞书并查重…（可直接点下方复制表格行）')
        self._prepare_worker = FeishuPrepareWorker(self.mode, self.rows, self.settings, self)
        self._prepare_worker.prepared.connect(self._on_prepared)
        self._prepare_worker.failed.connect(self._on_prepare_failed)
        self._prepare_worker.start()

    def _on_prepared(self, info: dict):
        self._prepare_worker = None
        self.spreadsheet_token = info['spreadsheet_token']
        self.sheet_id = info['sheet_id']
        self.sheet_name = info['sheet_name']
        self.duplicate_count = info['duplicate_count']
        self.rows = info['rows']

        # 个人报销：如果人员为空，自动带入飞书登录姓名；如项目为空，带入上次项目名
        if self.mode == 'personal':
            user_name = info.get('user_name', '')
            if user_name and not self.batch_person.text().strip():
                self.batch_person.setText(user_name)
            last_proj = self.settings.get('last_personal_project', '')
            for row in self.rows:
                if not row.get('person') and self.batch_person.text().strip():
                    row['person'] = self.batch_person.text().strip()
                if not row.get('project') and last_proj:
                    row['project'] = last_proj

        title = info.get('spreadsheet_title') or '飞书报销表'
        if info.get('auth_mode') == 'bot':
            user_tag = '（机器人免登录模式）'
        elif info.get('user_name'):
            user_tag = f"（当前登录：{info['user_name']}）"
        else:
            user_tag = ''
        self.target_label.setText(f"目标：{title} / {self.sheet_name}{user_tag}")
        self._populate_table()

    def _on_prepare_failed(self, error: str):
        self._prepare_worker = None
        self.spreadsheet_token = ''
        self.sheet_id = ''
        self.target_label.setText('飞书直传暂不可用，可直接使用「复制表格行」粘贴')
        self.hint_label.setText(f'直传连接提示：{error}（不影响直接复制表格行粘贴到飞书）')
        self._update_summary()

    def _copy_rows_for_feishu(self):
        tsv, count = format_rows_as_tsv(self.mode, self.rows)
        if not count:
            QMessageBox.information(self, '提示', '请至少勾选一条报销记录。')
            return
        if self.mode == 'personal' and hasattr(self, 'batch_project'):
            proj = self.batch_project.text().strip()
            if proj:
                cfg = load_settings()
                cfg['last_personal_project'] = proj
                save_settings(cfg)
        QApplication.clipboard().setText(tsv)
        paste_col = 'C 列（项目）' if self.mode == 'media' else 'A 列（项目）'
        att_col = 'L 列（发票文件或截图）' if self.mode == 'media' else 'H 列（发票文件或截图）'
        self.hint_label.setText(
            f'已复制 {count} 行到剪贴板！请切到飞书表格表尾的 {paste_col} 按 Cmd+V 粘贴，再将对应原票拖入 {att_col}。'
        )
        self.hint_label.setStyleSheet('font-size: 12px; color: #0E7477; font-weight: 600;')

    def _reveal_selected_pdf(self):
        r_idx = self.table.currentRow()
        if r_idx < 0 and self.rows:
            r_idx = 0
        if 0 <= r_idx < len(self.rows):
            files = self.rows[r_idx].get('files') or []
            if files:
                target = Path(files[0])
                if sys.platform == 'darwin' and target.exists():
                    subprocess.Popen(['open', '-R', str(target)])
                else:
                    QDesktopServices.openUrl(QUrl.fromLocalFile(str(target.parent)))

    def _open_feishu_settings(self):
        from gui.settings_dialog import SettingsDialog
        dlg = SettingsDialog(self, initial_tab=1)
        if dlg.exec() == dlg.DialogCode.Accepted:
            self._start_prepare()

    def _start_upload(self):
        if self._upload_worker is not None:
            return
        selected = [r for r in self.rows if r.get('selected', True)]
        if not selected:
            QMessageBox.information(self, '提示', '请至少勾选一条报销记录。')
            return

        if self.mode == 'personal':
            missing_person = [i + 1 for i, r in enumerate(selected) if not (r.get('person') or '').strip()]
            if missing_person:
                QMessageBox.warning(self, '缺少报销人', '请先填写「报销人」后再上传。')
                return

        self.upload_btn.setEnabled(False)
        self.upload_btn.setText('上传中…')
        self.cancel_btn.setEnabled(False)
        self.table.setEnabled(False)
        self.progress_bar.setRange(0, 100)
        self.progress_bar.setValue(0)
        self.progress_bar.setFormat('准备上传…')
        self.progress_bar.show()

        self._upload_worker = FeishuUploadWorker(
            self.mode, self.rows, self.spreadsheet_token, self.sheet_id, self.settings, self,
        )
        self._upload_worker.progress.connect(self._on_upload_progress)
        self._upload_worker.succeeded.connect(self._on_upload_succeeded)
        self._upload_worker.failed.connect(self._on_upload_failed)
        self._upload_worker.start()

    def _on_upload_progress(self, current: int, total: int, message: str):
        self.progress_bar.setRange(0, max(1, total))
        self.progress_bar.setValue(current)
        self.progress_bar.setFormat(message)

    def _on_upload_succeeded(self, res: dict):
        self._upload_worker = None
        # 记住个人报销最近填写的项目名
        if self.mode == 'personal' and hasattr(self, 'batch_project'):
            proj = self.batch_project.text().strip()
            if proj:
                cfg = load_settings()
                cfg['last_personal_project'] = proj
                save_settings(cfg)

        verify_text = '回读核验一致' if res.get('verified') else '已写入（请人工核对）'
        summary_lines = [
            f"工作表：{self.sheet_name}",
            f"写入位置：第 {res['start_row']}–{res['end_row']} 行（共 {res['uploaded_rows']} 条）",
            f"合计金额：¥{res['total_amount']:,.2f}",
            f"上传附件：{res['attachment_count']} 个文件 · {verify_text}",
        ]
        result_dlg = ScrollableResultDialog(
            title='已同步到飞书表格',
            summary='\n'.join(summary_lines),
            details=res.get('warnings') or [],
            details_label='补充提醒：',
            buttons=(('打开飞书表格', 'open_feishu', False), ('完成', 'ok', True)),
            parent=self,
        )
        result_dlg.exec()
        if result_dlg.choice == 'open_feishu':
            self._open_feishu_url()
        self.accept()

    def _on_upload_failed(self, error: str):
        self._upload_worker = None
        self.progress_bar.hide()
        self.table.setEnabled(True)
        self.cancel_btn.setEnabled(True)
        self.upload_btn.setText('确认上传到飞书')
        self._update_summary()
        QMessageBox.critical(self, '同步飞书失败', error)

    def _open_selected_pdf(self):
        r_idx = self.table.currentRow()
        if 0 <= r_idx < len(self.rows):
            files = self.rows[r_idx].get('files') or []
            if files:
                QDesktopServices.openUrl(QUrl.fromLocalFile(files[0]))

    def _open_feishu_url(self):
        url = (self.settings.get('feishu_url') or '').strip()
        if url:
            QDesktopServices.openUrl(QUrl(url))

    def closeEvent(self, event):
        if self._upload_worker is not None and self._upload_worker.isRunning():
            event.ignore()
            return
        super().closeEvent(event)
