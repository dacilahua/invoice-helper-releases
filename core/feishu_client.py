"""Stdlib-only Feishu OpenAPI client: Device Flow OAuth, Wiki/Sheets & media upload."""
import base64
import json
import logging
import mimetypes
import os
import re
import ssl
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple

from core.settings import feishu_auth_path

logger = logging.getLogger(__name__)

FEISHU_API_BASE = 'https://open.feishu.cn'
FEISHU_ACCOUNTS_BASE = 'https://accounts.feishu.cn'

DEFAULT_FEISHU_SCOPES = (
    'offline_access '
    'auth:user.id:read '
    'wiki:wiki:readonly '
    'sheets:spreadsheet.meta:read '
    'sheets:spreadsheet:read '
    'sheets:spreadsheet:write_only '
    'drive:file:upload'
)

MAX_MEDIA_UPLOAD_BYTES = 20 * 1024 * 1024  # Feishu upload_all 20MB limit
_RATE_LIMIT_CODES = {99991400, 99991403, 1061045, 90221}


class FeishuError(RuntimeError):
    """Readable Feishu API / authentication error."""

    def __init__(self, message: str, code: Optional[int] = None, raw: Any = None):
        super().__init__(message)
        self.code = code
        self.raw = raw


def _ssl_context() -> ssl.SSLContext:
    """Build an SSL context that works inside macOS PyInstaller bundles."""
    for ca_candidate in ('/etc/ssl/cert.pem', '/private/etc/ssl/cert.pem'):
        if os.path.isfile(ca_candidate):
            try:
                return ssl.create_default_context(cafile=ca_candidate)
            except Exception:
                pass
    try:
        import certifi  # type: ignore
        return ssl.create_default_context(cafile=certifi.where())
    except Exception:
        return ssl.create_default_context()


def _http_request(
    method: str,
    url: str,
    *,
    headers: Optional[Dict[str, str]] = None,
    body: Optional[bytes] = None,
    timeout: float = 30.0,
    max_retries: int = 3,
) -> Tuple[int, Dict[str, Any]]:
    req_headers = {'User-Agent': 'InvoiceHelper/1.14'}
    if headers:
        req_headers.update(headers)

    last_exc: Optional[Exception] = None
    for attempt in range(max_retries + 1):
        req = urllib.request.Request(url, data=body, headers=req_headers, method=method)
        try:
            with urllib.request.urlopen(req, timeout=timeout, context=_ssl_context()) as resp:
                status = resp.status
                raw_bytes = resp.read()
        except urllib.error.HTTPError as exc:
            status = exc.code
            raw_bytes = exc.read()
            if status in (429, 502, 503, 504) and attempt < max_retries:
                time.sleep(min(8.0, 0.8 * (2 ** attempt)))
                continue
        except (urllib.error.URLError, TimeoutError, OSError) as exc:
            last_exc = exc
            if attempt < max_retries:
                time.sleep(min(6.0, 0.7 * (2 ** attempt)))
                continue
            raise FeishuError(f'连接飞书失败，请检查网络：{exc}') from exc

        try:
            payload = json.loads(raw_bytes.decode('utf-8')) if raw_bytes else {}
        except Exception:
            payload = {'raw_text': raw_bytes.decode('utf-8', errors='replace')[:500]}

        code = payload.get('code') if isinstance(payload, dict) else None
        if code in _RATE_LIMIT_CODES and attempt < max_retries:
            time.sleep(min(8.0, 0.9 * (2 ** attempt)))
            continue
        return status, payload

    raise FeishuError(f'飞书请求重试后仍失败：{last_exc}')


def _api_json(
    method: str,
    path: str,
    *,
    access_token: str,
    params: Optional[Dict[str, Any]] = None,
    data: Optional[Dict[str, Any]] = None,
    timeout: float = 30.0,
) -> Dict[str, Any]:
    url = f'{FEISHU_API_BASE}{path}'
    if params:
        query = urllib.parse.urlencode({k: v for k, v in params.items() if v is not None})
        if query:
            url = f'{url}?{query}'
    headers = {'Authorization': f'Bearer {access_token}'}
    body = None
    if data is not None:
        headers['Content-Type'] = 'application/json; charset=utf-8'
        body = json.dumps(data, ensure_ascii=False).encode('utf-8')
    status, payload = _http_request(method, url, headers=headers, body=body, timeout=timeout)
    code = payload.get('code') if isinstance(payload, dict) else None
    if status >= 400 or (code is not None and code != 0):
        msg = _friendly_api_error(status, payload)
        raise FeishuError(msg, code=code if isinstance(code, int) else status, raw=payload)
    return payload


def _friendly_api_error(status: int, payload: Any) -> str:
    if not isinstance(payload, dict):
        return f'飞书接口返回异常（HTTP {status}）'
    code = payload.get('code')
    msg = payload.get('msg') or payload.get('error_description') or payload.get('error') or ''
    if code in (99991663, 99991668, 99991677, 20003, 20004) or status == 401:
        return '飞书登录已失效，请在「设置 → 飞书同步」中重新登录。'
    if code in (131006, 99991672, 99991679) or status == 403:
        return f'飞书权限不足或无权编辑该表格（{code}）：{msg}'
    if code in _RATE_LIMIT_CODES or status == 429:
        return '飞书接口请求过于频繁，请稍后重试。'
    return f'飞书接口错误（{code or status}）：{msg or "请稍后重试"}'


# ==================== 本地 Token 存储 ====================

def load_feishu_auth() -> Dict[str, Any]:
    path = feishu_auth_path()
    try:
        if not path.is_file():
            return {}
        data = json.loads(path.read_text(encoding='utf-8'))
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def save_feishu_auth(auth_data: Dict[str, Any]) -> None:
    path = feishu_auth_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(auth_data, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')
    try:
        os.chmod(path, 0o600)
    except OSError:
        pass


def clear_feishu_auth() -> None:
    path = feishu_auth_path()
    try:
        if path.is_file():
            path.unlink()
    except OSError:
        pass


# ==================== OAuth Device Flow ====================

def start_device_auth(
    app_id: str,
    app_secret: str,
    scopes: str = DEFAULT_FEISHU_SCOPES,
) -> Dict[str, Any]:
    """发起飞书 OAuth 2.0 Device Authorization，返回浏览器授权链接和 device_code。"""
    app_id = (app_id or '').strip()
    app_secret = (app_secret or '').strip()
    if not app_id or not app_secret:
        raise FeishuError('请先填写飞书 App ID 和 App Secret（或导入团队配置码）。')

    basic = base64.b64encode(f'{app_id}:{app_secret}'.encode('utf-8')).decode('ascii')
    form = urllib.parse.urlencode({
        'client_id': app_id,
        'scope': scopes,
    }).encode('utf-8')
    status, payload = _http_request(
        'POST',
        f'{FEISHU_ACCOUNTS_BASE}/oauth/v1/device_authorization',
        headers={
            'Authorization': f'Basic {basic}',
            'Content-Type': 'application/x-www-form-urlencoded',
        },
        body=form,
    )
    if status >= 400 or 'device_code' not in payload:
        raise FeishuError(_friendly_api_error(status, payload), raw=payload)
    return {
        'device_code': payload['device_code'],
        'user_code': payload.get('user_code', ''),
        'verification_uri': payload.get('verification_uri', ''),
        'verification_uri_complete': (
            payload.get('verification_uri_complete')
            or payload.get('verification_uri')
            or ''
        ),
        'expires_in': int(payload.get('expires_in', 240)),
        'interval': max(2, int(payload.get('interval', 5))),
    }


def poll_device_token(
    app_id: str,
    app_secret: str,
    device_code: str,
) -> Tuple[str, Dict[str, Any]]:
    """
    轮询一次 Device Flow 授权结果。
    返回 (status_str, payload):
      - 'ok': 登录成功，payload 含 access_token / refresh_token / expires_in
      - 'pending': 用户尚未在浏览器确认
      - 'slow_down': 需增大轮询间隔
    """
    form = urllib.parse.urlencode({
        'grant_type': 'urn:ietf:params:oauth:grant-type:device_code',
        'device_code': device_code,
        'client_id': app_id.strip(),
        'client_secret': app_secret.strip(),
    }).encode('utf-8')
    status, payload = _http_request(
        'POST',
        f'{FEISHU_API_BASE}/open-apis/authen/v2/oauth/token',
        headers={'Content-Type': 'application/x-www-form-urlencoded'},
        body=form,
        max_retries=1,
    )
    if status < 400 and payload.get('access_token'):
        return 'ok', payload
    err = str(payload.get('error', '') or '')
    if err == 'authorization_pending':
        return 'pending', payload
    if err == 'slow_down':
        return 'slow_down', payload
    if err == 'access_denied':
        raise FeishuError('已取消飞书授权。')
    if err == 'expired_token':
        raise FeishuError('飞书授权链接已过期，请重新点击登录。')
    raise FeishuError(_friendly_api_error(status, payload), raw=payload)


def refresh_user_token(app_id: str, app_secret: str, refresh_token: str) -> Dict[str, Any]:
    """用 refresh_token 静默续期 user_access_token。"""
    form = urllib.parse.urlencode({
        'grant_type': 'refresh_token',
        'refresh_token': refresh_token,
        'client_id': app_id.strip(),
        'client_secret': app_secret.strip(),
    }).encode('utf-8')
    status, payload = _http_request(
        'POST',
        f'{FEISHU_API_BASE}/open-apis/authen/v2/oauth/token',
        headers={'Content-Type': 'application/x-www-form-urlencoded'},
        body=form,
    )
    if status >= 400 or not payload.get('access_token'):
        raise FeishuError('飞书登录态已过期，请在设置里重新点击「登录飞书」。', raw=payload)
    return payload


def fetch_user_info(access_token: str) -> Dict[str, str]:
    """获取当前登录飞书用户姓名与 open_id。"""
    try:
        resp = _api_json('GET', '/open-apis/authen/v1/user_info', access_token=access_token)
        data = resp.get('data') or {}
        return {
            'name': str(data.get('name') or data.get('en_name') or '').strip(),
            'open_id': str(data.get('open_id') or '').strip(),
        }
    except Exception as exc:
        logger.warning('Fetch Feishu user info failed: %s', exc)
        return {'name': '', 'open_id': ''}


def persist_token_response(app_id: str, token_payload: Dict[str, Any]) -> Dict[str, Any]:
    now = time.time()
    access_token = token_payload['access_token']
    expires_in = int(token_payload.get('expires_in', 7200))
    refresh_token = token_payload.get('refresh_token', '')
    refresh_expires_in = int(token_payload.get('refresh_token_expires_in', 2592000))
    user_info = fetch_user_info(access_token)
    auth = {
        'app_id': app_id.strip(),
        'access_token': access_token,
        'expires_at': now + max(60, expires_in - 120),
        'refresh_token': refresh_token,
        'refresh_expires_at': now + max(300, refresh_expires_in - 300) if refresh_token else 0,
        'user_name': user_info.get('name', ''),
        'open_id': user_info.get('open_id', ''),
        'scope': token_payload.get('scope', ''),
    }
    save_feishu_auth(auth)
    return auth


_TENANT_TOKEN_CACHE: Dict[str, Tuple[str, float]] = {}


def get_tenant_access_token(app_id: str, app_secret: str) -> str:
    """获取企业自建应用 tenant_access_token（机器人免登录模式，带内存缓存）。"""
    app_id = (app_id or '').strip()
    app_secret = (app_secret or '').strip()
    if not app_id or not app_secret:
        raise FeishuError('请先填写飞书 App ID 和 App Secret（或导入团队配置码）。')

    cache_key = f'{app_id}:{app_secret[:6]}'
    cached = _TENANT_TOKEN_CACHE.get(cache_key)
    if cached and time.time() < cached[1]:
        return cached[0]

    body = json.dumps({'app_id': app_id, 'app_secret': app_secret}).encode('utf-8')
    status, payload = _http_request(
        'POST',
        f'{FEISHU_API_BASE}/open-apis/auth/v3/tenant_access_token/internal',
        headers={'Content-Type': 'application/json; charset=utf-8'},
        body=body,
    )
    code = payload.get('code') if isinstance(payload, dict) else None
    token = payload.get('tenant_access_token') if isinstance(payload, dict) else ''
    if status >= 400 or (code is not None and code != 0) or not token:
        raise FeishuError(f'获取飞书机器人凭证失败：{_friendly_api_error(status, payload)}', raw=payload)
    expire = int(payload.get('expire', 7200))
    _TENANT_TOKEN_CACHE[cache_key] = (token, time.time() + max(60, expire - 180))
    return token


def is_feishu_ready(settings: Dict[str, Any], auth: Optional[Dict[str, Any]] = None) -> bool:
    """判断当前飞书配置是否已具备直接同步条件（兼容机器人免登录与个人登录）。"""
    url = (settings.get('feishu_url') or '').strip()
    app_id = (settings.get('feishu_app_id') or '').strip()
    app_secret = (settings.get('feishu_app_secret') or '').strip()
    if not (url and app_id):
        return False
    if (settings.get('feishu_auth_mode') or 'bot') == 'bot':
        return bool(app_secret)
    auth_data = auth if auth is not None else load_feishu_auth()
    return bool(auth_data and auth_data.get('access_token'))


def get_valid_access_token(settings: Dict[str, Any]) -> Tuple[str, Dict[str, Any]]:
    """返回可用的飞书访问令牌：机器人模式取 tenant_access_token，个人模式取 user_access_token。"""
    app_id = (settings.get('feishu_app_id') or '').strip()
    app_secret = (settings.get('feishu_app_secret') or '').strip()
    auth_mode = (settings.get('feishu_auth_mode') or 'bot').strip()

    if auth_mode == 'bot':
        token = get_tenant_access_token(app_id, app_secret)
        return token, {
            'mode': 'bot',
            'user_name': (settings.get('reporter') or '').strip(),
        }

    auth = load_feishu_auth()
    if not auth or not auth.get('access_token'):
        raise FeishuError('尚未登录飞书，请先在「设置 → 飞书同步」中登录。')
    if app_id and auth.get('app_id') and auth['app_id'] != app_id:
        raise FeishuError('飞书应用配置已变更，请在「设置 → 飞书同步」中重新登录。')

    now = time.time()
    if now < float(auth.get('expires_at', 0)):
        return auth['access_token'], auth

    refresh_token = auth.get('refresh_token', '')
    if not refresh_token or now >= float(auth.get('refresh_expires_at', 0)):
        raise FeishuError('飞书登录已过期，请在「设置 → 飞书同步」中重新登录。')
    if not app_id or not app_secret:
        raise FeishuError('缺少飞书应用凭证，无法自动续期，请检查团队飞书配置。')

    refreshed = refresh_user_token(app_id, app_secret, refresh_token)
    updated = persist_token_response(app_id, refreshed)
    if not updated.get('user_name') and auth.get('user_name'):
        updated['user_name'] = auth['user_name']
        save_feishu_auth(updated)
    return updated['access_token'], updated


# ==================== URL 解析、工作表查询与写入 ====================

def parse_feishu_url(url: str) -> Dict[str, str]:
    """解析飞书 /wiki/ 或 /sheets/ 链接，提取类型、token 和 ?sheet= 参数。"""
    cleaned = (url or '').strip()
    if not cleaned:
        raise FeishuError('请先在设置中填写飞书表格链接。')
    parsed = urllib.parse.urlparse(cleaned)
    query = urllib.parse.parse_qs(parsed.query)
    sheet_id = (query.get('sheet') or [''])[0].strip()

    m = re.search(r'/wiki/([A-Za-z0-9_-]+)', parsed.path)
    if m:
        return {'kind': 'wiki', 'token': m.group(1), 'sheet_id': sheet_id}
    m = re.search(r'/(?:sheets|spreadsheets)/([A-Za-z0-9_-]+)', parsed.path)
    if m:
        return {'kind': 'sheet', 'token': m.group(1), 'sheet_id': sheet_id}
    # 兼容直接粘贴裸 token
    if re.fullmatch(r'[A-Za-z0-9_-]{16,64}', cleaned):
        return {'kind': 'sheet', 'token': cleaned, 'sheet_id': ''}
    raise FeishuError('无法识别该飞书表格链接，请粘贴完整的飞书 /wiki/ 或 /sheets/ 地址。')


def parse_feishu_folder_url(url: str) -> str:
    """解析飞书云空间文件夹链接（/drive/folder/<token>），返回 folder_token。"""
    cleaned = (url or '').strip()
    if not cleaned:
        raise FeishuError('尚未配置飞书安装包目录链接。')
    parsed = urllib.parse.urlparse(cleaned)
    m = re.search(r'/drive/folder/([A-Za-z0-9_-]+)', parsed.path)
    if m:
        return m.group(1)
    if re.fullmatch(r'[A-Za-z0-9_-]{16,64}', cleaned):
        return cleaned
    raise FeishuError('请粘贴飞书云盘文件夹链接（形如 https://xxx.feishu.cn/drive/folder/...）。')


def list_drive_folder_files(
    folder_token: str,
    access_token: str,
    *,
    max_pages: int = 5,
) -> List[Dict[str, Any]]:
    """列出飞书云空间指定文件夹下的文件列表（用于国内飞书更新源检测新版 DMG）。"""
    files: List[Dict[str, Any]] = []
    page_token = ''
    for _ in range(max_pages):
        params: Dict[str, Any] = {
            'folder_token': folder_token,
            'page_size': 200,
            'order_by': 'EditedTime',
            'direction': 'DESC',
        }
        if page_token:
            params['page_token'] = page_token
        resp = _api_json(
            'GET',
            '/open-apis/drive/v1/files',
            access_token=access_token,
            params=params,
        )
        data = resp.get('data') or {}
        files.extend(data.get('files') or [])
        if not data.get('has_more') or not data.get('next_page_token'):
            break
        page_token = str(data['next_page_token'])
    return files


def resolve_spreadsheet(url: str, access_token: str) -> Dict[str, str]:
    """将飞书 Wiki 或 Sheets 链接解析为真实的 spreadsheet_token。"""
    info = parse_feishu_url(url)
    if info['kind'] == 'sheet':
        return {
            'spreadsheet_token': info['token'],
            'title': '',
            'url_sheet_id': info['sheet_id'],
        }
    resp = _api_json(
        'GET',
        '/open-apis/wiki/v2/spaces/get_node',
        access_token=access_token,
        params={'token': info['token']},
    )
    node = (resp.get('data') or {}).get('node') or {}
    obj_type = node.get('obj_type', '')
    obj_token = node.get('obj_token', '')
    if obj_type != 'sheet' or not obj_token:
        raise FeishuError(f'该知识库链接不是飞书电子表格（实际类型：{obj_type or "未知"}）。')
    return {
        'spreadsheet_token': obj_token,
        'title': str(node.get('title') or ''),
        'url_sheet_id': info['sheet_id'],
    }


def list_sheets(
    spreadsheet_token: str,
    access_token: str,
    *,
    include_hidden: bool = False,
) -> List[Dict[str, Any]]:
    """查询电子表格中的工作表列表。"""
    resp = _api_json(
        'GET',
        f'/open-apis/sheets/v3/spreadsheets/{spreadsheet_token}/sheets/query',
        access_token=access_token,
    )
    raw_sheets = (resp.get('data') or {}).get('sheets') or []
    result = []
    for item in raw_sheets:
        hidden = bool(item.get('hidden', False))
        if hidden and not include_hidden:
            continue
        grid = item.get('grid_properties') or {}
        result.append({
            'sheet_id': str(item.get('sheet_id') or ''),
            'title': str(item.get('title') or ''),
            'index': int(item.get('index', 0)),
            'hidden': hidden,
            'row_count': int(grid.get('row_count', 0)),
            'column_count': int(grid.get('column_count', 0)),
        })
    result.sort(key=lambda s: s['index'])
    return result


def read_sheet_values(
    spreadsheet_token: str,
    sheet_id: str,
    cell_range: str,
    access_token: str,
    *,
    render_option: str = 'FormattedValue',
) -> List[List[Any]]:
    """读取电子表格指定区域单元格值。"""
    full_range = urllib.parse.quote(f'{sheet_id}!{cell_range}', safe='!:')
    resp = _api_json(
        'GET',
        f'/open-apis/sheets/v2/spreadsheets/{spreadsheet_token}/values/{full_range}',
        access_token=access_token,
        params={'valueRenderOption': render_option},
    )
    value_range = (resp.get('data') or {}).get('valueRange') or {}
    return value_range.get('values') or []


def read_all_sheet_rows(
    spreadsheet_token: str,
    sheet_id: str,
    col_end: str,
    access_token: str,
    *,
    row_count: Optional[int] = None,
    chunk_size: int = 1000,
) -> List[List[Any]]:
    """分页读取工作表全部有效行（覆盖中间空行与合并行，避免漏读表尾数据）。"""
    total_rows = row_count
    if not total_rows:
        sheets = list_sheets(spreadsheet_token, access_token, include_hidden=True)
        matched = next((s for s in sheets if s['sheet_id'] == sheet_id), None)
        total_rows = int(matched.get('row_count') or 1500) if matched else 1500
    total_rows = max(1, min(total_rows, 20000))

    all_rows: List[List[Any]] = []
    start = 1
    while start <= total_rows:
        end = min(total_rows, start + chunk_size - 1)
        chunk = read_sheet_values(
            spreadsheet_token, sheet_id, f'A{start}:{col_end}{end}', access_token,
        )
        all_rows.extend(chunk)
        # 若该分片实际返回行数少于请求行数，补足占位保持行号对齐
        expected_len = end - start + 1
        if len(chunk) < expected_len:
            all_rows.extend([[] for _ in range(expected_len - len(chunk))])
        start = end + 1
    return all_rows


def _row_has_any_value(row: List[Any]) -> bool:
    for cell in row:
        if cell is None:
            continue
        if isinstance(cell, str):
            if cell.strip():
                return True
        elif isinstance(cell, list):
            if any(
                (isinstance(seg, dict) and str(seg.get('text') or seg.get('fileToken') or '').strip())
                or (not isinstance(seg, dict) and str(seg).strip())
                for seg in cell
            ):
                return True
        elif isinstance(cell, dict):
            if str(cell.get('text') or cell.get('fileToken') or '').strip():
                return True
        else:
            return True
    return False


def find_last_non_empty_row(
    spreadsheet_token: str,
    sheet_id: str,
    col_end: str,
    access_token: str,
    *,
    row_count: Optional[int] = None,
) -> Tuple[int, int]:
    """
    扫描工作表 A..col_end 全部行，返回 (last_non_empty_row, total_row_count)。
    用于把 values_append 锚定到真实表尾，避免插入到上方合并单元格或中间空行中。
    """
    rows = read_all_sheet_rows(
        spreadsheet_token, sheet_id, col_end, access_token, row_count=row_count,
    )
    total_rows = len(rows)
    for idx in range(total_rows - 1, -1, -1):
        if _row_has_any_value(rows[idx]):
            return idx + 1, total_rows
    return 1, total_rows


def ensure_sheet_rows(
    spreadsheet_token: str,
    sheet_id: str,
    needed_row: int,
    current_row_count: int,
    access_token: str,
) -> int:
    """若工作表总行数不足 needed_row，向表尾追加足够空行并返回最新总行数。"""
    if needed_row <= current_row_count:
        return current_row_count
    extra = needed_row - current_row_count + 20
    _api_json(
        'POST',
        f'/open-apis/sheets/v2/spreadsheets/{spreadsheet_token}/dimension_range',
        access_token=access_token,
        data={
            'dimension': {
                'sheetId': sheet_id,
                'majorDimension': 'ROWS',
                'length': extra,
            }
        },
        timeout=30.0,
    )
    return current_row_count + extra


def _encode_multipart_form(
    fields: Dict[str, str],
    file_field: str,
    file_name: str,
    file_bytes: bytes,
    content_type: str,
) -> Tuple[str, bytes]:
    boundary = f'----InvoiceHelperBoundary{uuid.uuid4().hex}'
    chunks: List[bytes] = []
    for key, val in fields.items():
        chunks.append(
            f'--{boundary}\r\n'
            f'Content-Disposition: form-data; name="{key}"\r\n\r\n'
            f'{val}\r\n'.encode('utf-8')
        )
    safe_name = file_name.replace('"', '_')
    chunks.append(
        f'--{boundary}\r\n'
        f'Content-Disposition: form-data; name="{file_field}"; filename="{safe_name}"\r\n'
        f'Content-Type: {content_type}\r\n\r\n'.encode('utf-8')
    )
    chunks.append(file_bytes)
    chunks.append(f'\r\n--{boundary}--\r\n'.encode('utf-8'))
    return f'multipart/form-data; boundary={boundary}', b''.join(chunks)


def upload_sheet_media(
    spreadsheet_token: str,
    file_path: str,
    access_token: str,
) -> Dict[str, Any]:
    """上传本地发票/行程单/凭证文件到电子表格素材库，返回 file_token。"""
    path = Path(file_path)
    if not path.is_file():
        raise FeishuError(f'本地文件不存在：{path.name}')
    size = path.stat().st_size
    if size <= 0:
        raise FeishuError(f'文件为空，无法上传：{path.name}')
    if size > MAX_MEDIA_UPLOAD_BYTES:
        raise FeishuError(f'文件超过飞书 20MB 限制：{path.name}')

    file_bytes = path.read_bytes()
    mime_type = mimetypes.guess_type(path.name)[0] or 'application/octet-stream'
    content_type, body = _encode_multipart_form(
        fields={
            'file_name': path.name,
            'parent_type': 'sheet_file',
            'parent_node': spreadsheet_token,
            'size': str(size),
        },
        file_field='file',
        file_name=path.name,
        file_bytes=file_bytes,
        content_type=mime_type,
    )
    status, payload = _http_request(
        'POST',
        f'{FEISHU_API_BASE}/open-apis/drive/v1/medias/upload_all',
        headers={
            'Authorization': f'Bearer {access_token}',
            'Content-Type': content_type,
        },
        body=body,
        timeout=60.0,
    )
    code = payload.get('code') if isinstance(payload, dict) else None
    file_token = ((payload.get('data') or {}).get('file_token')
                  if isinstance(payload, dict) else '')
    if status >= 400 or (code is not None and code != 0) or not file_token:
        raise FeishuError(f'上传附件「{path.name}」失败：{_friendly_api_error(status, payload)}', raw=payload)
    return {
        'file_token': file_token,
        'file_name': path.name,
        'mime_type': mime_type,
        'size': size,
    }


def _parse_updated_row_bounds(updated_range: str) -> Tuple[int, int]:
    """从 'Sheet1!A199:I203' 解析出 (199, 203)。"""
    part = updated_range.split('!', 1)[-1]
    m = re.match(r'^[A-Z]+(\d+)(?::[A-Z]+(\d+))?$', part.strip(), re.IGNORECASE)
    if not m:
        raise FeishuError(f'无法解析飞书返回的写入区域：{updated_range}')
    start_row = int(m.group(1))
    end_row = int(m.group(2) or start_row)
    return start_row, end_row


def append_rows_atomic(
    spreadsheet_token: str,
    sheet_id: str,
    col_range: str,
    values: List[List[Any]],
    access_token: str,
) -> Dict[str, Any]:
    """
    原子追加行到工作表末尾（insertDataOption=INSERT_ROWS）。
    多人同一时刻上传时由飞书服务端串行分配不重叠行号，不会互相覆盖或穿插。
    """
    resp = _api_json(
        'POST',
        f'/open-apis/sheets/v2/spreadsheets/{spreadsheet_token}/values_append',
        access_token=access_token,
        params={'insertDataOption': 'INSERT_ROWS'},
        data={
            'valueRange': {
                'range': f'{sheet_id}!{col_range}',
                'values': values,
            }
        },
        timeout=45.0,
    )
    updates = (resp.get('data') or {}).get('updates') or {}
    updated_range = str(updates.get('updatedRange') or '')
    if not updated_range:
        raise FeishuError('飞书追加行未返回写入区域，请检查表格状态。', raw=resp)
    start_row, end_row = _parse_updated_row_bounds(updated_range)
    return {
        'updated_range': updated_range,
        'start_row': start_row,
        'end_row': end_row,
        'updated_rows': int(updates.get('updatedRows', end_row - start_row + 1)),
    }


def write_cell_attachments(
    spreadsheet_token: str,
    sheet_id: str,
    start_row: int,
    col_letter: str,
    attachments_per_row: List[List[Dict[str, Any]]],
    access_token: str,
) -> str:
    """
    将已上传的 file_token 以飞书单元格原生附件格式写入指定列。
    优先走 sheet_ai/v2 set_cell_range；若当前租户未开放则降级尝试 sheets/v2 attachment 结构。
    返回实际使用的写入通道名称（'sheet_ai' / 'sheets_v2' / 'text_only'）。
    """
    if not attachments_per_row:
        return 'none'
    end_row = start_row + len(attachments_per_row) - 1
    cell_range = f'{col_letter}{start_row}:{col_letter}{end_row}'

    # 通道 1: sheet_ai/v2 set_cell_range（与飞书客户端原生单元格附件 100% 同构）
    ai_cells = []
    for row_files in attachments_per_row:
        if not row_files:
            ai_cells.append([{'value': ''}])
            continue
        segments = []
        for idx, meta in enumerate(row_files):
            if idx > 0:
                segments.append({'type': 'text', 'text': '\n'})
            segments.append({
                'type': 'attachment',
                'text': meta['file_name'],
                'attachment_token': meta['file_token'],
                'mime_type': meta['mime_type'],
                'file_size': meta['size'],
            })
        ai_cells.append([{'rich_text': segments}])

    try:
        _api_json(
            'POST',
            f'/open-apis/sheet_ai/v2/spreadsheets/{spreadsheet_token}/tools/invoke_write',
            access_token=access_token,
            data={
                'tool_name': 'set_cell_range',
                'input': json.dumps({
                    'excel_id': spreadsheet_token,
                    'sheet_id': sheet_id,
                    'range': cell_range,
                    'cells': ai_cells,
                }, ensure_ascii=False),
            },
            timeout=45.0,
        )
        return 'sheet_ai'
    except FeishuError as exc:
        logger.warning('sheet_ai attachment write unavailable (%s), trying sheets/v2 fallback', exc)

    # 通道 2: sheets/v2 values attachment segment
    v2_values = []
    for row_files in attachments_per_row:
        if not row_files:
            v2_values.append([''])
            continue
        segs = []
        for idx, meta in enumerate(row_files):
            if idx > 0:
                segs.append({'type': 'text', 'text': '\n'})
            segs.append({
                'type': 'attachment',
                'fileToken': meta['file_token'],
                'text': meta['file_name'],
                'mimeType': meta['mime_type'],
                'size': meta['size'],
            })
        v2_values.append([segs])

    try:
        _api_json(
            'PUT',
            f'/open-apis/sheets/v2/spreadsheets/{spreadsheet_token}/values',
            access_token=access_token,
            data={
                'valueRange': {
                    'range': f'{sheet_id}!{cell_range}',
                    'values': v2_values,
                }
            },
            timeout=45.0,
        )
        return 'sheets_v2'
    except FeishuError as exc:
        logger.warning('sheets/v2 attachment write failed (%s); keeping filename text', exc)
        return 'text_only'


def apply_sheet_formats(
    spreadsheet_token: str,
    sheet_id: str,
    format_specs: List[Tuple[str, str]],
    access_token: str,
) -> None:
    """批量设置单元格数字/文本/日期格式（如发票号码列强制文本 '@' 防科学计数法）。"""
    if not format_specs:
        return
    data_list = [
        {
            'ranges': [f'{sheet_id}!{rng}'],
            'style': {'formatter': fmt},
        }
        for rng, fmt in format_specs
    ]
    try:
        _api_json(
            'PUT',
            f'/open-apis/sheets/v2/spreadsheets/{spreadsheet_token}/styles_batch_update',
            access_token=access_token,
            data={'data': data_list},
            timeout=30.0,
        )
    except Exception as exc:
        logger.warning('Apply sheet formats failed (non-fatal): %s', exc)
