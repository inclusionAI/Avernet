"""Allowlisted job policy fields; never reflect provider/authentication extensions."""
from pydantic import BaseModel, Field, StrictBool, StrictInt, StrictStr


class RoutineEngineProperties(BaseModel):
    """Optional engine-specific job policies; support depends on the addressed engine."""

    reuseSession: StrictBool | None = Field(default=None, description="Reuse a prior firing session when supported.")
    reuse_session: StrictBool | None = Field(default=None, description="Read-compatible spelling of the session reuse policy.")
    kind: StrictStr | None = Field(default=None, description="Engine-specific task kind.")
    space: StrictStr | None = Field(default=None, description="Task workspace identifier; not a routing identity.")
    user: StrictStr | None = Field(default=None, description="Task policy user; does not grant access or select a runtime.")
    agent: StrictStr | None = Field(default=None, description="Task policy agent; does not override the addressed bot.")
    workflow: StrictStr | None = Field(default=None, description="Historical workflow identifier, when reported.")
    maxTaskNum: StrictInt | None = Field(default=None, description="Maximum work items per firing.")
    triggerTime: StrictStr | None = Field(default=None, description="Work-item status that triggers processing.")
    custom_message: StrictStr | None = Field(default=None, description="Instruction template for an individual work item.")


def project_engine_properties(value: object) -> RoutineEngineProperties | None:
    if not isinstance(value, dict):
        return None
    # Malformed optional metadata must not break listing otherwise valid jobs.
    fields = {}
    for key in RoutineEngineProperties.model_fields:
        item = value.get(key)
        expected = bool if key in {"reuseSession", "reuse_session"} else int if key == "maxTaskNum" else str
        if type(item) is expected:
            fields[key] = item
    return RoutineEngineProperties(**fields) if fields else None
