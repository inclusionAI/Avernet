"""Artifact provenance before independent semantic acceptance, including groups."""

import asyncio
from ...runtime_logging import runtime_logged
from ...errors import ContextCollabValidationError as Invalid


class HostEvidence:
    def __init__(self, journal, decisions):
        self.journal, self.decisions = journal, decisions

    @runtime_logged
    def prior_artifacts(self, results, collet_id):
        return read_prior_artifacts(self.journal, results, collet_id)

    @staticmethod
    def bounded(artifacts):
        if (
            len(artifacts) > 100
            or sum(len(a["content"].encode()) for a in artifacts) > 262144
        ):
            raise Invalid("artifact verification read budget exceeded")
        return artifacts

    @runtime_logged
    async def verify(self, key, payload, settings):
        event = payload["event"]
        if event == "overall_finish":
            artifacts = await asyncio.to_thread(
                self.prior_artifacts, payload["previous_results"], payload["collet_id"]
            )
            refs = payload["evidence"].get("evidence_refs")
            objective = payload["objective"]
            acceptance = ["总体目标已完成：" + objective]
            workers = [a["creator_bot"] for a in artifacts]
        else:
            handoff, evidence = payload["handoff"], payload["evidence"]
            task = handoff["task"]
            refs = (
                evidence.get("evidence_refs")
                if event == "propose_finish"
                else evidence.get("artifacts")
            )
            if event == "report_final":
                if type(refs) is not list or any(
                    type(r) is not dict or set(r) - {"artifact_id", "content_hash"}
                    for r in refs
                ):
                    raise Invalid("final report requires exact artifact references")
                refs = [r.get("artifact_id") for r in refs]
            if (
                type(refs) is not list
                or not 1 <= len(refs) <= 100
                or any(type(r) is not str for r in refs)
                or len(set(refs)) != len(refs)
            ):
                raise Invalid("completion requires bounded unique artifact IDs")
            artifacts = await asyncio.to_thread(
                lambda: self.bounded(
                    [self.journal.artifact(r, payload["collet_id"]) for r in refs]
                )
            )
            if event == "report_final":
                for reference, artifact in zip(evidence["artifacts"], artifacts):
                    if (
                        "content_hash" in reference
                        and reference["content_hash"] != artifact["content_hash"]
                    ):
                        raise Invalid(
                            "artifact content hash does not match stored evidence"
                        )
            workers = handoff["execution_context"]["roster"]
            for artifact in artifacts:
                if (
                    artifact["collet_id"] != handoff["trace"]["collet_id"]
                    or artifact["task_id"] != handoff["task_id"]
                    or artifact["attempt_id"] != handoff["attempt_id"]
                    or artifact["creator_bot"] not in workers
                ):
                    raise Invalid(
                        "artifact does not belong to this assigned task/attempt"
                    )
            group = handoff["execution_context"].get("group")
            if group:
                contributors = {a["creator_bot"] for a in artifacts}
                constraints = task["constraints"]
                required = (
                    len(workers)
                    if constraints["completion"] == "all"
                    else constraints["quorum"]
                )
                if len(contributors) < required:
                    raise Invalid(
                        "group completion has insufficient attributed member artifacts"
                    )
                for bot in contributors:
                    member = payload["members"][bot]
                    if (
                        member["status"] != "RUNNING"
                        or not member["route"]
                        or member["route"]["session_id"] != group["session_id"]
                    ):
                        raise Invalid(
                            "group artifact lacks original shared-session delivery"
                        )
            objective, acceptance = task["objective"], task["acceptance"]
            if event == "propose_finish":
                objective = payload["overall_objective"]
                acceptance = ["总体目标已完成：" + objective]
        ids = {a["artifact_id"] for a in artifacts}
        if not refs or any(type(r) is not str for r in refs) or not set(refs) <= ids:
            raise Invalid("overall finish refers to unaccepted or missing work")
        decision = await self.decisions.decide(
            key,
            "review",
            {"objective": objective, "acceptance": acceptance, "artifacts": artifacts},
            settings.reviewer_bots,
            collet_id=payload["collet_id"],
            exclude=workers,
        )
        return {
            "accepted": decision.get("accepted") is True,
            "checks": decision.get("checks", []),
        }


def read_prior_artifacts(journal, results, collet_id):
    artifacts = []
    for result in results:
        for reference in result["artifact_refs"]:
            artifact = journal.artifact(reference["artifact_id"], collet_id)
            if (
                artifact["task_id"] != result["task_id"]
                or artifact["attempt_id"] != result["accepted_attempt_id"]
            ):
                raise Invalid("dependency artifact has wrong task/attempt provenance")
            artifacts.append(artifact)
    return HostEvidence.bounded(artifacts)
