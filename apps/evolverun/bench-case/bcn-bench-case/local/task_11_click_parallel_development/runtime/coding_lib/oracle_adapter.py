"""Evaluator-only adaptations of pinned upstream tests to their public requirements."""
import ast
import hashlib
import json
from pathlib import Path

MANIFEST = Path(__file__).resolve().parents[2] / 'source/asset-manifest.json'
TARGET_PATCH = 'feature4-tests.patch'
TARGET_TEST = 'test_cleanup_timeout_slow_cleanup'


def _digest(data):
    return hashlib.sha256(data).hexdigest()


def _function(source):
    functions = [node for node in ast.parse(source).body
                 if isinstance(node, ast.FunctionDef) and node.name == TARGET_TEST]
    if len(functions) != 1:
        raise ValueError('Expected exactly one pinned cleanup-timeout warning test')
    return functions[0]


def apply_oracle_adaptations(project, test_patch):
    """Accept echo or a logging warning, retaining every other upstream assertion."""
    test_patch = Path(test_patch)
    if test_patch.name != TARGET_PATCH:
        return []
    patch_bytes = test_patch.read_bytes()
    expected = json.loads(MANIFEST.read_text())['assets'][TARGET_PATCH]['sha256']
    if _digest(patch_bytes) != expected:
        raise ValueError('Cannot adapt an unrecognized upstream oracle patch')
    added = '\n'.join(line[1:] for line in patch_bytes.decode().splitlines()
                      if line.startswith('+') and not line.startswith('+++'))
    upstream = _function(added)
    path = Path(project) / 'tests/test_context.py'
    source = path.read_text()
    target = _function(source)
    if ast.dump(target, include_attributes=False) != ast.dump(upstream, include_attributes=False):
        raise ValueError('Applied upstream warning test changed before adaptation')
    if target.args.args or target.decorator_list:
        raise ValueError('Unexpected upstream warning test signature')
    lines = source.splitlines(keepends=True)
    original = ''.join(lines[target.lineno - 1:target.end_lineno])
    replacements = {
        f'def {TARGET_TEST}():': f'def {TARGET_TEST}(caplog):',
        '    with patch("click.core.echo") as mock_echo:':
            '    caplog.clear()\n'
            '    with patch("click.core.echo") as mock_echo, caplog.at_level(logging.WARNING):',
        '        mock_echo.assert_called_once()':
            '        assert mock_echo.called or any(\n'
            '            record.levelno >= logging.WARNING for record in caplog.records\n'
            '        ), "Expected a cleanup-timeout warning via echo or logging"',
    }
    adapted = original
    for before, after in replacements.items():
        if adapted.count(before) != 1:
            raise ValueError('Pinned warning test no longer has the expected shape')
        adapted = adapted.replace(before, after, 1)
    updated = ''.join(lines[:target.lineno - 1]) + adapted + ''.join(lines[target.end_lineno:])
    ast.parse(updated)
    path.write_text(updated)
    return [{'id': 'task09-cleanup-timeout-warning-v1',
             'test': 'tests/test_context.py::' + TARGET_TEST,
             'upstream_patch_sha256': expected,
             'original_test_sha256': _digest(original.encode()),
             'adapted_test_sha256': _digest(adapted.encode()),
             'accepted_channels': ['click.core.echo', 'logging.WARNING or higher']}]
