import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')

from PyQt6.QtCore import QEventLoop, QMimeData, QPoint, QPointF, QTimer, Qt, QUrl
from PyQt6.QtGui import QDragEnterEvent, QDropEvent
from PyQt6.QtWidgets import QApplication, QFileDialog, QMessageBox, QWidget

from gui.media_window import MediaDetailDialog, MediaWindow


def scan_result(folder):
    return {
        'rows': [dict(
            date='2026-10-21', media='测试媒体', person='测试出席人',
            category='加油费', amount=20.0, actual=20.0,
            source_pdf=str(Path(folder) / '发票.pdf'), issues=[],
        )],
        'unmatched_trips': [],
        'warnings': [],
    }


class MediaWindowTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.first = self.root / '项目一'
        self.second = self.root / '项目二'
        self.first.mkdir()
        self.second.mkdir()
        os.environ['INVOICE_HELPER_SETTINGS_PATH'] = str(self.root / 'settings.json')
        self.addCleanup(lambda: os.environ.pop('INVOICE_HELPER_SETTINGS_PATH', None))
        with patch('gui.media_window.GlassHero', self.stub_hero):
            self.page = MediaWindow()
        self.page.resize(760, 600)
        self.page.show()
        self.addCleanup(self.page.close)

    @staticmethod
    def stub_hero(idle_hint=''):
        from PyQt6.QtCore import pyqtSignal

        class Hero(QWidget):
            clicked = pyqtSignal()

            def __init__(self):
                super().__init__()
                self._mode = 'idle'
                self._amount = 0.0
                self._folder_name = ''

            def set_loading(self):
                self._mode = 'loading'

            def set_result(self, amount, folder_name, caption=''):
                self._mode = 'result'
                self._amount = amount
                self._folder_name = folder_name

            def reset_idle(self):
                self._mode = 'idle'

            def set_active(self, active):
                pass

        return Hero()

    def wait_for_scan(self):
        worker = self.page.worker
        self.assertIsNotNone(worker)
        loop = QEventLoop()
        worker.finished.connect(loop.quit)
        timer = QTimer()
        timer.setSingleShot(True)
        timer.timeout.connect(loop.quit)
        timer.start(5000)
        loop.exec()
        self.assertFalse(self.page.busy())

    def test_one_click_scan_and_new_project_after_export(self):
        with patch('gui.media_window.scan_media', side_effect=scan_result):
            self.page.start_scan(self.first)
            self.wait_for_scan()
            self.assertTrue(self.page.export.isVisible())
            self.assertTrue(self.page.export.isEnabled())
            self.assertTrue(self.page.detail_btn.isVisible())
            self.assertTrue(self.page.fee_chips['加油费'].isVisible())
            self.assertEqual(self.page.hero._amount, 20.0)

            with patch('gui.media_window.show_export_result', return_value='close'):
                self.page._run(
                    lambda: (self.first / '报销.xlsx', {'folder': str(self.first), 'jobs': []}),
                    self.page.exported,
                )
                self.wait_for_scan()
            self.assertEqual(self.page.last_export, self.first / '报销.xlsx')

            with patch.object(QFileDialog, 'getExistingDirectory', return_value=str(self.second)):
                self.page.choose_folder()
            self.wait_for_scan()

        self.assertEqual(self.page.folder, self.second)
        self.assertEqual(self.page.project['name'], '项目二')
        self.assertTrue(self.page.export.isEnabled())

    def test_detail_dialog_edit_and_cancel_dirty_drop(self):
        with patch('gui.media_window.scan_media', side_effect=scan_result):
            self.page.start_scan(self.first)
            self.wait_for_scan()
            dialog = MediaDetailDialog(self.page.data, self.page.project, self.page)
            dialog.table.item(0, 2).setText('改过的姓名')
            self.assertTrue(dialog.changed)
            self.page.dirty = True
            dialog.close()

            mime = QMimeData()
            mime.setUrls([QUrl.fromLocalFile(str(self.second))])
            for response in (QMessageBox.StandardButton.No, QMessageBox.StandardButton.Yes):
                with patch.object(QMessageBox, 'question', return_value=response):
                    args = (Qt.DropAction.CopyAction, mime, Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier)
                    enter = QDragEnterEvent(QPoint(16, 16), *args)
                    drop = QDropEvent(QPointF(16, 16), *args)
                    QApplication.sendEvent(self.page, enter)
                    self.assertTrue(enter.isAccepted())
                    QApplication.sendEvent(self.page, drop)
                    if response == QMessageBox.StandardButton.No:
                        self.assertEqual(self.page.folder, self.first)
                        self.assertEqual(self.page.data['rows'][0]['person'], '改过的姓名')
                    else:
                        self.wait_for_scan()
                        self.assertEqual(self.page.folder, self.second)

    def test_failed_read_keeps_loaded_project(self):
        with patch('gui.media_window.scan_media', side_effect=scan_result):
            self.page.start_scan(self.first)
            self.wait_for_scan()
        with patch('gui.media_window.scan_media', side_effect=OSError('无法读取')), \
                patch.object(QMessageBox, 'warning') as warning, \
                patch('gui.media_window.logger.exception'):
            self.page.start_scan(self.second)
            self.wait_for_scan()
            warning.assert_called_once()
        self.assertEqual(self.page.folder, self.first)
        self.assertEqual(self.page.data['rows'][0]['date'], '2026-10-21')
        self.assertTrue(self.page.export.isEnabled())


if __name__ == '__main__':
    unittest.main()
