"""Persistent user-editable settings for Invoice Helper."""
import base64
import json
import os
import sys
from pathlib import Path
from typing import Dict, Any

FEISHU_TEAM_CONFIG_PREFIX = 'IHFEISHU1:'

DEFAULT_SETTINGS: Dict[str, Any] = {
    'reporter': '',
    'office_city': '北京',
    'meal_allowance_per_day': 80.0,
    'finance_contact': '',
    'special_note': '',
    'media_contact': '',
    'media_standard': '',
    'feishu_app_id': '',
    'feishu_app_secret': '',
    'feishu_auth_mode': 'bot',
    'feishu_url': '',
    'feishu_update_folder_url': '',
    'feishu_personal_sheet_id': '',
    'feishu_personal_sheet_name': '',
    'feishu_media_sheet_id': '',
    'feishu_media_sheet_name': '',
    'last_personal_project': '',
}

_STRING_KEYS = (
    'reporter', 'office_city', 'finance_contact', 'special_note',
    'media_contact', 'media_standard',
    'feishu_app_id', 'feishu_app_secret', 'feishu_auth_mode', 'feishu_url',
    'feishu_update_folder_url',
    'feishu_personal_sheet_id', 'feishu_personal_sheet_name',
    'feishu_media_sheet_id', 'feishu_media_sheet_name',
    'last_personal_project',
)

_TEAM_FEISHU_KEYS = (
    'feishu_app_id', 'feishu_app_secret', 'feishu_auth_mode', 'feishu_url',
    'feishu_update_folder_url',
    'feishu_personal_sheet_id', 'feishu_personal_sheet_name',
    'feishu_media_sheet_id', 'feishu_media_sheet_name',
)


def settings_path() -> Path:
    override = os.environ.get('INVOICE_HELPER_SETTINGS_PATH')
    if override:
        return Path(override)
    if sys.platform == 'darwin':
        return Path.home() / 'Library' / 'Application Support' / 'InvoiceHelper' / 'settings.json'
    return Path.home() / '.config' / 'invoice_helper' / 'settings.json'


def feishu_auth_path() -> Path:
    override = os.environ.get('INVOICE_HELPER_FEISHU_AUTH_PATH')
    if override:
        return Path(override)
    return settings_path().parent / 'feishu_auth.json'


def normalize_settings(raw: Dict[str, Any]) -> Dict[str, Any]:
    data = dict(DEFAULT_SETTINGS)
    if not isinstance(raw, dict):
        return data
    for key in _STRING_KEYS:
        value = raw.get(key)
        if isinstance(value, str):
            data[key] = value.strip()
    if data['feishu_auth_mode'] not in ('bot', 'user'):
        data['feishu_auth_mode'] = 'bot'
    try:
        allowance = float(raw.get('meal_allowance_per_day', data['meal_allowance_per_day']))
        if 0 <= allowance <= 10000:
            data['meal_allowance_per_day'] = round(allowance, 2)
    except (TypeError, ValueError):
        pass
    return data


def load_settings() -> Dict[str, Any]:
    path = settings_path()
    try:
        if not path.is_file():
            return dict(DEFAULT_SETTINGS)
        raw = json.loads(path.read_text(encoding='utf-8'))
        return normalize_settings(raw)
    except Exception:
        return dict(DEFAULT_SETTINGS)


def save_settings(settings: Dict[str, Any]) -> Dict[str, Any]:
    normalized = normalize_settings(settings)
    path = settings_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(normalized, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')
    return normalized


def export_feishu_team_config(settings: Dict[str, Any]) -> str:
    """编码团队共享的飞书配置（不含任何个人登录令牌或报销人姓名）。"""
    normalized = normalize_settings(settings)
    payload = {key: normalized[key] for key in _TEAM_FEISHU_KEYS}
    raw = json.dumps(payload, ensure_ascii=False, separators=(',', ':')).encode('utf-8')
    token = base64.urlsafe_b64encode(raw).decode('ascii')
    return f'{FEISHU_TEAM_CONFIG_PREFIX}{token}'


def parse_feishu_team_config(text: str) -> Dict[str, str]:
    """解码团队飞书配置码或 JSON，返回白名单字段。"""
    cleaned = (text or '').strip()
    if not cleaned:
        raise ValueError('配置内容为空')
    if cleaned.startswith(FEISHU_TEAM_CONFIG_PREFIX):
        encoded = cleaned[len(FEISHU_TEAM_CONFIG_PREFIX):].strip()
        padded = encoded + '=' * (-len(encoded) % 4)
        try:
            decoded = base64.urlsafe_b64decode(padded.encode('ascii')).decode('utf-8')
            obj = json.loads(decoded)
        except Exception as exc:
            raise ValueError('团队配置码格式无效，请检查是否复制完整') from exc
    else:
        try:
            obj = json.loads(cleaned)
        except Exception as exc:
            raise ValueError('无法识别配置内容，请粘贴管理员分享的团队配置码') from exc
    if not isinstance(obj, dict):
        raise ValueError('配置内容格式不正确')
    result = {}
    for key in _TEAM_FEISHU_KEYS:
        val = obj.get(key)
        if isinstance(val, str):
            result[key] = val.strip()
    if not (result.get('feishu_app_id') or result.get('feishu_url')):
        raise ValueError('配置码中缺少飞书应用或表格信息')
    return result
