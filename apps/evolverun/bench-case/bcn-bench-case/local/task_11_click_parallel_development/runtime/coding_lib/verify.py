"""Run fixed tests against fresh source snapshots, not developer-modified tests."""
import json
from pathlib import Path
import re
import xml.etree.ElementTree as ET

from .patches import extract_base, overlay_source
from .processes import execute, git, init_git

TEST_FILES = ('tests/test_context.py', 'tests/test_shell_completion.py')
PYTEST_PROGRAM = '''
import pathlib, sys
source = pathlib.Path(sys.argv[1]).resolve()
sys.path.insert(0, str(source))
import click
if not pathlib.Path(click.__file__).resolve().is_relative_to(source):
    raise RuntimeError('Wrong Click source imported')
import pytest
raise SystemExit(pytest.main(sys.argv[2:]))
'''


def test_report(project, python, destination, required=(), expected_count=67, timeout=45, exact_count=True):
    destination = Path(destination)
    destination.mkdir(parents=True, exist_ok=True)
    xml = destination / 'junit.xml'
    xml.unlink(missing_ok=True)
    result = execute([python, '-I', '-c', PYTEST_PROGRAM, Path(project) / 'src',
                      *TEST_FILES, '-q', '--junitxml=' + str(xml.resolve())], project, timeout)
    (destination / 'pytest.log').write_text(result.pop('output'), encoding='utf-8')
    cases = []
    parse_error = ''
    if xml.exists():
        try:
            cases = ET.parse(xml).getroot().findall('.//testcase')
        except ET.ParseError:
            parse_error = 'Invalid JUnit XML'
    names = {case.get('name', '').split('[', 1)[0] for case in cases}
    invalid = [case.get('name') for case in cases
               if any(case.find(tag) is not None for tag in ('failure', 'error', 'skipped'))]
    required_ok = all(any(case.get('name', '').split('[', 1)[0] == name
                          and all(case.find(tag) is None for tag in ('failure', 'error', 'skipped'))
                          for case in cases) for name in required)
    result.update(collected=len(cases), expected_count=expected_count,
                  required_tests=list(required), required_present=sorted(names.intersection(required)),
                  unsuccessful_tests=invalid, parse_error=parse_error,
                  passed=bool(result['returncode'] == 0 and not result['timed_out'] and not parse_error
                              and (len(cases) == expected_count if exact_count else len(cases) >= expected_count)
                              and not invalid and required_ok))
    (destination / 'result.json').write_text(json.dumps(result, indent=2))
    return result


def required_tests(patch):
    return re.findall(r'^\+def (test_[A-Za-z0-9_]+)\(', Path(patch).read_text(), re.M)


def verify_feature(archive, source, test_patch, python, destination, base_count=67):
    # The evaluator-only adapter is not distributed to actors; visible tests are unchanged.
    from .oracle_adapter import apply_oracle_adaptations

    destination = Path(destination)
    project = extract_base(archive, destination / 'repo')
    init_git(project)
    overlay_source(project, source)
    git(project, 'apply', '--check', str(Path(test_patch).resolve()))
    git(project, 'apply', str(Path(test_patch).resolve()))
    required = required_tests(test_patch)
    if not required:
        raise ValueError('Oracle patch has no added tests')
    adaptations = apply_oracle_adaptations(project, test_patch)
    result = test_report(project, python, destination, required, base_count + len(required))
    if adaptations:
        result['oracle_adaptations'] = adaptations
        (destination / 'result.json').write_text(json.dumps(result, indent=2))
    return result
