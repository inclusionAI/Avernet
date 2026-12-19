"""Transactional, scoped template authoring/selection. No public CRUD API."""

import json
from copy import deepcopy

from ..collaboration_dsl.templates import CollaborationTemplate, system_templates
from ...errors import (
    ContextCollabNotFoundError as Missing,
    ContextCollabVersionConflict as Conflict,
    ContextCollabValidationError as Invalid,
)
from .program import canonical
from ..persistence.collaboration_models import CollaborationTemplateRow as Row


def _validation_parameters(parameter_schema):
    """Build representative parameters for validating a complete definition."""
    schemas = parameter_schema["parameters"]
    if type(schemas) is not dict:
        raise Invalid("template parameters must be a mapping")
    sample = {}
    for name, rule in schemas.items():
        if type(rule) is not dict:
            raise Invalid("unsupported template parameter")
        if "default" in rule:
            sample[name] = deepcopy(rule["default"])
        elif "default_from" in rule:
            predecessor = rule["default_from"]
            if type(predecessor) is not str or predecessor not in sample:
                raise Invalid("template validation requires a parameter default")
            sample[name] = deepcopy(sample[predecessor])
        elif rule.get("type") == "integer":
            sample[name] = max(1, rule.get("min", 1))
        elif rule.get("type") == "modes":
            choices = rule.get("enum")
            if type(choices) is not list or not choices:
                raise Invalid("template stage modes require an enum")
            sample[name] = choices[0]
        elif rule.get("type") == "string":
            choices = rule.get("enum")
            sample[name] = (
                choices[0] if type(choices) is list and choices else "validation"
            )
        else:
            raise Invalid("template validation requires a parameter default")
    result = {}
    for name, value in sample.items():
        when = schemas[name].get("when", {})
        if type(when) is not dict:
            raise Invalid("template conditional parameter requires a mapping")
        if any(sample.get(key) != expected for key, expected in when.items()):
            continue
        result[name] = value
    return result


class TemplateRepository:
    def __init__(self, storage):
        self.storage = storage

    def _read(self, row):
        value = CollaborationTemplate(
            row.template_key,
            row.template_version,
            row.origin,
            row.owner_product_key,
            row.dsl,
            json.loads(row.parameter_schema),
            tuple(json.loads(row.required_capabilities)),
        )
        if (
            row.definition_schema != "context-collab/template@1"
            or row.dsl_language != "context-collab-dsl"
            or row.dsl_version != 1
            or row.definition_digest != value.definition_digest
        ):
            raise Invalid("template definition integrity failure")
        return value

    def select(self, session, selected, product_key, actor):
        self.storage.authorization.check("read", actor, actor.actor)
        origin = selected["origin"]
        owner = "" if origin == "system" else product_key
        row = (
            self.storage.query(session, Row)
            .filter_by(
                origin=origin,
                owner_product_key=owner,
                template_key=selected["template_id"],
                template_version=selected["template_version"],
            )
            .one_or_none()
        )
        if row is None or row.status != "ONLINE":
            raise Missing("exact ONLINE collaboration template not found")
        value = self._read(row)
        if (
            selected.get("template_record_id", row.id) != row.id
            or selected.get("template_digest", row.definition_digest)
            != row.definition_digest
        ):
            raise Conflict("template reference does not match selected namespace")
        return value, {
            "template_record_id": row.id,
            "template_digest": row.definition_digest,
            "definition": value.to_dict(),
        }

    def install_system(self, actor):
        with self.storage.transaction(write=True) as session:
            return [
                self._register(session, value, actor, "ONLINE")
                for value in system_templates()
            ]

    def register(self, value: CollaborationTemplate, actor):
        if value.origin != "product_custom":
            raise Invalid("system templates require explicit install_system")
        with self.storage.transaction(write=True) as session:
            return self._register(session, value, actor, "DRAFT")

    def _register(self, session, value, actor, status):
        self.storage.authorization.check("create", actor, actor.actor)
        existing = (
            self.storage.query(session, Row)
            .filter_by(
                origin=value.origin,
                owner_product_key=value.owner_product_key,
                template_key=value.template_id,
                template_version=value.version,
            )
            .with_for_update()
            .one_or_none()
        )
        if existing:
            self._read(existing)
            if existing.definition_digest != value.definition_digest:
                raise Conflict("immutable template version digest conflict")
            return existing.id
        identity = canonical(actor.actor.to_dict())
        row = Row(
            **self.storage.axes(),
            origin=value.origin,
            owner_product_key=value.owner_product_key,
            template_key=value.template_id,
            template_version=value.version,
            name=value.template_id,
            description="",
            definition_schema="context-collab/template@1",
            dsl_language="context-collab-dsl",
            dsl_version=1,
            dsl=value.dsl,
            parameter_schema=canonical(value.parameter_schema),
            required_capabilities=canonical(value.required_capabilities),
            definition_digest=value.definition_digest,
            status=status,
            revision=1,
            creator=identity,
            modifier=identity,
        )
        session.add(row)
        session.flush()
        return row.id

    def set_status(
        self,
        identity,
        expected_revision,
        status,
        actor,
        *,
        sample_parameters=None,
        sample_bindings=None,
    ):
        if status not in {"ONLINE", "OFFLINE"}:
            raise Invalid("invalid template publication status")
        with self.storage.transaction(write=True) as session:
            row = (
                self.storage.query(session, Row)
                .filter_by(id=identity)
                .with_for_update()
                .one_or_none()
            )
            if row is None:
                raise Missing("collaboration template not found")
            self.storage.authorization.check("update", actor, actor.actor)
            value = self._read(row)
            if row.revision != expected_revision:
                raise Conflict("stale template revision")
            if row.status == "DRAFT" and status == "ONLINE":
                if sample_parameters is None or sample_bindings is None:
                    raise Invalid("template publication requires validation bindings")
                value.expand(sample_parameters, sample_bindings)
            row.status, row.revision, row.modifier = (
                status,
                row.revision + 1,
                canonical(actor.actor.to_dict()),
            )

    def update_draft(self, identity, expected_revision, value, actor):
        with self.storage.transaction(write=True) as session:
            row = (
                self.storage.query(session, Row)
                .filter_by(id=identity)
                .with_for_update()
                .one_or_none()
            )
            if row is None:
                raise Missing("collaboration template not found")
            self.storage.authorization.check("update", actor, actor.actor)
            if (
                value.origin,
                value.owner_product_key,
                value.template_id,
                value.version,
            ) != (
                row.origin,
                row.owner_product_key,
                row.template_key,
                row.template_version,
            ):
                raise Invalid("template namespace and exact version are immutable")
            if row.status != "DRAFT" or row.revision != expected_revision:
                raise Conflict("only the current DRAFT revision can be edited")
            row.dsl = value.dsl
            row.parameter_schema = canonical(value.parameter_schema)
            row.required_capabilities = canonical(value.required_capabilities)
            row.definition_digest = value.definition_digest
            row.revision += 1
            row.modifier = canonical(actor.actor.to_dict())

    def create_record(self, definition, creator):
        """Create a trusted product-custom DRAFT row.

        The request is trusted ingress, but this repository still validates the
        complete definition and its representative expansion before SQL. Exact
        definition replay is idempotent and never changes an existing row.
        """

        value = CollaborationTemplate(
            definition.template_key,
            definition.template_version,
            "product_custom",
            definition.owner_product_key,
            definition.dsl,
            deepcopy(definition.parameter_schema),
            tuple(definition.required_capabilities),
        )
        value.expand(
            _validation_parameters(deepcopy(value.parameter_schema)),
            {},
        )
        with self.storage.transaction(write=True) as session:
            existing = (
                self.storage.query(session, Row)
                .filter_by(
                    origin=value.origin,
                    owner_product_key=value.owner_product_key,
                    template_key=value.template_id,
                    template_version=value.version,
                )
                .with_for_update()
                .one_or_none()
            )
            if existing is not None:
                self._read(existing)
                if existing.definition_digest != value.definition_digest:
                    raise Conflict("immutable template version digest conflict")
                return existing.id, existing.revision, existing.definition_digest, False
            row = Row(
                **self.storage.axes(),
                origin=value.origin,
                owner_product_key=value.owner_product_key,
                template_key=value.template_id,
                template_version=value.version,
                name=definition.name,
                description=definition.description,
                definition_schema="context-collab/template@1",
                dsl_language="context-collab-dsl",
                dsl_version=1,
                dsl=value.dsl,
                parameter_schema=canonical(value.parameter_schema),
                required_capabilities=canonical(value.required_capabilities),
                definition_digest=value.definition_digest,
                status="DRAFT",
                revision=1,
                creator=creator,
                modifier=creator,
            )
            session.add(row)
            session.flush()
            return row.id, row.revision, row.definition_digest, True

    def update_record(self, identity, expected_revision, changes, modifier):
        """Permission-free maintenance of the underlying mode-definition row.

        Identity, namespace and exact version are immutable. The supplied fields
        are validated by CollaborationTemplate before any SQL write. Existing
        ONLINE mode definitions may be repaired in place; frozen Profiles and
        Collets retain their original resolved DSL.
        """
        from dataclasses import replace

        with self.storage.transaction(write=True) as session:
            row = (
                self.storage.query(session, Row)
                .filter_by(id=identity)
                .with_for_update()
                .one_or_none()
            )
            if row is None:
                raise Missing("collaboration template not found")
            if row.revision != expected_revision:
                raise Conflict("stale template revision")
            current = self._read(row)
            value = replace(
                current,
                dsl=(
                    changes.dsl
                    if changes.dsl is not None
                    else current.dsl
                ),
                parameter_schema=(
                    changes.parameter_schema
                    if changes.parameter_schema is not None
                    else current.parameter_schema
                ),
                required_capabilities=(
                    changes.required_capabilities
                    if changes.required_capabilities is not None
                    else current.required_capabilities
                ),
            )
            if changes.dsl is not None or changes.parameter_schema is not None:
                value.expand(
                    _validation_parameters(deepcopy(value.parameter_schema)),
                    {"workflow": {"stages": []}},
                )
            row.name = changes.name if changes.name is not None else row.name
            row.description = (
                changes.description
                if changes.description is not None
                else row.description
            )
            if changes.status is not None:
                row.status = changes.status
            row.dsl = value.dsl
            row.parameter_schema = canonical(value.parameter_schema)
            row.required_capabilities = canonical(value.required_capabilities)
            row.definition_digest = value.definition_digest
            row.revision += 1
            row.modifier = modifier
            session.flush()
            return row.id, row.revision, row.definition_digest

    def list_for_product(self, product_key, actor):
        self.storage.authorization.check("read", actor, actor.actor)
        from sqlalchemy import or_, and_

        with self.storage.transaction() as session:
            rows = (
                self.storage.query(session, Row)
                .filter(
                    or_(
                        and_(Row.origin == "system", Row.owner_product_key == ""),
                        and_(
                            Row.origin == "product_custom",
                            Row.owner_product_key == product_key,
                        ),
                    )
                )
                .order_by(Row.origin, Row.template_key, Row.template_version)
                .all()
            )
            return [
                {
                    "id": r.id,
                    "status": r.status,
                    "revision": r.revision,
                    "definition": self._read(r).to_dict(),
                }
                for r in rows
            ]
