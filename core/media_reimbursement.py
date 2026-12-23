"""Scan media reimbursement folders and export the finance worksheet."""
import re
import unicodedata
from collections import Counter, defaultdict
from datetime import date
from pathlib import Path

from openpyxl import Workbook, load_workbook
from openpyxl.cell.rich_text import CellRichText, InlineFont, TextBlock
from openpyxl.styles import Alignment, Border, Font, PatternFill, Side

from core.didi_parser import CITIES
from core.pdf_utils import extract_invoice_fields, pdf_ocr_text, pdf_to_text
from core.print_export import generate_print_bundle, is_print_output


CATEGORIES = ('加油费', '打车费', '餐费', '高速费', '其他')
DESCRIPTIONS = dict(zip(CATEGORIES, ('加油票', '打车票', '餐费', '高速费', '其他')))
SUMMARY_COLUMNS = ('发票号码', '媒体名称', '姓名', '金额', '发票类别')
HEADERS = ('序号', '发票日期', '发票号码\n（填写后六位）', '发票类型\n（普票/专票）',
           '发票金额', '实际报销金额', '媒体名称', '出席人', '费用说明', '媒介联系人', '财务审核说明')

_COPY_SUFFIX_RE = re.compile(r'\s*[（(]\s*\d+\s*[)）]\s*$')
_PURE_AMOUNT_RE = re.compile(r'^[¥￥]?\s*\d+(?:\.\d*)?\s*元?$')
_NOISE_TOKEN_RE = re.compile(
    r'滴滴出行|滴滴|高德打车|高德|曹操出行|曹操|火箭出行|首汽约车|首汽|享道出行|享道|t3出行|网约车'
    r'|电子(?:发票?|行(?:程单?)?)|增值税|普通|专用|数电'
    r'|行程报销单|行程单|行程|报销单|报销|发票'
    r'|加油票|加油费|加油|燃油|油费|打车票|打车费|打车|出租车'
    r'|餐费|餐饮|餐票|餐补|高速费|高速|通行费|过路费',
    re.IGNORECASE,
)


def _category(value):
    for label, keywords in (
        ('加油费', ('加油', '燃油', '油费')),
        ('高速费', ('高速', '通行费', '过路费')),
        ('打车费', ('打车', '出租车', '滴滴', '曹操出行', '火箭出行', '网约车')),
        ('餐费', ('餐费', '餐饮', '餐票', '餐补')),
    ):
        if any(word in value for word in keywords):
            return label
    return '其他'


def _read_summaries(folder):
    records = defaultdict(list)
    for path in sorted(folder.iterdir()):
        if path.suffix.lower() != '.xlsx' or path.name.startswith(('~$', '.')):
            continue
        try:
            workbook = load_workbook(path, read_only=True, data_only=True, keep_links=False)
        except Exception:
            continue
        try:
            for sheet in workbook:
                rows = sheet.values
                header = next(rows, ())
                if not set(SUMMARY_COLUMNS).issubset(header):
                    continue
                columns = [header.index(name) for name in SUMMARY_COLUMNS]
                for row in rows:
                    number, media, person, amount, category = (row[index] for index in columns)
                    if isinstance(number, int) and 6 <= len(str(number)) <= 15:
                        number = str(number).zfill(6)
                    if isinstance(number, str) and re.fullmatch(r'\d{6,20}', number.strip()):
                        records[number.strip()].append((str(media or '').strip(), str(person or '').strip(),
                                                        amount, str(category or '').strip()))
        finally:
            workbook.close()
    return records


def _full_number(text):
    labelled = re.search(r'发票\s*号码\s*[:：]?\s*(\d{8,20})(?!\d)', text)
    if labelled:
        return labelled[1]
    candidates = set(re.findall(r'(?<!\d)\d{20}(?!\d)', text))
    return candidates.pop() if len(candidates) == 1 else ''


def _is_city_segment(segment: str) -> bool:
    cleaned = _COPY_SUFFIX_RE.sub('', segment).strip()
    if cleaned.endswith('市') and len(cleaned) >= 3:
        cleaned = cleaned[:-1]
    return cleaned in CITIES


def _is_noise_segment(segment: str) -> bool:
    cleaned = _COPY_SUFFIX_RE.sub('', segment).strip()
    if not cleaned:
        return True
    if _PURE_AMOUNT_RE.fullmatch(cleaned):
        return True
    if _is_city_segment(cleaned):
        return True
    # 剥离常见票种、平台词和纯金额数字后，若无残留有效内容，说明整段是票据/费用标签
    residual = _NOISE_TOKEN_RE.sub('', cleaned)
    residual = re.sub(r'[¥￥\d.\s元()（）\[\]【】]+', '', residual)
    return not residual


def _filename_people(path):
    """从文件名提取 (媒体名称, 出席人)，兼容以下常见格式：
      - 媒体-姓名-滴滴电子发票-115.4
      - 媒体-姓名-19.9元-滴滴电子发票
      - 媒体-姓名-加油票-320.44
      - [打车]滴滴电子发票97.1-媒体-姓名
    """
    stem = unicodedata.normalize('NFKC', path.stem)
    stem = re.sub(r'^\s*[\[【][^\]】]+[\]】]\s*', '', stem)
    raw_parts = [part.strip() for part in re.split(r'[-－—_]', stem) if part.strip()]

    semantic = []
    for part in raw_parts:
        if _is_noise_segment(part):
            continue
        cleaned = _COPY_SUFFIX_RE.sub('', part).strip()
        # 仅剥离明确带“元”/小数点/空格分隔的金额前缀，保留“30秒懂车”“58车”等含数字媒体名
        cleaned = re.sub(r'^(?:[¥￥]\s*\d+(?:\.\d*)?|\d+(?:\.\d*)?\s*元|\d+\.\d+)\s*', '', cleaned).strip()
        cleaned = re.sub(r'\s*(?:[¥￥]\s*\d+(?:\.\d*)?|\d+(?:\.\d*)?\s*元|\d+\.\d+)$', '', cleaned).strip()
        if cleaned and not _is_noise_segment(cleaned):
            semantic.append(cleaned)

    if len(semantic) < 2:
        return '', ''
    media, person = semantic[0], semantic[1]
    if not media or not re.search(r'[\u4e00-\u9fffA-Za-z]', person):
        return '', ''
    return media, person


def _folder_contact(pdf: Path, root: Path) -> str:
    """从顶层子文件夹名自动识别媒介联系人（如 张三、李四、abc-... -> ABC）。"""
    try:
        rel_parts = pdf.relative_to(root).parts
    except ValueError:
        return ''
    if len(rel_parts) < 2:
        return ''
    top = unicodedata.normalize('NFKC', rel_parts[0]).strip()
    head = re.split(r'[-－—_\s]+', top)[0].strip()
    if not head:
        return ''
    # 2-4 位中文姓名
    if re.fullmatch(r'[\u4e00-\u9fff]{2,4}', head):
        return head
    # 2-6 位纯英文缩写（如 zxy -> ZXY）
    if re.fullmatch(r'[A-Za-z]{2,6}', head):
        return head.upper()
    return ''


def _trip_key(path, *, drop_copy_suffix: bool = False):
    name = unicodedata.normalize('NFKC', path.stem).casefold()
    if drop_copy_suffix:
        name = _COPY_SUFFIX_RE.sub('', name)
    name = re.sub(
        r'滴滴出行|滴滴|高德打车|高德|曹操出行|曹操|火箭出行|首汽约车|首汽|享道出行|享道|t3出行|出行'
        r'|电子(?:发票?|行(?:程单?)?)|增值税|普通|专用|数电'
        r'|行程报销单|行程单|行程|报销单|报销|发票|(?<=\d)元',
        '',
        name,
    )
    return re.sub(r'[\s_\-－—]+', '', name)


def _extract_trip_amount_cents(compact: str):
    match = re.search(r'(?:合计金额|总金额|合计|总计)[:¥￥]*([\d,]+(?:\.\d{1,2})?)', compact)
    if not match:
        return None
    try:
        return round(float(match[1].replace(',', '')) * 100)
    except ValueError:
        return None


def _rel_display(path: Path, folder: Path) -> str:
    try:
        return str(path.relative_to(folder))
    except ValueError:
        return path.name


def scan_media(folder):
    folder = Path(folder)
    summary = _read_summaries(folder)
    rows, trips, warnings = [], [], []
    seen = {}
    for pdf in sorted(folder.rglob('*'), key=lambda p: str(p.relative_to(folder))):
        if (pdf.suffix.lower() != '.pdf' or not pdf.is_file() or pdf.is_symlink()
                or any(part.startswith('.') for part in pdf.relative_to(folder).parts)
                or is_print_output(pdf)):
            continue
        text = unicodedata.normalize('NFKC', pdf_to_text(str(pdf)))
        if not text.strip():
            ocr_text = pdf_ocr_text(str(pdf))
            if ocr_text:
                text = unicodedata.normalize('NFKC', ocr_text)
        compact = re.sub(r'\s+', '', text)
        invoice = '发票' in compact and ('价税合计' in compact or bool(_full_number(text)))
        if not invoice and ('行程单' in compact or '行程报销单' in compact):
            trips.append((
                pdf,
                _extract_trip_amount_cents(compact),
                _trip_key(pdf, drop_copy_suffix=False),
                _trip_key(pdf, drop_copy_suffix=True),
                pdf.parent,
            ))
            continue
        if not invoice:
            warnings.append(f'{_rel_display(pdf, folder)}：未识别为发票或行程单，未计入金额')
            continue
        number = _full_number(text)
        fields = extract_invoice_fields(text)
        if number and number in seen:
            first_rel = _rel_display(seen[number], folder)
            warnings.append(
                f'{_rel_display(pdf, folder)}：完整发票号重复（与 {first_rel} 同号，疑似放错或重复提交），未重复计入'
            )
            continue
        if number:
            seen[number] = pdf
        category = _category(pdf.name)
        media, person = _filename_people(pdf)
        contact = _folder_contact(pdf, folder)
        rows.append(dict(
            number=number, date=fields['date'], amount=fields['amount'] or None,
            actual=fields['amount'] or None, category=category, media=media, person=person,
            contact=contact,
            invoice_type='专票' if '专用发票' in compact else
            '普票' if '普通发票' in compact or '通行费' in compact else '',
            source_pdf=str(pdf), trip_pdf=None, issues=[],
        ))

    suffix_counts = Counter(row['number'][-6:] for row in rows if row['number'])
    for row in rows:
        number = row['number']
        issues = row['issues']
        records = summary.get(number, []) if number else []
        if not records and number and suffix_counts[number[-6:]] == 1:
            records = summary.get(number[-6:], [])
        if len(records) == 1:
            media, person, expected, kind = records[0]
            row['media'] = media or row['media']
            row['person'] = person or row['person']
            sheet_kind = _category(kind)
            if row['category'] == '其他':
                row['category'] = sheet_kind
            elif sheet_kind != '其他' and sheet_kind != row['category']:
                issues.append('文件名与汇总表的费用类别不一致')
            try:
                if row['amount'] is not None and abs(float(expected) - row['amount']) > 0.005:
                    issues.append('票面金额与汇总表不一致')
            except (TypeError, ValueError):
                pass
        elif records:
            issues.append('汇总表中有多个匹配行')
        if not (row['media'] and row['person']):
            issues.append('媒体或出席人待补充')
        if not (number and row['date'] and row['amount'] and row['invoice_type']):
            issues.append('票面信息不完整')
        if row['category'] == '其他':
            issues.append('费用类别待核对')

    # 三阶段打车行程单唯一配对：
    # 1. 严格清洗 key（保留 (1)/(2) 序号）+ 金额一致
    # 2. 宽松清洗 key（忽略下载重名 (1) 后缀）+ 金额一致
    # 3. 同子目录下唯一金额兜底配对（不跨目录误配）
    used = set()
    taxi_indices = [i for i, row in enumerate(rows) if row['category'] == '打车费']

    def _pair_stage(matcher):
        candidates = {}
        for index in taxi_indices:
            row = rows[index]
            if row['trip_pdf'] is not None or row['amount'] is None:
                continue
            src = Path(row['source_pdf'])
            cents = round(row['amount'] * 100)
            matched = [
                ti for ti, trip in enumerate(trips)
                if ti not in used and matcher(src, cents, trip)
            ]
            if matched:
                candidates[index] = matched
        use_count = Counter(ti for tis in candidates.values() for ti in tis)
        for index, tis in candidates.items():
            if len(tis) == 1 and use_count[tis[0]] == 1:
                used.add(tis[0])
                rows[index]['trip_pdf'] = str(trips[tis[0]][0])

    # 阶段 1：严格 key + 同金额
    _pair_stage(lambda src, cents, trip: _trip_key(src, drop_copy_suffix=False) == trip[2] and cents == trip[1])
    # 阶段 2：忽略 (1) 后缀 key + 同金额
    _pair_stage(lambda src, cents, trip: _trip_key(src, drop_copy_suffix=True) == trip[3] and cents == trip[1])
    # 阶段 3：同目录唯一金额兜底
    _pair_stage(lambda src, cents, trip: src.parent == trip[4] and cents == trip[1])

    for index in taxi_indices:
        if not rows[index]['trip_pdf']:
            rows[index]['issues'].append('未能唯一配对行程单')

    rows.sort(key=lambda row: CATEGORIES.index(row['category']))
    return {
        'rows': rows,
        'warnings': warnings,
        'unmatched_trips': [str(trip[0]) for i, trip in enumerate(trips) if i not in used],
    }


def write_media_excel(rows, project, path):
    wb = Workbook()
    ws = wb.active
    ws.title = '媒体报销明细表'
    ws.sheet_view.showGridLines = False
    ws.freeze_panes = 'A6'
    orange, gray, blue, yellow = 'F79646', 'D9D9D9', 'D6EAF1', 'FFFF00'
    side = Side(style='thin', color='000000')
    border = Border(left=side, right=side, top=side, bottom=side)

    def put(row, col, value=None, fill='FFFFFF', bold=False, color='000000', size=11):
        cell = ws.cell(row, col, value)
        if isinstance(value, str):
            cell.data_type = 's'
        cell.font = Font(name='Microsoft YaHei', size=size, bold=bold, color=color)
        cell.alignment = Alignment(horizontal='center', vertical='center', wrap_text=True)
        cell.fill = PatternFill('solid', fgColor=fill)
        cell.border = border
        return cell

    def band(row, first, last, value, fill='FFFFFF', color='000000'):
        for col in range(first, last + 1):
            put(row, col, fill=fill)
        if first != last:
            ws.merge_cells(start_row=row, start_column=first, end_row=row, end_column=last)
        return put(row, first, value, fill, True, color, 16 if row == 1 else 11)

    red = InlineFont(rFont='Microsoft YaHei', sz=16, b=True, color='FF0000')
    band(1, 1, 11, CellRichText(TextBlock(red, '营收类'), '-媒体报销明细表 ',
                               TextBlock(red, '（本页不需打印）')))
    band(2, 1, 3, '项目名称', orange)
    band(2, 4, 11, project.get('name', ''), color='FF0000')
    band(3, 1, 3, '项目地点', orange)
    band(3, 4, 7, project.get('location', ''), color='FF0000')
    band(3, 8, 9, '项目执行时间', orange)
    band(3, 10, 11, project.get('date', ''), color='FF0000')
    band(4, 1, 3, '对客结算标准（城际交通、餐费）', orange)
    band(4, 4, 11, project.get('standard', ''), color='FF0000')
    for col, name in enumerate(HEADERS, 1):
        put(5, col, name, yellow if col == 11 else orange, True)
    for row_index, row in enumerate(rows, 6):
        try:
            issued = date.fromisoformat(row['date'])
            date_text = f'{issued.month}月{issued.day}日'
        except ValueError:
            date_text = row['date']
        description = DESCRIPTIONS[row['category']]
        contact = row.get('contact') or project.get('contact', '')
        values = (row_index - 5, date_text, row['number'][-6:], row['invoice_type'], row['amount'],
                  row['actual'], row['media'], row['person'], description, contact,
                  description)
        for col, value in enumerate(values, 1):
            cell = put(row_index, col, value, 'FFFFFF' if col == 1 else gray if col <= 5
                       else yellow if col == 11 else blue)
            if col == 3:
                cell.number_format = '@'
            elif col in (5, 6):
                cell.number_format = '0.00'
        ws.row_dimensions[row_index].height = 24
    total = 6 + len(rows)
    for col in range(1, 12):
        put(total, col, '总计：' if col == 4 else None, gray if 2 <= col <= 5
            else yellow if col == 11 else blue if col >= 6 else 'FFFFFF', True)
    for letter in 'EF':
        cell = ws[f'{letter}{total}']
        cell.value = f'=SUM({letter}6:{letter}{total - 1})' if rows else 0
        cell.number_format = '0.00'
    band(total + 1, 1, 3, '财务审核意见', yellow)
    band(total + 1, 4, 11, None, yellow)
    for letter, width in zip('ABCDEFGHIJK', (7, 13, 17, 18, 12, 15, 22, 18, 18, 15, 18)):
        ws.column_dimensions[letter].width = width
    for row, height in enumerate((58, 24, 24, 24, 38), 1):
        ws.row_dimensions[row].height = height
    with Path(path).open('xb') as file:
        wb.save(file)


def export_media_prints(rows, project, path, unmatched_trips):
    name = project.get('name', '')
    ordinary, paired, missing = [], [], []
    for row in rows:
        item = dict(row, project_name=name)
        if row['category'] != '打车费':
            ordinary.append(item)
        elif row['trip_pdf']:
            paired.append(item)
        else:
            missing.append(f"未纳入打印：{Path(row['source_pdf']).name}（缺少匹配的行程单）")
    return generate_print_bundle({'traffic_invoices': paired, 'meal_invoices': ordinary,
                                  'unmatched_didi_trips': unmatched_trips}, path,
                                 trip_label='打车', extra_warnings=missing)
