# Invoice Helper V1.5.2 - Didi Parser
# Changelog V1.5.2:
#   - 优化: 用共享的 extract_invoice_fields (取最大值=价税合计)
# Changelog V1.5.1:
#   - 优化: 改用 pypdfium2 替代 pdfplumber（更轻更快）
# Changelog V1.4.6:
#   - 新增: 滴滴行程报销单 PDF 解析（纯文本 PDF，无需 OCR）
#   - 新增: 提取项目地点（剔除"北京"，保留出差城市）
#   - 新增: 提取项目执行时间（最早-最晚打车日期）
#   - 新增: 提取滴滴合计金额

import re
import logging
from datetime import date, datetime
from pathlib import Path
from typing import List, Dict, Optional, Set, Tuple

from core.pdf_utils import pdf_to_text, extract_tables_as_text, extract_invoice_fields
from core.settings import load_settings

logger = logging.getLogger(__name__)


def _extract_text(pdf_path: str) -> str:
    """PDF 提取全部页文本（用 pypdfium2）"""
    return pdf_to_text(pdf_path)


def _extract_tables(pdf_path: str) -> List[List[List[str]]]:
    """提取 PDF 表格文本（pypdfium2 按行近似）"""
    return extract_tables_as_text(pdf_path)


# 中国主要城市（用于从滴滴行程单中提取项目地点）
CITIES = {
    '北京', '上海', '广州', '深圳', '合肥', '重庆', '成都', '武汉', '杭州', '南京',
    '西安', '苏州', '天津', '青岛', '长沙', '郑州', '沈阳', '大连', '厦门', '福州',
    '济南', '昆明', '拉萨', '南昌', '贵阳', '南宁', '太原', '石家庄', '哈尔滨',
    '长春', '兰州', '银川', '西宁', '乌鲁木齐', '海口', '三亚', '无锡', '佛山',
    '东莞', '珠海', '温州', '泉州', '烟台', '潍坊', '唐山', '保定', '邯郸',
    '秦皇岛', '沧州', '廊坊', '承德', '张家口', '衡水', '邢台', '宁波', '常州',
    '徐州', '南通', '扬州', '盐城', '淮安', '连云港', '镇江', '泰州', '宿迁',
    '绍兴', '嘉兴', '湖州', '金华', '衢州', '舟山', '台州', '丽水',
    '桂林', '柳州', '北海', '钦州', '防城港', '玉林', '百色', '贺州',
    '河池', '来宾', '崇左', '琼海', '儋州', '五指山', '文昌', '万宁', '东方',
    '惠州', '中山', '江门', '肇庆', '汕头', '湛江', '茂名', '清远', '揭阳', '潮州',
    '梅州', '河源', '汕尾', '阳江', '韶关', '云浮',
    '芜湖', '蚌埠', '淮南', '马鞍山', '淮北', '铜陵', '安庆', '黄山', '滁州',
    '阜阳', '宿州', '六安', '亳州', '池州', '宣城',
    '洛阳', '开封', '新乡', '焦作', '安阳', '南阳', '商丘', '许昌', '信阳',
    '宜昌', '襄阳', '荆州', '黄冈', '孝感', '十堰', '荆门', '咸宁', '恩施',
    '绵阳', '德阳', '宜宾', '泸州', '南充', '乐山', '达州', '眉山', '资阳', '攀枝花',
    '株洲', '湘潭', '衡阳', '岳阳', '常德', '郴州', '张家界', '怀化', '永州', '邵阳',
    '赣州', '九江', '上饶', '景德镇', '宜春', '吉安', '抚州', '萍乡', '新余', '鹰潭',
    '漳州', '莆田', '龙岩', '三明', '南平', '宁德',
    '威海', '淄博', '临沂', '济宁', '泰安', '德州', '聊城', '滨州', '东营', '枣庄', '日照', '菏泽',
    '呼和浩特', '包头', '鄂尔多斯', '赤峰', '通辽', '呼伦贝尔',
    '大庆', '齐齐哈尔', '牡丹江', '佳木斯', '黑河', '漠河',
    '吉林', '延吉', '四平', '通化', '白山', '松原', '白城',
    '鞍山', '抚顺', '本溪', '丹东', '锦州', '营口', '盘锦', '葫芦岛',
    '咸阳', '宝鸡', '渭南', '延安', '榆林', '汉中', '安康',
    '大理', '丽江', '曲靖', '玉溪', '保山', '西双版纳', '香格里拉',
    '遵义', '安顺', '毕节', '六盘水', '凯里',
    '大同', '运城', '临汾', '晋中', '长治', '晋城',
    '天水', '酒泉', '嘉峪关', '敦煌', '张掖',
    '克拉玛依', '喀什', '伊犁', '库尔勒', '阿克苏', '吐鲁番', '阿勒泰',
    '香港', '澳门', '台北',
}

# 默认公司办公地（可通过设置修改）
OFFICE_CITY = '北京'

DATE_PATTERN = re.compile(r'行程起止日期[:：]\s*(\d{4}-\d{2}-\d{2})\s*至\s*(\d{4}-\d{2}-\d{2})')
TOTAL_PATTERN = re.compile(r'共\s*(\d+)\s*笔行程[，,\s]*合计\s*([\d,]+\.\d{1,2}|[\d,]+)\s*元')
APPLY_PATTERN = re.compile(r'申请日期[:：]\s*(\d{4}-\d{2}-\d{2})')
RIDE_START_PATTERN = re.compile(r'(?:^|\n)\s*(\d+)\s+\S+\s+(\d{2})-(\d{2})\s+(\d{2}):(\d{2})\b')
RIDE_BODY_PATTERN = re.compile(r'周[一二三四五六日天]\s+([^\s]+)\s+(.+)')
RIDE_TRAILING_STATS_PATTERN = re.compile(r'\s+\d+(?:\.\d+)?\s+[\d,]+\.\d{2}(?:\s+.*)?$')

HUB_KEYWORDS = (
    '机场', '航站楼', 'T1', 'T2', 'T3',
    '火车站', '高铁站', '客运站', '进站口', '出站口', '候车区',
    '国内出发', '国际出发', '国内到达', '国际到达',
    '虹桥站', '清河站', '昌平北站', '通州站', '亦庄站', '黄村站',
)
HOTEL_KEYWORDS = ('酒店', '宾馆', '饭店', '民宿', '公寓', '招待所', '大厦')

# 城市列关键字（滴滴表头）
CITY_COL_KEYWORDS = ['城市']


def _find_column_index(header_row: List[str], keywords: List[str]) -> int:
    """在表头行中找到含关键字的列索引"""
    for i, cell in enumerate(header_row):
        if cell is None:
            continue
        cell_clean = str(cell).replace('\n', '').strip()
        for kw in keywords:
            if kw in cell_clean:
                return i
    return -1


def _extract_cities_from_tables(tables: List[List[List[str]]]) -> Set[str]:
    """
    V1.4.6: 从滴滴行程单表格中提取"城市"列的所有值
    关键修复: 只读"城市"列，不被"起点"列里的"杭州路"误识为城市
    """
    cities = set()
    for table in tables:
        if not table or len(table) < 2:
            continue
        header = table[0]
        col_idx = _find_column_index(header, CITY_COL_KEYWORDS)
        if col_idx < 0:
            continue
        # 读数据行
        for row in table[1:]:
            if col_idx >= len(row):
                continue
            cell = row[col_idx]
            if cell is None:
                continue
            cell_clean = str(cell).replace('\n', '').replace('市', '').strip()
            if cell_clean in CITIES:
                cities.add(cell_clean)
    return cities


def _resolve_ride_date(month: int, day: int, start_date: date, end_date: date) -> Optional[date]:
    """Resolve MM-DD within [start_date, end_date], including year rollovers."""
    years = [start_date.year] if start_date.year == end_date.year else [start_date.year, end_date.year]
    for year in years:
        try:
            candidate = date(year, month, day)
        except ValueError:
            continue
        if start_date <= candidate <= end_date:
            return candidate
    try:
        return date(end_date.year, month, day)
    except ValueError:
        return None


def _split_origin_destination(route_text: str) -> Tuple[str, str]:
    """Split Didi origin/destination fields anchored around `landmark|detail` pipes."""
    cleaned = route_text.strip()
    if '|' in cleaned:
        last_pipe = cleaned.rfind('|')
        left_of_pipe = cleaned[:last_pipe]
        space_before_dest = left_of_pipe.rfind(' ')
        if space_before_dest > 0:
            return cleaned[:space_before_dest].strip(), cleaned[space_before_dest + 1:].strip()
        first_pipe = cleaned.find('|')
        if first_pipe != last_pipe:
            space_after_first = cleaned.find(' ', first_pipe)
            if 0 < space_after_first < last_pipe:
                return cleaned[:space_after_first].strip(), cleaned[space_after_first + 1:].strip()
    parts = cleaned.split()
    if len(parts) >= 2:
        mid = len(parts) // 2
        return ' '.join(parts[:mid]), ' '.join(parts[mid:])
    return cleaned, ''


def _is_transport_hub(place: str, city: str = '') -> bool:
    """Detect airports and intercity railway stations while ignoring subway stops."""
    if not place:
        return False
    normalized = re.sub(r'地铁站', '', place)
    if any(keyword in normalized for keyword in HUB_KEYWORDS):
        return True
    if city:
        if re.search(rf'{re.escape(city)}(?:[东西南北]|朝阳|丰台|大兴|亦庄)?站', normalized):
            return True
    return bool(re.search(r'(?<!地铁)(?<!公交)(?<!加油)站(?:[-－—]|$|\s)', normalized))


def _classify_ride_role(origin: str, destination: str, city: str) -> str:
    origin_hub = _is_transport_hub(origin, city)
    dest_hub = _is_transport_hub(destination, city)
    if dest_hub and not origin_hub:
        return 'outbound'
    if origin_hub and not dest_hub:
        return 'inbound'
    if origin_hub and dest_hub:
        return 'transfer'
    return 'local'


def _extract_rides_from_text(text: str, start_date: date, end_date: date) -> List[Dict]:
    """Parse individual Didi ride records (`date`, `time`, `city`, `role`, etc.)."""
    matches = list(RIDE_START_PATTERN.finditer(text))
    rides: List[Dict] = []
    for index, match in enumerate(matches):
        month = int(match.group(2))
        day = int(match.group(3))
        ride_time = f"{match.group(4)}:{match.group(5)}"
        ride_date = _resolve_ride_date(month, day, start_date, end_date)
        if ride_date is None:
            continue

        block_start = match.end()
        block_end = matches[index + 1].start() if index + 1 < len(matches) else len(text)
        block_lines = [line.strip() for line in text[block_start:block_end].splitlines() if line.strip()]
        body_match = RIDE_BODY_PATTERN.search(' '.join(block_lines))
        if not body_match:
            continue
        city_token = body_match.group(1).replace('市', '').strip()
        city = city_token if city_token in CITIES else next((c for c in CITIES if city_token.startswith(c)), '')
        if not city:
            continue

        # Join wrapped lines after the city token without inserting spaces inside split CJK nouns.
        raw_after_city = text[block_start:block_end]
        city_pos = raw_after_city.find(body_match.group(1))
        tail_lines = [line.strip() for line in raw_after_city[city_pos + len(body_match.group(1)):].splitlines() if line.strip()]
        joined_parts: List[str] = []
        for line in tail_lines:
            if not joined_parts:
                joined_parts.append(line)
            elif '|' in line.split(' ', 1)[0] or re.match(r'^\d+(?:\.\d+)?\s+[\d,]+\.\d{2}', line):
                joined_parts.append(' ' + line)
            else:
                # Continuation of wrapped place name; preserve space only if line begins with ASCII/digit.
                joined_parts.append((' ' if line[0].isascii() else '') + line)
        route_clean = RIDE_TRAILING_STATS_PATTERN.sub('', ''.join(joined_parts)).strip()
        origin, destination = _split_origin_destination(route_clean)
        rides.append({
            'date': ride_date,
            'time': ride_time,
            'city': city,
            'origin': origin,
            'destination': destination,
            'role': _classify_ride_role(origin, destination, city),
            'ended_at_hotel': any(kw in destination for kw in HOTEL_KEYWORDS),
        })
    return rides


def parse_didi_trip(trip_pdf: str) -> Optional[Dict]:
    """
    解析单张滴滴行程报销单 PDF (V1.4.6+)
    - 行程起止/笔数/合计/逐笔行程 走文本解析
    - 城市优先从逐笔行程或表格"城市"列提取

    Returns:
        dict: {
            'date_range': (datetime, datetime),
            'apply_date': datetime,
            'trip_count': int,
            'total_amount': float,
            'cities': Set[str],
            'rides': List[Dict],
        }
    """
    text = _extract_text(trip_pdf)
    if not text:
        return None

    # 1. 行程起止日期
    m_range = DATE_PATTERN.search(text)
    if not m_range:
        logger.warning(f"未找到行程起止日期 in {trip_pdf}")
        return None

    try:
        start_date = datetime.strptime(m_range.group(1), '%Y-%m-%d').date()
        end_date = datetime.strptime(m_range.group(2), '%Y-%m-%d').date()
    except ValueError:
        return None

    # 2. 笔数 + 合计金额
    m_total = TOTAL_PATTERN.search(text)
    trip_count = int(m_total.group(1)) if m_total else 0
    total_amount = float(m_total.group(2).replace(',', '')) if m_total else 0.0

    # 3. 申请日期
    m_apply = APPLY_PATTERN.search(text)
    apply_date = None
    if m_apply:
        try:
            apply_date = datetime.strptime(m_apply.group(1), '%Y-%m-%d').date()
        except ValueError:
            pass

    # 4. 逐笔解析行程（精确获取每笔日期、城市与机场/车站方向）
    rides = _extract_rides_from_text(text, start_date, end_date)
    cities = {ride['city'] for ride in rides}
    if not cities:
        tables = _extract_tables(trip_pdf)
        cities = _extract_cities_from_tables(tables)
    if not cities:
        logger.warning(f"表格未解析出城市，回退到文本: {trip_pdf}")
        cities = _extract_cities_from_text_fallback(text)

    return {
        'date_range': (start_date, end_date),
        'apply_date': apply_date,
        'trip_count': trip_count,
        'total_amount': total_amount,
        'cities': cities,
        'rides': rides,
    }


def _extract_cities_from_text_fallback(text: str) -> Set[str]:
    """V1.4.6 兜底: 文本方式提取城市（仅作 fallback）"""
    cities = set()
    for city in CITIES:
        if city in text:
            # 排除路名场景：判断"杭州"前后是否为"路|街|大道|区"
            for match in re.finditer(re.escape(city), text):
                start = max(0, match.start() - 3)
                end = min(len(text), match.end() + 3)
                context = text[start:end]
                if any(road in context for road in ['路', '街', '大道', '区', '站']):
                    continue
                cities.add(city)
                break
    return cities


def parse_didi_invoice(invoice_pdf: str) -> Optional[Dict]:
    """
    解析滴滴电子发票 PDF（普通发票）
    V1.5.2: 用共享的稳健解析器（处理列错位 PDF）

    Returns:
        dict: {
            'number': str,        # 发票号码（后6位）
            'date': str,          # 开票日期 (YYYY-MM-DD)
            'type': str,          # 普票
            'amount': float,      # 金额
            'raw_text': str,
        }
    """
    text = _extract_text(invoice_pdf)
    fields = extract_invoice_fields(text)
    number = fields['number']
    date = fields['date']
    amount = fields['amount']

    return {
        'number': number,
        'date': date,
        'type': fields.get('invoice_type') or '普票',
        'amount': amount,
        'raw_text': text[:500],
    }


def aggregate_event_didi(didi_dir: str, office_city: Optional[str] = None) -> Dict:
    """
    聚合一个差旅事件下的所有滴滴行程单 + 发票

    Args:
        didi_dir: 滴滴子目录路径 (含 滴滴出行行程报销单*.pdf + 滴滴电子发票*.pdf)
        office_city: 办公地城市名（默认从本地设置读取）

    Returns:
        {
            'trips': [...],          # 所有行程单 (按字母序)
            'invoices': [...],        # 所有电子发票
            'date_range': (min, max), # 整个事件的起止
            'cities': List[str],      # 出差城市（按行程金额降序，最主要的城市在前）
            'office_cities': List[str], # 出现办公地的子集
            'total_amount': float,    # 滴滴费用合计（来自所有行程单）
        }
    """
    if office_city is None:
        office_city = load_settings().get('office_city', OFFICE_CITY)
    didi_dir = Path(didi_dir)
    if not didi_dir.exists():
        return {
            'trips': [],
            'invoices': [],
            'date_range': None,
            'cities': [],
            'office_cities': [],
            'total_amount': 0.0,
        }

    trips = []
    print_trips = []
    invoices = []
    # 用 dict 跟踪每个城市的估算行程金额，按金额降序排，确保主出差城市在前
    city_amounts: Dict[str, float] = {}
    office_cities: set = set()
    all_dates = []
    total_amount = 0.0

    for pdf in sorted(p for p in didi_dir.iterdir() if p.is_file() and p.suffix.lower() == '.pdf'):
        name = pdf.name
        if '行程' in name:
            t = parse_didi_trip(str(pdf))
            print_trips.append({
                'source_pdf': str(pdf),
                'total_amount': t.get('total_amount') if t else None,
                'cities': sorted(t.get('cities', ())) if t else [],
            })
            if t:
                t.setdefault('source_pdf', str(pdf))
                trips.append(t)
                all_dates.extend(t['date_range'])
                total_amount += t['total_amount']
                city_count = len(t['cities'])
                share = (t['total_amount'] / city_count) if city_count else 0.0
                for c in t['cities']:
                    city_amounts[c] = city_amounts.get(c, 0.0) + share
                    if office_city and c == office_city:
                        office_cities.add(c)
        elif '发票' in name:
            inv = parse_didi_invoice(str(pdf))
            if inv:
                inv['source_pdf'] = str(pdf)
                invoices.append(inv)

    date_range = None
    if all_dates:
        date_range = (min(all_dates), max(all_dates))

    # V1.6.1: 城市按行程金额降序排（驻场主要城市排第一）
    cities_sorted = sorted(city_amounts.keys(),
                          key=lambda c: city_amounts[c],
                          reverse=True)

    return {
        'trips': trips,
        'print_trips': print_trips,
        'invoices': invoices,
        'date_range': date_range,
        'cities': cities_sorted,
        'office_cities': list(office_cities),
        'total_amount': total_amount,
    }


def compute_travel_segments(trips: List[Dict], office_city: Optional[str] = OFFICE_CITY) -> List[Dict]:
    """
    Split Didi trips into actual out-of-town travel segments, excluding intermediate
    stays in `office_city`.

    - Office outbound rides (home/office -> airport/station) start or split a trip.
    - Office inbound rides (airport/station -> home/office) close the active trip.
    - Pure local office rides split/close any earlier unclosed segment.
    - Only segments with at least one non-office-city ride count as business travel.
    """
    all_rides = [ride for trip in trips for ride in (trip.get('rides') or ())]
    if not all_rides:
        return []

    def role_rank(ride: Dict) -> int:
        is_office = bool(office_city and ride['city'] == office_city)
        role = ride.get('role', 'local')
        if is_office and role == 'outbound':
            return 0
        if not is_office:
            return 1
        if is_office and role == 'inbound':
            return 2
        return 3

    ordered = sorted(all_rides, key=lambda r: (r['date'], r.get('time', ''), role_rank(r)))
    segments: List[Dict] = []
    active: Optional[Dict] = None

    def finalize_active(end_date: date, *, has_inbound_return: bool) -> None:
        nonlocal active
        if active is None:
            return
        if active['cities']:
            days = (end_date - active['start']).days + 1
            segments.append({
                'start': active['start'],
                'end': end_date,
                'days': days,
                'allowance_days': max(days - 1, 0),
                'cities': list(active['cities']),
                'has_inbound_return': has_inbound_return,
                'ended_at_hotel': active['last_ended_at_hotel'] and not has_inbound_return,
            })
        active = None

    for ride in ordered:
        ride_date = ride['date']
        city = ride['city']
        is_office = bool(office_city and city == office_city)
        role = ride.get('role', 'local')

        if is_office:
            if role == 'outbound':
                if active is not None:
                    if active['start'] < ride_date or active['cities']:
                        finalize_active(active['last_away'] or active['start'], has_inbound_return=False)
                if active is None:
                    active = {
                        'start': ride_date,
                        'last_away': None,
                        'cities': [],
                        'last_ended_at_hotel': False,
                    }
            elif role == 'inbound':
                if active is not None and active['cities']:
                    end_day = max(ride_date, active['last_away'] or ride_date)
                    finalize_active(end_day, has_inbound_return=True)
            else:
                if active is not None:
                    if active['cities'] and (active['last_away'] or active['start']) < ride_date:
                        finalize_active(active['last_away'] or active['start'], has_inbound_return=False)
        else:
            if active is None:
                active = {
                    'start': ride_date,
                    'last_away': ride_date,
                    'cities': [city],
                    'last_ended_at_hotel': bool(ride.get('ended_at_hotel')),
                }
            else:
                active['last_away'] = ride_date
                if city not in active['cities']:
                    active['cities'].append(city)
                active['last_ended_at_hotel'] = bool(ride.get('ended_at_hotel'))

    if active is not None and active['cities']:
        finalize_active(active['last_away'] or active['start'], has_inbound_return=False)

    return segments
