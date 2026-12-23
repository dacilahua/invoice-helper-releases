"""Merge original PDF pages into separate simplex and duplex print jobs."""
import json
import re
import tempfile
import unicodedata
from collections import Counter
from pathlib import Path

import pypdfium2 as pdfium

PRINT_MARKER = '.invoice-helper-print'
A4_WIDTH = 595.2756
A4_HEIGHT = 841.8898


def is_print_output(path):
    return any((parent / PRINT_MARKER).is_file() for parent in (path, *path.parents))


def _pair_key(path):
    stem = unicodedata.normalize('NFKC', Path(path).stem).casefold()
    stem = re.sub(r'滴滴|出行|电子|普通|数电|增值税|发票|行程单|行程|报销单|报销', '', stem)
    return re.sub(r'[\s_\-－—]+', '', stem)


def pair_didi_documents(invoices, trips):
    """Pair within one source directory, without reusing a trip statement."""
    result = [{'source_pdf': inv.get('source_pdf'), 'trip_pdf': None} for inv in invoices]
    used = set()
    invoice_keys = Counter(_pair_key(inv.get('source_pdf') or '') for inv in invoices)
    blocked = set()
    for index, inv in enumerate(invoices):
        key = _pair_key(inv.get('source_pdf') or '')
        matches = [i for i, trip in enumerate(trips)
                   if key and _pair_key(trip['source_pdf']) == key]
        if not matches:
            continue
        if len(matches) != 1 or invoice_keys[key] != 1:
            blocked.add(index)
            result[index]['print_warning'] = '文件编号重复，无法确认行程单'
            continue
        match = matches[0]
        total = trips[match].get('total_amount')
        if total is not None and abs(inv['amount'] - total) > 0.011:
            blocked.add(index)
            result[index]['print_warning'] = '同编号发票与行程单金额不一致'
            continue
        result[index]['trip_pdf'] = trips[match]['source_pdf']
        used.add(match)

    pending = [i for i, pair in enumerate(result) if not pair['trip_pdf'] and i not in blocked]
    amounts = Counter(round(invoices[i]['amount'], 2) for i in pending)
    for index in pending:
        amount = round(invoices[index]['amount'], 2)
        matches = [i for i, trip in enumerate(trips) if i not in used
                   and trip.get('total_amount') is not None
                   and abs(amount - trip['total_amount']) < 0.011]
        if amounts[amount] == 1 and len(matches) == 1:
            match = matches[0]
            result[index]['trip_pdf'] = trips[match]['source_pdf']
            used.add(match)
        else:
            result[index]['print_warning'] = '缺少对应行程单或存在多个候选文件'
    return result, [trip['source_pdf'] for i, trip in enumerate(trips) if i not in used]


def _append_pdf(target, source_path):
    """Import pages unchanged, preserving their content, boxes and rotation."""
    if not source_path or not Path(source_path).is_file():
        raise ValueError(f'原始 PDF 不存在：{source_path or "未记录文件路径"}')
    with pdfium.PdfDocument(str(source_path)) as source:
        if not len(source):
            raise ValueError(f'PDF 没有页面：{source_path}')
        target.import_pages(source)
        return len(source)


def _blank_page(target):
    size = target.get_page_size(len(target) - 1) if len(target) else (A4_WIDTH, A4_HEIGHT)
    page = target.new_page(*size)
    page.close()


def generate_print_bundle(data, excel_path, *, trip_label='滴滴', extra_warnings=()):
    from core.excel_generator import _group_project_expenses, _project_views

    excel_path = Path(excel_path)
    destination = excel_path.with_name(excel_path.stem + '_打印文件')
    number = 2
    while destination.exists():
        destination = excel_path.with_name(f'{excel_path.stem}_打印文件_{number}')
        number += 1

    ordinary = []
    didi = []
    for project in _project_views(data):
        didi.extend(project.get('traffic_invoices', []))
        ordinary.extend(project.get('meal_invoices', []))
        for _, invoices in _group_project_expenses(project.get('expense_invoices', [])):
            ordinary.extend(invoices)

    warnings = list(extra_warnings)
    jobs = []
    manifest = {'jobs': jobs, 'warnings': warnings}
    with tempfile.TemporaryDirectory(prefix='.invoice-print-', dir=excel_path.parent) as temp:
        staging = Path(temp)
        (staging / PRINT_MARKER).write_text('1\n', encoding='utf-8')
        if ordinary:
            with pdfium.PdfDocument.new() as doc:
                entries = []
                try:
                    for inv in ordinary:
                        start = len(doc) + 1
                        count = _append_pdf(doc, inv.get('source_pdf'))
                        entries.append({'project': inv.get('project_name', ''),
                                        'source': inv.get('source_pdf'),
                                        'pages': [start, start + count - 1]})
                    name = '01_普通发票_单面打印.pdf'
                    doc.save(str(staging / name))
                    jobs.append({'file': name, 'mode': '单面', 'pages': len(doc), 'entries': entries})
                except Exception as exc:
                    warnings.append(f'普通发票打印 PDF 未生成：{exc}')

        if didi:
            issues = [f"{Path(inv.get('source_pdf') or trip_label + '发票').name}："
                      f"{inv.get('print_warning') or '缺少对应行程单'}"
                      for inv in didi if not inv.get('source_pdf') or not inv.get('trip_pdf')]
            if issues:
                warnings.append(f'{trip_label}双面 PDF 未生成，需核对配对：' + '；'.join(issues))
            else:
                with pdfium.PdfDocument.new() as doc:
                    entries = []
                    try:
                        for inv in didi:
                            start = len(doc) + 1
                            _append_pdf(doc, inv['source_pdf'])
                            # A trip statement starts on a reverse side, even for a multi-page invoice.
                            if len(doc) % 2 == 0:
                                _blank_page(doc)
                            trip_start = len(doc) + 1
                            _append_pdf(doc, inv['trip_pdf'])
                            padding = len(doc) % 2 == 1
                            if padding:
                                _blank_page(doc)
                            entries.append({'project': inv.get('project_name', ''),
                                            'invoice': inv['source_pdf'], 'trip': inv['trip_pdf'],
                                            'pages': [start, len(doc)], 'trip_start': trip_start,
                                            'trailing_blank': padding})
                        name = f'02_{trip_label}发票及行程单_双面长边打印.pdf'
                        doc.save(str(staging / name))
                        jobs.append({'file': name, 'mode': '双面长边', 'pages': len(doc), 'entries': entries})
                    except Exception as exc:
                        warnings.append(f'{trip_label}双面 PDF 未生成：{exc}')

        for source in data.get('unmatched_didi_trips', []):
            source_path = Path(source)
            try:
                display = str(source_path.relative_to(excel_path.parent))
            except ValueError:
                display = source_path.name
            warnings.append(f'未纳入打印：{display}（未匹配到发票）')
        instructions = [
            '打印说明', '',
            '01：普通发票，A4，单面打印，每张纸 1 页。',
            f'02：{trip_label}发票和对应行程单，A4，双面打印，长边翻转，每面 1 页。',
            'PDF 直接合并原始页面，保留原有尺寸和横竖方向；横向发票不会再套入竖向 A4。',
            '打印时选择“自动横向/纵向”和“适合纸张”，不要统一强制纵向。',
            '双面文件请打印全部页面，关闭“跳过空白页”，不要使用每张纸多页。',
            f'空白页用于保证下一组{trip_label}从新纸张正面开始；多页行程单会完整保留。',
            '水单、付款/支付截图不纳入打印；没有餐费发票的占位行不会生成假发票。',
            '原 PDF 内容直接保留，不转成图片、不重新压缩；原文件本身的留白不作裁切。', '',
        ]
        for job in jobs:
            instructions.append(f"{job['file']}：{job['pages']} 页")
            for entry in job['entries']:
                filename = Path(entry.get('source') or entry['invoice']).name
                instructions.append(f"  第 {entry['pages'][0]}-{entry['pages'][1]} 页："
                                    f"{entry['project']} / {filename}")
        if warnings:
            instructions.extend(['', '需核对：', *warnings])
        (staging / '打印说明.txt').write_text('\n'.join(instructions) + '\n', encoding='utf-8')
        (staging / '打印清单.json').write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding='utf-8')
        staging.rename(destination)
    return {'folder': str(destination), 'jobs': jobs, 'warnings': warnings}
