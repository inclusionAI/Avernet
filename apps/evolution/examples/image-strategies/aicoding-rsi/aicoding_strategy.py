"""Reference AICoding RSI strategy exercising StrategyContext v2 ports.

Demonstrates the six-stage incremental loop without hardcoding OSS paths,
credentials, or Git remotes:
1. Full task discovery + fingerprint-based incremental skipping via ``ctx.state``
   and ``ctx.experience``.
2. Per-task blank-context Judge subagent (``read_only=True``).
3. Guaranteed progress persistence to ``ctx.state`` even with zero candidates or
   early stop on cancellation / budget exhaustion.
4. Main-model synthesis across judgments.
5. Isolated Optimizer subagent on checked-out ``ctx.repos`` workspaces producing
   scope-validated ``RepoPatch`` objects.
6. Per-task independent blank-context Reviewer subagent (``read_only=True``)
   seeing only raw evidence and the candidate diff before candidate submission.
"""

from __future__ import annotations

import json
from typing import Any

from avernet_evolution.strategy_sdk import (
    Candidate,
    ExitStatus,
    RepoPatch,
    RunSummary,
    StrategyContext,
    TaskSummary,
)

STATE_KEY = "analyses/index"
LAST_EVAL_STATE_KEY = "evaluations/latest"
REQUIRED_CAPABILITIES = (
    "candidates@1",
    "models@1",
    "state.kv@1",
    "experience.tasks@1",
    "repos.readonly@1",
    "agents.isolated@1",
)


def _extract_json(text: str) -> dict[str, Any]:
    cleaned = text.strip()
    if "```" in cleaned:
        blocks = cleaned.split("```")
        for idx in range(1, len(blocks), 2):
            block = blocks[idx].strip()
            if block.startswith(("json\n", "JSON\n")):
                block = block.split("\n", 1)[1].strip()
            try:
                parsed = json.loads(block)
                if isinstance(parsed, dict):
                    return parsed
            except json.JSONDecodeError:
                continue
    try:
        parsed = json.loads(cleaned)
    except json.JSONDecodeError:
        start = cleaned.find("{")
        end = cleaned.rfind("}")
        if start == -1 or end <= start:
            raise
        parsed = json.loads(cleaned[start : end + 1])
    if not isinstance(parsed, dict):
        raise TypeError("expected JSON object from model/subagent")
    return parsed


def _budget_exhausted(ctx: StrategyContext) -> bool:
    rem = ctx.budget.remaining()
    return rem.max_wall_clock_s <= 0 or rem.spent_usd >= rem.max_usd


def _index_entries(raw: dict[str, Any] | None) -> dict[str, dict[str, Any]]:
    if not raw:
        return {}
    tasks = raw.get("tasks")
    return dict(tasks) if isinstance(tasks, dict) else {}


def _needs_judge(task: TaskSummary, index: dict[str, dict[str, Any]]) -> bool:
    if not task.terminal_eligible:
        return False
    record = index.get(task.task_key)
    if not isinstance(record, dict):
        return True
    last_completed = record.get("last_completed")
    if not isinstance(last_completed, dict):
        return True
    return last_completed.get("evidence_fingerprint") != task.evidence_fingerprint


class Strategy:
    async def run(self, ctx: StrategyContext) -> RunSummary:
        for capability in REQUIRED_CAPABILITIES:
            if capability not in ctx.granted:
                raise ValueError(f"missing required capability: {capability}")

        if ctx.cancelled.is_set() or _budget_exhausted(ctx):
            return RunSummary(summary="Stopped before discovery due to cancellation or budget.")

        state_doc = await ctx.state.get(STATE_KEY) or {
            "schema_version": 1,
            "fingerprint_version": 1,
            "tasks": {},
        }
        index = _index_entries(state_doc)

        dima_ids = ctx.params.get("dima_ids")
        tasks = await ctx.experience.list_tasks(ids=dima_ids)
        todo = [task for task in tasks if _needs_judge(task, index)]
        skipped = len(tasks) - len(todo)

        judgments: list[dict[str, Any]] = []
        interrupted = False
        for task in todo:
            if ctx.cancelled.is_set() or _budget_exhausted(ctx):
                interrupted = True
                break

            dima_snippet = ""
            try:
                raw_dima = await ctx.experience.read_file(task.task_key, "dima.json")
                dima_snippet = raw_dima.decode("utf-8", errors="replace")[:8000]
            except FileNotFoundError:
                dima_snippet = ""

            judge_prompt = (
                f"Role: Independent blank-context Judge.\n"
                f"Task: {task.task_key} ({task.title})\n"
                f"Status: {task.status} | Fingerprint: {task.evidence_fingerprint}\n"
                f"Signals: Prioritize engineer feedback and final PR review/adoption outcome.\n"
                f"Rules:\n"
                f"- Do NOT hunt for friction in session traces; intermediate exploration/retries are not final errors.\n"
                f"- Only read session rollout.jsonl.gz in workdir if a concrete outcome deviation needs mechanism explanation.\n"
                f"- Record final delivery, engineer feedback, verified deviation, and evidence locations; "
                f"if no deviation exists, state why and do NOT force a candidate.\n"
                f"Dima JSON:\n{dima_snippet}\n"
            )
            result = await ctx.subagents.run(
                role="judge",
                prompt=judge_prompt,
                workdir=ctx.experience.task_dir(task.task_key),
                read_only=True,
                max_turns=24,
            )
            if result.exit_status is not ExitStatus.COMPLETED:
                index[task.task_key] = {
                    "last_completed": (index.get(task.task_key) or {}).get("last_completed"),
                    "attempt": {
                        "run_id": ctx.run_id,
                        "evidence_fingerprint": task.evidence_fingerprint,
                        "status": "failed",
                        "reason": f"judge exited with {result.exit_status.value}",
                    },
                }
                continue

            artifact_path = f"judge/{task.task_key}/{ctx.run_id}.md"
            await ctx.artifacts.put(artifact_path, result.text.encode("utf-8"))
            index[task.task_key] = {
                "last_completed": {
                    "evidence_fingerprint": task.evidence_fingerprint,
                    "artifact": artifact_path,
                    "run_id": ctx.run_id,
                },
                "attempt": {
                    "run_id": ctx.run_id,
                    "evidence_fingerprint": task.evidence_fingerprint,
                    "status": "completed",
                },
            }
            judgments.append(
                {"task_key": task.task_key, "fingerprint": task.evidence_fingerprint, "text": result.text}
            )

        # Persist incremental progress unconditionally (0 candidates or interrupted runs still save state).
        updated_state = {
            "schema_version": 1,
            "fingerprint_version": 1,
            "tasks": index,
        }
        await ctx.state.put(STATE_KEY, updated_state)

        metrics: dict[str, float] = {
            "tasks_scanned": float(len(tasks)),
            "tasks_skipped": float(skipped),
            "tasks_judged": float(len(judgments)),
            "candidates_submitted": 0.0,
        }
        if interrupted:
            return RunSummary(
                summary=f"Saved incremental progress after judging {len(judgments)} task(s); stopped early.",
                metrics=metrics,
            )

        analysis_only = (
            bool(ctx.params.get("analysis_only")) or ctx.params.get("benchmark_mode") == "analysis_only"
        )
        available_repos = await ctx.repos.list_repos()
        failed_count = sum(
            1
            for rec in index.values()
            if isinstance(rec, dict)
            and isinstance(rec.get("attempt"), dict)
            and rec["attempt"].get("run_id") == ctx.run_id
            and rec["attempt"].get("status") == "failed"
        )

        async def _write_report(
            *,
            outcome: str,
            candidate_id: str | None = None,
            theme_title: str | None = None,
            review_notes: list[str] | None = None,
        ) -> None:
            lines = [
                f"# RSI Run Report (`{ctx.run_id}`)",
                "",
                "## Coverage & Frozen Revisions",
                f"- Tasks scanned: {len(tasks)} | judged: {len(judgments)} | skipped (cached): {skipped} | failed: {failed_count}",
                f"- Frozen repos: `{json.dumps(available_repos, sort_keys=True)}`",
                "",
                "## Outcome",
                f"- Status: {outcome}",
            ]
            if theme_title:
                lines.append(f"- Selected theme: {theme_title}")
            if candidate_id:
                lines.append(f"- Candidate ID: `{candidate_id}`")
            if review_notes:
                lines.extend(["", "## Independent Reviewer Notes", *review_notes])
            body = ("\n".join(lines) + "\n").encode("utf-8")
            await ctx.artifacts.put("report.md", body)
            await ctx.artifacts.put("daily_report.md", body)

        last_eval = await ctx.state.get(LAST_EVAL_STATE_KEY)
        retry_after_eval_feedback = (
            isinstance(last_eval, dict)
            and isinstance(last_eval.get("gate"), dict)
            and last_eval["gate"].get("verdict") != "PASS"
        )
        synthesis_judgments = list(judgments)
        if not synthesis_judgments and retry_after_eval_feedback and not analysis_only:
            # All tasks were already judged in a prior round whose candidate failed
            # evaluation; carry cached task keys + eval feedback into synthesis so
            # the evolution loop continues instead of stalling.
            for task in tasks:
                rec = index.get(task.task_key)
                if isinstance(rec, dict) and isinstance(rec.get("last_completed"), dict):
                    synthesis_judgments.append(
                        {
                            "task_key": task.task_key,
                            "fingerprint": task.evidence_fingerprint,
                            "text": (
                                f"Cached judgment artifact: {rec['last_completed'].get('artifact', '')} "
                                f"(re-synthesizing after prior evaluation feedback)"
                            ),
                        }
                    )

        if not synthesis_judgments or analysis_only:
            await _write_report(
                outcome="analysis_only (no candidate)" if analysis_only else "no new judgments"
            )
            return RunSummary(
                summary=f"Scanned {len(tasks)} task(s), judged {len(judgments)}, skipped {skipped}; no candidate.",
                metrics=metrics,
            )

        synth_reply = await ctx.models.complete(
            messages=[
                {
                    "role": "system",
                    "content": (
                        "Merge task judgments, filter reasonable product HITL, preserve disagreements and "
                        "counter-examples, and classify themes into implement/needs_evidence/no_change. "
                        "Method/workflow improvements belong in skills; domain knowledge belongs in knowledge docs. "
                        "If prior_evaluation is present with a non-PASS verdict, do NOT repeat the same patch; "
                        "incorporate the evaluation feedback to propose a revised minimal fix. "
                        "Do NOT force a candidate when evidence is insufficient. Return JSON: "
                        '{"selected": null | {"title": str, "rationale": str, "repos": [str], '
                        '"task_keys": [str], "scope_mode": "repo_scoped"|"full", "instructions": str}}'
                    ),
                },
                {
                    "role": "user",
                    "content": json.dumps(
                        {
                            "available_repos": available_repos,
                            "max_themes": int(ctx.params.get("max_themes", 1)),
                            "prior_evaluation": last_eval if retry_after_eval_feedback else None,
                            "judgments": synthesis_judgments,
                        },
                        ensure_ascii=False,
                    ),
                },
            ],
            max_tokens=1024,
        )
        plan = _extract_json(synth_reply.text).get("selected")
        if not plan:
            await _write_report(outcome="synthesis found no actionable candidate")
            return RunSummary(
                summary=f"Judged {len(judgments)} task(s); synthesis found no actionable candidate.",
                metrics=metrics,
            )

        target_repos = [r for r in plan.get("repos", []) if r in available_repos]
        if not target_repos:
            raise ValueError("synthesis selected no available target repository")

        cited_tasks = tuple(str(k) for k in plan.get("task_keys", []) if k) or tuple(
            item["task_key"] for item in synthesis_judgments
        )
        evidence = tuple(f"task:{key}" for key in cited_tasks)
        rationale = str(plan["rationale"]).strip()

        repo_scope = getattr(ctx, "repo_mutation_scope", None)
        allowlist_hint = (
            f"Allowed paths (strictly stay within allowlist): {list(repo_scope.allowlist)}\n"
            if repo_scope is not None and getattr(repo_scope, "allowlist", None)
            else ""
        )
        prior_eval_hint = (
            f"Prior evaluation feedback (do NOT repeat the failed patch): "
            f"{json.dumps(last_eval.get('gate'), ensure_ascii=False)}\n"
            if retry_after_eval_feedback and isinstance(last_eval, dict)
            else ""
        )
        repo_patches: list[RepoPatch] = []
        for repo_name in target_repos:
            workspace = await ctx.repos.checkout(repo_name, key=f"opt_{ctx.run_id}")
            opt_result = await ctx.subagents.run(
                role="optimizer",
                prompt=(
                    f"Role: Holistic Optimizer.\n"
                    f"Repository: {repo_name} @ {workspace.base_sha}\n"
                    f"{allowlist_hint}"
                    f"{prior_eval_hint}"
                    f"Theme: {plan.get('title', '')}\n"
                    f"Instructions: {plan.get('instructions', '')}\n"
                ),
                workdir=workspace.root,
                read_only=False,
                max_turns=25,
            )
            if opt_result.exit_status is not ExitStatus.COMPLETED:
                return RunSummary(
                    summary=f"Optimizer failed on {repo_name} ({opt_result.exit_status.value}).",
                    metrics=metrics,
                )
            repo_patches.append(await workspace.to_patch(rationale=rationale, evidence=evidence))

        # Independent blank-context Reviewer per cited task: only raw evidence + diff, never Judge/Optimizer chat.
        diff_bundle = "\n\n".join(
            f"=== {rp.repo} @ {rp.base_sha} ===\n{rp.unified_diff}" for rp in repo_patches
        )
        review_lines: list[str] = []
        approved = True
        for task_key in cited_tasks:
            review_result = await ctx.subagents.run(
                role="reviewer",
                prompt=(
                    f"Role: Independent blank-context Reviewer (Standards + Spec).\n"
                    f"Task: {task_key}\n"
                    f"Candidate Diff:\n{diff_bundle}\n"
                    f'Return JSON: {{"approved": true|false, "notes": str}}'
                ),
                workdir=ctx.experience.task_dir(task_key),
                read_only=True,
                max_turns=20,
            )
            verdict = _extract_json(review_result.text)
            task_ok = bool(verdict.get("approved")) and review_result.exit_status is ExitStatus.COMPLETED
            review_lines.append(
                f"- {task_key}: {'APPROVED' if task_ok else 'REJECTED'} — {verdict.get('notes', '')}"
            )
            if not task_ok:
                approved = False

        await ctx.artifacts.put("review_report.md", ("\n".join(review_lines) + "\n").encode("utf-8"))
        if not approved:
            await _write_report(
                outcome="candidate rejected by independent reviewer",
                theme_title=str(plan.get("title", "")),
                review_notes=review_lines,
            )
            return RunSummary(
                summary=f"Candidate rejected by independent Reviewer after judging {len(judgments)} task(s).",
                metrics=metrics,
            )

        scope_mode = (
            "repo_scoped" if plan.get("scope_mode") == "repo_scoped" and len(repo_patches) == 1 else "full"
        )
        candidate_id = await ctx.candidates.submit(
            Candidate(
                repo_patches=tuple(repo_patches),
                scope_mode=scope_mode,
                rationale=rationale,
                evidence=evidence,
            )
        )
        metrics["candidates_submitted"] = 1.0
        await _write_report(
            outcome=f"candidate submitted ({scope_mode})",
            candidate_id=candidate_id,
            theme_title=str(plan.get("title", "")),
            review_notes=review_lines,
        )
        return RunSummary(
            summary=f"Submitted candidate {candidate_id} ({scope_mode}) from {len(judgments)} judged task(s).",
            metrics=metrics,
        )
