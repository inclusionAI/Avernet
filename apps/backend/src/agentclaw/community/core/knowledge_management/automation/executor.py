"""Simple task execution: page in memory, retry from the start via TaskWorker."""

from agentclaw.community.core.knowledge_management.automation.types import PAGE_SIZE
from agentclaw.community.core.ports.bot_knowledge_authorization import (
    BotKnowledgeTransitionExecutor,
)
from agentclaw.community.kernel.knowledge import KnowledgeError
from agentclaw.community.kernel.knowledge_management import KnowledgeManagementError


class KnowledgeAutomationExecutor(BotKnowledgeTransitionExecutor):
    def __init__(self, repository, access, source):
        self.repository, self.access, self.source = repository, access, source

    def _state(self, kb_id, identity, actor_id):
        rows = self.access.states(kb_id=kb_id, actor_id=actor_id, identities=[identity])
        if len(rows) != 1:
            raise KnowledgeManagementError("KNOWLEDGE_CATALOG_INVALID")
        state = rows[0]
        if (state["bot_id"], state["owner_id"]) != identity:
            raise KnowledgeManagementError("KNOWLEDGE_CATALOG_INVALID")
        return state

    def _set(self, kb_id, identity, granted, actor_id, *, only_missing=False):
        state = self._state(kb_id, identity, actor_id)
        if only_missing and state["revision"] > 0:
            return
        if state["granted"] == granted and (
            granted or state["revision"] > 0 or not only_missing
        ):
            return
        self.access.set_grant(
            kb_id=kb_id,
            actor_id=actor_id,
            bot_id=identity[0],
            owner_id=identity[1],
            granted=granted,
            expected_revision=state["revision"],
        )

    def _space(self, subject):
        return (
            subject.space_id
            if subject.space_id is not None
            else self.repository.resolve_personal_space(subject.owner_id)
        )

    def _matches(self, bot_pk, subject, space_id):
        current = self.repository.current_bot(bot_pk)
        if not current or (
            current["bot_id"],
            current["owner_id"],
            current["entity_id"],
        ) != (subject.bot_id, subject.owner_id, subject.entity_id):
            return False
        current_space = current["space_id"]
        if current_space is None:
            current_space = self.repository.resolve_personal_space(current["owner_id"])
        return current_space == space_id

    def _libraries(self, space_id, *, enabled_only):
        cursor = ""
        while True:
            page = (
                self.repository.policies(space_id, cursor=cursor, limit=PAGE_SIZE)
                if enabled_only
                else self.access.catalog(
                    space_id=space_id, cursor=cursor, limit=PAGE_SIZE
                )
            )
            yield from page["items"]
            next_cursor = page["next_cursor"]
            if next_cursor is None:
                return
            if not isinstance(next_cursor, str) or next_cursor <= cursor:
                raise KnowledgeManagementError("KNOWLEDGE_CATALOG_INVALID")
            cursor = next_cursor

    def apply(self, change):
        before, after = change.before, change.after
        if (
            before is not None
            and after is not None
            and self._space(before) == self._space(after)
        ):
            self._handoff(change)
            return
        if before is not None:
            old_space = self._space(before)
            # A stale exit must not revoke this same subject after it returned.
            if not self._matches(change.bot_pk, before, old_space):
                try:
                    for item in self._libraries(old_space, enabled_only=False):
                        if not self._matches(change.bot_pk, before, old_space):
                            self._set(
                                item["kb_id"],
                                (before.bot_id, before.owner_id),
                                False,
                                item["owner_id"],
                            )
                except KnowledgeManagementError as exc:
                    # A space without a synchronized ECB tenant has no
                    # provider-owned libraries to revoke. Continue with the
                    # destination space instead of leaving the transition
                    # pending; other remote failures remain retryable.
                    if exc.code != "KNOWLEDGE_REMOTE_NOT_FOUND":
                        raise
        if after is not None:
            new_space = self._space(after)
            if not self._matches(change.bot_pk, after, new_space):
                return
            for item in self._libraries(new_space, enabled_only=True):
                if not self._matches(change.bot_pk, after, new_space):
                    return
                if self.repository.policy(new_space, item["kb_id"])["enabled"]:
                    try:
                        self._set(
                            item["kb_id"],
                            (after.bot_id, after.owner_id),
                            True,
                            self.access.owner(space_id=new_space, kb_id=item["kb_id"]),
                        )
                    except (KnowledgeManagementError, KnowledgeError) as exc:
                        # Retained ON policies can outlive their provider library.
                        if not (
                            exc.code == "KNOWLEDGE_REMOTE_NOT_FOUND"
                            or (isinstance(exc, KnowledgeError) and exc.status == 404)
                        ):
                            raise

    def fill(self, payload):
        space_id, kb_id = payload["space_id"], payload["kb_id"]
        policy = self.repository.policy(space_id, kb_id)
        if not policy["enabled"] or policy["revision"] != payload["policy_revision"]:
            return
        actor_id = self.access.owner(space_id=space_id, kb_id=kb_id)
        cursor = 0
        while True:
            policy = self.repository.policy(space_id, kb_id)
            if (
                not policy["enabled"]
                or policy["revision"] != payload["policy_revision"]
            ):
                return
            page = self.source.automation_candidates(
                space_id, cursor=cursor, limit=PAGE_SIZE
            )
            for bot in page["items"]:
                identity = (bot["bot_id"], bot["owner_id"])
                policy = self.repository.policy(space_id, kb_id)
                if (
                    not policy["enabled"]
                    or policy["revision"] != payload["policy_revision"]
                ):
                    return
                current = self.repository.current_bot(bot["bot_pk"])
                if (
                    current
                    and (current["bot_id"], current["owner_id"]) == identity
                    and (
                        current["space_id"] == space_id
                        or (
                            current["space_id"] is None
                            and self.repository.resolve_personal_space(
                                current["owner_id"]
                            )
                            == space_id
                        )
                    )
                ):
                    self._set(kb_id, identity, True, actor_id)
            next_cursor = page["next_cursor"]
            if next_cursor is None:
                return
            if type(next_cursor) is not int or next_cursor <= cursor:
                raise KnowledgeManagementError("KNOWLEDGE_CATALOG_INVALID")
            cursor = next_cursor

    def _handoff(self, change):
        before, after = change.before, change.after
        if before.owner_id == after.owner_id:
            return
        space_id = self._space(before)
        for item in self._libraries(space_id, enabled_only=False):
            kb_id = item["kb_id"]
            old_identity = (before.bot_id, before.owner_id)
            if self._matches(change.bot_pk, after, space_id):
                previous = self._state(kb_id, old_identity, item["owner_id"])
                if previous["revision"] > 0:
                    # New record first: retries retain its already-carried choice.
                    self._set(
                        kb_id,
                        (after.bot_id, after.owner_id),
                        previous["granted"],
                        item["owner_id"],
                        only_missing=True,
                    )
            if not self._matches(change.bot_pk, before, space_id):
                self._set(kb_id, old_identity, False, item["owner_id"])
