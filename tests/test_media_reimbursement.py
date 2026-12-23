import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from openpyxl import Workbook, load_workbook

from core.media_reimbursement import HEADERS, scan_media, write_media_excel


class MediaReimbursementTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.folder = Path(temp.name)
        self.text = {}

    def pdf(self, filename, text):
        path = self.folder / filename
        path.touch()
        self.text[str(path)] = text

    def invoice(self, filename, number, amount, kind='普通'):
        self.pdf(filename, f'电子发票（增值税{kind}发票）\n发票号码：{number}\n'
                 f'开票日期：2026年7月25日\n价税合计：¥{amount:.2f}')

    def scan(self):
        with patch('core.media_reimbursement.pdf_to_text', side_effect=self.text.__getitem__):
            return scan_media(self.folder)

    def test_flat_scan_distinguishes_trips_and_deduplicates_full_number(self):
        self.invoice('【打车】高德打车电子发票36.11-媒体A-张三.pdf', '11111111111111045457', 36.11)
        self.invoice('【加油】200-媒体B-李四.pdf', '22222222222222045457', 200)
        self.invoice('【加油】副本-媒体B-李四.pdf', '22222222222222045457', 200)
        self.pdf('【打车】高德打车电子行程单36.11元-媒体A-张三.pdf', '高德打车电子行程单\n合计36.11')
        self.pdf('支付凭证.pdf', '付款金额 ¥200.00')
        result = self.scan()
        self.assertEqual(len(result['rows']), 2)
        self.assertEqual(len(result['warnings']), 2)
        self.assertEqual(result['unmatched_trips'], [])
        taxi = next(row for row in result['rows'] if row['category'] == '打车费')
        self.assertIn('行程单', taxi['trip_pdf'])

    def test_summary_and_finance_columns(self):
        self.invoice('【加油】发票.pdf', '11111111111111045457', 100, kind='专用')
        wb = Workbook()
        wb.active.append(['序号', '发票日期', '发票号码', '媒体名称', '姓名', '金额', '发票类别'])
        wb.active.append([1, '7月25日', '11111111111111045457', '媒体甲', '甲、乙', 90, '加油费'])
        wb.save(self.folder / '汇总.xlsx')
        rows = self.scan()['rows']
        self.assertEqual(rows[0]['media'], '媒体甲')
        self.assertEqual(rows[0]['person'], '甲、乙')
        self.assertIn('票面金额与汇总表不一致', rows[0]['issues'])
        self.assertEqual(rows[0]['actual'], 100)
        path = self.folder / '导出.xlsx'
        write_media_excel(rows, {'name': '=未执行的文字', 'contact': '联系人'}, path)
        with path.open('rb') as file:
            result = load_workbook(file)
            sheet = result.active
            self.assertEqual(tuple(c.value for c in sheet[5]), HEADERS)
            self.assertEqual(sheet['D2'].data_type, 's')
            self.assertEqual(sheet['B6'].value, '7月25日')
            self.assertEqual(sheet['C6'].value, '045457')
            self.assertEqual(sheet['D6'].value, '专票')
            self.assertEqual(sheet['I6'].value, '加油票')
            self.assertEqual(sheet['K6'].value, sheet['I6'].value)
            self.assertEqual(sheet['K6'].fill.fgColor.rgb[-6:], 'FFFF00')
            self.assertEqual(sheet['E7'].value, '=SUM(E6:E6)')
            self.assertIsNone(sheet['D8'].value)
            result.close()

    def test_didi_trip_statement_filename_people_and_folder_contact(self):
        # 模拟多媒介目录结构与多种命名格式
        sub_a = self.folder / '张三'
        sub_b = self.folder / '李四'
        sub_c = self.folder / 'abc-品牌上市专访媒体报销'
        sub_d = self.folder / '王五'
        for d in (sub_a, sub_b, sub_c, sub_d):
            d.mkdir()

        def sub_invoice(sub, name, number, amount):
            path = sub / name
            path.touch()
            self.text[str(path)] = (
                f'电子发票（增值税普通发票）\n发票号码：{number}\n'
                f'开票日期：2026年11月06日\n价税合计：¥{amount:.2f}'
            )

        def sub_trip(sub, name, amount):
            path = sub / name
            path.touch()
            self.text[str(path)] = f'滴滴出行行程报销单\n共 2 笔行程，合计 {amount:.2f} 元'

        # 1. 滴滴电子发票 vs 滴滴出行行程报销单（含“出行”二字）
        sub_invoice(sub_a, '30秒懂车-甲某-滴滴电子发票-115.4.pdf', '10000000000000000001', 115.40)
        sub_trip(sub_a, '30秒懂车-甲某-滴滴出行行程报销单-115.4.pdf', 115.40)
        # 2. 同人两单带 (1)/(2) 序号
        sub_invoice(sub_a, '示例传媒-乙某-滴滴电子发票(1).pdf', '10000000000000000002', 46.10)
        sub_trip(sub_a, '示例传媒-乙某-滴滴出行行程报销单(1).pdf', 46.10)
        sub_invoice(sub_a, '示例传媒-乙某-滴滴电子发票(2).pdf', '10000000000000000003', 43.60)
        sub_trip(sub_a, '示例传媒-乙某-滴滴出行行程报销单(2).pdf', 43.60)
        # 3. 行程单单边多出 (1) 下载副本后缀
        sub_invoice(sub_b, '示例汽车-丙某-203.1元-滴滴电子发票.pdf', '10000000000000000004', 203.10)
        sub_trip(sub_b, '示例汽车-丙某-203.1元-滴滴出行行程报销单(1).pdf', 203.10)
        # 4. 英文缩写子目录 -> ABC
        sub_invoice(sub_c, '滴滴电子发票97.1-示例车评-丁某.pdf', '10000000000000000005', 97.10)
        sub_trip(sub_c, '滴滴行程单97.1-示例车评-丁某.pdf', 97.10)
        # 5. 金额-餐费-城市 不应误识别为媒体与姓名
        sub_invoice(sub_d, '278.68元-餐费-合肥(1).pdf', '10000000000000000006', 278.68)
        # 6. 同完整发票号重复文件（只留第一份并标出冲突文件）
        sub_invoice(sub_a, '媒体甲-戊某-加油票-462.87.pdf', '10000000000000000007', 462.87)
        sub_invoice(sub_d, '媒体乙-己某-加油票-462.87.pdf', '10000000000000000007', 462.87)

        result = self.scan()
        self.assertEqual(result['unmatched_trips'], [])
        self.assertEqual(len(result['warnings']), 1)
        self.assertIn('媒体甲-戊某-加油票-462.87.pdf', result['warnings'][0])

        by_num = {row['number']: row for row in result['rows']}
        self.assertEqual((by_num['10000000000000000001']['media'], by_num['10000000000000000001']['person'],
                          by_num['10000000000000000001']['contact']), ('30秒懂车', '甲某', '张三'))
        self.assertTrue(by_num['10000000000000000001']['trip_pdf'])
        self.assertIn('(1)', by_num['10000000000000000002']['trip_pdf'])
        self.assertIn('(2)', by_num['10000000000000000003']['trip_pdf'])
        self.assertEqual((by_num['10000000000000000004']['media'], by_num['10000000000000000004']['person'],
                          by_num['10000000000000000004']['contact']), ('示例汽车', '丙某', '李四'))
        self.assertTrue(by_num['10000000000000000004']['trip_pdf'])
        self.assertEqual((by_num['10000000000000000005']['media'], by_num['10000000000000000005']['person'],
                          by_num['10000000000000000005']['contact']), ('示例车评', '丁某', 'ABC'))
        self.assertEqual((by_num['10000000000000000006']['media'], by_num['10000000000000000006']['person'],
                          by_num['10000000000000000006']['contact']), ('', '', '王五'))
        self.assertIn('媒体或出席人待补充', by_num['10000000000000000006']['issues'])
        self.assertEqual((by_num['10000000000000000007']['media'], by_num['10000000000000000007']['person']),
                         ('媒体甲', '戊某'))
