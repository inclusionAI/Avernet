"""Actor-facing artifact commands. Evaluator always reconstructs code independently."""
import argparse
import json
from pathlib import Path

from .patches import digest, make_patch, publish, read_source, tree_digest
from .verify import test_report


def main(workspace):
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest='action', required=True)
    commands.add_parser('export')
    commands.add_parser('status')
    commands.add_parser('test')
    args = parser.parse_args()
    workspace = Path(workspace).resolve()
    context = json.loads((workspace / '.coding/context.json').read_text())
    project = workspace / 'repo'
    if args.action == 'test':
        result = test_report(project, context['python'], workspace / '.coding/local-tests', exact_count=False)
        print(json.dumps(result, ensure_ascii=False))
        return 0 if result['passed'] else 1
    source = read_source(project)
    if args.action == 'status':
        print(json.dumps({'role': context['role'], 'python': context['python'],
                          'base_commit': context['base_commit'], 'source_sha256': tree_digest(source)}))
        return 0
    if args.action == 'export':
        archive = workspace / '.coding/base.tar.gz'
        if digest(archive.read_bytes()) != context['base_archive_sha256']:
            raise ValueError('Local baseline archive changed')
        patch = make_patch(archive, source, workspace / '.coding')
        result = publish(workspace / '.coding/exports', context['role'], patch)
        result.update(source_sha256=tree_digest(source), feature=context['feature'])
        print(json.dumps(result, ensure_ascii=False))
        return 0
