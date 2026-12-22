"""Automatic grants reuse native APIs with the library's current Owner as actor."""

from urllib.parse import quote

from agentclaw.community.adapters.knowledge_platform.catalog import (
    RemoteKnowledgeCatalog,
)
from agentclaw.community.kernel.knowledge import require_knowledge_id
from agentclaw.community.kernel.knowledge_management import KnowledgeManagementError


class OwnerAutomationGrantAccess:
    def __init__(self, remote, identities, source):
        self.catalog_client = RemoteKnowledgeCatalog(
            remote, identities, source.platform
        )
        self.source = source

    def _read(self, space_id, suffix, *, params=None):
        reader = self.catalog_client.identities.staff_no(
            self.source.automation_reader(space_id)
        )
        return self.catalog_client._read(
            self.catalog_client.remote.path(space_id) + suffix,
            {"actor_staff_no": reader, **(params or {})},
        )

    def _owner(self, item):
        try:
            return self.catalog_client.identities.staff_no(item["owner_staff_no"])
        except (KeyError, ValueError, TypeError):
            raise KnowledgeManagementError("KNOWLEDGE_CATALOG_INVALID") from None

    def owner(self, *, space_id, kb_id):
        require_knowledge_id(kb_id, "kb_id")
        payload = self._read(space_id, "/knowledge-bases/" + quote(kb_id, safe=""))
        if payload.get("kb_id") != kb_id:
            raise KnowledgeManagementError("KNOWLEDGE_CATALOG_INVALID")
        return self._owner(payload)

    def catalog(self, *, space_id, cursor, limit):
        payload = self._read(
            space_id, "/knowledge-bases", params={"cursor": cursor, "limit": limit}
        )
        # The existing legacy projection includes canonical current Owners and
        # pending libraries; the browser's `items` projection omits Owner IDs.
        items, next_cursor = payload.get("knowledge_bases"), payload.get("next_cursor")
        if (
            payload.get("space_id") != str(space_id)
            or not isinstance(items, list)
            or len(items) > limit
            or (
                next_cursor is not None
                and (not isinstance(next_cursor, str) or next_cursor <= cursor)
            )
        ):
            raise KnowledgeManagementError("KNOWLEDGE_CATALOG_INVALID")
        result = []
        for item in items:
            try:
                kb_id = require_knowledge_id(item["kb_id"], "kb_id")
            except (KeyError, ValueError, TypeError):
                raise KnowledgeManagementError("KNOWLEDGE_CATALOG_INVALID") from None
            result.append({"kb_id": kb_id, "owner_id": self._owner(item)})
        return {"items": result, "next_cursor": next_cursor}

    def states(self, *, kb_id, actor_id, identities):
        return self.catalog_client.grant_states(
            kb_id=kb_id, actor_id=actor_id, identities=identities, env=self.source.env
        )["items"]

    def set_grant(self, **kwargs):
        return self.catalog_client.set_grant(**kwargs)
