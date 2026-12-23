"""Smart Chinese city extraction for invoices with Didi trip cross-inference."""
import re
import unicodedata
from collections import Counter
from datetime import date
from pathlib import Path
from typing import Dict, Iterable, List, Optional, Tuple

from core.didi_parser import CITIES, parse_didi_trip

# 20 位全电发票号第 3-4 位对应直辖市代码（省级代码无法确定具体地级市，仅用于四大直辖市兜底）
_MUNICIPALITY_CODES = {
    '11': '北京',
    '12': '天津',
    '31': '上海',
    '50': '重庆',
}

# 按长度降序编译正则，避免短城市名误截长城市名（如“哈尔滨”优先于短词）
_SORTED_CITIES = sorted(CITIES, key=len, reverse=True)
_CITY_PATTERN = re.compile('|'.join(re.escape(c) for c in _SORTED_CITIES))

# 常见街道/路名误匹配排除（例如“南京路”、“杭州路”、“北京西路”）
_ROAD_SUFFIX_RE = re.compile(r'^(?:东|西|南|北|中)?(?:路|街|大道|巷|胡同|道|桥|广场|大厦|饭店|菜|烤鸭)')


def _find_cities_in_text(text: str) -> List[str]:
    if not text:
        return []
    found = []
    for match in _CITY_PATTERN.finditer(text):
        city = match.group(0)
        after = text[match.end():match.end() + 5]
        # 若后面紧跟“路/街/大道”等，说明是路名而非城市名（如“合肥市南京路”）
        if _ROAD_SUFFIX_RE.match(after):
            continue
        found.append(city)
    return found


def extract_city_from_filename(file_path: str) -> str:
    """从文件名独立分段提取明确城市名（如 '天津-滴滴出行行程报销单-39.2.pdf' -> '天津'）。"""
    stem = unicodedata.normalize('NFKC', Path(file_path).stem)
    parts = [p.strip() for p in re.split(r'[-－—_\s()（）\[\]【】]+', stem) if p.strip()]
    for part in parts:
        cleaned = part[:-1] if part.endswith('市') and len(part) >= 3 else part
        if cleaned in CITIES:
            return cleaned
    return ''


def _extract_seller_section(text: str) -> str:
    """
    提取发票中的销售方区块，剔除购买方区块，
    避免购买方公司名/地址里的城市（如“北京XX科技有限公司”）污染外地餐饮/打车票。
    """
    normalized = unicodedata.normalize('NFKC', text or '')
    lines = [line.strip() for line in normalized.splitlines() if line.strip()]
    if not lines:
        return ''

    seller_lines: List[str] = []
    in_seller = False
    for line in lines:
        compact = re.sub(r'\s+', '', line)
        # 一行里同时出现“购买方”和“销售方”（数电发票左右并排布局）：只取销售方右侧
        if '销售方' in compact or '销方' in compact:
            in_seller = True
            idx = max(line.rfind('销售方'), line.rfind('销方'))
            if idx >= 0:
                seller_lines.append(line[idx:])
            continue
        if in_seller:
            if any(stop in compact for stop in ('价税合计', '备注', '开票人', '项目名称', '货物或应税劳务')):
                in_seller = False
                continue
            seller_lines.append(line)

    # 补充显式的“销方名称 / 销售方名称”行（兼容数电票竖排或两栏提取）
    for m in re.finditer(r'(?:销\s*售\s*方|销\s*方)\s*(?:信息|名称)?[：:\s]*([^\n]{2,60})', normalized):
        seller_lines.append(m.group(1))

    # 兼容左右两栏文本：若某行包含两个“名称：”，后一个通常是销售方名称
    for line in lines:
        names = re.findall(r'名\s*称\s*[：:]\s*([^\s：:]{2,40})', line)
        if len(names) >= 2:
            seller_lines.append(names[-1])

    # 兼容数电发票竖排提取（“销\n售\n方\n信\n息”跨行拆开）
    vert = re.search(r'销\s*售\s*方\s*(?:信\s*息)?([\s\S]{0,220})', normalized)
    if vert:
        snippet = re.split(r'价\s*税\s*合\s*计|备\s*注|开\s*票\s*人', vert.group(1))[0]
        seller_lines.append(snippet)

    # 全文若出现两次“名称：”，第一次是购买方，第二次是销售方
    all_names = re.findall(r'名\s*称\s*[：:]\s*([^\n：:]{2,45})', normalized)
    if len(all_names) >= 2:
        seller_lines.append(all_names[1])

    return '\n'.join(seller_lines)


def _extract_tax_bureau_city(text: str) -> str:
    """从发票抬头监制章（国家税务总局XX市税务局 / XX市电子税务局）提取城市。"""
    normalized = unicodedata.normalize('NFKC', text or '')
    compact = re.sub(r'\s+', '', normalized)
    for pattern in (
        r'国家税务总局([\u4e00-\u9fff]{2,8}?)(?:市|地区)?税务局',
        r'([\u4e00-\u9fff]{2,6}?)(?:市)?电子税务局',
    ):
        for m in re.finditer(pattern, compact):
            region = m.group(1)
            cities = _find_cities_in_text(region)
            if cities:
                return cities[0]
    return ''


def _municipality_from_invoice_number(invoice_number: str) -> str:
    num = re.sub(r'\D', '', invoice_number or '')
    if len(num) == 20:
        return _MUNICIPALITY_CODES.get(num[2:4], '')
    return ''


def extract_city_from_invoice(
    text: str,
    *,
    invoice_number: str = '',
    file_path: str = '',
    trip_pdf: Optional[str] = None,
) -> Tuple[str, str]:
    """
    提取单张发票的开票地区，返回 (city, source_note)。
    注意：绝不回退到常驻办公城市；无法判定时返回 ('', '')。
    优先级：
      1. 关联的滴滴行程单城市列
      2. 发票销售方名称/地址中的城市（屏蔽购买方公司名）
      3. 发票监制章税务局城市（如国家税务总局合肥市税务局）
      4. 文件名中显式标注的城市分段
      5. 20 位全电发票号的直辖市代码（北京/天津/上海/重庆）
    """
    # 1. 滴滴行程单城市列最准确
    if trip_pdf and Path(trip_pdf).is_file():
        try:
            trip = parse_didi_trip(trip_pdf)
            if trip:
                ride_cities = [r.get('city', '').strip() for r in (trip.get('rides') or []) if r.get('city')]
                if ride_cities:
                    return Counter(ride_cities).most_common(1)[0][0], 'didi_trip'
                cities = sorted(trip.get('cities') or ())
                if cities:
                    return cities[0], 'didi_trip'
        except Exception:
            pass

    # 2. 销售方名称/地址
    seller_text = _extract_seller_section(text)
    seller_cities = _find_cities_in_text(seller_text)
    if seller_cities:
        return seller_cities[0], 'seller'

    # 3. 税务局监制章
    tax_city = _extract_tax_bureau_city(text)
    if tax_city:
        return tax_city, 'tax_bureau'

    # 4. 文件名显式城市分段
    if file_path:
        fname_city = extract_city_from_filename(file_path)
        if fname_city:
            return fname_city, 'filename'

    # 5. 20 位全电票直辖市代码
    muni = _municipality_from_invoice_number(invoice_number)
    if muni:
        return muni, 'invoice_code'

    return '', ''


def _parse_iso_date(value) -> Optional[date]:
    if not value:
        return None
    if isinstance(value, date):
        return value
    m = re.search(r'(\d{4})[-/](\d{1,2})[-/](\d{1,2})', str(value))
    if not m:
        return None
    try:
        return date(int(m.group(1)), int(m.group(2)), int(m.group(3)))
    except ValueError:
        return None


def infer_missing_cities_from_batch(
    rows: List[Dict],
    *,
    didi_date_cities: Optional[Iterable[Tuple[str, str]]] = None,
    max_day_gap: int = 2,
) -> None:
    """
    对仍未识别出开票地区的发票（如无地址餐饮小票），利用同批次滴滴行程日期或同日已识别发票反推城市。
    仍无法判定时保持空字符串 ''，绝不硬填常驻城市。
    """
    didi_dated: List[Tuple[date, str]] = []
    didi_all_cities: List[str] = []
    for d_str, city in (didi_date_cities or ()):
        if not city:
            continue
        didi_all_cities.append(city)
        parsed = _parse_iso_date(d_str)
        if parsed:
            didi_dated.append((parsed, city))

    # 收集行内已知的打车城市与所有已知日期城市
    row_dated_didi: List[Tuple[date, str]] = []
    row_dated_other: List[Tuple[date, str]] = []
    for row in rows:
        city = (row.get('city') or '').strip()
        if not city:
            continue
        is_taxi = row.get('_is_taxi') or ('交通' in str(row.get('category', ''))) or ('打车' in str(row.get('category', '')))
        if is_taxi:
            didi_all_cities.append(city)
        parsed = _parse_iso_date(row.get('iso_date') or row.get('date') or '')
        if parsed:
            if is_taxi:
                row_dated_didi.append((parsed, city))
            else:
                row_dated_other.append((parsed, city))

    all_didi_dated = didi_dated + row_dated_didi
    unique_didi_cities = set(didi_all_cities)

    for row in rows:
        if (row.get('city') or '').strip():
            continue
        row_date = _parse_iso_date(row.get('iso_date') or row.get('date') or '')

        inferred = ''
        # 1. 优先匹配同日或 ±max_day_gap 天内最近的滴滴行程城市
        if row_date and all_didi_dated:
            best_gap = max_day_gap + 1
            same_gap_cities: List[str] = []
            for d, city in all_didi_dated:
                gap = abs((d - row_date).days)
                if gap < best_gap:
                    best_gap = gap
                    same_gap_cities = [city]
                elif gap == best_gap:
                    same_gap_cities.append(city)
            if best_gap <= max_day_gap and same_gap_cities:
                inferred = Counter(same_gap_cities).most_common(1)[0][0]

        # 2. 次选：若整批滴滴行程仅发生在同一个城市，直接沿用该出差城市
        if not inferred and len(unique_didi_cities) == 1:
            inferred = next(iter(unique_didi_cities))

        # 3. 再次选：同日其他已识别发票的唯一城市
        if not inferred and row_date and row_dated_other:
            same_day = [c for d, c in row_dated_other if d == row_date]
            if len(set(same_day)) == 1:
                inferred = same_day[0]

        if inferred:
            row['city'] = inferred
            row['city_source'] = 'inferred_from_didi'
