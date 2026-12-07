"""Read-only external production records, separate from the native run ledger.

The manifest is user data under an episode's output directory. It records what
actually happened elsewhere; reading it never submits jobs or records QC votes.
Only registered, local media and documents can be served.
"""
from __future__ import annotations

import json
import re
from pathlib import Path, PurePosixPath, PureWindowsPath
from typing import Any, Mapping
from urllib.parse import quote


class ProductionError(ValueError):
    pass


FILE_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,127}\Z")
MIME_TYPES = {
    '.mp4': 'video/mp4', '.webm': 'video/webm',
    '.m4a': 'audio/mp4', '.mp3': 'audio/mpeg', '.wav': 'audio/wav',
    '.png': 'image/png', '.jpg': 'image/jpeg', '.jpeg': 'image/jpeg', '.webp': 'image/webp',
    '.json': 'application/json', '.md': 'text/markdown', '.txt': 'text/plain', '.pdf': 'application/pdf',
}


def is_archive(spec: Mapping[str, Any]) -> bool:
    return bool(spec.get('production_archive'))


def _root(spec: Mapping[str, Any], project_root: Path) -> Path:
    raw = Path(str(spec['output_root']))
    root = (raw if raw.is_absolute() else project_root / raw).resolve()
    if root == project_root.resolve() or not root.is_relative_to(project_root.resolve()):
        raise ProductionError('制作记录的输出目录必须在当前数据目录内')
    return root


def read_manifest(spec: Mapping[str, Any], project_root: Path) -> dict[str, Any] | None:
    root = _root(spec, project_root)
    path = root / 'manifests' / 'production.json'
    if not path.is_file():
        return None
    if not path.resolve().is_relative_to(root):
        raise ProductionError('制作记录文件超出项目输出目录')
    try:
        if path.stat().st_size > 10 * 1024 * 1024:
            raise ProductionError('制作记录文件过大')
        data = json.loads(path.read_text(encoding='utf-8-sig'))
    except (OSError, ValueError) as exc:
        raise ProductionError('制作记录文件无法读取，请检查 JSON 内容') from exc
    if not isinstance(data, dict) or data.get('schema_version') != 1:
        raise ProductionError('制作记录格式不支持（需要 schema_version: 1）')
    if not isinstance(data.get('files', {}), dict):
        raise ProductionError('制作记录的 files 必须是文件登记表')
    for key in ('shots', 'references', 'documents', 'stages'):
        if not isinstance(data.get(key, []), list):
            raise ProductionError(f'制作记录的 {key} 必须是列表')
        if any(not isinstance(item, dict) for item in data.get(key, [])):
            raise ProductionError(f'制作记录的 {key} 条目必须是对象')
    for key in ('stats', 'format', 'validation'):
        if not isinstance(data.get(key, {}), dict):
            raise ProductionError(f'制作记录的 {key} 必须是对象')
    return data


def registered_file(spec: Mapping[str, Any], manifest: Mapping[str, Any], file_id: str,
                    project_root: Path) -> tuple[Path, str] | None:
    if not isinstance(file_id, str) or not FILE_ID.fullmatch(file_id):
        return None
    entry = manifest.get('files', {}).get(file_id)
    if not isinstance(entry, Mapping):
        return None
    value = entry.get('path')
    if not isinstance(value, str) or not value or '\\' in value or '\x00' in value:
        return None
    win = PureWindowsPath(value)
    if (value.startswith(('/', '~')) or win.drive or win.root or ':' in value
            or '..' in PurePosixPath(value).parts):
        return None
    root = _root(spec, project_root)
    file = (root / value).resolve()
    if not file.is_relative_to(root) or not file.is_file():
        return None
    mime = MIME_TYPES.get(file.suffix.lower())
    if not mime or entry.get('media_type', mime) != mime:
        return None
    return file, mime


def summary(spec: Mapping[str, Any], project_root: Path) -> dict[str, Any] | None:
    if not is_archive(spec):
        return None
    try:
        manifest = read_manifest(spec, project_root)
    except ProductionError:
        return {'exists': False, 'error': '制作记录无法读取', 'read_only': True}
    if manifest is None:
        return {'exists': False, 'read_only': True}
    stats = manifest.get('stats') or {}
    return {'exists': True, 'read_only': True, **{k: stats.get(k, 0) for k in
            ('shot_count', 'task_count', 'retake_count', 'total_credits')}}


def view(spec: Mapping[str, Any], project_root: Path) -> dict[str, Any]:
    manifest = read_manifest(spec, project_root)
    if manifest is None:
        return {'exists': False}
    base = f"/api/episodes/storyvideo/{quote(str(spec['id']), safe='')}/production/file/"

    def url(file_id: Any) -> str | None:
        if not isinstance(file_id, str) or not registered_file(spec, manifest, file_id, project_root):
            return None
        return base + quote(file_id, safe='')

    def public(value: Any) -> Any:
        if isinstance(value, list):
            return [public(item) for item in value]
        if not isinstance(value, Mapping):
            return value
        result = {}
        for key, item in value.items():
            # URLs are derived exclusively from the file registry. External
            # signed URLs and machine paths are never used as playback links.
            if key in ('files', 'path', 'source_path') or key.endswith('_url'):
                continue
            if key == 'file':
                result['url'] = url(item)
            elif key.endswith('_file'):
                result[key[:-5] + '_url'] = url(item)
            else:
                result[key] = public(item)
        return result

    return {**public(manifest), 'exists': True}
