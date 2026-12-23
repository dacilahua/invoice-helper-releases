import tempfile
import unittest
from pathlib import Path

import pypdfium2 as pdfium

from core.print_export import generate_print_bundle, pair_didi_documents, is_print_output, _append_pdf


class PrintExportTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)

    def pdf(self, name, pages=1, color=(0, 0, 0)):
        path = self.root / name
        with pdfium.PdfDocument.new() as document:
            for _ in range(pages):
                page = document.new_page(600, 400)
                raw = pdfium.raw.FPDFPageObj_CreateNewRect(100, 100, 200, 200)
                pdfium.raw.FPDFPageObj_SetFillColor(raw, *color, 255)
                pdfium.raw.FPDFPath_SetDrawMode(raw, 1, 0)
                page.insert_obj(pdfium.PdfObject(raw, pdf=document))
                page.gen_content()
                page.close()
            document.save(str(path))
        return str(path)

    def test_duplex_padding_and_excludes_auxiliary_material(self):
        ordinary = self.pdf('普通发票.pdf', color=(255, 0, 0))
        invoice_a = self.pdf('滴滴电子发票A.pdf')
        invoice_b = self.pdf('滴滴电子发票B.pdf')
        trip_a = self.pdf('滴滴行程单A.pdf', pages=2)
        trip_b = self.pdf('滴滴行程单B.pdf')
        data = {'projects': [
            {'name': '甲', 'traffic_invoices': [
                {'source_pdf': invoice_a, 'trip_pdf': trip_a, 'project_name': '甲'},
                {'source_pdf': invoice_b, 'trip_pdf': trip_b, 'project_name': '甲'}],
             'meal_invoices': [], 'expense_invoices': [
                 {'source_pdf': ordinary, 'expense_type': '客户招待', 'project_name': '甲',
                  'attachments': ['不存在的水单.jpg', '不存在的支付截图.pdf']}]},
            {'name': '乙', 'traffic_invoices': [], 'meal_invoices': [], 'expense_invoices': []}]}
        result = generate_print_bundle(data, self.root / '报销.xlsx')
        self.assertEqual(result['warnings'], [])
        self.assertEqual([j['pages'] for j in result['jobs']], [1, 6])
        entries = result['jobs'][1]['entries']
        self.assertEqual([e['pages'] for e in entries], [[1, 4], [5, 6]])
        self.assertEqual([e['trip_start'] for e in entries], [2, 6])
        folder = Path(result['folder'])
        self.assertTrue(is_print_output(folder))
        with pdfium.PdfDocument(str(folder / result['jobs'][1]['file'])) as doc:
            for index in range(len(doc)):
                page = doc[index]
                self.assertEqual(page.get_width(), 600)
                self.assertEqual(page.get_height(), 400)
                pixels = page.render(scale=0.2).to_pil().convert('RGB')
                extrema = pixels.getextrema()
                self.assertEqual(all(lo == 255 for lo, hi in extrema), index == 3)
                page.close()
        repeated = generate_print_bundle(data, self.root / '报销.xlsx')
        self.assertNotEqual(result['folder'], repeated['folder'])

    def test_merge_preserves_page_boxes_rotation_and_rendering(self):
        original = self.pdf('原始横向.pdf')
        cropped = self.root / '带裁切和旋转.pdf'
        with pdfium.PdfDocument(original) as doc:
            page = doc[0]
            page.set_cropbox(50, 50, 550, 350)
            page.set_rotation(90)
            page.close()
            doc.save(str(cropped))
        merged = self.root / '合并.pdf'
        with pdfium.PdfDocument.new() as doc:
            self.assertEqual(_append_pdf(doc, original), 1)
            self.assertEqual(_append_pdf(doc, cropped), 1)
            doc.save(str(merged))
        with pdfium.PdfDocument(str(merged)) as result:
            for index, path in enumerate((original, cropped)):
                with pdfium.PdfDocument(str(path)) as source:
                    before, after = source[0], result[index]
                    self.assertEqual(before.get_size(), after.get_size())
                    self.assertEqual(before.get_mediabox(), after.get_mediabox())
                    self.assertEqual(before.get_cropbox(), after.get_cropbox())
                    self.assertEqual(before.get_rotation(), after.get_rotation())
                    self.assertEqual(before.render().to_pil().tobytes(),
                                     after.render().to_pil().tobytes())
                    self.assertEqual([o.type for o in before.get_objects()],
                                     [o.type for o in after.get_objects()])
                    before.close()
                    after.close()

    def test_pair_by_suffix_then_unique_amount(self):
        invoices = [{'source_pdf': '滴滴电子发票A.pdf', 'amount': 10},
                    {'source_pdf': '一张发票.pdf', 'amount': 20}]
        trips = [{'source_pdf': '滴滴行程报销单A.pdf', 'total_amount': 10},
                 {'source_pdf': '另外一张行程单.pdf', 'total_amount': 20}]
        pairs, unused = pair_didi_documents(invoices, trips)
        self.assertEqual([p['trip_pdf'] for p in pairs], [t['source_pdf'] for t in trips])
        self.assertEqual(unused, [])

    def test_ambiguous_or_mismatched_pairs_do_not_guess(self):
        invoices = [{'source_pdf': '滴滴发票A.pdf', 'amount': 10}]
        trips = [{'source_pdf': '滴滴行程单A.pdf', 'total_amount': 20}]
        pairs, _ = pair_didi_documents(invoices, trips)
        self.assertIsNone(pairs[0]['trip_pdf'])
        self.assertIn('金额不一致', pairs[0]['print_warning'])
        trips = [{'source_pdf': '第一份行程单.pdf', 'total_amount': 10},
                 {'source_pdf': '第二份行程单.pdf', 'total_amount': 10}]
        pairs, _ = pair_didi_documents(invoices, trips)
        self.assertIsNone(pairs[0]['trip_pdf'])
        data = {'project_name': '甲', 'traffic_invoices': pairs}
        result = generate_print_bundle(data, self.root / '待核对.xlsx')
        self.assertEqual(result['jobs'], [])
        self.assertIn('滴滴双面 PDF 未生成', result['warnings'][0])

    def test_corrupt_source_is_reported_without_partial_job(self):
        broken = self.root / '损坏发票.pdf'
        broken.write_bytes(b'not a PDF')
        data = {'meal_invoices': [{'source_pdf': str(broken)}]}
        result = generate_print_bundle(data, self.root / '损坏.xlsx')
        self.assertEqual(result['jobs'], [])
        self.assertTrue(result['warnings'])


if __name__ == '__main__':
    unittest.main()
