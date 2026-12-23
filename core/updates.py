"""Validate public (GitHub) and team (Feishu Drive) release metadata."""
import json
import platform
import re
import sys
from pathlib import Path
from typing import Any, Dict, Iterable, Optional
from urllib.parse import urlsplit

_DMG_VERSION_RE = re.compile(r'[vV]?(\d+\.\d+\.\d+)')
_INTEL_HINT_RE = re.compile(r'(?:intel|x86_64|x64)', re.IGNORECASE)
_ARM_HINT_RE = re.compile(r'(?:arm64|apple|silicon)', re.IGNORECASE)


def version_tuple(value):
    match = re.fullmatch(r'[vV]?(\d+)\.(\d+)\.(\d+)', value.strip())
    if not match:
        raise ValueError('版本号格式不正确')
    return tuple(int(part) for part in match.groups())


def current_arch() -> str:
    """返回当前 Mac 架构标识：'arm64' 或 'x86_64'。"""
    machine = (platform.machine() or '').lower()
    if machine in ('x86_64', 'amd64', 'i386'):
        return 'x86_64'
    return 'arm64'


def release_repository():
    base = Path(getattr(sys, '_MEIPASS', Path(__file__).resolve().parents[1]))
    config = json.loads((base / 'assets' / 'updates.json').read_text(encoding='utf-8'))
    repository = config.get('repository', '')
    if repository and not re.fullmatch(r'[A-Za-z0-9-]+/[A-Za-z0-9_.-]+', repository):
        raise ValueError('更新地址配置不正确')
    return repository


def newer_release(payload, current, repository):
    if not isinstance(payload, dict):
        raise ValueError('更新信息格式不正确')
    if payload.get('draft') or payload.get('prerelease'):
        return None
    latest = payload.get('tag_name', '')
    if not isinstance(latest, str):
        raise ValueError('版本号格式不正确')
    if version_tuple(latest) <= version_tuple(current):
        return None
    url = payload.get('html_url', '')
    if not isinstance(url, str):
        raise ValueError('新版下载地址不正确')
    parsed = urlsplit(url)
    if (parsed.scheme != 'https' or parsed.netloc != 'github.com'
            or not parsed.path.startswith(f'/{repository}/releases/tag/')):
        raise ValueError('新版下载地址不正确')
    return {'version': latest.lstrip('vV'), 'url': url}


def parse_dmg_release_entry(item: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    """
    从飞书云空间文件项解析安装包版本与芯片架构。
    支持：
      - 报销助手 V1.14.4.dmg -> arm64
      - 报销助手 V1.14.4 Intel.dmg -> x86_64
      - InvoiceHelper-1.14.4-macOS-arm64.dmg / -x86_64.dmg
    """
    if not isinstance(item, dict):
        return None
    name = str(item.get('name') or '').strip()
    if not name.lower().endswith('.dmg'):
        return None
    m = _DMG_VERSION_RE.search(name)
    if not m:
        return None
    ver_str = m.group(1)
    try:
        ver_tuple = version_tuple(ver_str)
    except ValueError:
        return None
    if _INTEL_HINT_RE.search(name):
        arch = 'x86_64'
    elif _ARM_HINT_RE.search(name):
        arch = 'arm64'
    else:
        arch = 'arm64'
    url = str(item.get('url') or '').strip()
    if url:
        parsed = urlsplit(url)
        if parsed.scheme != 'https':
            url = ''
    return {
        'version': ver_str,
        'version_tuple': ver_tuple,
        'arch': arch,
        'name': name,
        'url': url,
        'token': str(item.get('token') or ''),
    }


def newer_feishu_release(
    files: Iterable[Dict[str, Any]],
    current: str,
    *,
    arch: Optional[str] = None,
    folder_url: str = '',
) -> Optional[Dict[str, Any]]:
    """从飞书云盘目录文件列表中筛选适配当前 Mac 架构的最新正式版 DMG。"""
    target_arch = arch or current_arch()
    cur_tuple = version_tuple(current)
    candidates = []
    for item in files or ():
        parsed = parse_dmg_release_entry(item)
        if not parsed:
            continue
        if parsed['arch'] != target_arch:
            continue
        candidates.append(parsed)
    if not candidates:
        return None
    best = max(candidates, key=lambda c: c['version_tuple'])
    if best['version_tuple'] <= cur_tuple:
        return None
    return {
        'version': best['version'],
        'arch': best['arch'],
        'name': best['name'],
        'url': best['url'] or folder_url,
        'folder_url': folder_url,
    }
