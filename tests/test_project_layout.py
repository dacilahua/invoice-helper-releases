import tempfile
import unittest
from datetime import date
from pathlib import Path
from unittest.mock import patch

from openpyxl import Workbook
from core import excel_generator


class ProjectLayoutTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name) / '报销'
        self.root.mkdir()

    def file(self, relative):
        path = self.root / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.touch()

    def scan(self):
        didi = {
            'trips': [], 'invoices': [{'number': '123456', 'date': '2026-10-24',
                                       'amount': 100, 'raw_text': ''}],
            'date_range': (date(2026, 10, 20), date(2026, 10, 24)),
            'cities': [], 'office_cities': [], 'total_amount': 100,
        }
        with patch.object(excel_generator, 'aggregate_event_didi', return_value=didi), \
             patch.object(excel_generator, 'pdf_to_text', return_value=''), \
             patch.object(excel_generator, 'extract_invoice_fields', return_value={
                 'number': '654321', 'date': '2026-10-24', 'amount': 50,
             }):
            return excel_generator._collect_travel_invoices(self.root)

    def test_sibling_categories_are_one_project(self):
        self.file('滴滴/滴滴电子发票.pdf')
        self.file('餐补/餐票.pdf')
        self.file('招待/客户晚餐-发票.pdf')
        data = self.scan()
        self.assertEqual([p['name'] for p in data['projects']], ['报销'])
        project = data['projects'][0]
        self.assertEqual((len(project['traffic_invoices']), len(project['meal_invoices']),
                          len(project['expense_invoices'])), (1, 1, 1))
        self.assertEqual(project['meal_allowance'], 320)

    def test_top_level_projects_stay_separate(self):
        self.file('预售/滴滴/滴滴电子发票.pdf')
        self.file('预售/招待/客户午餐-发票.pdf')
        self.file('车展/顺丰电子发票.pdf')
        projects = {p['name']: p for p in self.scan()['projects']}
        self.assertEqual(set(projects), {'预售', '车展'})
        self.assertEqual(len(projects['预售']['traffic_invoices']), 1)
        self.assertEqual(len(projects['预售']['expense_invoices']), 1)
        self.assertEqual(projects['车展']['expense_invoices'][0]['expense_type'], '快递')
        self.assertIsNone(projects['车展']['meal_allowance'])

    def test_root_category_and_named_project_are_separate(self):
        self.file('滴滴/滴滴电子发票.pdf')
        self.file('招待/客户晚餐-发票.pdf')
        self.file('项目A/招待/客户午餐-发票.pdf')
        projects = {p['name']: p for p in self.scan()['projects']}
        self.assertEqual(set(projects), {'报销', '项目A'})
        self.assertEqual(len(projects['报销']['expense_invoices']), 1)
        self.assertEqual(len(projects['项目A']['expense_invoices']), 1)

    def test_invoice_dates_include_day_suffix(self):
        self.file('滴滴/滴滴电子发票.pdf')
        self.file('招待/客户晚餐-发票.pdf')
        workbook = Workbook()
        excel_generator._build_sheet2_expense(workbook, self.scan())
        sheet = workbook['费用报销明细表']
        dates = [sheet.cell(row, 3).value for row in range(5, sheet.max_row + 1)]
        self.assertEqual(dates.count('10月24日'), 2)

    def test_generated_print_folders_are_not_scanned(self):
        self.file('滴滴/滴滴电子发票.pdf')
        self.file('报销_打印文件/.invoice-helper-print')
        self.file('报销_打印文件/滴滴/滴滴电子发票.pdf')
        self.file('报销_打印文件/餐补/餐票.pdf')
        self.file('报销_打印文件/普通发票.pdf')
        data = self.scan()
        self.assertEqual([p['name'] for p in data['projects']], ['报销'])
        self.assertEqual(len(data['traffic_invoices']), 1)
        self.assertEqual(data['meal_invoices'], [])
        self.assertEqual(data['entertainment_invoices'], [])


if __name__ == '__main__':
    unittest.main()
