"""Feishu spreadsheet row mapping, duplicate detection, and atomic sync."""
import logging
import re
import time
import unicodedata
from datetime import date
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple

from core.city_extractor import extract_city_from_invoice, infer_missing_cities_from_batch
from core.didi_parser import parse_didi_trip
from core.feishu_client import (
    FeishuError,
    append_rows_atomic,
    apply_sheet_formats,
    ensure_sheet_rows,
    find_last_non_empty_row,
    read_sheet_values,
    upload_sheet_media,
    write_cell_attachments,
)
from core.media_reimbursement import DESCRIPTIONS as MEDIA_DESCRIPTIONS
from core.pdf_utils import pdf_to_text

logger = logging.getLogger(__name__)

PERSONAL_CATEGORIES = (
    '交通', '餐补', '餐费', '客户招待', '公关维护', '垫付', '火车票', '住宿', '其它',
)
MEDIA_FEISHU_CATEGORIES = (
    '打车票', '餐费', '加油票', '高速费', '交通（停车费）', '其他',
)

_EXCEL_EPOCH = date(1899, 12, 30)


def _format_cn_date(iso_date: str) -> str:
    """将 YYYY-MM-DD 转为 '11月13日'，若已是中文或日期区间则原样保留。"""
    if not iso_date:
        return ''
    m = re.match(r'^(\d{4})[-/](\d{1,2})[-/](\d{1,2})$', iso_date.strip())
    if m:
        return f'{int(m.group(2))}月{int(m.group(3))}日'
    return iso_date.strip()


def _iso_to_excel_serial(iso_date: str) -> Any:
    """将 YYYY-MM-DD 转为 Excel/飞书真日期序列号（与原媒体表 D 列一致）。"""
    m = re.match(r'^(\d{4})[-/](\d{1,2})[-/](\d{1,2})$', (iso_date or '').strip())
    if not m:
        return _format_cn_date(iso_date)
    try:
        dt = date(int(m.group(1)), int(m.group(2)), int(m.group(3)))
        return (dt - _EXCEL_EPOCH).days
    except ValueError:
        return _format_cn_date(iso_date)


def _invoice_type_label(files: List[str]) -> str:
    """飞书表格“发票类型”列习惯填 '电子'（PDF/电子票）或 '纸质'。"""
    if any(Path(f).suffix.lower() == '.pdf' for f in files):
        return '电子'
    return '电子'


def _personal_category_from_expense(expense_type: str) -> str:
    mapping = {
        '客户招待': '客户招待',
        '快递': '垫付',
        '活动': '垫付',
        '其他': '其它',
    }
    return mapping.get(expense_type, '其它')


def _dedupe_files(paths: List[str]) -> List[str]:
    seen = set()
    result = []
    for p in paths:
        if not p:
            continue
        norm = str(Path(p))
        if norm not in seen and Path(norm).is_file():
            seen.add(norm)
            result.append(norm)
    return result


def build_personal_feishu_rows(
    data: Dict[str, Any],
    *,
    project_name: str = '',
    reporter: str = '',
    feishu_user_name: str = '',
) -> List[Dict[str, Any]]:
    """
    将个人报销扫描结果转换为飞书《员工日常报销》待上传行（对应 A-I 列）。
    每张发票（或“滴滴发票 + 行程单”一套）占一行，不做合并单元格。
    """
    default_person = (reporter or feishu_user_name or '').strip()
    default_project = (project_name or data.get('project_name') or '').strip()

    # 收集滴滴行程中所有带日期的城市，供无地址餐饮票反推开票地区
    didi_date_cities: List[Tuple[Any, str]] = []
    for trip in data.get('didi_trips') or []:
        if not trip:
            continue
        for ride in trip.get('rides') or []:
            if ride.get('date') and ride.get('city'):
                didi_date_cities.append((ride['date'], ride['city']))
        trip_cities = sorted(trip.get('cities') or ())
        if trip.get('date_range') and len(trip_cities) == 1:
            didi_date_cities.append((trip['date_range'][0], trip_cities[0]))

    rows: List[Dict[str, Any]] = []

    # 1. 交通费（滴滴发票 + 配对行程单）
    for inv in data.get('traffic_invoices') or []:
        source_pdf = inv.get('source_pdf', '')
        trip_pdf = inv.get('trip_pdf') or ''
        files = _dedupe_files([source_pdf, trip_pdf])
        text = pdf_to_text(source_pdf) if source_pdf and Path(source_pdf).is_file() else ''
        city, city_src = extract_city_from_invoice(
            text, invoice_number=inv.get('number', ''), file_path=source_pdf, trip_pdf=trip_pdf,
        )
        # 若行程单解析出明确日期-城市，也补充到批次字典供餐饮票参考
        if trip_pdf and Path(trip_pdf).is_file():
            try:
                parsed_trip = parse_didi_trip(trip_pdf)
                if parsed_trip:
                    for ride in parsed_trip.get('rides') or []:
                        if ride.get('date') and ride.get('city'):
                            didi_date_cities.append((ride['date'], ride['city']))
            except Exception:
                pass
        row_project = (inv.get('project_name') or default_project).strip()
        iso_date = inv.get('date', '')
        rows.append({
            'selected': True,
            'project': row_project,
            'date': _format_cn_date(iso_date),
            'iso_date': iso_date,
            'person': default_person,
            'amount': round(float(inv.get('amount') or 0.0), 2),
            'category': '交通',
            'city': city,
            'city_source': city_src,
            'invoice_type': _invoice_type_label(files),
            'files': files,
            'remark': '',
            'number': inv.get('number', ''),
            'duplicate': False,
            'duplicate_reason': '',
            'warnings': ['缺少配对行程单'] if not trip_pdf else [],
            '_is_taxi': True,
        })

    # 2. 餐补发票
    for inv in data.get('meal_invoices') or []:
        source_pdf = inv.get('source_pdf', '')
        files = _dedupe_files([source_pdf])
        text = pdf_to_text(source_pdf) if source_pdf and Path(source_pdf).is_file() else ''
        city, city_src = extract_city_from_invoice(
            text, invoice_number=inv.get('number', ''), file_path=source_pdf,
        )
        row_project = (inv.get('project_name') or default_project).strip()
        iso_date = inv.get('date', '')
        rows.append({
            'selected': True,
            'project': row_project,
            'date': _format_cn_date(iso_date),
            'iso_date': iso_date,
            'person': default_person,
            'amount': round(float(inv.get('amount') or 0.0), 2),
            'category': '餐补',
            'city': city,
            'city_source': city_src,
            'invoice_type': _invoice_type_label(files),
            'files': files,
            'remark': '',
            'number': inv.get('number', ''),
            'duplicate': False,
            'duplicate_reason': '',
            'warnings': [],
            '_is_taxi': False,
        })

    # 3. 客户招待 / 快递 / 活动 / 其他（附带水单/付款凭证一起上传到 H 列）
    for inv in data.get('entertainment_invoices') or []:
        source_pdf = inv.get('source_pdf', '')
        extra_atts = [str(p) for p in (inv.get('attachments') or [])]
        files = _dedupe_files([source_pdf, *extra_atts])
        text = pdf_to_text(source_pdf) if source_pdf and Path(source_pdf).is_file() else ''
        city, city_src = extract_city_from_invoice(
            text, invoice_number=inv.get('number', ''), file_path=source_pdf,
        )
        row_project = (inv.get('project_name') or default_project).strip()
        iso_date = inv.get('date', '')
        face_amt = round(float(inv.get('amount') or 0.0), 2)
        actual_amt = round(float(inv.get('actual_amount') if inv.get('actual_amount') is not None else face_amt), 2)
        remark = ''
        if face_amt > 0 and abs(face_amt - actual_amt) > 0.005:
            remark = f'票面{face_amt:g}（实报{actual_amt:g}）'
        rows.append({
            'selected': True,
            'project': row_project,
            'date': _format_cn_date(iso_date),
            'iso_date': iso_date,
            'person': default_person,
            'amount': actual_amt,
            'category': _personal_category_from_expense(inv.get('expense_type', '其他')),
            'city': city,
            'city_source': city_src,
            'invoice_type': _invoice_type_label(files),
            'files': files,
            'remark': remark,
            'number': inv.get('number', ''),
            'duplicate': False,
            'duplicate_reason': '',
            'warnings': ['付款凭证未完整识别'] if inv.get('payment_ocr_failed') else [],
            '_is_taxi': False,
        })

    # 利用同批滴滴行程城市反推无地址餐饮小票的城市（仍无则留空）
    infer_missing_cities_from_batch(rows, didi_date_cities=didi_date_cities)
    return rows


def build_media_feishu_rows(
    data: Dict[str, Any],
    project: Dict[str, Any],
) -> List[Dict[str, Any]]:
    """
    将媒体报销扫描结果转换为飞书《媒体日常报销统计表》待上传行（对应 C-M 列）。
    """
    project_name = (project.get('name') or '').strip()
    default_contact = (project.get('contact') or '').strip()
    didi_date_cities: List[Tuple[str, str]] = []
    rows: List[Dict[str, Any]] = []

    for row in data.get('rows') or []:
        source_pdf = row.get('source_pdf', '')
        trip_pdf = row.get('trip_pdf') or ''
        files = _dedupe_files([source_pdf, trip_pdf])
        text = pdf_to_text(source_pdf) if source_pdf and Path(source_pdf).is_file() else ''
        city, city_src = extract_city_from_invoice(
            text, invoice_number=row.get('number', ''), file_path=source_pdf, trip_pdf=trip_pdf,
        )
        if trip_pdf and Path(trip_pdf).is_file():
            try:
                parsed_trip = parse_didi_trip(trip_pdf)
                if parsed_trip:
                    for ride in parsed_trip.get('rides') or []:
                        if ride.get('date') and ride.get('city'):
                            didi_date_cities.append((ride['date'], ride['city']))
            except Exception:
                pass
        iso_date = row.get('date', '')
        cat_label = MEDIA_DESCRIPTIONS.get(row.get('category', '其他'), row.get('category', '其他'))
        contact = (row.get('contact') or default_contact).strip()
        amount = round(float(row.get('actual') if row.get('actual') is not None else (row.get('amount') or 0.0)), 2)
        rows.append({
            'selected': True,
            'project': project_name,
            'date': _format_cn_date(iso_date),
            'iso_date': iso_date,
            'number': str(row.get('number') or '').strip(),
            'media': str(row.get('media') or '').strip(),
            'person': str(row.get('person') or '').strip(),
            'amount': amount,
            'category': cat_label,
            'city': city,
            'city_source': city_src,
            'invoice_type': _invoice_type_label(files),
            'files': files,
            'remark': contact,
            'duplicate': False,
            'duplicate_reason': '',
            'warnings': list(row.get('issues') or []),
            '_is_taxi': row.get('category') == '打车费',
        })

    infer_missing_cities_from_batch(rows, didi_date_cities=didi_date_cities)
    return rows


# ==================== 写前查重 ====================

def _cell_text(cell: Any) -> str:
    if cell is None:
        return ''
    if isinstance(cell, list):
        parts = []
        for seg in cell:
            if isinstance(seg, dict):
                parts.append(str(seg.get('text') or ''))
            else:
                parts.append(str(seg))
        return ''.join(parts).strip()
    if isinstance(cell, dict):
        return str(cell.get('text') or '').strip()
    return str(cell).strip()


def _parse_float(cell: Any) -> Optional[float]:
    txt = _cell_text(cell).replace(',', '').replace('¥', '').replace('￥', '').strip()
    if not txt:
        return None
    try:
        return round(float(txt), 2)
    except ValueError:
        return None


def _norm_filename(name: str) -> str:
    return unicodedata.normalize('NFKC', name or '').strip().casefold()


def check_duplicates_against_sheet(
    mode: str,
    rows: List[Dict[str, Any]],
    existing_values: List[List[Any]],
) -> int:
    """
    将待上传行与飞书现有表数据比对查重。
    命中重复项自动标为 duplicate=True 且默认取消勾选（防止重复记账），返回命中数。
    """
    dup_count = 0
    if mode == 'media':
        existing_full = set()
        existing_suffix6 = set()
        for raw_row in existing_values[1:]:
            if len(raw_row) <= 4:
                continue
            num = re.sub(r'\D', '', _cell_text(raw_row[4]))
            if len(num) >= 8:
                existing_full.add(num)
                existing_suffix6.add(num[-6:])
            elif len(num) == 6:
                existing_suffix6.add(num)
        for row in rows:
            num = re.sub(r'\D', '', str(row.get('number') or ''))
            if not num:
                continue
            if num in existing_full:
                row['duplicate'] = True
                row['duplicate_reason'] = f'飞书表中已存在同号发票（{num}）'
                row['selected'] = False
                dup_count += 1
            elif len(num) >= 6 and num[-6:] in existing_suffix6:
                row['duplicate'] = True
                row['duplicate_reason'] = f'飞书表中已存在后6位同号发票（{num[-6:]}）'
                row['selected'] = False
                dup_count += 1
    else:
        # 个人表按 (人员, 金额, 附件文件名) 查重
        existing_keys = set()
        last_person = ''
        for raw_row in existing_values[1:]:
            person = _cell_text(raw_row[2]) if len(raw_row) > 2 else ''
            if person:
                last_person = person
            else:
                person = last_person
            amt = _parse_float(raw_row[3]) if len(raw_row) > 3 else None
            att_text = _cell_text(raw_row[7]) if len(raw_row) > 7 else ''
            if amt is None or not att_text:
                continue
            for line in att_text.splitlines():
                fname = _norm_filename(line)
                if fname:
                    existing_keys.add((person, amt, fname))

        for row in rows:
            person = (row.get('person') or '').strip()
            amt = round(float(row.get('amount') or 0.0), 2)
            fnames = [_norm_filename(Path(p).name) for p in (row.get('files') or [])]
            matched = [fn for fn in fnames if (person, amt, fn) in existing_keys]
            if matched:
                row['duplicate'] = True
                row['duplicate_reason'] = f'飞书表中已存在同人同金额同文件（{Path(row["files"][0]).name}）'
                row['selected'] = False
                dup_count += 1
    return dup_count


# ==================== 原子上传执行 ====================

def sync_rows_to_feishu(
    mode: str,
    rows: List[Dict[str, Any]],
    spreadsheet_token: str,
    sheet_id: str,
    access_token: str,
    *,
    progress_cb: Optional[Callable[[int, int, str], None]] = None,
    throttle_sec: float = 0.22,
) -> Dict[str, Any]:
    """
    并发安全同步流程：
      1. 串行上传本地发票/行程单到飞书素材库拿 file_token（带礼貌限速，防 5 QPS 限流）；
      2. 整批数据通过 values_append (INSERT_ROWS) 一次原子写入表尾，多人并发零覆盖、零穿插；
      3. 按飞书返回的精确行号写入原生单元格附件与列格式（防长发票号科学计数法）；
      4. 回读写入区域核验行数与总金额。
    """
    selected_rows = [r for r in rows if r.get('selected', True)]
    if not selected_rows:
        raise FeishuError('未勾选任何需要上传的报销行。')

    # 校验无空附件行（保证发票都上传了）
    no_file_rows = [i + 1 for i, r in enumerate(selected_rows) if not r.get('files')]
    if no_file_rows:
        raise FeishuError(f'第 {", ".join(map(str, no_file_rows))} 行缺少发票文件，请先补齐或取消勾选。')

    # Step 1: 收集唯一文件并串行上传
    unique_files: List[str] = []
    seen_files = set()
    for r in selected_rows:
        for fpath in r.get('files') or []:
            if fpath not in seen_files:
                seen_files.add(fpath)
                unique_files.append(fpath)

    total_steps = len(unique_files) + 3
    uploaded_meta: Dict[str, Dict[str, Any]] = {}
    for idx, fpath in enumerate(unique_files, 1):
        if progress_cb:
            progress_cb(idx - 1, total_steps, f'正在上传附件（{idx}/{len(unique_files)}）：{Path(fpath).name}')
        uploaded_meta[fpath] = upload_sheet_media(spreadsheet_token, fpath, access_token)
        if throttle_sec > 0 and idx < len(unique_files):
            time.sleep(throttle_sec)

    # Step 2: 定位真实表尾（越过上方合并单元格与中间空行），构造整批行并原子追加
    if progress_cb:
        progress_cb(len(unique_files), total_steps, f'正在定位表尾并原子写入 {len(selected_rows)} 条报销明细…')

    col_end = 'M' if mode == 'media' else 'I'
    last_row, sheet_row_count = find_last_non_empty_row(spreadsheet_token, sheet_id, col_end, access_token)
    anchor_row = max(2, last_row + 1)
    needed_end = anchor_row + len(selected_rows) - 1
    sheet_row_count = ensure_sheet_rows(
        spreadsheet_token, sheet_id, needed_end, sheet_row_count, access_token,
    )
    range_end = max(needed_end, sheet_row_count)

    values: List[List[Any]] = []
    attachments_per_row: List[List[Dict[str, Any]]] = []
    for r in selected_rows:
        row_metas = [uploaded_meta[f] for f in r['files']]
        attachments_per_row.append(row_metas)
        placeholder_names = '\n'.join(m['file_name'] for m in row_metas)
        amt = round(float(r.get('amount') or 0.0), 2)
        # 锚点首列（个人表 A 列项目 / 媒体表 C 列项目）不可为空，确保多人并发 values_append 严格顺序排号不碰撞
        proj_val = (r.get('project') or '').strip() or '日常'
        if mode == 'media':
            date_val = _iso_to_excel_serial(r.get('iso_date') or r.get('date') or '')
            values.append([
                proj_val,
                date_val,
                str(r.get('number') or '').strip(),
                (r.get('media') or '').strip(),
                (r.get('person') or '').strip(),
                amt,
                (r.get('category') or '').strip(),
                (r.get('city') or '').strip(),
                (r.get('invoice_type') or '电子').strip(),
                placeholder_names,
                (r.get('remark') or '').strip(),
            ])
        else:
            values.append([
                proj_val,
                (r.get('date') or '').strip(),
                (r.get('person') or '').strip(),
                amt,
                (r.get('category') or '').strip(),
                (r.get('city') or '').strip(),
                (r.get('invoice_type') or '电子').strip(),
                placeholder_names,
                (r.get('remark') or '').strip(),
            ])

    # 个人表写 A{anchor_row}:I{range_end}；媒体表写 C{anchor_row}:M{range_end}
    # 区间高度 >= len(values) 避免 90202 错误，同时起始行在真实表尾之下、支持并发顺延
    col_range = f'C{anchor_row}:M{range_end}' if mode == 'media' else f'A{anchor_row}:I{range_end}'
    append_res = append_rows_atomic(spreadsheet_token, sheet_id, col_range, values, access_token)
    start_row = append_res['start_row']
    end_row = append_res['end_row']

    # Step 3: 写入原生单元格附件 + 规范列格式
    if progress_cb:
        progress_cb(len(unique_files) + 1, total_steps, f'正在绑定发票附件（第 {start_row}-{end_row} 行）…')

    att_col = 'L' if mode == 'media' else 'H'
    att_channel = write_cell_attachments(
        spreadsheet_token, sheet_id, start_row, att_col, attachments_per_row, access_token,
    )

    if mode == 'media':
        formats = [
            (f'D{start_row}:D{end_row}', 'm"月"d"日"'),
            (f'E{start_row}:E{end_row}', '@'),
            (f'H{start_row}:H{end_row}', '0.00'),
        ]
    else:
        formats = [
            (f'D{start_row}:D{end_row}', '0.00'),
        ]
    apply_sheet_formats(spreadsheet_token, sheet_id, formats, access_token)

    # Step 4: 回读校验
    if progress_cb:
        progress_cb(len(unique_files) + 2, total_steps, '正在回读校验写入结果…')

    expected_count = len(selected_rows)
    expected_total = round(sum(float(r.get('amount') or 0.0) for r in selected_rows), 2)
    verify_range = f'A{start_row}:M{end_row}' if mode == 'media' else f'A{start_row}:I{end_row}'
    warnings: List[str] = []
    verified = False
    try:
        readback = read_sheet_values(spreadsheet_token, sheet_id, verify_range, access_token)
        amt_idx = 7 if mode == 'media' else 3
        actual_count = len(readback)
        actual_total = round(sum(_parse_float(r[amt_idx]) or 0.0 for r in readback if len(r) > amt_idx), 2)
        if actual_count == expected_count and abs(actual_total - expected_total) <= 0.02:
            verified = True
        else:
            warnings.append(
                f'回读核验存在差异：预期 {expected_count} 行 ¥{expected_total:,.2f}，'
                f'读回 {actual_count} 行 ¥{actual_total:,.2f}，请打开飞书表格确认。'
            )
    except Exception as exc:
        warnings.append(f'写入已完成，但回读校验失败：{exc}')

    if att_channel == 'text_only':
        warnings.append('当前飞书应用不支持单元格原生附件接口，已写入文件名文本（附件文件已上传到表格素材库）。')

    if progress_cb:
        progress_cb(total_steps, total_steps, '同步完成')

    return {
        'uploaded_rows': expected_count,
        'start_row': start_row,
        'end_row': end_row,
        'updated_range': append_res['updated_range'],
        'total_amount': expected_total,
        'attachment_count': len(unique_files),
        'attachment_channel': att_channel,
        'verified': verified,
        'warnings': warnings,
    }


def _tsv_cell(value: Any) -> str:
    """清理单元格中的制表符与换行，避免粘贴到飞书表格时串列或换行错位。"""
    if value is None:
        return ''
    text = str(value).replace('\r\n', ' ').replace('\n', ' ').replace('\r', ' ').replace('\t', ' ')
    return text.strip()


def format_rows_as_tsv(mode: str, rows: List[Dict[str, Any]]) -> Tuple[str, int]:
    """
    将勾选的报销行格式化为制表符分隔文本（TSV），可直接 Cmd+V 粘贴到飞书电子表格。
      - personal: A–I 列（项目、日期、人员、金额、发票类别、开票地区、发票类型、留空附件格、备注）
      - media:    C–M 列（项目、发票日期、发票号码、媒体、人员、金额、发票类别、开票地区、发票类型、留空附件格、备注）
    返回 (tsv_text, row_count)。
    """
    selected = [r for r in rows if r.get('selected', True)]
    lines: List[str] = []
    for r in selected:
        amt_val = round(float(r.get('amount') or 0.0), 2)
        amt_text = f'{amt_val:.2f}'.rstrip('0').rstrip('.')
        if mode == 'media':
            cols = [
                _tsv_cell(r.get('project') or '日常'),
                _tsv_cell(r.get('date') or ''),
                _tsv_cell(r.get('number') or ''),
                _tsv_cell(r.get('media') or ''),
                _tsv_cell(r.get('person') or ''),
                amt_text,
                _tsv_cell(r.get('category') or ''),
                _tsv_cell(r.get('city') or ''),
                _tsv_cell(r.get('invoice_type') or '电子'),
                '',  # L 列留空，方便直接拖入原始发票 PDF 附件
                _tsv_cell(r.get('remark') or ''),
            ]
        else:
            cols = [
                _tsv_cell(r.get('project') or '日常'),
                _tsv_cell(r.get('date') or ''),
                _tsv_cell(r.get('person') or ''),
                amt_text,
                _tsv_cell(r.get('category') or ''),
                _tsv_cell(r.get('city') or ''),
                _tsv_cell(r.get('invoice_type') or '电子'),
                '',  # H 列留空，方便直接拖入原始发票 PDF 附件
                _tsv_cell(r.get('remark') or ''),
            ]
        lines.append('\t'.join(cols))
    return '\n'.join(lines), len(selected)
