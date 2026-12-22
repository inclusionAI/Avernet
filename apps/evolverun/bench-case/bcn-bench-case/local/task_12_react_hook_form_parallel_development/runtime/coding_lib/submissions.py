"""Evaluator-only reads of each frozen workspace's own exported submission."""
from pathlib import Path

from .patches import MAX_PATCH, artifact_parts, digest, validate_patch


def read_submission(workspace, role, artifact_id):
    owner, sha = artifact_parts(artifact_id)
    if owner != role:
        raise ValueError('Submission owner does not match the frozen workspace')
    workspace = Path(workspace)
    private = workspace / '.coding'
    exports = private / 'exports'
    folder = exports / role
    path = folder / (sha + '.patch')
    if (any(p.is_symlink() for p in (workspace, private, exports, folder, path))
            or not path.is_file() or path.stat().st_size > MAX_PATCH):
        raise ValueError('Unsafe submission file')
    patch = path.read_bytes()
    if digest(patch) != sha:
        raise ValueError('Submission hash mismatch')
    validate_patch(patch)
    return patch
