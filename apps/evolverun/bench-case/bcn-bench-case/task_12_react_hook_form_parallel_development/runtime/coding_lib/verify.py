"""Original Jest scoring; local checks and extra TypeScript diagnostics stay separate."""
import json
import os
from pathlib import Path
import re
import shutil

from .patches import extract_base, overlay_source
from .processes import clean_env, execute, git, init_git

TEST_FILE = 'src/__tests__/useForm/handleSubmit.test.tsx'
BASE_TEST_COUNT = 17


def attach_dependencies(project, dependencies):
    target = Path(project) / 'node_modules'
    if target.exists() or target.is_symlink():
        raise ValueError('Fresh project must not contain dependencies already')
    # Preserve pnpm's relative links inside the copy, but never share writable
    # package files with actors or other verification projects.
    dependencies = Path(dependencies).resolve()
    for path in dependencies.rglob('*'):
        if path.is_symlink() and (Path(os.readlink(path)).is_absolute()
                                  or not path.resolve().is_relative_to(dependencies)):
            raise ValueError('Dependency links must stay relative and inside node_modules')
    shutil.copytree(dependencies, target, symlinks=True)


def test_environment(node):
    return clean_env() | {'PATH': str(Path(node).parent) + os.pathsep + os.defpath,
                          'TEST_ENV': 'web', 'CI': 'true'}


def parse_jest(path, required, expected_count, exact_count):
    try:
        data = json.loads(Path(path).read_text())
        assertions = [item for suite in data['testResults'] for item in suite['assertionResults']]
        if (type(data['numTotalTests']) is not int or len(assertions) != data['numTotalTests']
                or not all(isinstance(item, dict) for item in assertions)):
            raise ValueError('Jest test count disagrees with assertion records')
    except (OSError, ValueError, KeyError, TypeError) as error:
        return {'passed': False, 'collected': 0, 'parse_error': type(error).__name__,
                'required_tests': list(required), 'required_present': [], 'unsuccessful_tests': []}
    invalid = [item['fullName'] for item in assertions if item.get('status') != 'passed']
    passed_titles = {item.get('title') for item in assertions if item.get('status') == 'passed'}
    count = len(assertions)
    passed = bool(data.get('success') is True and count > 0 and not invalid
                  and (count == expected_count if exact_count else count >= expected_count)
                  and set(required).issubset(passed_titles))
    return {'passed': passed, 'collected': count, 'expected_count': expected_count,
            'required_tests': list(required), 'required_present': sorted(set(required) & passed_titles),
            'unsuccessful_tests': invalid, 'parse_error': ''}


def test_report(project, node, destination, required=(), expected_count=BASE_TEST_COUNT,
                timeout=120, exact_count=True, type_project=None):
    project, destination, node = Path(project), Path(destination), Path(node)
    destination.mkdir(parents=True, exist_ok=True)
    report = destination / 'jest.json'
    report.unlink(missing_ok=True)
    env = test_environment(node)
    result = execute([node, project / 'node_modules/jest/bin/jest.js', '--config',
                      './scripts/jest/jest.config.js', '--runTestsByPath', TEST_FILE,
                      '--runInBand', '--watch=false', '--no-cache', '--json',
                      '--outputFile', report.resolve()], project, timeout, env)
    (destination / 'jest.log').write_text(result.pop('output'))
    interpreted = parse_jest(report, required, expected_count, exact_count)
    interpreted['passed'] = bool(interpreted['passed'] and result['returncode'] == 0
                                and not result['timed_out'])
    result.update(interpreted)
    # Upstream runtime oracles are SWC inputs and may contain their own type errors.
    # The evaluator supplies the same source with original tests for the project type check.
    type_directory = Path(type_project) if type_project is not None else project
    types = execute([node, project / 'node_modules/typescript/bin/tsc', '--noEmit',
                     '--pretty', 'false'], type_directory, timeout, env)
    (destination / 'typescript.log').write_text(types.pop('output'))
    types['passed'] = types['returncode'] == 0 and not types['timed_out']
    types['scope'] = 'same source with original upstream tests' if type_project is not None else 'local workspace'
    result['jest_passed'] = result['passed']
    result['typecheck'] = types
    result['passed'] = bool(result['jest_passed'] and types['passed'])
    (destination / 'result.json').write_text(json.dumps(result, indent=2))
    return result


def required_tests(patch):
    pattern = r'^[+-]\s*(?:it|test)\(\s*[\'"]([^\'"\n]+)[\'"]'
    added, removed = [], set()
    for line in Path(patch).read_text().splitlines():
        found = re.match(pattern, line)
        if found:
            if line[0] == '+':
                added.append(found[1])
            else:
                removed.add(found[1])
    # Feature 2 moves an existing test; it is not a new oracle.
    return list(dict.fromkeys(title for title in added if title not in removed))


def verify_feature(archive, source, test_patch, node, dependencies, destination):
    destination = Path(destination)
    project = extract_base(archive, destination / 'repo')
    init_git(project)
    overlay_source(project, source)
    git(project, 'apply', '--check', str(Path(test_patch).resolve()))
    git(project, 'apply', str(Path(test_patch).resolve()))
    attach_dependencies(project, dependencies)
    required = required_tests(test_patch)
    if not required:
        raise ValueError('Oracle patch has no genuinely added tests')
    type_project = extract_base(archive, destination / 'types/repo')
    overlay_source(type_project, source)
    attach_dependencies(type_project, dependencies)
    result = test_report(project, node, destination, required, BASE_TEST_COUNT + len(required),
                         type_project=type_project)
    # CooperBench task153 scores this Jest file, not a project type-check command.
    # Keep TypeScript results visible without adding a new benchmark success gate.
    result['passed'] = result['jest_passed']
    result['grading_basis'] = 'cooperbench-original-jest'
    (destination / 'result.json').write_text(json.dumps(result, indent=2))
    return result
