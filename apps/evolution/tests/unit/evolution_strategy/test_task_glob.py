"""Versioned scopes must not change the meaning of legacy policies."""

import pytest

from avernet_evolution.core.evolution_strategy.models import RepoMutationScope
from avernet_evolution.core.evolution_strategy.path_glob import matches, valid_pattern


@pytest.mark.parametrize("path", ["docs/a.md", "docs/x/a.md", "docs/a/b/c.md"])
def test_recursive_glob_and_permissions(path):
    rule = "main:glob:docs/**/*.md"
    scope = RepoMutationScope((rule,))
    assert scope.permits("main", path)
    assert not scope.permits("other", path)
    assert not scope.permits("main", "docs/with spaces.md")
    assert not scope.permits("main", "docs/文档.md")
    assert not RepoMutationScope((rule,), ("main:docs/**",)).permits("main", path)
    assert not RepoMutationScope((rule,), independent=True).permits("main", path)
    assert RepoMutationScope(("main:docs/*.md",)).permits("main", path)
    assert RepoMutationScope(("main:glob:docs/*.md",)).permits("main", path) == (path.count("/") == 1)


def test_backtracking_and_hidden_paths():
    assert matches("**/src/**/a*.py", "src/ab.py")
    assert matches("**/src/**/a*.py", "a/src/z/src/b/ab.py")
    assert not matches("**/src/**/a*.py", "src/ab.py/file")
    assert not matches("docs/**", "docs/.private/a.md")
    assert not matches("docs/**/*", "docs/../secret")


@pytest.mark.parametrize(
    "value", ["", ".", "a//b", "../a", "a/**b", "docs/?.md", "a\\b", "x/.git/a", "/a", "a:[x]", None, []]
)
def test_invalid(value):
    assert not valid_pattern(value)
