"""Shared mechanics for the four explicit collaboration-mode domain objects."""

from typing import ClassVar

from ...errors import ContextCollabValidationError as Invalid
from ..collaboration_dsl.templates import system_templates


class StandardCollabMode:
    name: ClassVar[str]
    template_id: ClassVar[str]

    @property
    def template_version(self) -> str:
        return next(
            template
            for template in system_templates()
            if template.template_id == self.template_id
        ).version

    def internal_selection(self, parameters: dict) -> dict:
        if type(parameters) is not dict:
            raise Invalid("mode parameters must be an object")
        return {
            "kind": "template",
            "origin": "system",
            "template_id": self.template_id,
            "template_version": self.template_version,
            "parameters": parameters,
        }
