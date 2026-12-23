import os
import tempfile
import unittest
from datetime import date
from pathlib import Path
from unittest.mock import patch

from openpyxl import Workbook, load_workbook

from core import didi_parser, excel_generator, ocr_engine, pdf_utils, settings


class CoreParsingAndSettingsTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        os.environ['INVOICE_HELPER_SETTINGS_PATH'] = str(self.root / 'settings.json')
        self.addCleanup(lambda: os.environ.pop('INVOICE_HELPER_SETTINGS_PATH', None))

    def test_xiaoxie_window_takes_precedence_and_supports_thousands_separator(self):
        text = (
            '电子发票（增值税专用发票）\n'
            '发票号码：25117000000000012345\n'
            '开票日期：2026年08月09日\n'
            '明细参考预算：¥99,999.00\n'
            '价税合计（大写）壹仟贰佰叁拾肆元伍角陆分\n'
            '（小写）\n'
            '金额 ¥1,164.68\n'
            '税额 ¥69.88\n'
            '合计 ¥1,234.56\n'
        )
        fields = pdf_utils.extract_invoice_fields(text)
        self.assertEqual(fields['number'], '012345')
        self.assertEqual(fields['date'], '2026-08-09')
        self.assertEqual(fields['amount'], 1234.56)
        self.assertEqual(fields['invoice_type'], '专票')

    def test_macos_version_tuple_comparison(self):
        with patch('core.ocr_engine.platform.system', return_value='Darwin'), \
             patch('core.ocr_engine.platform.mac_ver', return_value=('10.9.5', ('', '', ''), 'x86_64')):
            self.assertFalse(ocr_engine._macos_version_at_least(10, 15))
        with patch('core.ocr_engine.platform.system', return_value='Darwin'), \
             patch('core.ocr_engine.platform.mac_ver', return_value=('14.6.1', ('', '', ''), 'arm64')):
            self.assertTrue(ocr_engine._macos_version_at_least(10, 15))

    def test_settings_roundtrip_and_bounds(self):
        saved = settings.save_settings({
            'reporter': '李明',
            'office_city': '上海',
            'meal_allowance_per_day': 100,
            'finance_contact': '财务组',
            'special_note': '需备注项目号',
            'media_contact': '王媒介',
            'media_standard': '实报实销',
        })
        loaded = settings.load_settings()
        self.assertEqual(saved, loaded)
        self.assertEqual(loaded['office_city'], '上海')
        self.assertEqual(loaded['meal_allowance_per_day'], 100.0)

        # 非法餐补回退默认值
        bad = settings.normalize_settings({'meal_allowance_per_day': -50})
        self.assertEqual(bad['meal_allowance_per_day'], 80.0)

    def test_didi_city_amount_split_and_office_city(self):
        didi_dir = self.root / '滴滴'
        didi_dir.mkdir()
        trip_a = didi_dir / '滴滴行程单1.pdf'
        trip_b = didi_dir / '滴滴行程单2.pdf'
        trip_a.touch()
        trip_b.touch()

        def fake_parse(path):
            if path.endswith('1.pdf'):
                return {
                    'date_range': (date(2026, 8, 1), date(2026, 8, 2)),
                    'apply_date': date(2026, 8, 3),
                    'trip_count': 2,
                    'total_amount': 100.0,
                    'cities': {'上海', '合肥'},
                }
            return {
                'date_range': (date(2026, 8, 2), date(2026, 8, 3)),
                'apply_date': date(2026, 8, 3),
                'trip_count': 2,
                'total_amount': 80.0,
                'cities': {'合肥'},
            }

        with patch.object(didi_parser, 'parse_didi_trip', side_effect=fake_parse):
            result = didi_parser.aggregate_event_didi(str(didi_dir), office_city='上海')
        # 合肥: 50 + 80 = 130 > 上海: 50，主出差城市排第一，且识别上海为办公地
        self.assertEqual(result['cities'][0], '合肥')
        self.assertEqual(result['office_cities'], ['上海'])

    def test_multiple_invoices_same_group_not_overwritten_and_excel_formats(self):
        proj = self.root / '测试报销'
        ent = proj / '客户招待'
        ent.mkdir(parents=True)
        (ent / '1-发票1.pdf').touch()
        (ent / '1-发票2.pdf').touch()

        with patch.object(excel_generator, '_extract_pdf_invoice', side_effect=[
            {'number': '001234', 'date': '2026-08-01', 'amount': 120.5, 'invoice_type': '专票'},
            {'number': '005678', 'date': '2026-08-02', 'amount': 88.0, 'invoice_type': '普票'},
        ]):
            cfg = settings.save_settings({
                'reporter': '张测试',
                'office_city': '上海',
                'meal_allowance_per_day': 100.0,
                'finance_contact': '',
                'special_note': '',
            })
            data = excel_generator._collect_travel_invoices(proj, settings=cfg)

        self.assertEqual(len(data['entertainment_invoices']), 2)
        out = self.root / 'out.xlsx'
        excel_generator.generate_travel_excel(str(proj), str(out), data=data, settings=cfg)

        wb = load_workbook(out)
        self.addCleanup(wb.close)
        # Sheet 1 不应包含硬编码的内部客户/人名
        s1_values = [cell.value for row in wb['财务辅助表使用说明'].iter_rows() for cell in row if cell.value]
        self.assertFalse(any('奥迪' in str(v) or '汪玉敏' in str(v) for v in s1_values))

        # Sheet 2 验证专票、前导零文本格式、报销人、公式
        s2 = wb['费用报销明细表']
        inv_rows = [r for r in range(5, s2.max_row + 1) if s2.cell(r, 4).value in ('001234', '005678')]
        self.assertEqual(len(inv_rows), 2)
        first_row = inv_rows[0]
        self.assertEqual(s2.cell(first_row, 4).number_format, '@')
        self.assertEqual(s2.cell(first_row, 5).value, '专票')
        self.assertEqual(s2.cell(5, 12).value, '张测试')

    def test_empty_sheet2_sum_formula_is_valid(self):
        wb = Workbook()
        wb.remove(wb.active)
        empty_data = {
            'project_name': '空项目', 'source_dir': str(self.root),
            'cities': [], 'date_range': None, 'days': 0, 'projects': [],
            'traffic_invoices': [], 'meal_invoices': [], 'entertainment_invoices': [],
        }
        excel_generator._build_sheet2_expense(wb, empty_data)
        s2 = wb['费用报销明细表']
        # 不应出现 =SUM(G5:G4)
        for row in s2.iter_rows(values_only=True):
            for val in row:
                if isinstance(val, str):
                    self.assertNotIn('G5:G4', val)

    def test_payment_amount_extraction_prefers_actual_paid_over_discount_and_original(self):
        sample_wechat = (
            '订单金额 ¥360.00\n'
            '立减优惠 -¥40.00\n'
            '实付金额：¥320.00\n'
            '支付成功\n'
        )
        self.assertEqual(excel_generator._extract_payment_amount_from_text(sample_wechat), 320.0)

        sample_deduct = (
            '微信支付\n'
            '某餐厅\n'
            '-1,288.50\n'
            '支付成功\n'
            '优惠金额 100.00\n'
        )
        self.assertEqual(excel_generator._extract_payment_amount_from_text(sample_deduct), 1288.5)
        self.assertIsNone(excel_generator._extract_payment_amount_from_text('没有金额的截图'))

    def test_traffic_description_prefers_paired_trip_city_and_ignores_buyer_office_city(self):
        didi_dir = self.root / '12月报销' / '滴滴'
        didi_dir.mkdir(parents=True)
        (didi_dir / '滴滴电子发票(1).pdf').touch()
        (didi_dir / '滴滴出行行程报销单(1).pdf').touch()
        (didi_dir / '滴滴电子发票B.pdf').touch()
        (didi_dir / '滴滴出行行程报销单B.pdf').touch()
        (didi_dir / '滴滴电子发票A.pdf').touch()
        (didi_dir / '滴滴出行行程报销单A.pdf').touch()

        trip_texts = {
            '滴滴出行行程报销单(1).pdf': (
                '· 申请日期：2026-12-01 · 行程起止日期：2026-11-27 至 2026-11-27\n'
                '· 共1笔行程， 合计147.60元\n'
                '1 甄选快车 11-27 22:59\n'
                '周五 常州市 奔牛机场|奔牛机场 天宁区|常州舜杰明都大酒店 46.6 147.60\n'
            ),
            '滴滴出行行程报销单B.pdf': (
                '· 申请日期：2026-12-22 · 行程起止日期：2026-12-18 至 2026-12-18\n'
                '· 共1笔行程， 合计42.84元\n'
                '1 甄选快车 12-18 10:52\n'
                '周五 长春市 新春|宝迪克商务广场 解放大路|长春凯悦酒店 3.0 42.84\n'
            ),
            '滴滴出行行程报销单A.pdf': (
                '· 申请日期：2026-12-22 · 行程起止日期：2026-12-11 至 2026-12-11\n'
                '· 共1笔行程， 合计30.90元\n'
                '1 滴滴轻享 12-11 18:36\n'
                '周五 北京市 北京南站-P4停车场-网约车候车区 朝阳区|康营家园 12.7 30.90\n'
            ),
        }
        invoice_texts = {
            '滴滴电子发票(1).pdf': (
                '发票号码: 26117000000000349896\n开票日期: 2026年12月01日\n'
                '名称：北京示例营销科技有限公司\n名称：滴滴出行科技有限公司\n价税合计（小写）¥147.60\n'
            ),
            '滴滴电子发票B.pdf': (
                '发票号码: 26227000000143805706\n开票日期: 2026年12月22日\n'
                '名称：北京示例营销科技有限公司\n名称：吉林滴滴畅行科技有限公司\n价税合计（小写）¥42.84\n'
            ),
            '滴滴电子发票A.pdf': (
                '发票号码: 26117000002057953336\n开票日期: 2026年12月22日\n'
                '名称：北京示例营销科技有限公司\n名称：北京滴滴出行科技有限公司\n价税合计（小写）¥30.90\n'
            ),
        }

        def fake_text(path):
            name = Path(path).name
            return trip_texts.get(name) or invoice_texts.get(name, '')

        with patch.object(didi_parser, '_extract_text', side_effect=fake_text), \
             patch.object(didi_parser, '_extract_tables', return_value=[]):
            data = excel_generator._collect_travel_invoices(
                self.root / '12月报销',
                settings={'office_city': '北京', 'meal_allowance_per_day': 80.0},
            )

        desc_by_num = {inv['number']: inv['description'] for inv in data['traffic_invoices']}
        self.assertEqual(desc_by_num['349896'], '12月报销｜常州市内通行')
        self.assertEqual(desc_by_num['805706'], '12月报销｜长春市内通行')
        self.assertEqual(desc_by_num['953336'], '12月报销｜北京市内通行')

        # Unpaired invoice fallback must ignore buyer company city (`北京示例...`).
        unpaired = {
            'raw_text': '名称：北京示例营销科技有限公司\n名称：滴滴出行科技有限公司\n',
        }
        self.assertEqual(
            excel_generator._build_traffic_desc(unpaired, ['常州'], office_city='北京'),
            '市内通行',
        )

    def test_segmented_out_of_town_meal_allowance_excludes_intermediate_office_stays(self):
        didi_dir = self.root / '12月报销' / '滴滴'
        didi_dir.mkdir(parents=True)
        for name in (
            '滴滴出行行程报销单(1).pdf', '滴滴电子发票(1).pdf',
            '滴滴出行行程报销单A.pdf', '滴滴电子发票A.pdf',
            '滴滴出行行程报销单B.pdf', '滴滴电子发票B.pdf',
            '滴滴出行行程报销单C.pdf', '滴滴电子发票C.pdf',
        ):
            (didi_dir / name).touch()

        trip_texts = {
            '滴滴出行行程报销单(1).pdf': (
                '· 申请日期：2026-12-01 · 行程起止日期：2026-11-25 至 2026-11-27\n'
                '· 共2笔行程， 合计475.28元\n'
                '1 滴滴轻享 11-25 16:10\n'
                '周三 广州市 白云机场|白云机场 天河区|梵源酒店 35.5 327.68\n'
                '2 甄选快车 11-27 22:59\n'
                '周五 常州市 奔牛机场|奔牛机场 天宁区|常州舜杰明都大酒店 46.6 147.60\n'
            ),
            '滴滴出行行程报销单A.pdf': (
                '· 申请日期：2026-12-22 · 行程起止日期：2026-12-07 至 2026-12-17\n'
                '· 共3笔行程， 合计299.30元\n'
                '1 滴滴轻享 12-07 14:17\n'
                '周一 北京市 顺白路|康营家园 丰台区|北京南站-西进站口 33.5 88.80\n'
                '2 滴滴轻享 12-11 18:36\n'
                '周五 北京市 北京南站-P4停车场-网约车候车区 朝阳区|康营家园 35.8 153.00\n'
                '3 滴滴轻享 12-17 09:32\n'
                '周四 北京市 顺白路|康营家园 姚家园|北京朝阳站-北进站口 16.2 57.50\n'
            ),
            '滴滴出行行程报销单C.pdf': (
                '· 申请日期：2026-12-22 · 行程起止日期：2026-12-07 至 2026-12-09\n'
                '· 共2笔行程， 合计70.80元\n'
                '1 滴滴特快 12-07 20:02\n'
                '周一 合肥市 高铁路|合肥南站 包河区|艺龙酒店 9.8 21.90\n'
                '2 快车 12-09 09:39\n'
                '周三 合肥市 杭州路|艺龙酒店 包河区|工厂 6.2 48.90\n'
            ),
            '滴滴出行行程报销单B.pdf': (
                '· 申请日期：2026-12-22 · 行程起止日期：2026-12-18 至 2026-12-18\n'
                '· 共1笔行程， 合计42.84元\n'
                '1 甄选快车 12-18 16:11\n'
                '周五 长春市 解放大路|长春凯悦酒店 绿园区|长春西站 11.1 42.84\n'
            ),
        }
        invoice_texts = {
            '滴滴电子发票(1).pdf': '发票号码: 26117000000000349896\n开票日期: 2026年12月01日\n价税合计（小写）¥475.28\n',
            '滴滴电子发票A.pdf': '发票号码: 26117000002057953336\n开票日期: 2026年12月22日\n价税合计（小写）¥299.30\n',
            '滴滴电子发票C.pdf': '发票号码: 26347000000308235655\n开票日期: 2026年12月22日\n价税合计（小写）¥70.80\n',
            '滴滴电子发票B.pdf': '发票号码: 26227000000143805706\n开票日期: 2026年12月22日\n价税合计（小写）¥42.84\n',
        }

        def fake_text(path):
            name = Path(path).name
            return trip_texts.get(name) or invoice_texts.get(name, '')

        with patch.object(didi_parser, '_extract_text', side_effect=fake_text), \
             patch.object(didi_parser, '_extract_tables', return_value=[]):
            data = excel_generator._collect_travel_invoices(
                self.root / '12月报销',
                settings={'office_city': '北京', 'meal_allowance_per_day': 80.0},
            )

        project = data['projects'][0]
        self.assertEqual(
            [(s['start'], s['end'], s['days'], s['allowance_days']) for s in project['travel_segments']],
            [
                (date(2026, 11, 25), date(2026, 11, 27), 3, 2),
                (date(2026, 12, 7), date(2026, 12, 11), 5, 4),
                (date(2026, 12, 17), date(2026, 12, 18), 2, 1),
            ],
        )
        # 2 + 4 + 1 = 7 餐补天 × 80 = 560（而不是 24-1=23 天 × 80 = 1840）
        self.assertEqual(project['meal_allowance'], 560.0)
        self.assertEqual(len(data['segment_warnings']), 1)

        out = self.root / 'out_12.xlsx'
        excel_generator.generate_travel_excel(str(self.root / '12月报销'), str(out), data=data)
        wb = load_workbook(out)
        self.addCleanup(wb.close)
        s2 = wb['费用报销明细表']
        self.assertEqual(s2['J3'].value, '11月25日-11月27日、12月7日-12月11日、12月17日-12月18日')
        meal_rows = [r for r in range(5, s2.max_row + 1) if s2.cell(r, 8).value == '餐补']
        self.assertEqual(len(meal_rows), 1)
        self.assertEqual(s2.cell(meal_rows[0], 7).value, 560.0)
        self.assertIn('出差3段（已剔除回北京时段）', s2.cell(meal_rows[0], 9).value)

        # Pure office-city local rides earn zero out-of-town meal allowance.
        local_only = [{
            'rides': [
                {'date': date(2026, 12, 12), 'time': '09:00', 'city': '北京', 'role': 'local', 'ended_at_hotel': False},
                {'date': date(2026, 12, 14), 'time': '18:00', 'city': '北京', 'role': 'local', 'ended_at_hotel': False},
            ]
        }]
        self.assertEqual(didi_parser.compute_travel_segments(local_only, office_city='北京'), [])


if __name__ == '__main__':
    unittest.main()
