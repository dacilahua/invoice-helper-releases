"""Editable preferences dialog with Personal/Media rules and Feishu sync setup."""
import logging
from typing import List, Dict, Any, Optional

from PyQt6.QtCore import QThread, QUrl, pyqtSignal
from PyQt6.QtGui import QDesktopServices
from PyQt6.QtWidgets import (
    QApplication, QComboBox, QDialog, QDoubleSpinBox, QFormLayout, QFrame,
    QHBoxLayout, QInputDialog, QLabel, QLineEdit, QMessageBox, QPushButton,
    QTabWidget, QVBoxLayout, QWidget,
)

from core.feishu_client import (
    clear_feishu_auth,
    get_valid_access_token,
    list_sheets,
    load_feishu_auth,
    resolve_spreadsheet,
)
from core.settings import (
    DEFAULT_SETTINGS,
    export_feishu_team_config,
    load_settings,
    parse_feishu_team_config,
    save_settings,
)
from gui.feishu_dialog import FeishuAuthWorker

logger = logging.getLogger(__name__)


class SheetFetchWorker(QThread):
    fetched = pyqtSignal(dict)
    failed = pyqtSignal(str)

    def __init__(self, settings: Dict[str, Any], parent=None):
        super().__init__(parent)
        self.settings = dict(settings)

    def run(self):
        try:
            token, _ = get_valid_access_token(self.settings)
            resolved = resolve_spreadsheet(self.settings.get('feishu_url', ''), token)
            sheets = list_sheets(resolved['spreadsheet_token'], token, include_hidden=False)
            self.fetched.emit({
                'title': resolved.get('title', ''),
                'url_sheet_id': resolved.get('url_sheet_id', ''),
                'sheets': sheets,
            })
        except Exception as exc:
            logger.exception('Fetch Feishu sheets failed')
            self.failed.emit(str(exc))


class SettingsDialog(QDialog):
    settings_saved = pyqtSignal(dict)

    def __init__(self, parent=None, initial_tab: int = 0):
        super().__init__(parent)
        self.setWindowTitle('报销设置')
        self.setMinimumWidth(540)
        self._auth_worker: Optional[FeishuAuthWorker] = None
        self._sheet_worker: Optional[SheetFetchWorker] = None
        self._last_auth_url = ''
        self._sheets_cache: List[Dict[str, Any]] = []
        self._build_ui()
        self._load_values(load_settings())
        self._refresh_auth_status()
        if 0 <= initial_tab < self.tabs.count():
            self.tabs.setCurrentIndex(initial_tab)

    def _build_ui(self):
        layout = QVBoxLayout(self)
        layout.setContentsMargins(20, 18, 20, 16)
        layout.setSpacing(12)

        self.tabs = QTabWidget()
        self.tabs.addTab(self._build_general_tab(), '报销规则')
        self.tabs.addTab(self._build_feishu_tab(), '飞书同步')
        layout.addWidget(self.tabs, stretch=1)

        buttons = QHBoxLayout()
        reset_btn = QPushButton('恢复默认')
        reset_btn.setObjectName('MediaQuietAction')
        reset_btn.clicked.connect(lambda: self._load_values(DEFAULT_SETTINGS))
        buttons.addWidget(reset_btn)
        buttons.addStretch()

        cancel_btn = QPushButton('取消')
        cancel_btn.setObjectName('MediaQuietAction')
        cancel_btn.clicked.connect(self.reject)
        buttons.addWidget(cancel_btn)

        save_btn = QPushButton('保存')
        save_btn.setObjectName('MediaExport')
        save_btn.setDefault(True)
        save_btn.clicked.connect(self._save)
        buttons.addWidget(save_btn)

        layout.addLayout(buttons)

    def _build_general_tab(self) -> QWidget:
        tab = QWidget()
        vbox = QVBoxLayout(tab)
        vbox.setContentsMargins(14, 14, 14, 10)
        vbox.setSpacing(12)

        hint = QLabel('以下信息仅保存在本机，导出 Excel 或同步飞书时自动带入，随时可修改。')
        hint.setWordWrap(True)
        hint.setObjectName('MediaMuted')
        vbox.addWidget(hint)

        form = QFormLayout()
        form.setSpacing(10)

        self.reporter = QLineEdit()
        self.reporter.setPlaceholderText('可选，例如：张三（留空时同步飞书自动取登录人姓名）')
        form.addRow('默认报销人', self.reporter)

        self.office_city = QLineEdit()
        self.office_city.setPlaceholderText('常驻办公城市，例如：北京（留空则不过滤）')
        form.addRow('办公城市', self.office_city)

        self.meal_rate = QDoubleSpinBox()
        self.meal_rate.setRange(0.0, 10000.0)
        self.meal_rate.setDecimals(2)
        self.meal_rate.setSingleStep(10.0)
        self.meal_rate.setSuffix(' 元/天')
        form.addRow('出差餐补标准', self.meal_rate)

        self.finance_contact = QLineEdit()
        self.finance_contact.setPlaceholderText('可选，留空则不在使用说明页显示')
        form.addRow('财务咨询联系人', self.finance_contact)

        self.special_note = QLineEdit()
        self.special_note.setPlaceholderText('可选，如特定项目的发票备注要求')
        form.addRow('票据说明备注', self.special_note)

        divider = QFrame()
        divider.setFrameShape(QFrame.Shape.HLine)
        divider.setStyleSheet('color: #d7e3e7;')
        form.addRow(divider)

        self.media_contact = QLineEdit()
        self.media_contact.setPlaceholderText('可选，媒体报销默认媒介联系人')
        form.addRow('默认媒介联系人', self.media_contact)

        self.media_standard = QLineEdit()
        self.media_standard.setPlaceholderText('可选，媒体报销默认对客结算标准')
        form.addRow('对客结算标准', self.media_standard)

        vbox.addLayout(form)
        vbox.addStretch()
        return tab

    def _build_feishu_tab(self) -> QWidget:
        tab = QWidget()
        vbox = QVBoxLayout(tab)
        vbox.setContentsMargins(14, 14, 14, 10)
        vbox.setSpacing(12)

        # 团队一键配置分享/导入条
        team_bar = QHBoxLayout()
        team_bar.setSpacing(8)
        team_hint = QLabel('全组接入：组员导入管理员分享的配置码后，在「报销规则」填自己姓名即可直接上传。')
        team_hint.setWordWrap(True)
        team_hint.setObjectName('MediaMuted')
        team_bar.addWidget(team_hint, stretch=1)

        import_btn = QPushButton('导入团队配置')
        import_btn.setObjectName('MediaQuietAction')
        import_btn.clicked.connect(self._import_team_config)
        team_bar.addWidget(import_btn)

        export_btn = QPushButton('复制配置码')
        export_btn.setObjectName('MediaQuietAction')
        export_btn.setToolTip('仅导出表格链接与应用配置，不含个人登录令牌与姓名')
        export_btn.clicked.connect(self._export_team_config)
        team_bar.addWidget(export_btn)
        vbox.addLayout(team_bar)

        form = QFormLayout()
        form.setSpacing(10)

        self.feishu_url = QLineEdit()
        self.feishu_url.setPlaceholderText('粘贴飞书表格链接（支持 /wiki/... 或 /sheets/...）')
        form.addRow('飞书表格链接', self.feishu_url)

        self.feishu_update_folder_url = QLineEdit()
        self.feishu_update_folder_url.setPlaceholderText('可选：飞书云盘安装包目录链接（/drive/folder/...），用于国内高速检查更新')
        form.addRow('飞书更新目录', self.feishu_update_folder_url)

        app_id_row = QHBoxLayout()
        app_id_row.setSpacing(6)
        self.feishu_app_id = QLineEdit()
        self.feishu_app_id.setPlaceholderText('例如：cli_xxxxxxxxxxxx')
        self.feishu_app_id.textChanged.connect(lambda _: self._refresh_auth_status())
        app_id_row.addWidget(self.feishu_app_id, stretch=1)
        self.open_console_btn = QPushButton('去飞书后台看 ↗')
        self.open_console_btn.setObjectName('MediaQuietAction')
        self.open_console_btn.setToolTip('打开飞书开放平台 → 进入应用 → 左侧「凭证与基础信息」查看 App ID 与 App Secret')
        self.open_console_btn.clicked.connect(self._open_feishu_console)
        app_id_row.addWidget(self.open_console_btn)
        form.addRow('飞书 App ID', app_id_row)

        secret_row = QHBoxLayout()
        secret_row.setSpacing(6)
        self.feishu_app_secret = QLineEdit()
        self.feishu_app_secret.setEchoMode(QLineEdit.EchoMode.Password)
        self.feishu_app_secret.setPlaceholderText('仅保存在本机，不写入公开源码')
        self.feishu_app_secret.textChanged.connect(lambda _: self._refresh_auth_status())
        secret_row.addWidget(self.feishu_app_secret, stretch=1)
        self.toggle_secret_btn = QPushButton('显示')
        self.toggle_secret_btn.setObjectName('MediaQuietAction')
        self.toggle_secret_btn.setCheckable(True)
        self.toggle_secret_btn.toggled.connect(self._toggle_secret_echo)
        secret_row.addWidget(self.toggle_secret_btn)
        form.addRow('App Secret', secret_row)

        cred_hint = QLabel('路径：飞书开放平台 → 进入自建应用 → 左侧「凭证与基础信息」（组员直接导入配置码即可，无需填写）。')
        cred_hint.setWordWrap(True)
        cred_hint.setObjectName('MediaMuted')
        form.addRow('', cred_hint)

        self.auth_mode_combo = QComboBox()
        self.auth_mode_combo.addItem('机器人免登录（推荐：全组导入即用，免超管审批）', 'bot')
        self.auth_mode_combo.addItem('个人账号登录（需应用可用范围包含该成员）', 'user')
        self.auth_mode_combo.view().setMinimumWidth(360)
        self.auth_mode_combo.currentIndexChanged.connect(lambda _: self._refresh_auth_status())
        form.addRow('接入方式', self.auth_mode_combo)

        # 登录状态行
        auth_row = QHBoxLayout()
        auth_row.setSpacing(8)
        self.auth_status_label = QLabel('未登录')
        self.auth_status_label.setObjectName('MediaMuted')
        auth_row.addWidget(self.auth_status_label, stretch=1)

        self.copy_auth_url_btn = QPushButton('复制授权链接')
        self.copy_auth_url_btn.setObjectName('MediaQuietAction')
        self.copy_auth_url_btn.clicked.connect(self._copy_auth_url)
        self.copy_auth_url_btn.hide()
        auth_row.addWidget(self.copy_auth_url_btn)

        self.login_btn = QPushButton('登录飞书')
        self.login_btn.setObjectName('MediaExport')
        self.login_btn.clicked.connect(self._start_feishu_login)
        auth_row.addWidget(self.login_btn)

        self.logout_btn = QPushButton('退出')
        self.logout_btn.setObjectName('MediaQuietAction')
        self.logout_btn.clicked.connect(self._logout_feishu)
        auth_row.addWidget(self.logout_btn)
        form.addRow('飞书账号', auth_row)

        divider = QFrame()
        divider.setFrameShape(QFrame.Shape.HLine)
        divider.setStyleSheet('color: #d7e3e7;')
        form.addRow(divider)

        # 工作表拉取与绑定
        fetch_row = QHBoxLayout()
        fetch_row.setSpacing(8)
        self.sheets_hint = QLabel('登录后点击拉取，即可选择个人/媒体对应的工作表。')
        self.sheets_hint.setObjectName('MediaMuted')
        fetch_row.addWidget(self.sheets_hint, stretch=1)
        self.fetch_sheets_btn = QPushButton('拉取工作表列表')
        self.fetch_sheets_btn.setObjectName('MediaQuietAction')
        self.fetch_sheets_btn.clicked.connect(self._fetch_sheets)
        fetch_row.addWidget(self.fetch_sheets_btn)
        form.addRow('工作表绑定', fetch_row)

        self.personal_sheet_combo = QComboBox()
        self.personal_sheet_combo.setEditable(False)
        self.personal_sheet_combo.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToContents)
        self.personal_sheet_combo.view().setMinimumWidth(360)
        form.addRow('个人报销子表', self.personal_sheet_combo)

        self.media_sheet_combo = QComboBox()
        self.media_sheet_combo.setEditable(False)
        self.media_sheet_combo.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToContents)
        self.media_sheet_combo.view().setMinimumWidth(360)
        form.addRow('媒体报销子表', self.media_sheet_combo)

        vbox.addLayout(form)
        vbox.addStretch()
        return tab

    def _open_feishu_console(self):
        app_id = self.feishu_app_id.text().strip()
        if app_id.startswith('cli_') and len(app_id) >= 12:
            url = f'https://open.feishu.cn/app/{app_id}/baseinfo'
        else:
            url = 'https://open.feishu.cn/app'
        QDesktopServices.openUrl(QUrl(url))

    def _toggle_secret_echo(self, checked: bool):
        self.feishu_app_secret.setEchoMode(
            QLineEdit.EchoMode.Normal if checked else QLineEdit.EchoMode.Password
        )
        self.toggle_secret_btn.setText('隐藏' if checked else '显示')

    def _set_combo_single(self, combo: QComboBox, sheet_id: str, sheet_name: str):
        combo.clear()
        if sheet_id:
            label = f'{sheet_name} ({sheet_id})' if sheet_name else sheet_id
            combo.addItem(label, {'sheet_id': sheet_id, 'title': sheet_name or sheet_id})
        else:
            combo.addItem('自动匹配（建议点击上方拉取列表）', {'sheet_id': '', 'title': ''})

    def _load_values(self, data: dict):
        self.reporter.setText(data.get('reporter', ''))
        self.office_city.setText(data.get('office_city', '北京'))
        self.meal_rate.setValue(float(data.get('meal_allowance_per_day', 80.0)))
        self.finance_contact.setText(data.get('finance_contact', ''))
        self.special_note.setText(data.get('special_note', ''))
        self.media_contact.setText(data.get('media_contact', ''))
        self.media_standard.setText(data.get('media_standard', ''))

        self.feishu_url.setText(data.get('feishu_url', ''))
        self.feishu_update_folder_url.setText(data.get('feishu_update_folder_url', ''))
        self.feishu_app_id.setText(data.get('feishu_app_id', ''))
        self.feishu_app_secret.setText(data.get('feishu_app_secret', ''))
        auth_mode = data.get('feishu_auth_mode', 'bot')
        idx = self.auth_mode_combo.findData(auth_mode)
        self.auth_mode_combo.setCurrentIndex(idx if idx >= 0 else 0)
        self._set_combo_single(
            self.personal_sheet_combo,
            data.get('feishu_personal_sheet_id', ''),
            data.get('feishu_personal_sheet_name', ''),
        )
        self._set_combo_single(
            self.media_sheet_combo,
            data.get('feishu_media_sheet_id', ''),
            data.get('feishu_media_sheet_name', ''),
        )

    def _collect_current_settings(self) -> Dict[str, Any]:
        p_meta = self.personal_sheet_combo.currentData() or {}
        m_meta = self.media_sheet_combo.currentData() or {}
        existing = load_settings()
        return {
            'reporter': self.reporter.text().strip(),
            'office_city': self.office_city.text().strip(),
            'meal_allowance_per_day': self.meal_rate.value(),
            'finance_contact': self.finance_contact.text().strip(),
            'special_note': self.special_note.text().strip(),
            'media_contact': self.media_contact.text().strip(),
            'media_standard': self.media_standard.text().strip(),
            'feishu_url': self.feishu_url.text().strip(),
            'feishu_update_folder_url': self.feishu_update_folder_url.text().strip(),
            'feishu_app_id': self.feishu_app_id.text().strip(),
            'feishu_app_secret': self.feishu_app_secret.text().strip(),
            'feishu_auth_mode': self.auth_mode_combo.currentData() or 'bot',
            'feishu_personal_sheet_id': p_meta.get('sheet_id', ''),
            'feishu_personal_sheet_name': p_meta.get('title', ''),
            'feishu_media_sheet_id': m_meta.get('sheet_id', ''),
            'feishu_media_sheet_name': m_meta.get('title', ''),
            'last_personal_project': existing.get('last_personal_project', ''),
        }

    def _refresh_auth_status(self):
        mode = self.auth_mode_combo.currentData() or 'bot'
        if mode == 'bot':
            self.copy_auth_url_btn.hide()
            self.login_btn.hide()
            self.logout_btn.hide()
            if self.feishu_app_id.text().strip() and self.feishu_app_secret.text().strip():
                self.auth_status_label.setText('机器人免登录已就绪（无需登录飞书，直接点下方拉取工作表即可测试）')
                self.auth_status_label.setStyleSheet('font-size: 12px; color: #0E7477; font-weight: 600;')
            else:
                self.auth_status_label.setText('请先填写 App ID / Secret，或点击上方「导入团队配置」')
                self.auth_status_label.setStyleSheet('font-size: 12px; color: #526A70;')
            return

        self.login_btn.show()
        auth = load_feishu_auth()
        if auth and auth.get('access_token'):
            name = auth.get('user_name') or '已授权飞书账号'
            self.auth_status_label.setText(f'已登录：{name}')
            self.auth_status_label.setStyleSheet('font-size: 12px; color: #0E7477; font-weight: 600;')
            self.login_btn.setText('重新登录')
            self.logout_btn.show()
        else:
            self.auth_status_label.setText('未登录（点击右侧按钮在浏览器授权一次即可）')
            self.auth_status_label.setStyleSheet('font-size: 12px; color: #526A70;')
            self.login_btn.setText('登录飞书')
            self.logout_btn.hide()

    def _start_feishu_login(self):
        if self._auth_worker is not None and self._auth_worker.isRunning():
            self._auth_worker.cancel()
            self._auth_worker.wait(500)
            self._auth_worker = None
            self.copy_auth_url_btn.hide()
            self._refresh_auth_status()
            return

        app_id = self.feishu_app_id.text().strip()
        app_secret = self.feishu_app_secret.text().strip()
        if not app_id or not app_secret:
            QMessageBox.warning(self, '缺少应用配置', '请先填写飞书 App ID 和 App Secret，或点击上方「导入团队配置」。')
            return

        self.login_btn.setText('取消授权')
        self.logout_btn.hide()
        self.auth_status_label.setText('正在获取飞书授权链接…')
        self.auth_status_label.setStyleSheet('font-size: 12px; color: #8A510B;')

        self._auth_worker = FeishuAuthWorker(app_id, app_secret, self)
        self._auth_worker.auth_url_ready.connect(self._on_auth_url_ready)
        self._auth_worker.login_succeeded.connect(self._on_login_succeeded)
        self._auth_worker.login_failed.connect(self._on_login_failed)
        self._auth_worker.start()

    def _on_auth_url_ready(self, url: str, user_code: str):
        self._last_auth_url = url
        self.copy_auth_url_btn.show()
        code_tip = f'（确认码：{user_code}）' if user_code else ''
        self.auth_status_label.setText(f'已打开浏览器，请在飞书中点「同意」{code_tip}')
        if url:
            QDesktopServices.openUrl(QUrl(url))

    def _copy_auth_url(self):
        if self._last_auth_url:
            QApplication.clipboard().setText(self._last_auth_url)
            QMessageBox.information(self, '已复制', '授权链接已复制到剪贴板，可粘贴到浏览器打开。')

    def _on_login_succeeded(self, auth: dict):
        self._auth_worker = None
        self.copy_auth_url_btn.hide()
        if auth.get('user_name') and not self.reporter.text().strip():
            self.reporter.setText(auth['user_name'])
        self._refresh_auth_status()
        # 登录成功后，如果已填表格链接，自动拉取工作表列表
        if self.feishu_url.text().strip():
            self._fetch_sheets()

    def _on_login_failed(self, error: str):
        self._auth_worker = None
        self.copy_auth_url_btn.hide()
        self._refresh_auth_status()
        QMessageBox.warning(self, '飞书登录失败', error)

    def _logout_feishu(self):
        clear_feishu_auth()
        self._refresh_auth_status()

    def _fetch_sheets(self):
        if self._sheet_worker is not None and self._sheet_worker.isRunning():
            return
        cfg = self._collect_current_settings()
        if not cfg.get('feishu_url'):
            QMessageBox.warning(self, '缺少链接', '请先粘贴飞书表格链接。')
            return
        self.fetch_sheets_btn.setEnabled(False)
        self.fetch_sheets_btn.setText('拉取中…')
        self._sheet_worker = SheetFetchWorker(cfg, self)
        self._sheet_worker.fetched.connect(self._on_sheets_fetched)
        self._sheet_worker.failed.connect(self._on_sheets_failed)
        self._sheet_worker.start()

    def _on_sheets_fetched(self, info: dict):
        self._sheet_worker = None
        self.fetch_sheets_btn.setEnabled(True)
        self.fetch_sheets_btn.setText('拉取工作表列表')
        sheets = info.get('sheets') or []
        self._sheets_cache = sheets
        if not sheets:
            QMessageBox.warning(self, '无可见工作表', '该飞书表格中未找到可见的工作表。')
            return

        cur_personal = (self.personal_sheet_combo.currentData() or {}).get('sheet_id', '')
        cur_media = (self.media_sheet_combo.currentData() or {}).get('sheet_id', '')
        url_sid = info.get('url_sheet_id', '')

        self.personal_sheet_combo.clear()
        self.media_sheet_combo.clear()
        for s in sheets:
            label = f"{s['title']} ({s['sheet_id']})"
            meta = {'sheet_id': s['sheet_id'], 'title': s['title']}
            self.personal_sheet_combo.addItem(label, meta)
            self.media_sheet_combo.addItem(label, meta)

        def _pick_index(preferred_id: str, keywords: tuple, fallback_id: str = '') -> int:
            for sid in (preferred_id, fallback_id):
                if sid:
                    for idx, s in enumerate(sheets):
                        if s['sheet_id'] == sid:
                            return idx
            for idx, s in enumerate(sheets):
                if any(kw in s['title'] for kw in keywords):
                    return idx
            return 0

        self.personal_sheet_combo.setCurrentIndex(_pick_index(cur_personal, ('员工', '个人', '日常报销'), url_sid))
        self.media_sheet_combo.setCurrentIndex(_pick_index(cur_media, ('媒体',)))
        title = info.get('title') or '飞书表格'
        self.sheets_hint.setText(f'已加载《{title}》，共 {len(sheets)} 个可见工作表。')

    def _on_sheets_failed(self, error: str):
        self._sheet_worker = None
        self.fetch_sheets_btn.setEnabled(True)
        self.fetch_sheets_btn.setText('拉取工作表列表')
        QMessageBox.warning(self, '拉取工作表失败', error)

    def _import_team_config(self):
        text, ok = QInputDialog.getMultiLineText(
            self,
            '导入团队飞书配置',
            '粘贴管理员分享的团队配置码（IHFEISHU1:...）：',
        )
        if not ok or not text.strip():
            return
        try:
            imported = parse_feishu_team_config(text)
        except ValueError as exc:
            QMessageBox.warning(self, '导入失败', str(exc))
            return
        merged = self._collect_current_settings()
        merged.update(imported)
        self._load_values(merged)
        self._refresh_auth_status()
        if merged.get('feishu_auth_mode') == 'bot':
            QMessageBox.information(
                self,
                '导入成功',
                '已导入团队飞书配置（机器人免登录模式）。\n请顺手在「报销规则」填写你的默认报销人姓名，点「保存」即可直接同步，无需登录飞书。',
            )
        else:
            QMessageBox.information(self, '导入成功', '已填入团队飞书表格与应用配置，请点击「登录飞书」完成授权并保存。')

    def _export_team_config(self):
        cfg = self._collect_current_settings()
        if not (cfg.get('feishu_app_id') or cfg.get('feishu_url')):
            QMessageBox.warning(self, '暂无可分享配置', '请先填写飞书表格链接和应用信息。')
            return
        code = export_feishu_team_config(cfg)
        QApplication.clipboard().setText(code)
        QMessageBox.information(
            self,
            '已复制团队配置码',
            '团队配置码已复制到剪贴板，可发到组内群。\n（仅含表格链接、子表绑定与应用配置，不含你的个人登录令牌与姓名）',
        )

    def _save(self):
        saved = save_settings(self._collect_current_settings())
        self.settings_saved.emit(saved)
        self.accept()

    def closeEvent(self, event):
        if self._auth_worker is not None and self._auth_worker.isRunning():
            self._auth_worker.cancel()
            self._auth_worker.wait(500)
        super().closeEvent(event)
