# Invoice Helper - PDF Utilities
# 统一 PDF 处理：使用 pypdfium2 提取文本、渲染图片、提取发票字段

import logging
import os
import re as _re
import tempfile
import unicodedata
from typing import Optional, List, Tuple

logger = logging.getLogger(__name__)

try:
    import pypdfium2 as pdfium
    _AVAILABLE = True
except ImportError:
    _AVAILABLE = False
    logger.warning("pypdfium2 not installed, PDF features unavailable")


def is_available() -> bool:
    return _AVAILABLE


def pdf_to_text(pdf_path: str) -> str:
    """提取 PDF 全部页文本（按页拼接）"""
    if not _AVAILABLE:
        return ''
    try:
        with pdfium.PdfDocument(pdf_path) as doc:
            texts = []
            for i in range(len(doc)):
                page = doc[i]
                textpage = page.get_textpage()
                text = textpage.get_text_range() or ''
                texts.append(text)
                textpage.close()
                page.close()
            return '\n'.join(texts)
    except Exception as e:
        logger.error(f"PDF text extract failed {pdf_path}: {e}")
        return ''


def pdf_page_to_image(pdf_path: str, page_index: int = 0, scale: float = 2.0):
    """将 PDF 指定页渲染为 PIL Image（scale=2.0 ≈ 144 DPI）"""
    if not _AVAILABLE:
        return None
    try:
        with pdfium.PdfDocument(pdf_path) as doc:
            if page_index < 0 or page_index >= len(doc):
                return None
            page = doc[page_index]
            bitmap = page.render(scale=scale)
            pil_img = bitmap.to_pil().copy()
            bitmap.close()
            page.close()
            return pil_img
    except Exception as e:
        logger.error(f"PDF render failed {pdf_path}: {e}")
        return None


def pdf_first_page_to_image(pdf_path: str, dpi: int = 150):
    """首页转 PIL Image，dpi 控制清晰度"""
    scale = dpi / 72.0
    return pdf_page_to_image(pdf_path, page_index=0, scale=scale)


def pdf_to_images(pdf_path: str, dpi: int = 150, max_pages: int = 10) -> List:
    """将 PDF 所有页（最多 max_pages 页）渲染为 PIL Image 列表"""
    if not _AVAILABLE:
        return []
    images = []
    scale = dpi / 72.0
    try:
        with pdfium.PdfDocument(pdf_path) as doc:
            count = min(len(doc), max_pages)
            for i in range(count):
                page = doc[i]
                bitmap = page.render(scale=scale)
                images.append(bitmap.to_pil().copy())
                bitmap.close()
                page.close()
    except Exception as e:
        logger.error(f"PDF multi-page render failed {pdf_path}: {e}")
    return images


def pdf_ocr_text(pdf_path: str, dpi: int = 240) -> str:
    """对扫描型 PDF 首页执行 OCR 兜底提取文本"""
    try:
        if not os.path.isfile(pdf_path) or os.path.getsize(pdf_path) == 0:
            return ''
    except OSError:
        return ''
    pil_img = pdf_first_page_to_image(pdf_path, dpi=dpi)
    if pil_img is None:
        return ''
    tmp_path = None
    try:
        from core.ocr_engine import recognize_image
        fd, tmp_path = tempfile.mkstemp(suffix='.png', prefix='pdf_ocr_')
        os.close(fd)
        pil_img.convert('RGB').save(tmp_path, 'PNG')
        return recognize_image(tmp_path) or ''
    except Exception as e:
        logger.warning(f"PDF OCR fallback failed {pdf_path}: {e}")
        return ''
    finally:
        if tmp_path:
            try:
                os.unlink(tmp_path)
            except OSError:
                pass


def pdf_to_thumbnail(pdf_path: str, size: Tuple[int, int] = (120, 120)):
    """PDF 首页转缩略图 PIL Image"""
    try:
        from PIL import Image
        pil_img = pdf_first_page_to_image(pdf_path, dpi=72)
        if pil_img is None:
            return None
        pil_img.thumbnail(size, Image.Resampling.LANCZOS)
        return pil_img.copy()
    except Exception as e:
        logger.error(f"PDF thumbnail failed {pdf_path}: {e}")
        return None


def get_pdf_info(pdf_path: str) -> Optional[dict]:
    """获取 PDF 基本信息"""
    if not _AVAILABLE:
        return None
    try:
        with pdfium.PdfDocument(pdf_path) as doc:
            page_count = len(doc)
            width = height = 0
            if page_count > 0:
                page = doc[0]
                width = int(page.get_width())
                height = int(page.get_height())
                page.close()
            return {
                'width': width,
                'height': height,
                'format': 'PDF',
                'pages': page_count,
                'path': pdf_path,
                'name': os.path.basename(pdf_path),
            }
    except Exception as e:
        logger.error(f"PDF info failed {pdf_path}: {e}")
        return None


def extract_tables_as_text(pdf_path: str) -> List[List[List[str]]]:
    """提取 PDF 表格（按行分割文本，模拟表格结构）"""
    if not _AVAILABLE:
        return []
    try:
        with pdfium.PdfDocument(pdf_path) as doc:
            all_tables = []
            for i in range(len(doc)):
                page = doc[i]
                textpage = page.get_textpage()
                text = textpage.get_text_range() or ''
                textpage.close()
                page.close()
                rows = []
                for line in text.split('\n'):
                    line = line.strip()
                    if not line:
                        continue
                    cells = _re.split(r'\s{2,}|\t', line)
                    cells = [c.strip() for c in cells if c.strip()]
                    if cells:
                        rows.append(cells)
                if rows:
                    all_tables.append(rows)
            return all_tables
    except Exception as e:
        logger.error(f"PDF table extract failed {pdf_path}: {e}")
        return []


# ==================== 发票字段提取 ====================

_XIAOXIE_PATTERNS = [
    r'[（(]\s*小\s*写\s*[)）]',
    r'小\s*写',
]

_JIATUIHEJI_PATTERNS = [
    r'价\s*税\s*合\s*计',
]

_AMOUNT_NUM_RE = r'(\d{1,3}(?:,\d{3})*(?:\.\d{1,2})|\d+\.\d{1,2})'
_CURRENCY_AMOUNT_RE = _re.compile(r'[¥￥]\s*' + _AMOUNT_NUM_RE)


def _parse_amount_list(matches: List[str]) -> List[float]:
    vals = []
    for raw in matches:
        try:
            val = float(raw.replace(',', ''))
        except ValueError:
            continue
        if 0 < val < 10_000_000:
            vals.append(val)
    return vals


def _extract_invoice_number(text: str) -> str:
    """提取发票号码（返回后6位）"""
    m = _re.search(r'发票\s*号码\s*[：:]?\s*(\d{8,20})', text)
    if m:
        return m.group(1)[-6:]
    candidates = _re.findall(r'(?<!\d)(\d{15,22})(?!\d)', text)
    for c in candidates:
        return c[-6:]
    return ''


def _extract_invoice_date(text: str) -> str:
    """提取开票日期，返回 YYYY-MM-DD"""
    m = _re.search(r'开票\s*日期\s*[：:]?\s*(\d{4})\s*年\s*(\d{1,2})\s*月\s*(\d{1,2})\s*日', text)
    if m:
        return f"{m.group(1)}-{int(m.group(2)):02d}-{int(m.group(3)):02d}"
    m = _re.search(r'(\d{4})\s*年\s*(\d{1,2})\s*月\s*(\d{1,2})\s*日', text)
    if m:
        return f"{m.group(1)}-{int(m.group(2)):02d}-{int(m.group(3)):02d}"
    m = _re.search(r'(\d{4})[年/-](\d{1,2})[月/-](\d{1,2})', text)
    if m:
        return f"{m.group(1)}-{int(m.group(2)):02d}-{int(m.group(3)):02d}"
    return ''


def _extract_invoice_type(text: str) -> str:
    """识别发票类型（专票/普票）"""
    compact = _re.sub(r'\s+', '', text or '')
    if '专用发票' in compact or '专票' in compact:
        return '专票'
    if '普通发票' in compact or '普票' in compact or '通行费' in compact:
        return '普票'
    return ''


def _extract_invoice_amount(text: str) -> float:
    """
    提取发票价税合计金额。
    优先级：
      1. "(小写)" 之后 500 字符内的所有 ¥ 金额取最大值
      2. "价税合计" 之后 500 字符内的所有 ¥ 金额取最大值
      3. 全篇所有 ¥ 金额中的最大值
      4. "合计" 后的首个金额
    """
    if not text:
        return 0.0

    # 1. "小写"之后 500 字符内的所有金额中取最大（使用贪婪窗口）
    for pat in _XIAOXIE_PATTERNS:
        m = _re.search(pat + r'(.{0,500})', text, _re.DOTALL)
        if m:
            vals = _parse_amount_list(_CURRENCY_AMOUNT_RE.findall(m.group(1)))
            if vals:
                return round(max(vals), 2)

    # 2. "价税合计"之后 500 字符内的所有金额取最大
    for pat in _JIATUIHEJI_PATTERNS:
        m = _re.search(pat + r'(.{0,500})', text, _re.DOTALL)
        if m:
            vals = _parse_amount_list(_CURRENCY_AMOUNT_RE.findall(m.group(1)))
            if vals:
                return round(max(vals), 2)

    # 3. 兜底：所有 ¥XX.XX 中的最大值
    vals = _parse_amount_list(_CURRENCY_AMOUNT_RE.findall(text))
    if vals:
        return round(max(vals), 2)

    # 4. 最终兜底：找"合计"后第一个数字
    m = _re.search(r'合\s*计\s*[：:]?\s*[¥￥]?\s*' + _AMOUNT_NUM_RE, text)
    if m:
        vals = _parse_amount_list([m.group(1)])
        if vals:
            return round(vals[0], 2)

    return 0.0


def extract_invoice_fields(text: str) -> dict:
    """
    从发票文本中统一提取字段
    Returns: {number, date, amount, invoice_type}
    """
    normalized = unicodedata.normalize('NFKC', text or '')
    return {
        'number': _extract_invoice_number(normalized),
        'date': _extract_invoice_date(normalized),
        'amount': _extract_invoice_amount(normalized),
        'invoice_type': _extract_invoice_type(normalized),
    }
