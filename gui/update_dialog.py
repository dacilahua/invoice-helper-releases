"""Version and update dialog supporting Feishu Drive (team fast lane) and GitHub fallback."""
import json
import logging
from typing import Optional

from PyQt6.QtCore import Qt, QThread, QUrl, pyqtSignal
from PyQt6.QtGui import QDesktopServices
from PyQt6.QtNetwork import QNetworkAccessManager, QNetworkReply, QNetworkRequest
from PyQt6.QtWidgets import QDialog, QHBoxLayout, QLabel, QPushButton, QVBoxLayout

from core.feishu_client import (
    get_valid_access_token,
    list_drive_folder_files,
    parse_feishu_folder_url,
)
from core.settings import load_settings
from core.updates import (
    current_arch,
    newer_feishu_release,
    newer_release,
    release_repository,
)

logger = logging.getLogger(__name__)


class FeishuUpdateWorker(QThread):
    finished_check = pyqtSignal(object)  # release dict or None
    failed = pyqtSignal(str)

    def __init__(self, current_version: str, settings: dict, parent=None):
        super().__init__(parent)
        self.current_version = current_version
        self.settings = dict(settings)

    def run(self):
        try:
            folder_url = (self.settings.get('feishu_update_folder_url') or '').strip()
            folder_token = parse_feishu_folder_url(folder_url)
            token, _ = get_valid_access_token(self.settings)
            files = list_drive_folder_files(folder_token, token)
            release = newer_feishu_release(
                files,
                self.current_version,
                arch=current_arch(),
                folder_url=folder_url,
            )
            self.finished_check.emit(release)
        except Exception as exc:
            logger.exception('Feishu update check failed')
            self.failed.emit(str(exc))


class UpdateDialog(QDialog):
    def __init__(self, version, parent=None):
        super().__init__(parent)
        self.version = version
        self.release_url: Optional[str] = None
        self.folder_url: Optional[str] = None
        self.reply = None
        self.feishu_worker: Optional[FeishuUpdateWorker] = None
        self.network = QNetworkAccessManager(self)
        self.setWindowTitle('版本与更新')
        self.setMinimumWidth(440)

        arch_label = 'Intel Mac (x86_64)' if current_arch() == 'x86_64' else 'Apple Silicon (arm64)'

        layout = QVBoxLayout(self)
        layout.setContentsMargins(24, 22, 24, 20)
        layout.setSpacing(14)

        title = QLabel('报销助手')
        title.setStyleSheet('font-size: 20px; font-weight: 700; color: #15282C;')
        layout.addWidget(title)

        self.meta_label = QLabel(f'当前版本  V{version}  ·  {arch_label}')
        self.meta_label.setObjectName('MediaMuted')
        layout.addWidget(self.meta_label)

        self.source_label = QLabel('')
        self.source_label.setObjectName('MediaMuted')
        layout.addWidget(self.source_label)

        self.status = QLabel('')
        self.status.setTextFormat(Qt.TextFormat.PlainText)
        self.status.setWordWrap(True)
        self.status.setMinimumHeight(52)
        layout.addWidget(self.status)

        buttons = QHBoxLayout()
        buttons.setSpacing(8)
        self.folder_button = QPushButton('打开安装包目录')
        self.folder_button.setObjectName('MediaQuietAction')
        self.folder_button.clicked.connect(self.open_folder)
        self.folder_button.hide()
        buttons.addWidget(self.folder_button)
        buttons.addStretch()

        close = QPushButton('关闭')
        close.setObjectName('MediaQuietAction')
        close.clicked.connect(self.close)
        self.check_button = QPushButton('检查更新')
        self.check_button.setObjectName('MediaQuietAction')
        self.check_button.clicked.connect(self.check_updates)
        self.download_button = QPushButton('前往下载新版')
        self.download_button.setObjectName('MediaExport')
        self.download_button.clicked.connect(self.open_release)
        self.download_button.hide()

        buttons.addWidget(close)
        buttons.addWidget(self.check_button)
        buttons.addWidget(self.download_button)
        layout.addLayout(buttons)

        self._refresh_source_label()

    def _use_feishu_source(self, cfg: dict) -> bool:
        return bool(
            (cfg.get('feishu_update_folder_url') or '').strip()
            and (cfg.get('feishu_app_id') or '').strip()
        )

    def _refresh_source_label(self):
        cfg = load_settings()
        if self._use_feishu_source(cfg):
            self.folder_url = cfg.get('feishu_update_folder_url', '').strip()
            self.source_label.setText('更新源：飞书云盘（国内高速直连）')
            self.folder_button.show()
        else:
            self.folder_url = None
            self.source_label.setText('更新源：GitHub Releases（可在设置 → 飞书同步配置飞书更新目录）')
            self.folder_button.hide()

    def showEvent(self, event):
        super().showEvent(event)
        self._refresh_source_label()

    def check_updates(self):
        if self.reply is not None or (self.feishu_worker is not None and self.feishu_worker.isRunning()):
            return
        self.release_url = None
        self.download_button.hide()
        cfg = load_settings()
        self._refresh_source_label()

        if self._use_feishu_source(cfg):
            self.status.setText('正在从飞书云盘检查最新版本…')
            self.check_button.setEnabled(False)
            self.feishu_worker = FeishuUpdateWorker(self.version, cfg, self)
            self.feishu_worker.finished_check.connect(self._on_feishu_checked)
            self.feishu_worker.failed.connect(self._on_feishu_failed)
            self.feishu_worker.start()
            return

        # 外部公开版回退 GitHub Releases
        try:
            repository = release_repository()
        except (OSError, ValueError):
            self.status.setText('更新地址配置不正确，请联系发布者。')
            return
        if not repository:
            self.status.setText('尚未配置更新地址，暂时无法检查更新。')
            return
        self.status.setText('正在从 GitHub 检查更新…')
        self.check_button.setEnabled(False)
        request = QNetworkRequest(QUrl(f'https://api.github.com/repos/{repository}/releases/latest'))
        request.setRawHeader(b'Accept', b'application/vnd.github+json')
        request.setRawHeader(b'User-Agent', b'InvoiceHelper')
        request.setTransferTimeout(15000)
        self.reply = self.network.get(request)
        self.reply.finished.connect(lambda: self.finish_check(repository))

    def _on_feishu_checked(self, release):
        self.feishu_worker = None
        self.check_button.setEnabled(True)
        if release:
            arch_cn = 'Intel Mac 版' if release.get('arch') == 'x86_64' else 'Apple Silicon 版'
            self.status.setText(
                f"发现新版本 V{release['version']}（已自动匹配 {arch_cn}）\n"
                f"文件：{release['name']}"
            )
            self.release_url = release['url']
            self.download_button.setText('下载新版（飞书）')
            self.download_button.show()
        else:
            self.status.setText('当前已是飞书云盘中的最新版本。')

    def _on_feishu_failed(self, error: str):
        self.feishu_worker = None
        self.check_button.setEnabled(True)
        self.status.setText(f'飞书检查更新失败：{error}\n你也可以点左侧「打开安装包目录」手动下载。')

    def finish_check(self, repository):
        reply, self.reply = self.reply, None
        self.check_button.setEnabled(True)
        try:
            code = reply.attribute(QNetworkRequest.Attribute.HttpStatusCodeAttribute)
            if code == 404:
                self.status.setText('暂未找到公开发布的正式版本。')
                return
            if code in (403, 429):
                self.status.setText('GitHub 暂时限制了查询，请稍后重试。')
                return
            if reply.error() != QNetworkReply.NetworkError.NoError:
                self.status.setText('无法连接 GitHub，请检查网络后重试。当前版本仍可正常使用。')
                return
            release = newer_release(json.loads(bytes(reply.readAll())), self.version, repository)
            if release:
                self.status.setText(f"发现新版本 V{release['version']}，可前往下载。")
                self.release_url = release['url']
                self.download_button.setText('打开下载页')
                self.download_button.show()
            else:
                self.status.setText('当前已是最新正式版本。')
        except (ValueError, TypeError):
            self.status.setText('无法读取版本信息，请稍后重试。')
        finally:
            reply.deleteLater()

    def open_release(self):
        if self.release_url and not QDesktopServices.openUrl(QUrl(self.release_url)):
            self.status.setText('无法打开浏览器，请稍后重试。')

    def open_folder(self):
        if self.folder_url and not QDesktopServices.openUrl(QUrl(self.folder_url)):
            self.status.setText('无法打开飞书安装包目录，请稍后重试。')

    def closeEvent(self, event):
        if self.reply is not None:
            self.reply.abort()
        super().closeEvent(event)
