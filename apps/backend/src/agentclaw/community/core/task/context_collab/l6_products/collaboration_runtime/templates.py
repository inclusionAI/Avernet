"""Transactional, scoped template authoring/selection. No public CRUD API."""

import json
from ..collaboration_dsl.templates import CollaborationTemplate, system_templates
from ...errors import (
    ContextCollabNotFoundError as Missing,
    ContextCollabVersionConflict as Conflict,
    ContextCollabValidationError as Invalid,
)
from ...l5_methods.collaboration_runtime.program import canonical
from ..persistence.collaboration_models import CollaborationTemplateRow as Row


class TemplateRepository:
    def __init__(self, storage, access):
        self.storage, self.access = storage, access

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
        self.access.check_product(product_key, actor)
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
            raise Conflict("template reference does not match authorized namespace")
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
            raise Invalid("system templates require explicit system installer")
        with self.storage.transaction(write=True) as session:
            return self._register(session, value, actor, "DRAFT")

    def _register(self, session, value, actor, status):
        self.access.check_template(value.origin, value.owner_product_key, actor)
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
            self.access.check_template(row.origin, row.owner_product_key, actor)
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
            self.access.check_template(row.origin, row.owner_product_key, actor)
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

    def list_for_product(self, product_key, actor):
        self.access.check_product(product_key, actor)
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
