"""Invariant: no DomainError subclass declares a 5xx status (ADR-0020).

``domain_exception_handler`` emits ``exc.http_status`` verbatim, so a 5xx on any
subclass — including the base ``DomainError`` default — becomes an outbound 5xx.
This test walks the exception hierarchy so a future subclass cannot quietly
reintroduce one.
"""

import importlib

from secbaas.community.api import DomainError

# Modules that define DomainError subclasses. Imported explicitly so the test
# does not depend on import side effects elsewhere.
_CANDIDATE_MODULES = [
    "secbaas.community.api",
    "secbaas.community.api.bcn",
    "secbaas.community.api.bot_runtime",
    "secbaas.community.api.config_manage",
    "secbaas.community.api.device_manage",
    "secbaas.community.api.publish_manage",
    "secbaas.community.api.session_file_sharing",
    "secbaas.community.api.tenant_manage",
    "secbaas.community.api.template_manage",
    "secbaas.community.core.service.bot_session._exceptions",
]


def _walk_subclasses(root: type) -> list[type]:
    out: list[type] = []
    stack: list[type] = [root]
    while stack:
        cls = stack.pop()
        for sub in cls.__subclasses__():
            out.append(sub)
            stack.append(sub)
    return out


def _domain_error_subclasses() -> list[type]:
    for module_name in _CANDIDATE_MODULES:
        importlib.import_module(module_name)
    return _walk_subclasses(DomainError)


def test_domain_error_base_status_is_400() -> None:
    assert DomainError.http_status == 400


def test_no_domain_error_subclass_declares_a_5xx_status() -> None:
    offenders = [
        f"{cls.__module__}.{cls.__qualname__} (http_status={cls.http_status})"
        for cls in _domain_error_subclasses()
        if getattr(cls, "http_status", 400) >= 500
    ]
    assert not offenders, f"5xx DomainError subclasses found: {offenders}"


def test_hierarchy_walk_finds_subclasses() -> None:
    """Guard against the walker silently finding nothing."""
    assert len(_domain_error_subclasses()) >= 10


def test_bcn_unsupported_method_is_400_and_not_retryable() -> None:
    from secbaas.community.api.bcn import BcnUnsupportedMethodError

    err = BcnUnsupportedMethodError("PUT")
    assert err.http_status == 400
    assert err.retryable is False


def test_every_bcn_error_declares_retryable() -> None:
    """``retryable`` must be explicit, not inferred from a status class."""
    from secbaas.community.api.bcn import BcnError

    implicit = [
        f"{sub.__module__}.{sub.__qualname__}"
        for sub in _walk_subclasses(BcnError)
        if "retryable" not in vars(sub)
    ]
    assert not implicit, f"BcnError subclasses without explicit retryable: {implicit}"
