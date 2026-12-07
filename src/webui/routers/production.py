"""View locally imported production history without replaying generation."""
from pathlib import Path

from fastapi import APIRouter, HTTPException
from fastapi.responses import FileResponse

from storyvideo.spec import SpecError, load_spec
from .. import production
from ..deps import PROJECT_ROOT, spec_not_found_detail

router = APIRouter(tags=['production'])


def archive_mutation(method: str, path: str) -> bool:
    """Imported records can be viewed or archived, not silently regenerated."""
    if method not in {'POST', 'PUT', 'PATCH', 'DELETE'}:
        return False
    parts = path.rstrip('/').split('/')
    if len(parts) < 5 or parts[1:4] != ['api', 'episodes', 'storyvideo']:
        return False
    if method == 'DELETE' and len(parts) == 5:
        return False  # Existing project archive / restore remains available.
    from genkit.ids import is_valid_id
    if not is_valid_id(parts[4]):
        return False
    try:
        return production.is_archive(load_spec(parts[4], project_root=PROJECT_ROOT))
    except (SpecError, OSError, ValueError):
        return False


def _load(episode_id: str):
    try:
        return load_spec(episode_id, project_root=PROJECT_ROOT)
    except SpecError as exc:
        raise HTTPException(404, spec_not_found_detail(exc, episode_id)) from exc


@router.get('/api/episodes/storyvideo/{episode_id}/production')
def get_production(episode_id: str):
    try:
        return production.view(_load(episode_id), PROJECT_ROOT)
    except production.ProductionError as exc:
        raise HTTPException(400, str(exc)) from exc


@router.get('/api/episodes/storyvideo/{episode_id}/production/file/{file_id}')
def get_production_file(episode_id: str, file_id: str):
    spec = _load(episode_id)
    try:
        manifest = production.read_manifest(spec, PROJECT_ROOT)
        item = production.registered_file(spec, manifest, file_id, PROJECT_ROOT) if manifest else None
    except production.ProductionError as exc:
        raise HTTPException(400, str(exc)) from exc
    if not item:
        raise HTTPException(404, '没有这个制作资料文件')
    path, mime = item
    return FileResponse(path, media_type=mime, filename=path.name, content_disposition_type='inline',
                        headers={'X-Content-Type-Options': 'nosniff'})
