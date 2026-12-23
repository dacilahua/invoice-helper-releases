"""Unit tests for Feishu config sharing, city inference, deduplication, and atomic sync."""
import os
import tempfile
import unittest
from datetime import date
from pathlib import Path
from unittest import mock

os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')

from core.city_extractor import extract_city_from_invoice, infer_missing_cities_from_batch
from core.feishu_client import (
    FeishuError,
    _parse_updated_row_bounds,
    find_last_non_empty_row,
    get_valid_access_token,
    is_feishu_ready,
    parse_feishu_url,
)
from core.feishu_sync import (
    build_media_feishu_rows,
    build_personal_feishu_rows,
    check_duplicates_against_sheet,
    format_rows_as_tsv,
    sync_rows_to_feishu,
)
from core.settings import (
    FEISHU_TEAM_CONFIG_PREFIX,
    export_feishu_team_config,
    parse_feishu_team_config,
)


class FeishuConfigAndUrlTests(unittest.TestCase):
    def test_team_config_roundtrip_excludes_personal_fields(self):
        code = export_feishu_team_config({
            'reporter': '张三',
            'feishu_app_id': 'cli_test123',
            'feishu_app_secret': 'sec_xyz',
            'feishu_url': 'https://example.feishu.cn/wiki/WkToken123?sheet=AbCdEf',
            'feishu_personal_sheet_id': 'AbCdEf',
            'feishu_personal_sheet_name': '员工日常报销-测试',
            'feishu_media_sheet_id': 'ZyXwVu',
            'feishu_media_sheet_name': '媒体日常报销-测试',
        })
        self.assertTrue(code.startswith(FEISHU_TEAM_CONFIG_PREFIX))
        parsed = parse_feishu_team_config(code)
        self.assertEqual(parsed['feishu_app_id'], 'cli_test123')
        self.assertEqual(parsed['feishu_media_sheet_id'], 'ZyXwVu')
        self.assertNotIn('reporter', parsed)

    def test_parse_feishu_url_variants(self):
        wiki = parse_feishu_url('https://example.feishu.cn/wiki/WkDummyToken123456?sheet=ShTab1')
        self.assertEqual(wiki, {'kind': 'wiki', 'token': 'WkDummyToken123456', 'sheet_id': 'ShTab1'})

        sheet = parse_feishu_url('https://example.feishu.cn/sheets/ShtDummyToken987654?sheet=ShTab2')
        self.assertEqual(sheet, {'kind': 'sheet', 'token': 'ShtDummyToken987654', 'sheet_id': 'ShTab2'})

        with self.assertRaises(FeishuError):
            parse_feishu_url('https://example.com/not-feishu')

    def test_parse_updated_row_bounds(self):
        self.assertEqual(_parse_updated_row_bounds('ShTab1!A199:I205'), (199, 205))
        self.assertEqual(_parse_updated_row_bounds('ShTab2!A524:M524'), (524, 524))

    def test_bot_mode_ready_and_token_without_user_login(self):
        cfg = {
            'feishu_url': 'https://example.feishu.cn/wiki/WkDummyToken123456',
            'feishu_app_id': 'cli_dummy123',
            'feishu_app_secret': 'sec_dummy456',
            'feishu_auth_mode': 'bot',
            'reporter': '王五',
        }
        self.assertTrue(is_feishu_ready(cfg, auth={}))
        self.assertFalse(is_feishu_ready({**cfg, 'feishu_auth_mode': 'user'}, auth={}))
        with mock.patch('core.feishu_client.get_tenant_access_token', return_value='t-bot-token') as m_tok:
            token, meta = get_valid_access_token(cfg)
        self.assertEqual(token, 't-bot-token')
        self.assertEqual(meta['mode'], 'bot')
        self.assertEqual(meta['user_name'], '王五')
        m_tok.assert_called_once_with('cli_dummy123', 'sec_dummy456')


class CityExtractionTests(unittest.TestCase):
    def test_seller_city_not_polluted_by_beijing_buyer(self):
        invoice_text = (
            '电子发票（普通发票）\n'
            '购买方信息 名称：北京测试营销科技有限公司\n'
            '销售方信息 名称：合肥市新站区伍记巴蜀人家餐饮店（个体工商户）\n'
            '价税合计（小写）¥346.80\n'
        )
        city, source = extract_city_from_invoice(invoice_text)
        self.assertEqual(city, '合肥')
        self.assertEqual(source, 'seller')

        # 竖排拆行“销\n售\n方”+ 两次“名称：”
        vertical_text = (
            '购\n买\n方\n名称：北京某营销有限公司\n'
            '销\n售\n方\n名称：广州天河粤菜酒家\n'
            '价税合计 ¥200.00\n'
        )
        v_city, v_source = extract_city_from_invoice(vertical_text)
        self.assertEqual(v_city, '广州')
        self.assertEqual(v_source, 'seller')

    def test_road_name_not_misread_as_city(self):
        invoice_text = (
            '销售方信息\n'
            '名称：合肥滨湖餐饮有限公司\n'
            '地址：合肥市南京路88号\n'
        )
        city, _ = extract_city_from_invoice(invoice_text)
        self.assertEqual(city, '合肥')

    def test_tax_bureau_and_municipality_code_fallback(self):
        tax_text = '国家税务总局厦门市税务局\n电子发票\n销售方信息 名称：好味小馆\n'
        city, source = extract_city_from_invoice(tax_text)
        self.assertEqual(city, '厦门')
        self.assertEqual(source, 'tax_bureau')

        muni_city, muni_src = extract_city_from_invoice('电子发票\n销售方名称：某餐饮店', invoice_number='26317000003061525149')
        self.assertEqual(muni_city, '上海')
        self.assertEqual(muni_src, 'invoice_code')

    def test_addressless_dining_inferred_from_didi_otherwise_blank(self):
        rows = [
            {'category': '餐费', 'iso_date': '2026-11-09', 'city': ''},
            {'category': '餐费', 'iso_date': '2026-11-25', 'city': ''},
        ]
        # 11-09 有合肥滴滴行程，11-25 无行程且批次含两城 -> 第一条推合肥，第二条必须留空（不填办公城）
        infer_missing_cities_from_batch(
            rows,
            didi_date_cities=[(date(2026, 11, 9), '合肥'), (date(2026, 11, 1), '广州')],
        )
        self.assertEqual(rows[0]['city'], '合肥')
        self.assertEqual(rows[1]['city'], '')


class DeduplicationAndAtomicSyncTests(unittest.TestCase):
    def test_media_duplicate_detection(self):
        rows = [
            {'number': '26112000003435594691', 'selected': True, 'duplicate': False, 'duplicate_reason': ''},
            {'number': '26999000001111410298', 'selected': True, 'duplicate': False, 'duplicate_reason': ''},
            {'number': '26999000001111999999', 'selected': True, 'duplicate': False, 'duplicate_reason': ''},
        ]
        existing = [
            ['序号', '', '项目', '发票日期', '发票号码', '媒体', '人员', '金额'],
            ['1', '', '测试项目', '8月17日', '26112000003435594691', '示例媒体A', '甲某', '240'],
            ['', '', '测试项目', '8月18日', '410298', '示例媒体B', '乙某', '99.17'],
        ]
        dup_count = check_duplicates_against_sheet('media', rows, existing)
        self.assertEqual(dup_count, 2)
        self.assertFalse(rows[0]['selected'])
        self.assertFalse(rows[1]['selected'])
        self.assertTrue(rows[2]['selected'])

    def test_personal_duplicate_detection_handles_merged_person(self):
        rows = [
            {'person': '张三', 'amount': 346.8, 'files': ['/tmp/meal_a.pdf'], 'selected': True, 'duplicate': False, 'duplicate_reason': ''},
            {'person': '张三', 'amount': 120.0, 'files': ['/tmp/new_b.pdf'], 'selected': True, 'duplicate': False, 'duplicate_reason': ''},
        ]
        existing = [
            ['项目', '日期', '人员', '金额', '发票类别', '开票地区', '发票类型', '发票文件或截图', '备注'],
            ['日常驻场', '7月1日', '张三', '424.36', '交通', '合肥', '电子', 'didi.pdf', ''],
            ['', '', '', '346.8', '餐补', '合肥', '电子', 'meal_a.pdf\nmeal_b.pdf', ''],
        ]
        dup_count = check_duplicates_against_sheet('personal', rows, existing)
        self.assertEqual(dup_count, 1)
        self.assertFalse(rows[0]['selected'])
        self.assertTrue(rows[1]['selected'])

    def test_find_last_non_empty_row_skips_merged_top_and_middle_blanks(self):
        fake_rows = [
            ['项目', '日期', '人员', '金额'],
            ['日常驻场', '7月1日', '张三', '100'],
            ['', '', '', '200'],  # 合并单元格导致的 A 列为空
            ['', '', '', ''],     # 中间空行
            ['', '', '', ''],
            ['测试项目', '12月10日', '李四', '300'],  # 第 6 行真实末尾
            ['', '', '', ''],
            ['', '', '', ''],
        ]
        with mock.patch('core.feishu_client.read_all_sheet_rows', return_value=fake_rows):
            last, total = find_last_non_empty_row('tok', 'sid', 'I', 'u-token')
        self.assertEqual((last, total), (6, 8))

    def test_sync_rows_to_feishu_atomic_and_verified(self):
        with tempfile.TemporaryDirectory() as tmp:
            p1 = Path(tmp) / 'inv1.pdf'
            p2 = Path(tmp) / 'trip1.pdf'
            p1.write_bytes(b'%PDF-1.4 fake invoice')
            p2.write_bytes(b'%PDF-1.4 fake trip')

            rows = [{
                'selected': True,
                'project': '示例项目',
                'date': '11月9日',
                'iso_date': '2026-11-09',
                'number': '26342000001234567890',
                'media': '示例媒体C',
                'person': '丙某',
                'amount': 115.4,
                'category': '打车票',
                'city': '合肥',
                'invoice_type': '电子',
                'files': [str(p1), str(p2)],
                'remark': '联系人A',
            }]

            with mock.patch('core.feishu_sync.find_last_non_empty_row', return_value=(523, 674)) as m_last, \
                 mock.patch('core.feishu_sync.upload_sheet_media') as m_up, \
                 mock.patch('core.feishu_sync.append_rows_atomic') as m_app, \
                 mock.patch('core.feishu_sync.write_cell_attachments') as m_att, \
                 mock.patch('core.feishu_sync.apply_sheet_formats') as m_fmt, \
                 mock.patch('core.feishu_sync.read_sheet_values') as m_read:
                m_up.side_effect = [
                    {'file_token': 'ft_inv', 'file_name': 'inv1.pdf', 'mime_type': 'application/pdf', 'size': 21},
                    {'file_token': 'ft_trip', 'file_name': 'trip1.pdf', 'mime_type': 'application/pdf', 'size': 18},
                ]
                m_app.return_value = {'updated_range': 'ShTab2!C524:M524', 'start_row': 524, 'end_row': 524, 'updated_rows': 1}
                m_att.return_value = 'sheet_ai'
                m_read.return_value = [['', '', '示例项目', '11月9日', '26342000001234567890', '示例媒体C', '丙某', '115.4', '打车票', '合肥', '电子', 'inv1.pdf\ntrip1.pdf', '联系人A']]

                res = sync_rows_to_feishu(
                    'media', rows, 'tok_sheet', 'ShTab2', 'u-token', throttle_sec=0,
                )

            self.assertEqual(res['uploaded_rows'], 1)
            self.assertEqual(res['start_row'], 524)
            self.assertEqual(res['attachment_count'], 2)
            self.assertTrue(res['verified'])
            self.assertEqual(m_up.call_count, 2)
            m_last.assert_called_once()
            m_app.assert_called_once()
            self.assertEqual(m_app.call_args[0][2], 'C524:M674')
            self.assertEqual(len(m_app.call_args[0][3][0]), 11)
            m_att.assert_called_once()
            m_fmt.assert_called_once()

    def test_build_rows_helpers(self):
        with tempfile.TemporaryDirectory() as tmp:
            inv_pdf = Path(tmp) / 'a.pdf'
            inv_pdf.write_bytes(b'%PDF-1.4')
            personal_data = {
                'project_name': '示例项目',
                'didi_trips': [{'date_range': (date(2026, 11, 9), date(2026, 11, 10)), 'cities': {'合肥'}, 'rides': [{'date': date(2026, 11, 9), 'city': '合肥'}]}],
                'traffic_invoices': [],
                'meal_invoices': [{'number': '123456', 'date': '2026-11-09', 'amount': 80.0, 'source_pdf': str(inv_pdf)}],
                'entertainment_invoices': [],
            }
            with mock.patch('core.feishu_sync.pdf_to_text', return_value=''):
                p_rows = build_personal_feishu_rows(personal_data, reporter='张三')
            self.assertEqual(len(p_rows), 1)
            self.assertEqual(p_rows[0]['city'], '合肥')
            self.assertEqual(p_rows[0]['date'], '11月9日')

            media_data = {
                'rows': [{
                    'number': '26342000001234567890', 'date': '2026-11-09', 'amount': 100.0,
                    'actual': 100.0, 'category': '餐费', 'media': '示例媒体', 'person': '王五',
                    'contact': 'ABC', 'source_pdf': str(inv_pdf), 'trip_pdf': None, 'issues': [],
                }]
            }
            with mock.patch('core.feishu_sync.pdf_to_text', return_value='销售方信息 名称：合肥市某饭店'):
                m_rows = build_media_feishu_rows(media_data, {'name': '示例项目', 'contact': ''})
            self.assertEqual(m_rows[0]['city'], '合肥')
            self.assertEqual(m_rows[0]['remark'], 'ABC')

    def test_format_rows_as_tsv_personal_and_media(self):
        personal_rows = [
            {
                'selected': True, 'project': '日常驻场', 'date': '11月9日', 'person': '张三',
                'amount': 147.6, 'category': '交通', 'city': '常州', 'invoice_type': '电子',
                'remark': '实报\n无误',
            },
            {'selected': False, 'project': '跳过行', 'amount': 10.0},
        ]
        tsv, count = format_rows_as_tsv('personal', personal_rows)
        self.assertEqual(count, 1)
        cols = tsv.split('\t')
        self.assertEqual(len(cols), 9)
        self.assertEqual(cols, ['日常驻场', '11月9日', '张三', '147.6', '交通', '常州', '电子', '', '实报 无误'])

        media_rows = [{
            'selected': True, 'project': '示例项目', 'date': '11月9日', 'number': '26342000001234567890',
            'media': '示例媒体', 'person': '丙某', 'amount': 115.4, 'category': '打车票',
            'city': '合肥', 'invoice_type': '电子', 'remark': '联系人A',
        }]
        m_tsv, m_count = format_rows_as_tsv('media', media_rows)
        self.assertEqual(m_count, 1)
        m_cols = m_tsv.split('\t')
        self.assertEqual(len(m_cols), 11)
        self.assertEqual(m_cols[0], '示例项目')
        self.assertEqual(m_cols[2], '26342000001234567890')
        self.assertEqual(m_cols[9], '')
        self.assertEqual(m_cols[10], '联系人A')


if __name__ == '__main__':
    unittest.main()
