# Invoice Helper V1.6.0 - Excel Generator
# Changelog V1.6.0:
#   - 重写: 按交付格式生成 3 sheets（使用说明 + 费用报销明细表 + 审阅辅助材料夹）
#   - 重写: 按费用类型分组（交通费 → 餐补 → 客户招待），而非按事件分组
#   - 新增: Sheet 3 自动嵌入水单/支付截图，按 Sheet 2 费用顺序排列
#   - 新增: 客户招待费用说明自动从文件名解析（日期 + 餐别）
import os
import re
import logging
from io import BytesIO
from pathlib import Path
from datetime import datetime
from typing import List, Dict, Optional, Tuple
from PIL import Image as PILImage, ImageOps
from openpyxl import Workbook
from openpyxl.drawing.image import Image as XlImage
from openpyxl.utils import get_column_letter
from openpyxl.styles import Font, Alignment, PatternFill, Border, Side
from core.pdf_utils import (
    pdf_first_page_to_image as pdf_to_image,
    pdf_to_images,
    pdf_to_text,
    pdf_ocr_text,
    extract_invoice_fields,
)
from core.didi_parser import aggregate_event_didi, compute_travel_segments, OFFICE_CITY
from core.print_export import is_print_output, pair_didi_documents
from core.settings import load_settings

logger = logging.getLogger(__name__)

# ==================== 常量 ====================

REPORTER = ''
MEAL_ALLOWANCE_PER_DAY = 80  # 餐补上限: 80元/天

# 标准交付表中普通附件的统一显示高度（像素）。只调整 Excel 显示尺寸，
# 原始图片数据保持不变，宽度按原始比例计算。
UNIFIED_HEIGHT = 600
CONFIRMATION_MAX_WIDTH = 820

PAYMENT_KEYWORDS = [
    '支付截图', '付款截图', '支付凭证', '付款凭证',
    '支付记录', '回单', '银行流水', '付款', '支付',
]
# 非发票文件关键字（水单/行程单/支付截图等不作为发票，但仍嵌入 Sheet 3）
NON_INVOICE_KEYWORDS = [
    '水单', '小票', '订单', '对账单', '行程单', '运单明细',
    *PAYMENT_KEYWORDS,
]
PAYMENT_FILE_EXTENSIONS = {'.png', '.jpg', '.jpeg', '.bmp', '.webp', '.tif', '.tiff', '.pdf'}

PROJECT_EXPENSE_TYPE_ORDER = ('客户招待', '快递', '活动', '其他')
COURIER_KEYWORDS = (
    '顺丰', '闪送', '快递', '邮寄', '邮费', '运费', '物流',
    '德邦', '京东物流', '圆通', '中通', '申通', '韵达', 'ems', '邮政',
)
ACTIVITY_KEYWORDS = ('活动用水', '活动', '用水')

# 餐别关键字（从文件名解析）
MEAL_KEYWORDS = ['早餐', '午餐', '晚餐', '下午茶', '咖啡', '茶歇', '夜宵']
CONFIRMATION_KEYWORDS = ['领导确认', '确认', '报备']

# ==================== 样式 ====================

TITLE_FONT = Font(name='Microsoft YaHei', size=14, bold=True, color='C00000')
TITLE_ALIGN = Alignment(horizontal='center', vertical='center', wrap_text=True)
HEADER_FONT = Font(name='Microsoft YaHei', size=10, bold=True, color='FFFFFF')
HEADER_FILL = PatternFill('solid', fgColor='ED7D31')
HEADER_ALIGN = Alignment(horizontal='center', vertical='center', wrap_text=True)
ORANGE_FILL = PatternFill('solid', fgColor='FCE4D6')
YELLOW_FILL = PatternFill('solid', fgColor='FFF2CC')
LIGHT_BLUE_FILL = PatternFill('solid', fgColor='DDEBF7')
NORMAL_FONT = Font(name='Microsoft YaHei', size=10)
CENTER = Alignment(horizontal='center', vertical='center', wrap_text=True)
LEFT_ALIGN = Alignment(horizontal='left', vertical='center', wrap_text=True)
RIGHT_ALIGN = Alignment(horizontal='right', vertical='center', wrap_text=True)

_THIN = Side(border_style='thin', color='808080')
_THICK = Side(border_style='medium', color='000000')
BORDER_THIN = Border(left=_THIN, right=_THIN, top=_THIN, bottom=_THIN)
BORDER_THICK = Border(left=_THICK, right=_THICK, top=_THICK, bottom=_THICK)


# ==================== 数据收集 ====================

def _is_invoice_file(filename: str) -> bool:
    """判断是否为发票文件（排除水单/支付截图等）"""
    return not any(kw in filename for kw in NON_INVOICE_KEYWORDS)


def _is_payment_file(file_path: Path) -> bool:
    """Only payment evidence participates in actual-payment recognition."""
    return (
        file_path.suffix.lower() in PAYMENT_FILE_EXTENSIONS
        and any(keyword in file_path.name for keyword in PAYMENT_KEYWORDS)
    )


def _is_didi_document(file_path: Path) -> bool:
    """Recognize Didi invoices and trip statements by their explicit names."""
    return (
        file_path.is_file()
        and file_path.suffix.lower() == '.pdf'
        and '滴滴' in file_path.name
        and ('发票' in file_path.name or '行程' in file_path.name)
    )


def _find_didi_dirs(parent_dir: Path) -> List[Path]:
    """Find named Didi folders and project folders containing Didi PDFs."""
    directories = {path for path in parent_dir.rglob('滴滴')
                   if path.is_dir() and not is_print_output(path)}
    candidates = [path for path in [parent_dir, *parent_dir.rglob('*')]
                  if path.is_dir() and not is_print_output(path)]
    for directory in candidates:
        if any(_is_didi_document(path) for path in directory.iterdir()):
            directories.add(directory)
    return sorted(directories, key=lambda path: str(path.relative_to(parent_dir)))


def _extract_payment_amount_from_text(text: str) -> Optional[float]:
    """Extract the primary paid amount while ignoring order prices and discounts."""
    if not text or not text.strip():
        return None

    normalized = (
        text.replace(',', '')
        .replace('，', '')
        .replace('−', '-')
        .replace('–', '-')
        .replace('—', '-')
        .replace('￥', '¥')
    )
    lines = [line.strip() for line in normalized.splitlines() if line.strip()]
    direct_patterns = (
        r'(?:实际支付|实付|支付金额|付款金额|交易金额|本次支付|扣款金额|月付付款)'
        r'\s*[：:]?\s*¥?\s*-?\s*(\d{1,7}(?:\.\d{1,2})?)',
    )
    direct_amounts = []
    for pattern in direct_patterns:
        for match in re.finditer(pattern, normalized):
            value = float(match.group(1))
            if 0 < value < 1_000_000:
                direct_amounts.append(value)
    if direct_amounts:
        return round(max(direct_amounts), 2)

    strong_keywords = (
        '实付', '实际支付', '支付金额', '付款金额', '交易金额',
        '本次支付', '支付成功', '付款成功', '扣款金额', '支付合计',
    )
    excluded_keywords = ('优惠', '减免', '折扣', '红包', '立减', '订单金额', '原价', '应付')
    strong_lines = [
        index for index, line in enumerate(lines)
        if any(keyword in line for keyword in strong_keywords)
    ]
    amount_pattern = re.compile(
        r'(?<![\d.])(?P<sign>-)?\s*(?P<currency>¥)?\s*'
        r'(?P<amount>\d{1,7}(?:\.\d{1,2})?)(?![\d.])'
    )
    candidates = []
    for line_index, line in enumerate(lines):
        line_is_strong = any(keyword in line for keyword in strong_keywords)
        line_is_excluded = any(keyword in line for keyword in excluded_keywords)
        for match in amount_pattern.finditer(line):
            raw_amount = match.group('amount')
            has_decimal = '.' in raw_amount
            has_currency = bool(match.group('currency'))
            is_negative = bool(match.group('sign'))
            if not (has_decimal or has_currency or line_is_strong):
                continue

            value = float(raw_amount)
            if value <= 0 or value >= 1_000_000:
                continue

            score = 0
            if is_negative and (has_decimal or has_currency):
                score += 120
            if has_currency:
                score += 80
            if line_is_strong:
                score += 160
            if strong_lines:
                distance = min(abs(line_index - index) for index in strong_lines)
                if distance <= 2:
                    score += 100 - distance * 20
            if line_is_excluded:
                score -= 220
            candidates.append((score, value))

    eligible = [candidate for candidate in candidates if candidate[0] >= 60]
    if not eligible:
        return None
    _, value = max(eligible, key=lambda candidate: (candidate[0], candidate[1]))
    return round(value, 2)


def _extract_payment_amount(file_path: Path) -> Optional[float]:
    """OCR one payment document and return its main paid amount."""
    from core.ocr_engine import recognize_image

    image_path = str(file_path)
    temporary_path = None
    try:
        if file_path.suffix.lower() == '.pdf':
            import tempfile

            image = pdf_to_image(str(file_path), dpi=300)
            if image is None:
                return None
            fd, temporary_path = tempfile.mkstemp(suffix='.png', prefix='payment_')
            os.close(fd)
            image.convert('RGB').save(temporary_path, 'PNG')
            image_path = temporary_path

        text = recognize_image(image_path)
        amount = _extract_payment_amount_from_text(text)
        if amount is None:
            logger.warning("未识别到支付金额: %s", file_path.name)
        else:
            logger.info("识别支付金额 %s: %.2f", file_path.name, amount)
        return amount
    except Exception as e:
        logger.warning("支付金额识别失败 %s: %s", file_path.name, e)
        return None
    finally:
        if temporary_path:
            try:
                os.unlink(temporary_path)
            except OSError:
                pass


def _parse_meal_description(filename: str, cities: List[str]) -> str:
    """
    从客户招待文件名解析费用说明
    例: '1-6月11日午餐1-发票.pdf' → '6月11日合肥驻场，客户午餐'
    """
    name = Path(filename).stem
    city = cities[0] if cities else '驻场'

    # 解析日期: 6月11日
    m_date = re.search(r'(\d{1,2})月(\d{1,2})日', name)
    date_str = f"{m_date.group(0)}" if m_date else ''

    # 解析餐别
    meal_type = ''
    for kw in MEAL_KEYWORDS:
        if kw in name:
            meal_type = kw
            break

    # 组合
    parts = []
    if date_str:
        parts.append(date_str)
    parts.append(city)
    parts.append('驻场' if city != '驻场' else '')
    desc = ''.join(parts)
    if meal_type:
        desc += f'，客户{meal_type}'
    return desc


def _entertainment_group_key(file_path: Path) -> Optional[str]:
    """Group entertainment files by the common prefix before their material type."""
    material_types = (
        '付款截图', '支付截图', '付款凭证', '支付凭证', '支付记录',
        '银行流水', '对账单', '运单明细', '行程单', '发票', '付款', '支付',
        '水单', '小票', '订单', '回单',
    )
    pattern = rf"^(.+?)(?:[\s_\-－—]+)?(?:{'|'.join(material_types)})(?:\d+)?$"
    match = re.match(pattern, file_path.stem)
    if match:
        return match.group(1).strip()
    if file_path.suffix.lower() == '.pdf' and _is_invoice_file(file_path.name):
        return file_path.stem
    return None


def _classify_project_expense(file_path: Path) -> str:
    """Classify non-travel invoices conservatively from explicit path labels."""
    context = ' '.join(file_path.parts).lower()
    if '客户招待' in context or '招待' in context:
        return '客户招待'
    if any(keyword in context for keyword in COURIER_KEYWORDS):
        return '快递'
    if any(keyword in context for keyword in ACTIVITY_KEYWORDS):
        return '活动'
    return '其他'


def _group_project_expenses(invoices: List[Dict]) -> List[Tuple[str, List[Dict]]]:
    """Return project invoices in the stable order used by Sheets 2 and 3."""
    grouped = {fee_type: [] for fee_type in PROJECT_EXPENSE_TYPE_ORDER}
    for invoice in invoices:
        fee_type = invoice.get('expense_type', '其他')
        if fee_type not in grouped:
            fee_type = '其他'
        grouped[fee_type].append(invoice)
    return [
        (fee_type, grouped[fee_type])
        for fee_type in PROJECT_EXPENSE_TYPE_ORDER
        if grouped[fee_type]
    ]


def _project_views(data: Dict) -> List[Dict]:
    """Normalize current and legacy scan data into project-first groups."""
    if data.get('projects'):
        return data['projects']
    return [{
        'name': data.get('project_name', ''),
        'date_range': data.get('date_range'),
        'days': data.get('days'),
        'cities': data.get('cities', []),
        'traffic_invoices': data.get('traffic_invoices', []),
        'meal_invoices': data.get('meal_invoices', []),
        'meal_allowance': None,
        'meal_invoice_total': sum(
            invoice.get('amount', 0) for invoice in data.get('meal_invoices', [])
        ),
        'meal_invoice_missing': None,
        'expense_invoices': data.get('entertainment_invoices', []),
    }]


def _format_rate(value: float) -> str:
    return str(int(value)) if float(value).is_integer() else f"{value:g}"


def _extract_pdf_invoice(pdf_path: Path) -> Dict:
    """Extract invoice fields from PDF text, falling back to OCR for scanned PDFs."""
    text = pdf_to_text(str(pdf_path))
    fields = extract_invoice_fields(text)
    if fields.get('amount', 0.0) == 0.0 and not (text or '').strip():
        ocr_text = pdf_ocr_text(str(pdf_path))
        if ocr_text:
            ocr_fields = extract_invoice_fields(ocr_text)
            for key in ('number', 'date', 'amount', 'invoice_type'):
                if ocr_fields.get(key) and not fields.get(key):
                    fields[key] = ocr_fields[key]
    return fields


def _build_project_meal_rows(project: Dict, meal_rate: float = MEAL_ALLOWANCE_PER_DAY) -> List[Dict]:
    """Build meal invoice rows plus a placeholder for any uncovered allowance."""
    project_name = project['name']
    date_range = project.get('date_range')
    days = project.get('days')
    allowance = project.get('meal_allowance')
    missing = project.get('meal_invoice_missing')
    invoices = project.get('meal_invoices', [])
    segments = project.get('travel_segments') or []
    office_city = project.get('office_city') or OFFICE_CITY

    if segments and allowance is not None:
        invoice_status = (
            f"缺餐费发票¥{missing:.2f}"
            if missing and missing > 0
            else '餐费发票已足额'
        )
        allowance_text = _format_rate(allowance)
        if len(segments) >= 2:
            total_allowance_days = sum(seg['allowance_days'] for seg in segments)
            seg_parts = [
                f"{seg['start'].month}月{seg['start'].day}日-{seg['end'].month}月{seg['end'].day}日"
                f"（{seg['days']}-1={seg['allowance_days']}天）"
                for seg in segments
            ]
            description = (
                f"{project_name}｜出差{len(segments)}段（已剔除回{office_city}时段）："
                f"{'、'.join(seg_parts)}，共{total_allowance_days}天×{_format_rate(meal_rate)}={allowance_text}；"
                f"{invoice_status}"
            )
        else:
            seg = segments[0]
            date_text = f"{seg['start'].month}月{seg['start'].day}日-{seg['end'].month}月{seg['end'].day}日"
            description = (
                f"{project_name}｜{date_text}共{seg['days']}天，"
                f"（{seg['days']}-1）*{_format_rate(meal_rate)}={allowance_text}；{invoice_status}"
            )

        rows = []
        remaining_allowance = float(allowance)
        for invoice in invoices:
            actual_amount = min(invoice['amount'], max(remaining_allowance, 0))
            remaining_allowance = round(remaining_allowance - actual_amount, 2)
            rows.append({
                **invoice,
                'actual_amount': actual_amount,
                'description': description if not rows else '',
            })

        if not rows or (missing is not None and missing > 0):
            rows.append({
                'number': '',
                'date': '',
                'amount': None,
                'actual_amount': float(missing if missing is not None else allowance),
                'project_name': project_name,
                'description': description if not rows else '',
                'is_missing_invoice': True,
            })
        return rows

    if allowance == 0 and date_range is None and not invoices:
        return []

    if date_range and days is not None and allowance is not None:
        start, end = date_range
        date_text = f"{start.month}月{start.day}日-{end.month}月{end.day}日"
        invoice_status = (
            f"缺餐费发票¥{missing:.2f}"
            if missing and missing > 0
            else '餐费发票已足额'
        )
        allowance_text = _format_rate(allowance)
        description = (
            f"{project_name}｜{date_text}共{days}天，"
            f"（{days}-1）*{_format_rate(meal_rate)}={allowance_text}；{invoice_status}"
        )

        rows = []
        remaining_allowance = float(allowance)
        for invoice in invoices:
            actual_amount = min(invoice['amount'], max(remaining_allowance, 0))
            remaining_allowance = round(remaining_allowance - actual_amount, 2)
            rows.append({
                **invoice,
                'actual_amount': actual_amount,
                'description': description if not rows else '',
            })

        if not rows or (missing is not None and missing > 0):
            rows.append({
                'number': '',
                'date': '',
                'amount': None,
                'actual_amount': float(missing if missing is not None else allowance),
                'project_name': project_name,
                'description': description if not rows else '',
                'is_missing_invoice': True,
            })
        return rows

    description = (
        f"{project_name}｜未识别到滴滴行程；出差天数、餐补金额及缺票金额待填写"
    )
    if invoices:
        return [
            {
                **invoice,
                'actual_amount': None,
                'description': description if index == 0 else '',
            }
            for index, invoice in enumerate(invoices)
        ]
    return [{
        'number': '',
        'date': '',
        'amount': None,
        'actual_amount': None,
        'project_name': project_name,
        'description': description,
        'is_missing_invoice': True,
    }]


def _collect_travel_invoices(parent_dir: Path, settings: Optional[Dict] = None) -> Dict:
    """
    扫描差旅文件夹，按费用类型收集发票

    支持的文件夹结构:
      结构 A（直接）:
        parent_dir/
          ├── 滴滴/              # 交通费
          ├── 餐票/ or 餐费/ or 餐补/  # 餐补
          └── 客户招待/ or 招待/      # 客户招待

      结构 B（带个人差旅子目录，混合结构也支持）:
        parent_dir/
          ├── 个人差旅/
          │   ├── 滴滴/
          │   └── 餐补/
          └── 招待/              # 招待可在个人差旅内，也可在根目录
    """
    active_settings = dict(load_settings())
    if settings:
        active_settings.update(settings)
    office_city = active_settings.get('office_city', OFFICE_CITY)
    meal_rate = float(active_settings.get('meal_allowance_per_day', MEAL_ALLOWANCE_PER_DAY))

    # 保留原始目录用于 project_name
    original_dir = parent_dir

    # V1.6.1: 自动检测是否有多一层 "个人差旅" 子目录
    personal_dir = parent_dir / '个人差旅'
    has_personal = personal_dir.is_dir()

    # 辅助函数: 在多个候选目录 + 多个候选名称中查找子目录
    def find_subdir(names: list, search_dirs: list) -> Optional[Path]:
        for base in search_dirs:
            if base is None or not base.is_dir():
                continue
            for name in names:
                d = base / name
                if d.is_dir():
                    return d
        return None

    # 搜索目录优先级: 个人差旅/ 优先，然后根目录
    search_dirs = [personal_dir, original_dir] if has_personal else [original_dir]

    personal_names = {'个人差旅', '滴滴', '餐票', '餐费', '餐补'}
    expense_dir_names = personal_names | {'客户招待', '招待', '快递', '活动', '其他'}
    top_level_project_dirs = [
        child for child in sorted(original_dir.iterdir())
        if child.is_dir()
        and not child.name.startswith('.')
        and child.name not in expense_dir_names
        and not is_print_output(child)
    ]

    def project_name_for_path(path: Path) -> str:
        """Map any nested document directory to its top-level reimbursement project."""
        try:
            relative_parts = path.relative_to(original_dir).parts
        except ValueError:
            return original_dir.name
        if relative_parts and relative_parts[0] not in expense_dir_names:
            return relative_parts[0]
        return original_dir.name

    # 1. 滴滴（交通费）：支持任意项目层级，以及直接放在项目目录中的滴滴文件。
    didi_dirs = _find_didi_dirs(original_dir)
    didi_records = [
        {
            'path': path,
            'project_name': project_name_for_path(path),
            'result': aggregate_event_didi(str(path), office_city=office_city),
        }
        for path in didi_dirs
    ]
    didi_dates = [
        date
        for record in didi_records
        for result in [record['result']]
        if result['date_range']
        for date in result['date_range']
    ]
    didi_cities = []
    for record in didi_records:
        result = record['result']
        for city in result['cities']:
            if city not in didi_cities:
                didi_cities.append(city)
    didi = {
        'trips': [trip for record in didi_records for trip in record['result']['trips']],
        'invoices': [inv for record in didi_records for inv in record['result']['invoices']],
        'date_range': (min(didi_dates), max(didi_dates)) if didi_dates else None,
        'cities': didi_cities,
        'office_cities': list({
            city for record in didi_records for city in record['result']['office_cities']
        }),
        'total_amount': sum(record['result']['total_amount'] for record in didi_records),
    }

    traffic_invoices = []
    unmatched_didi_trips = []
    for record in didi_records:
        result = record['result']
        project_name = record['project_name']
        print_pairs, unmatched = pair_didi_documents(result['invoices'], result.get('print_trips', []))
        trip_cities_by_pdf = {
            entry['source_pdf']: entry.get('cities', [])
            for entry in result.get('print_trips', [])
            if entry.get('source_pdf')
        }
        unmatched_didi_trips.extend(unmatched)
        for inv, print_pair in zip(result['invoices'], print_pairs):
            trip_cities = trip_cities_by_pdf.get(print_pair.get('trip_pdf'))
            traffic_invoices.append({
                **print_pair,
                'number': inv['number'],
                'date': inv['date'],
                'amount': inv['amount'],
                'invoice_type': inv.get('type') or inv.get('invoice_type') or '普票',
                'project_name': project_name,
                'description': (
                    f"{project_name}｜"
                    f"{_build_traffic_desc(inv, result['cities'], office_city, trip_cities=trip_cities)}"
                ),
                'attachments': [],  # 交通费无附属材料
            })

    # 2. 餐补（餐票/餐费/餐补）：每个项目分别收集。
    meal_dir_names = {'餐票', '餐费', '餐补'}
    meal_dirs = {
        path for path in original_dir.rglob('*')
        if path.is_dir() and path.name in meal_dir_names and not is_print_output(path)
    }
    if original_dir.name in meal_dir_names:
        meal_dirs.add(original_dir)
    meal_invoices = []
    for meal_dir in sorted(meal_dirs):
        project_name = project_name_for_path(meal_dir)
        for pdf in sorted(meal_dir.glob('*.pdf')):
            fields = _extract_pdf_invoice(pdf)
            meal_invoices.append({
                'number': fields['number'],
                'date': fields['date'],
                'amount': fields['amount'],
                'invoice_type': fields.get('invoice_type') or '普票',
                'project_name': project_name,
                'source_pdf': str(pdf),
            })

    # 3. 招待项目：个人差旅及其专用目录之外的顶层文件夹都视为独立项目。
    ent_dirs = list(top_level_project_dirs) + [
        original_dir / name for name in ('客户招待', '招待', '快递', '活动', '其他')
        if (original_dir / name).is_dir() and not is_print_output(original_dir / name)
    ]
    if not ent_dirs and has_personal:
        legacy_ent_dir = find_subdir(['客户招待', '招待'], [personal_dir])
        if legacy_ent_dir:
            ent_dirs.append(legacy_ent_dir)
    if not ent_dirs and '招待' in original_dir.name:
        has_root_invoice = any(
            file_path.is_file()
            and file_path.suffix.lower() == '.pdf'
            and _is_invoice_file(file_path.name)
            for file_path in original_dir.iterdir()
        )
        if has_root_invoice:
            ent_dirs.append(original_dir)

    entertainment_invoices = []
    cities_list = [c for c in didi['cities'] if not office_city or c != office_city]
    show_project_name = bool(top_level_project_dirs)
    excluded_names = {'个人差旅', '滴滴', '餐票', '餐费', '餐补'}

    def is_excluded_entertainment_path(path: Path) -> bool:
        if is_print_output(path):
            return True
        relative_parts = path.relative_to(original_dir).parts
        if any(part in excluded_names for part in relative_parts):
            return True
        return any(didi_dir == path or didi_dir in path.parents for didi_dir in didi_dirs)

    for ent_dir in ent_dirs:
        scan_dirs = [ent_dir] + [
            path for path in sorted(ent_dir.rglob('*'))
            if path.is_dir()
            and not path.name.startswith('.')
            and not is_excluded_entertainment_path(path)
        ]
        for scan_dir in scan_dirs:
            # 按共同前缀分组，兼容日期餐别和金额前缀两种命名。
            groups = {}
            for f in sorted(scan_dir.iterdir()):
                if not f.is_file() or _is_didi_document(f):
                    continue
                group_key = _entertainment_group_key(f)
                if group_key is None:
                    continue

                if group_key not in groups:
                    groups[group_key] = {'invoices': [], 'attachments': []}
                if _is_invoice_file(f.name) and f.suffix.lower() == '.pdf':
                    groups[group_key]['invoices'].append(f)
                else:
                    # 水单/支付截图
                    groups[group_key]['attachments'].append(f)

            # 兼容“顺丰电子发票 + 发票运单明细”这类前缀不一致的命名：
            # 当前目录只有一组含发票时，其余孤立材料都归入该发票组。
            invoice_group_keys = [
                key for key, group in groups.items()
                if group['invoices']
            ]
            if len(invoice_group_keys) == 1:
                invoice_group_key = invoice_group_keys[0]
                invoice_group = groups[invoice_group_key]
                for group_key in list(groups):
                    if group_key == invoice_group_key or groups[group_key]['invoices']:
                        continue
                    invoice_group['attachments'].extend(groups[group_key]['attachments'])
                    del groups[group_key]

            # 解析每组发票（同组多张发票全部保留，不覆盖丢票）
            for group_key, group in groups.items():
                if not group['invoices']:
                    continue
                payment_files = [
                    attachment for attachment in group['attachments']
                    if _is_payment_file(attachment)
                ]
                payment_amounts = []
                for attachment in payment_files:
                    payment_amount = _extract_payment_amount(attachment)
                    if payment_amount is not None:
                        payment_amounts.append(payment_amount)

                payment_ocr_failed = bool(payment_files) and len(payment_amounts) != len(payment_files)
                payment_total = (
                    round(sum(payment_amounts), 2)
                    if payment_files and not payment_ocr_failed
                    else None
                )
                if payment_ocr_failed:
                    logger.warning(
                        "组 %s 的支付凭证未完整识别，实际报销金额回退为发票金额",
                        group_key,
                    )

                single_invoice_in_group = len(group['invoices']) == 1
                for idx, pdf in enumerate(group['invoices']):
                    fields = _extract_pdf_invoice(pdf)
                    if single_invoice_in_group and payment_total is not None:
                        actual_amount = round(min(fields['amount'], payment_total), 2)
                    else:
                        actual_amount = fields['amount']

                    expense_type = _classify_project_expense(pdf)
                    if expense_type == '客户招待':
                        description = _parse_meal_description(pdf.name, cities_list)
                    elif expense_type == '快递' and '顺丰' in str(pdf):
                        description = '顺丰快递'
                    elif expense_type == '快递' and '闪送' in str(pdf):
                        description = '闪送'
                    elif expense_type == '活动' and '用水' in str(pdf):
                        description = '活动用水'
                    else:
                        description = group_key
                    project_name = project_name_for_path(pdf)
                    if show_project_name:
                        description = f"{project_name}｜{description}"

                    entertainment_invoices.append({
                        'number': fields['number'],
                        'date': fields['date'],
                        'amount': fields['amount'],
                        'invoice_type': fields.get('invoice_type') or '普票',
                        'payment_amount': payment_total if idx == 0 else None,
                        'payment_ocr_failed': payment_ocr_failed if idx == 0 else False,
                        'actual_amount': actual_amount,
                        'expense_type': expense_type,
                        'project_name': project_name,
                        'description': description,
                        'source_pdf': str(pdf),
                        'attachments': [str(a) for a in group['attachments']] if idx == 0 else [],
                    })

    # 4. 项目信息：每个顶层目录独立计算交通、餐补及其他费用。
    project_names = [path.name for path in top_level_project_dirs]
    for invoice in [*traffic_invoices, *meal_invoices, *entertainment_invoices]:
        project_name = invoice.get('project_name', original_dir.name)
        if project_name not in project_names:
            project_names.append(project_name)
    if not project_names:
        project_names.append(original_dir.name)

    projects = []
    segment_warnings = []
    for project_name in project_names:
        project_didi_records = [
            record for record in didi_records
            if record['project_name'] == project_name
        ]
        project_trips = [
            trip
            for record in project_didi_records
            for trip in record['result'].get('trips', [])
        ]
        project_cities = []
        for record in project_didi_records:
            for city in record['result']['cities']:
                if (not office_city or city != office_city) and city not in project_cities:
                    project_cities.append(city)
        project_office_cities = [
            city
            for record in project_didi_records
            for city in record['result'].get('office_cities', [])
        ]

        has_parsed_rides = any(trip.get('rides') for trip in project_trips)
        if has_parsed_rides:
            travel_segments = compute_travel_segments(project_trips, office_city=office_city)
            project_days = sum(seg['days'] for seg in travel_segments)
            allowance_days = sum(seg['allowance_days'] for seg in travel_segments)
            project_date_range = (
                (travel_segments[0]['start'], travel_segments[-1]['end'])
                if travel_segments else None
            )
            meal_allowance = round(meal_rate * allowance_days, 2)
            for seg in travel_segments:
                if not seg['has_inbound_return'] and seg.get('ended_at_hotel'):
                    city_text = '、'.join(seg['cities']) or '外地'
                    span_text = f"{seg['start'].month}月{seg['start'].day}日-{seg['end'].month}月{seg['end'].day}日"
                    segment_warnings.append(
                        f"{project_name}：{span_text}（{city_text}）末笔行程入住酒店且未识别到返{office_city or '办公地'}记录，"
                        f"暂按{seg['days']}天（餐补{seg['allowance_days']}天）计算，如实际更晚返回请手工核对天数"
                    )
        else:
            project_dates = [
                date
                for record in project_didi_records
                if record['result']['date_range']
                for date in record['result']['date_range']
            ]
            if project_dates and project_office_cities and not project_cities:
                travel_segments = []
                project_date_range = None
                project_days = 0
                meal_allowance = 0.0
            else:
                project_date_range = (
                    (min(project_dates), max(project_dates))
                    if project_dates else None
                )
                project_days = (
                    (project_date_range[1] - project_date_range[0]).days + 1
                    if project_date_range else None
                )
                travel_segments = (
                    [{
                        'start': project_date_range[0],
                        'end': project_date_range[1],
                        'days': project_days,
                        'allowance_days': max(project_days - 1, 0),
                        'cities': list(project_cities),
                        'has_inbound_return': False,
                        'ended_at_hotel': False,
                    }]
                    if project_date_range and project_days is not None else []
                )
                meal_allowance = (
                    round(meal_rate * max(project_days - 1, 0), 2)
                    if project_days is not None else None
                )

        project_meals = [
            invoice for invoice in meal_invoices
            if invoice.get('project_name') == project_name
        ]
        meal_invoice_total = round(sum(invoice['amount'] for invoice in project_meals), 2)
        meal_invoice_missing = (
            round(max(meal_allowance - meal_invoice_total, 0), 2)
            if meal_allowance is not None else None
        )

        projects.append({
            'name': project_name,
            'date_range': project_date_range,
            'days': project_days,
            'travel_segments': travel_segments,
            'office_city': office_city,
            'cities': project_cities,
            'traffic_invoices': [
                invoice for invoice in traffic_invoices
                if invoice.get('project_name') == project_name
            ],
            'meal_invoices': project_meals,
            'meal_allowance': meal_allowance,
            'meal_invoice_total': meal_invoice_total,
            'meal_invoice_missing': meal_invoice_missing,
            'expense_invoices': [
                invoice for invoice in entertainment_invoices
                if invoice.get('project_name') == project_name
            ],
        })

    cities = [c for c in didi['cities'] if not office_city or c != office_city]
    all_segments = [seg for p in projects for seg in p.get('travel_segments', [])]
    if all_segments:
        date_range = (all_segments[0]['start'], all_segments[-1]['end'])
        days = sum(seg['days'] for seg in all_segments)
    else:
        date_range = didi['date_range']
        days = 0
        if date_range and not (didi['office_cities'] and not cities):
            days = (date_range[1] - date_range[0]).days + 1
        elif meal_invoices:
            dates = []
            for inv in meal_invoices:
                if inv['date']:
                    try:
                        dates.append(datetime.strptime(inv['date'], '%Y-%m-%d').date())
                    except ValueError:
                        pass
            if dates:
                date_range = (min(dates), max(dates))
                days = (date_range[1] - date_range[0]).days + 1

    return {
        'project_name': original_dir.name,
        'source_dir': str(original_dir),
        'cities': cities,
        'date_range': date_range,
        'days': days,
        'projects': projects,
        'segment_warnings': segment_warnings,
        'unmatched_didi_trips': unmatched_didi_trips,
        'didi_trips': didi['trips'],
        'traffic_invoices': traffic_invoices,
        'meal_invoices': meal_invoices,
        'entertainment_invoices': entertainment_invoices,
        'settings': active_settings,
    }


def _strip_invoice_buyer_lines(raw_text: str, office_city: str) -> str:
    """Ignore buyer metadata lines so buyer's city (e.g. 北京某公司...) never overrides travel city."""
    kept = []
    for line in raw_text.splitlines():
        if office_city and line.strip().startswith('名称：') and office_city in line and '滴滴' not in line:
            continue
        kept.append(line)
    return '\n'.join(kept)


def _build_traffic_desc(
    inv: Dict,
    all_cities,
    office_city: str = OFFICE_CITY,
    trip_cities: Optional[List[str]] = None,
) -> str:
    """构建交通费说明：优先采用配对行程单的实际乘车城市，其次从销售方/正文推断。"""
    if trip_cities:
        non_office = [c for c in trip_cities if not office_city or c != office_city]
        if non_office:
            return f"{'、'.join(non_office)}市内通行"
        if office_city and office_city in trip_cities:
            return f"{office_city}市内通行"

    raw = _strip_invoice_buyer_lines(inv.get('raw_text', ''), office_city)
    for city in all_cities:
        if office_city and city == office_city:
            continue
        if city in raw:
            return f"{city}市内通行"
    if office_city and (office_city in all_cities or office_city in raw) and office_city in raw:
        return f"{office_city}市内通行"
    return '市内通行'


# ==================== Sheet 1: 财务辅助表使用说明 ====================

def _build_sheet1_instruction(wb: Workbook, settings: Optional[Dict] = None):
    """Sheet 1: 财务辅助表使用说明（通用可配置模板）"""
    active_settings = settings or load_settings()
    ws = wb.create_sheet('财务辅助表使用说明')

    # 列宽
    for i, w in enumerate([2, 18, 4, 22, 8, 8, 8, 8, 12, 4, 10, 10, 14, 16, 2], 1):
        ws.column_dimensions[get_column_letter(i)].width = w

    # 标题
    ws.merge_cells('B1:N1')
    c = ws.cell(row=1, column=2, value='费用报销明细表')
    c.font = Font(name='Microsoft YaHei', size=16, bold=True, color='C00000')
    c.alignment = TITLE_ALIGN

    # 项目名称行
    ws.merge_cells('B2:D2')
    ws.cell(row=2, column=2, value='项目名称').font = Font(name='Microsoft YaHei', size=11, bold=True)
    ws.merge_cells('E2:N2')
    ws.cell(row=2, column=5, value='（必填）').alignment = LEFT_ALIGN

    # 项目地点行
    ws.merge_cells('B3:D3')
    ws.cell(row=3, column=2, value='项目地点').font = Font(name='Microsoft YaHei', size=11, bold=True)
    ws.merge_cells('E3:H3')
    ws.cell(row=3, column=5, value='（必填）').alignment = LEFT_ALIGN
    ws.cell(row=3, column=9, value='项目执行时间').font = Font(name='Microsoft YaHei', size=11, bold=True)
    ws.merge_cells('J3:N3')
    ws.cell(row=3, column=10, value='（必填）').alignment = LEFT_ALIGN

    # 表头
    headers = ['序号', '发票日期', '发票号码\n（填写后六位）', '发票类型\n（普票/专票）',
               '发票金额', '实际报销金额', '费用类型', '费用说明', '', '',
               '报销人', '是否替票', '是否有辅助材料', '财务审核说明']
    # 先写值，再合并 I4:K4（费用说明跨 3 列）
    for i, h in enumerate(headers, 2):
        c = ws.cell(row=4, column=i, value=h)
        c.font = HEADER_FONT
        c.fill = HEADER_FILL
        c.alignment = HEADER_ALIGN
        c.border = BORDER_THIN
    ws.merge_cells('I4:K4')

    # 空行（5-15）
    for r in range(5, 16):
        for col in range(2, 16):
            ws.cell(row=r, column=col).border = BORDER_THIN
        ws.cell(row=r, column=2, value=r - 4).alignment = CENTER

    # 借款金额行
    ws.merge_cells('B16:D16')
    ws.cell(row=16, column=2, value='借款金额').font = Font(name='Microsoft YaHei', size=11, bold=True)
    ws.merge_cells('E16:F16')
    ws.cell(row=16, column=7, value='费用总计').font = Font(name='Microsoft YaHei', size=11, bold=True)
    ws.merge_cells('H16:I16')
    ws.cell(row=16, column=10, value='实际报销支付金额').font = Font(name='Microsoft YaHei', size=11, bold=True)
    ws.merge_cells('J16:K16')
    ws.cell(row=16, column=12, value='=H12-I12' if False else '').alignment = CENTER

    # 财务审核意见
    ws.merge_cells('B17:N17')
    ws.cell(row=17, column=2, value='财务审核意见').font = Font(name='Microsoft YaHei', size=11, bold=True)

    # 重点说明
    ws.merge_cells('B18:N18')
    ws.cell(row=18, column=2, value='重点说明').font = Font(name='Microsoft YaHei', size=11, bold=True, color='C00000')

    instructions = [
        '1、辅助表文件名称：姓名+项目名称+提交日期；',
        '2、含【费用报销明细表】、【媒体报销明细表】、【媒体报销明细表-活动明细】、【审阅辅助材料夹】；',
        '3、表格中【必填项】信息，须详实填写，未按要求填写将予以退回；',
    ]
    for i, text in enumerate(instructions, 19):
        ws.merge_cells(f'B{i}:N{i}')
        ws.cell(row=i, column=2, value=text).alignment = LEFT_ALIGN

    # 填写说明
    ws.merge_cells('B22:N22')
    ws.cell(row=22, column=2, value='填写说明').font = Font(name='Microsoft YaHei', size=11, bold=True, color='C00000')
    fill_instructions = [
        '1、住宿费报销须写入住和退房时间、同住人姓名；',
        '2、交通费、过路费发票分开填写；',
        '3、公关维护宴请或团餐，须注明（人数及人员姓名）【见辅助表】；',
        '4、多张定额费用票据合并填写一条明细；【如停车费】',
        '5、网约车合并开票的填写一条明细表；多人同期报销交票时须分开填写；',
    ]
    for i, text in enumerate(fill_instructions, 23):
        ws.merge_cells(f'B{i}:N{i}')
        ws.cell(row=i, column=2, value=text).alignment = LEFT_ALIGN

    # 票据说明
    ws.merge_cells('B28:N28')
    ws.cell(row=28, column=2, value='票据说明').font = Font(name='Microsoft YaHei', size=11, bold=True, color='C00000')
    special_note = (active_settings.get('special_note') or '').strip()
    bill_items = []
    if special_note:
        bill_items.append(special_note)
    bill_items.extend([
        '费用核销辅助材料不需要打印（包括：付款截图、消费水单等）；',
        '媒体报销的发票须是活动期间、活动往返地；发票背面须有经办人签字；',
    ])
    row_cursor = 29
    for idx, text in enumerate(bill_items, 1):
        ws.merge_cells(f'B{row_cursor}:N{row_cursor}')
        ws.cell(row=row_cursor, column=2, value=f'{idx}、{text}').alignment = LEFT_ALIGN
        row_cursor += 1

    # 交票说明
    ws.merge_cells(f'B{row_cursor}:N{row_cursor}')
    ws.cell(row=row_cursor, column=2, value='交票说明').font = Font(name='Microsoft YaHei', size=11, bold=True, color='C00000')
    row_cursor += 1
    submit_instructions = [
        '1、过路费、出租车票、停车费等票据，须粘贴在发票登记流程单背面；',
        '2、须一并提交（网约车发票+纸质行程单、住宿费+住宿明细、公关维护宴请报备截图）；',
        '3、报销流程单、发票登记流程单、网约车行程单、发票须按顺序整理装订；',
        '4、票据放置顺序要同辅助明细表中费用顺序一致（发票→水单→付款截图）；',
    ]
    for text in submit_instructions:
        ws.merge_cells(f'B{row_cursor}:N{row_cursor}')
        ws.cell(row=row_cursor, column=2, value=text).alignment = LEFT_ALIGN
        row_cursor += 1

    # 财务咨询（仅在设置中配置时填写具体联系人）
    finance_contact = (active_settings.get('finance_contact') or '').strip()
    if finance_contact:
        ws.merge_cells(f'B{row_cursor}:C{row_cursor}')
        ws.cell(row=row_cursor, column=2, value='财务咨询：').font = Font(name='Microsoft YaHei', size=11, bold=True)
        ws.cell(row=row_cursor, column=4, value=finance_contact).font = Font(name='Microsoft YaHei', size=11)


# ==================== Sheet 2: 费用报销明细表 ====================

def _build_sheet2_expense(wb: Workbook, data: Dict, settings: Optional[Dict] = None) -> int:
    """
    Sheet 2: 费用报销明细表
    按费用类型分组：交通费 → 餐补 → 客户招待 → 快递 → 活动 → 其他
    Returns: 总行数
    """
    active_settings = settings or data.get('settings') or load_settings()
    reporter = active_settings.get('reporter', REPORTER)
    office_city = active_settings.get('office_city', OFFICE_CITY)
    meal_rate = float(active_settings.get('meal_allowance_per_day', MEAL_ALLOWANCE_PER_DAY))

    ws = wb.create_sheet('费用报销明细表')

    # 列宽：按标准交付表设置
    for i, w in enumerate([4.16, 6.33, 13.66, 11.83, 8.66, 12.33, 13.5,
                           15.5, 13.83, 7.16, 8.66, 11.16, 5.16, 15.83, 12.83], 1):
        ws.column_dimensions[get_column_letter(i)].width = w
    for row, height in {
        1: 23, 2: 20, 3: 20, 4: 40, 5: 19, 6: 19,
        7: 19, 8: 37, 9: 19, 10: 19,
    }.items():
        ws.row_dimensions[row].height = height

    # 行 1: 标题
    ws.merge_cells('B1:N1')
    c = ws.cell(row=1, column=2, value='费用报销明细表  （营收非营收通用）        ')
    c.font = Font(name='宋体', size=18, bold=True, color='FF0000')
    c.alignment = TITLE_ALIGN

    # 行 2: 项目名称
    ws.merge_cells('B2:D2')
    ws.cell(row=2, column=2, value='项目名称').font = Font(name='宋体', size=11, bold=True)
    ws.merge_cells('E2:N2')
    cities_str = '，'.join(data['cities']) if data['cities'] else office_city
    project_names = [project['name'] for project in _project_views(data)]
    project_name = '、'.join(project_names)
    c = ws.cell(row=2, column=5, value=project_name)
    c.alignment = LEFT_ALIGN
    c.font = Font(name='宋体', size=11, bold=True, color='FF0000')

    # 行 3: 项目地点 + 项目执行时间
    ws.merge_cells('B3:D3')
    ws.cell(row=3, column=2, value='项目地点').font = Font(name='宋体', size=11, bold=True)
    ws.merge_cells('E3:H3')
    ws.cell(row=3, column=5, value=cities_str).alignment = LEFT_ALIGN
    ws.cell(row=3, column=9, value='项目执行时间').font = Font(name='宋体', size=11, bold=True)
    ws.merge_cells('J3:N3')
    all_segments = [seg for p in _project_views(data) for seg in p.get('travel_segments', [])]
    if all_segments:
        date_str = '、'.join(
            f"{seg['start'].month}月{seg['start'].day}日-{seg['end'].month}月{seg['end'].day}日"
            for seg in all_segments
        )
    elif data['date_range']:
        start, end = data['date_range']
        date_str = f"{start.month}月{start.day}日-{end.month}月{end.day}日"
    else:
        date_str = ''
    c = ws.cell(row=3, column=10, value=date_str)
    c.alignment = CENTER
    c.font = Font(name='宋体', size=11, bold=True, color='FF0000')

    # 行 4: 表头
    headers = ['序号', '发票日期', '发票号码\n（填写后六位）', '发票类型\n（普票/专票）',
               '发票金额', '实际报销金额', '费用类型', '费用说明', '', '',
               '报销人', '是否替票', '是否有辅助材料', '财务审核说明']
    # 先写值，再合并 I4:K4（费用说明跨 3 列）
    for i, h in enumerate(headers, 2):
        c = ws.cell(row=4, column=i, value=h)
        c.font = Font(name='宋体', size=11, bold=True)
        c.fill = HEADER_FILL
        c.alignment = HEADER_ALIGN
        c.border = BORDER_THIN
    ws.merge_cells('I4:K4')

    # 数据行
    current_row = 5
    seq = 1
    grand_total_invoice = 0.0
    grand_total_actual = 0.0

    def _write_invoice_row(row_idx: int, seq_num: int, inv: Dict, fee_type: str,
                            desc: str, actual_amount: Optional[float], has_aux: bool,
                            is_first_in_group: bool, is_last_in_group: bool,
                            group_start_row: int) -> int:
        """写一行发票数据，返回下一行号"""
        nonlocal grand_total_invoice, grand_total_actual

        # 标准交付表使用月日文本（如“7月13日”），不写 Excel 日期序号。
        date_text = ''
        if inv.get('date'):
            try:
                d = datetime.strptime(inv['date'], '%Y-%m-%d').date()
                date_text = f"{d.month}月{d.day}日"
            except ValueError:
                date_text = inv['date']

        invoice_type = '' if inv.get('is_missing_invoice') else (inv.get('invoice_type') or '普票')
        row_data = [
            seq_num, date_text, inv.get('number', ''),
            invoice_type,
            inv.get('amount'), actual_amount, fee_type if is_first_in_group else '',
            desc, '', '', reporter if seq_num == 1 else '',
            '否' if seq_num == 1 else '', '是' if seq_num == 1 else '', ''
        ]
        for col, val in enumerate(row_data, 2):
            c = ws.cell(row=row_idx, column=col, value=val)
            c.font = Font(name='宋体', size=11)
            c.border = BORDER_THIN
            if col == 3:  # 日期列
                c.alignment = Alignment(vertical='center')
            elif col == 4:  # 发票号码（文本格式，保留前导零）
                c.alignment = CENTER
                c.number_format = '@'
            elif col == 5:  # 发票类型
                c.alignment = CENTER
            elif col == 6:  # 发票金额
                c.alignment = Alignment(vertical='center')
                c.fill = PatternFill('solid', fgColor='FFFF00')
                if isinstance(val, (int, float)):
                    c.number_format = '0.00'
            elif col == 7:  # 实际报销金额
                c.alignment = CENTER
                if isinstance(val, (int, float)):
                    c.number_format = '0.00'
            elif col == 8:  # 费用类型
                c.alignment = LEFT_ALIGN
                c.fill = LIGHT_BLUE_FILL
                c.font = Font(name='Microsoft YaHei', size=10)
            else:
                c.alignment = CENTER
            if inv.get('is_missing_invoice') and col in (3, 4, 5, 6, 7):
                c.fill = PatternFill('solid', fgColor='FFF2CC')

        # 合并费用类型
        if is_last_in_group and group_start_row != row_idx:
            for col in [8]:
                ws.merge_cells(start_row=group_start_row, end_row=row_idx,
                               start_column=col, end_column=col)
                for r in range(group_start_row, row_idx + 1):
                    ws.cell(row=r, column=col).border = BORDER_THIN

        if isinstance(inv.get('amount'), (int, float)):
            grand_total_invoice += inv['amount']
        if isinstance(actual_amount, (int, float)):
            grand_total_actual += actual_amount
        return row_idx + 1

    description_ranges = []

    def write_group(invoices: List[Dict], fee_type: str, merge_description: bool):
        nonlocal current_row, seq
        if not invoices:
            return
        group_start = current_row
        for index, invoice in enumerate(invoices):
            actual_amount = invoice.get('actual_amount', invoice.get('amount'))
            current_row = _write_invoice_row(
                current_row, seq, invoice, fee_type,
                invoice.get('description', ''), actual_amount,
                has_aux=bool(invoice.get('attachments')),
                is_first_in_group=(index == 0),
                is_last_in_group=(index == len(invoices) - 1),
                group_start_row=group_start,
            )
            seq += 1
        description_ranges.append((
            'group' if merge_description else 'row',
            group_start,
            current_row - 1,
        ))
        if merge_description:
            ws.row_dimensions[group_start].height = 36

    # Each project owns a complete traffic -> meal -> project-expense block.
    for project in _project_views(data):
        write_group(project.get('traffic_invoices', []), '交通费', False)
        write_group(_build_project_meal_rows(project, meal_rate=meal_rate), '餐补', True)
        for fee_type, invoices in _group_project_expenses(
            project.get('expense_invoices', [])
        ):
            write_group(invoices, fee_type, False)

    last_data_row = current_row - 1
    if last_data_row >= 5:
        for mode, start, end in description_ranges:
            if mode == 'group' and start < end:
                ws.merge_cells(start_row=start, end_row=end, start_column=9, end_column=11)
                for r in range(start, end + 1):
                    for col in range(9, 12):
                        ws.cell(row=r, column=col).border = BORDER_THIN
            else:
                for r in range(start, end + 1):
                    ws.merge_cells(start_row=r, end_row=r, start_column=9, end_column=11)
                    for col in range(9, 12):
                        ws.cell(row=r, column=col).border = BORDER_THIN

        for col in [12, 13, 14, 15]:
            ws.merge_cells(start_row=5, end_row=last_data_row, start_column=col, end_column=col)
            for r in range(5, last_data_row + 1):
                ws.cell(row=r, column=col).border = BORDER_THIN

    # === 借款金额 / 费用总计 / 实际报销支付金额 ===
    total_row = current_row
    ws.row_dimensions[total_row].height = 15
    ws.merge_cells(f'B{total_row}:D{total_row}')
    ws.cell(row=total_row, column=2, value='借款金额').font = Font(name='宋体', size=11, bold=True)
    ws.merge_cells(f'E{total_row}:F{total_row}')
    ws.cell(row=total_row, column=7, value='费用总计').font = Font(name='宋体', size=12, bold=True)
    sum_expr = f'=SUM(G5:G{last_data_row})' if last_data_row >= 5 else 0
    c = ws.cell(row=total_row, column=8, value=sum_expr)
    c.font = Font(name='宋体', size=11)
    c.alignment = CENTER
    c.number_format = '0.00'
    ws.merge_cells(f'H{total_row}:I{total_row}')
    ws.cell(row=total_row, column=10, value='实际报销支付金额').font = Font(name='宋体', size=11, bold=True)
    ws.merge_cells(f'J{total_row}:K{total_row}')
    ws.merge_cells(f'L{total_row}:N{total_row}')
    c = ws.cell(row=total_row, column=12, value=f'=H{total_row}')
    c.font = Font(name='宋体', size=11)
    c.alignment = CENTER
    c.number_format = '0.00'
    for col in range(2, 15):
        ws.cell(row=total_row, column=col).border = BORDER_THIN

    # 财务审核意见
    review_row = total_row + 1
    ws.row_dimensions[review_row].height = 15
    ws.merge_cells(f'B{review_row}:D{review_row}')
    ws.merge_cells(f'E{review_row}:N{review_row}')
    ws.cell(row=review_row, column=2, value='财务审核意见').font = Font(name='宋体', size=11)
    ws.cell(row=review_row, column=2).fill = PatternFill('solid', fgColor='FFFF00')
    for col in range(2, 15):
        ws.cell(row=review_row, column=col).border = BORDER_THIN

    return seq - 1  # 总行数


# ==================== Sheet 3: 审阅辅助材料夹 ====================


def _find_confirmation_images(parent_dir: Path) -> List[str]:
    """查找领导确认/报备截图，放在辅助材料页顶部。"""
    exts = {'.png', '.jpg', '.jpeg', '.bmp', '.webp', '.pdf'}
    matches = []
    for f in sorted(parent_dir.rglob('*')):
        if is_print_output(f.parent):
            continue
        if not f.is_file() or f.suffix.lower() not in exts:
            continue
        if any(kw in f.name for kw in CONFIRMATION_KEYWORDS):
            matches.append(str(f))
    return matches


def _build_sheet3_attachments(wb: Workbook, data: Dict):
    """Sheet 3: 审阅辅助材料夹 — 嵌入水单/支付截图，按 Sheet 2 顺序"""
    ws = wb.create_sheet('审阅辅助材料夹')

    # 列宽：按标准交付表设置
    for i, w in enumerate([11.16, 13, 13, 16.5, 17.16, 11.66, 13.83, 13, 13], 1):
        ws.column_dimensions[get_column_letter(i)].width = w
    for row, height in {2: 27, 3: 21, 4: 29, 10: 15}.items():
        ws.row_dimensions[row].height = height

    # 操作说明
    ws.cell(row=1, column=1, value='操作说明：').font = Font(name='Microsoft YaHei', size=11, bold=True)
    ws.merge_cells('A2:G2')
    ws.cell(row=2, column=1, value='1、核销辅助材料不需要打印；').alignment = LEFT_ALIGN
    ws.merge_cells('A3:I3')
    ws.cell(row=3, column=1, value='辅助材料包括：费用明细、水单、小票、付款截图、微信沟通记录、公关维护费报备截图、加油照片。').alignment = LEFT_ALIGN
    ws.merge_cells('A4:G4')
    ws.cell(row=4, column=1, value='2、请按照辅助表顺序放置费用附件。').alignment = LEFT_ALIGN

    ws.cell(row=6, column=1, value='领导确认').font = Font(name='宋体', size=11)

    def _embed_image_source(
        image_source,
        row: int,
        col: int,
        target_height: Optional[int] = None,
        max_width: Optional[int] = None,
    ):
        xl_img = XlImage(image_source)
        original_width = float(xl_img.width)
        original_height = float(xl_img.height)
        if target_height and original_height > 0:
            scale = target_height / original_height
            xl_img.height = target_height
            xl_img.width = original_width * scale
        if max_width and xl_img.width > max_width:
            scale = max_width / xl_img.width
            xl_img.width = max_width
            xl_img.height *= scale
        ws.add_image(xl_img, f"{get_column_letter(col)}{row}")

    def _load_image_sources(file_path: str) -> List:
        if file_path.lower().endswith('.pdf'):
            pages = pdf_to_images(file_path, dpi=240)
            sources = []
            for pil_img in pages:
                buf = BytesIO()
                pil_img.convert('RGB').save(buf, 'PNG')
                buf.seek(0)
                sources.append(buf)
            return sources

        with PILImage.open(file_path) as source_image:
            exif = source_image.getexif()
            orientation = exif.get(274, 1) if exif else 1
            fmt = (source_image.format or '').lower()
            if orientation != 1 or fmt not in {'png', 'jpeg', 'gif'}:
                # 修正手机竖拍 EXIF 旋转，并兼容 iPhone MPO 等非标准格式
                transposed = ImageOps.exif_transpose(source_image)
                buf = BytesIO()
                transposed.convert('RGB').save(buf, 'PNG')
                buf.seek(0)
                return [buf]
        return [file_path]

    confirmation_col = 1
    for img_path in _find_confirmation_images(Path(data.get('source_dir', '.'))):
        try:
            for source in _load_image_sources(img_path):
                _embed_image_source(source, 7, confirmation_col, max_width=CONFIRMATION_MAX_WIDTH)
                confirmation_col += 3
                if confirmation_col > 7:
                    break
            if confirmation_col > 7:
                break
        except Exception as e:
            logger.error(f"嵌入确认截图失败 {img_path}: {e}")

    # 按费用顺序收集所有附件。标准交付表中附件从第 24 行开始。
    current_row = 24
    current_col = 1

    # 项目费用附件，按项目及类别顺序与 Sheet 2 保持一致。
    for project in _project_views(data):
        for _, invoices in _group_project_expenses(project.get('expense_invoices', [])):
            for inv in invoices:
                attachments = inv.get('attachments', [])
                if not attachments:
                    continue

                for att_path in attachments:
                    try:
                        for source in _load_image_sources(att_path):
                            _embed_image_source(source, current_row, current_col, target_height=UNIFIED_HEIGHT)
                            current_col += 3
                            if current_col > 7:
                                current_col = 1
                                current_row += 33
                    except Exception as e:
                        logger.error(f"嵌入图片失败 {att_path}: {e}")

                # 每组费用之间空一行
                if current_col != 1:
                    current_col = 1
                    current_row += 33


# ==================== 主入口 ====================

def generate_travel_excel(
    parent_dir: str,
    output_path: str,
    data: Optional[Dict] = None,
    settings: Optional[Dict] = None,
) -> Dict:
    """
    生成差旅报销 Excel（3 sheets 交付格式）

    Returns:
        {
            'events': int,          # 项目数
            'rows': int,            # 数据行数
            'total_invoice': float, # 发票总额
            'total_actual': float,  # 实际报销总额
        }
    """
    parent_dir = Path(parent_dir)
    if not parent_dir.exists():
        raise FileNotFoundError(f"目录不存在: {parent_dir}")

    active_settings = dict(load_settings())
    if settings:
        active_settings.update(settings)
    meal_rate = float(active_settings.get('meal_allowance_per_day', MEAL_ALLOWANCE_PER_DAY))

    logger.info(f"开始生成差旅 Excel: {parent_dir}")

    # 1. 收集发票数据
    if data is None:
        data = _collect_travel_invoices(parent_dir, settings=active_settings)
    logger.info(f"数据收集完成: 项目 {len(_project_views(data))} 个, "
                f"交通费 {len(data['traffic_invoices'])} 张, "
                f"餐费发票 {len(data['meal_invoices'])} 张, "
                f"项目费用 {len(data['entertainment_invoices'])} 张")

    # 2. 创建 Workbook
    wb = Workbook()
    wb.remove(wb.active)  # 删除默认 sheet

    # 3. 构建 3 个 sheets
    _build_sheet1_instruction(wb, settings=active_settings)
    total_rows = _build_sheet2_expense(wb, data, settings=active_settings)
    _build_sheet3_attachments(wb, data)
    wb.calculation.fullCalcOnLoad = True
    wb.calculation.forceFullCalc = True

    # 4. 保存
    wb.save(output_path)
    logger.info(f"Excel 已保存: {output_path}")

    # 5. 计算统计
    total_invoice = sum(inv['amount'] for inv in data['traffic_invoices'])
    total_invoice += sum(inv['amount'] for inv in data['meal_invoices'])
    total_invoice += sum(inv['amount'] for inv in data['entertainment_invoices'])

    total_actual = sum(inv['amount'] for inv in data['traffic_invoices'])
    if data.get('projects'):
        total_actual += sum(
            project['meal_allowance']
            for project in data['projects']
            if project.get('meal_allowance') is not None
        )
    elif data['meal_invoices']:
        meal_cap = meal_rate * max(data['days'] - 1, 0)
        total_meal = sum(m['amount'] for m in data['meal_invoices'])
        total_actual += min(total_meal, meal_cap)
    total_actual += sum(
        inv.get('actual_amount', inv['amount'])
        for inv in data['entertainment_invoices']
    )

    return {
        'events': len(_project_views(data)),
        'rows': total_rows,
        'total_invoice': round(total_invoice, 2),
        'total_actual': round(total_actual, 2),
    }
