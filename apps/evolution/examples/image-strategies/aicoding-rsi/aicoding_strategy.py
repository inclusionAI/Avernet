"""Reference AICoding RSI strategy exercising StrategyContext v2 ports.

Demonstrates the six-stage incremental loop without hardcoding OSS paths,
credentials, or Git remotes:
1. Full task discovery + fingerprint-based incremental skipping via ``ctx.state``
   and ``ctx.experience``.
2. Per-task blank-context Judge subagent (``read_only=True``).
3. Guaranteed progress persistence to ``ctx.state`` even with zero candidates or
   early stop on cancellation / budget exhaustion.
4. Synthesis across judgments using a model or independent agent.
5. Isolated Optimizer subagent on checked-out ``ctx.repos`` workspaces producing
   scope-validated ``RepoPatch`` objects.
6. Per-task independent blank-context Reviewer subagent (``read_only=True``)
   seeing only raw evidence and the candidate diff before candidate submission.
"""

from __future__ import annotations

import asyncio
import gzip
import json
import re
import subprocess
from pathlib import Path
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


def _synthesis_attachment(payload: str) -> bytes:
    # A JSON string containing escaped newlines is still one line for file readers.
    data = json.loads(payload)
    for judgment in data["judgments"]:
        text = judgment["text"]
        if len(text) > 4096:
            del judgment["text"]
            judgment["text_chunks"] = [text[i : i + 4096] for i in range(0, len(text), 4096)]
    return json.dumps(data, indent=2, ensure_ascii=False).encode()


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


# Select evidence here, never in the transport. Use the same latest session
# snapshot as the incremental task fingerprint.
_TASK_FILES = {
    "task.json",
    "dima.json",
    "pr.json",
    "reviews.json",
    "review-comments.json",
    "comments.json",
    "issue-comments.json",
    "commits.json",
    "diff.json",
    "diff.txt",
    "documents.json",
    "evidence.json",
    "issue.json",
    "rollout.jsonl.gz",
    "rollout.jsonl",
    "rollout.txt",
    "assistant-messages.json",
    "events.json",
    "skill.md",
}


def _task_sources(root: Path) -> list[Path]:
    sources = []
    for path in sorted(root.rglob("*")):
        rel = path.relative_to(root)
        if path.name.lower() not in _TASK_FILES:
            continue
        if len(rel.parts) > 1 and rel.parts[0] not in {"prs", "sessions", "contexts", "evidence", "skills"}:
            continue
        if path.resolve() != path or not path.is_file():
            raise ValueError("unsafe task evidence path")
        if rel.parts[0] == "sessions" and len(rel.parts) >= 4:
            session = root / "sessions" / rel.parts[1]
            latest = max(p.name for p in session.iterdir() if p.is_dir() and not p.is_symlink())
            if rel.parts[2] != latest:
                continue
        sources.append(path)
    return sources


async def _task_files(ctx: StrategyContext, task_key: str, index: int) -> dict[str, str]:
    root = ctx.experience.task_dir(task_key).resolve()
    files = {}
    remaining = 96 * 1024 * 1024
    for i, path in enumerate(_task_sources(root)):
        rel = path.relative_to(root).as_posix()
        name = re.sub(r"[^a-zA-Z0-9_.-]", "_", rel)
        if "/" in rel:
            name = f"{i}-" + name[-152:]
        opener = gzip.open if path.suffix == ".gz" else open
        with opener(path, "rb") as stream:
            data = stream.read(remaining + 1)
        remaining -= len(data)
        if remaining < 0:
            raise ValueError("task evidence exceeds 96 MiB after decompression")
        if path.suffix == ".gz":
            name = name.removesuffix(".gz")
        if name in files:
            name = f"{i}-{name}"
        files[name] = await ctx.storage.write(f"output/evidence/{index}/{name}", data)
    if not files:
        raise ValueError("no readable evidence for task")
    return files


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
        if "max_tasks" in ctx.params:
            tasks = [task for task in tasks if task.terminal_eligible][: ctx.params["max_tasks"]]
        # A targeted replay must not erase the shared, incremental task index.
        judge_index = {} if ctx.params.get("force_rejudge") else index
        todo = [task for task in tasks if _needs_judge(task, judge_index)]
        skipped = len(tasks) - len(todo)

        host = ctx.params.get("agent_backend") == "host"
        # Leave room for synthesis, selection/edit and independent review. Unprocessed
        # tasks keep their old fingerprint and remain eligible in the next run.
        analysis_only = (
            bool(ctx.params.get("analysis_only")) or ctx.params.get("benchmark_mode") == "analysis_only"
        )
        deferred = 0
        if host:
            calls = ctx.params.get("max_agent_calls", 32)
            batch = calls if analysis_only else (calls - 3) // 2
            if batch < 1:
                raise ValueError("a candidate run requires at least 5 agent calls")
            deferred = max(0, len(todo) - batch)
            todo = todo[:batch]
        evidence_keys: dict[str, dict[str, str]] = {}
        judgments: list[dict[str, Any]] = []
        interrupted = False
        for task in todo:
            if ctx.cancelled.is_set() or _budget_exhausted(ctx):
                interrupted = True
                break

            judge_prompt = (
                f"Role: Independent blank-context Judge.\n"
                f"Task: {task.task_key} ({task.title})\n"
                f"Status: {task.status} | Fingerprint: {task.evidence_fingerprint}\n"
                f"Signals: Prioritize engineer feedback and final PR review/adoption outcome.\n"
                f"Rules:\n"
                f"- Do NOT hunt for friction in session traces; intermediate exploration/retries are not final errors.\n"
                f"- Record final delivery, engineer feedback, verified deviation, and evidence locations; "
                f"if no deviation exists, state why and do NOT force a candidate.\n"
            )
            if host:
                evidence_keys[task.task_key] = await _task_files(ctx, task.task_key, len(evidence_keys))
                result = await ctx.subagents.run(
                    prompt=judge_prompt
                    + "Read the task and final feedback first. Consult attached rollout traces only to explain concrete deviations. Mark unsupported conclusions as unknown. Keep the report under 600 characters.",
                    files=evidence_keys[task.task_key],
                )
            else:
                dima_snippet = ""
                try:
                    raw_dima = await ctx.experience.read_file(task.task_key, "dima.json")
                    dima_snippet = raw_dima.decode("utf-8", errors="replace")[:8000]
                except FileNotFoundError:
                    dima_snippet = ""

                result = await ctx.subagents.run(
                    role="judge",
                    prompt=judge_prompt
                    + "- Only read session rollout.jsonl.gz in workdir if a concrete outcome deviation needs mechanism explanation.\n"
                    + f"Dima JSON:\n{dima_snippet}\n",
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
            "tasks_deferred": float(deferred),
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

        available_repos = await ctx.repos.list_repos()
        if host and ctx.repo_mutation_scope:
            allowed = {rule.split(":", 1)[0] for rule in ctx.repo_mutation_scope.allowlist if ":" in rule}
            if "*" not in allowed:
                available_repos = {k: v for k, v in available_repos.items() if k in allowed}
        if ctx.params.get("target_repos"):
            available_repos = {k: v for k, v in available_repos.items() if k in ctx.params["target_repos"]}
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
                f"- Deferred to a later run: {deferred}",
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
                if host and len(synthesis_judgments) >= batch:
                    break
                if not task.terminal_eligible or _needs_judge(task, index):
                    continue
                rec = index.get(task.task_key)
                if isinstance(rec, dict) and isinstance(rec.get("last_completed"), dict):
                    text = (
                        f"Cached judgment artifact: {rec['last_completed'].get('artifact', '')} "
                        f"(re-synthesizing after prior evaluation feedback)"
                    )
                    if host:
                        # A new run cannot open the prior run's private artifact by name.
                        files = await _task_files(ctx, task.task_key, len(evidence_keys))
                        evidence_keys[task.task_key] = files
                        key = files.get("dima.json") or files.get("task.json")
                        if key:
                            text = (await ctx.storage.read(key)).decode()
                    synthesis_judgments.append(
                        {"task_key": task.task_key, "fingerprint": task.evidence_fingerprint, "text": text}
                    )

        if not synthesis_judgments or analysis_only:
            await _write_report(
                outcome="analysis_only (no candidate)" if analysis_only else "no new judgments"
            )
            return RunSummary(
                summary=f"Scanned {len(tasks)} task(s), judged {len(judgments)}, skipped {skipped}; no candidate.",
                metrics=metrics,
            )

        messages = [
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
        ]
        repo_scope = getattr(ctx, "repo_mutation_scope", None)
        allowlist_hint = (
            f"Allowed paths (strictly stay within allowlist): {list(repo_scope.allowlist)}\n"
            if repo_scope is not None and getattr(repo_scope, "allowlist", None)
            else ""
        )
        if host:
            key = await ctx.storage.write(
                "output/synthesis.json", _synthesis_attachment(messages[1]["content"])
            )
            prompt = (
                messages[0]["content"] + " Select at most one repository. Cite only supplied task keys. "
                "Read text_chunks in order as one judgment. Return only the JSON object. "
                "Propose only an evidence-backed improvement to an allowed Markdown file. "
                "Return selected=null when the only fix is outside that scope.\n" + allowlist_hint
            )
            # Reserve selection, editing and one independent review per possible citation.
            spare = calls >= len(todo) + len(synthesis_judgments) + 4
            for attempt in range(2):
                synth_reply = await ctx.subagents.run(prompt=prompt, files={"synthesis.json": key})
                if synth_reply.exit_status is not ExitStatus.COMPLETED:
                    raise RuntimeError("synthesis failed")
                try:
                    result = _extract_json(synth_reply.text)
                    if (
                        result.get("error")
                        or "selected" not in result
                        or (result["selected"] is not None and not isinstance(result["selected"], dict))
                    ):
                        raise RuntimeError("invalid synthesis response or unreadable evidence")
                    plan = result["selected"]
                    break
                except (json.JSONDecodeError, TypeError, RuntimeError):
                    if attempt or not spare or ctx.cancelled.is_set() or _budget_exhausted(ctx):
                        raise
                    prompt += " Re-read the attachment in ranges. Do not include tool calls or commentary."
        else:
            synth_reply = await ctx.models.complete(messages=messages, max_tokens=1024)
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
        if host:
            if len(target_repos) != 1 or not set(cited_tasks) <= {x["task_key"] for x in synthesis_judgments}:
                raise ValueError("invalid repository or evidence selection")
            cited_tasks = tuple(dict.fromkeys(cited_tasks))
        evidence = tuple(f"task:{key}" for key in cited_tasks)
        rationale = str(plan["rationale"]).strip()

        prior_eval_hint = (
            f"Prior evaluation feedback (do NOT repeat the failed patch): "
            f"{json.dumps(last_eval.get('gate'), ensure_ascii=False)}\n"
            if retry_after_eval_feedback and isinstance(last_eval, dict)
            else ""
        )
        repo_patches: list[RepoPatch] = []
        for repo_name in target_repos:
            workspace = await ctx.repos.checkout(repo_name, key=f"opt_{ctx.run_id}")
            prompt = (
                f"Role: Holistic Optimizer.\n"
                f"Repository: {repo_name} @ {workspace.base_sha}\n"
                f"{allowlist_hint}"
                f"{prior_eval_hint}"
                f"Theme: {plan.get('title', '')}\n"
                f"Instructions: {plan.get('instructions', '')}\n"
            )
            if ctx.params.get("agent_backend") == "host":
                changed = await _optimize_markdown(ctx, workspace.root, repo_name, prompt)
                if not changed:
                    await _write_report(outcome=f"Optimizer found no justified change for {repo_name}")
                    return RunSummary(summary="Optimizer found no justified change.", metrics=metrics)
            else:
                opt_result = await ctx.subagents.run(
                    role="optimizer",
                    prompt=prompt,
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
        if host:
            diff_key = await ctx.storage.write("output/review.diff", diff_bundle.encode())
        for task_key in cited_tasks:
            if host:
                review_result = await ctx.subagents.run(
                    prompt="Independently review the diff against the raw task. The candidate improves reusable "
                    "instructions for future tasks. It must not implement the original ticket. "
                    "Check that the evidence supports the improvement. Reject unsupported edits. "
                    'Return JSON: {"approved": true|false, "notes": str}',
                    inputs={"task": task_key},
                    files={"candidate.diff": diff_key, **evidence_keys[task_key]},
                )
            else:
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
            if review_result.exit_status is not ExitStatus.COMPLETED:
                raise RuntimeError("independent review failed")
            verdict = _extract_json(review_result.text)
            task_ok = verdict.get("approved") is True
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


async def _optimize_markdown(ctx: StrategyContext, root: Path, repo: str, task: str) -> bool:
    """The strategy owns file selection, mutation and the repository boundary."""
    scope = ctx.repo_mutation_scope
    if not scope:
        raise ValueError("repository allowlist required for remote optimization")

    async def ask(*, files: dict[str, str] | None = None, **fields: Any) -> dict[str, Any]:
        response = await ctx.subagents.run(skill="optimizer", inputs={"task": task, **fields}, files=files)
        if response.exit_status is not ExitStatus.COMPLETED:
            raise RuntimeError("remote optimizer failed")
        return _extract_json(response.text)

    root = root.resolve()
    listing = await asyncio.to_thread(
        subprocess.check_output, ["git", "ls-files", "-z", "--", "*.md"], cwd=root
    )
    paths = listing.decode().split("\0")
    allowed = [
        p
        for p in paths
        if p and scope.permits(repo, p) and (root / p).resolve() == root / p and (root / p).is_file()
    ]
    if not allowed:
        raise ValueError("no tracked Markdown files in optimizer scope")
    if len(allowed) == 1:
        path = allowed[0]
    else:
        paths_key = await ctx.storage.write(
            "output/optimizer/paths.json", json.dumps(allowed, ensure_ascii=False).encode()
        )
        selection = await ask(phase="select", files={"paths.json": paths_key})
        if selection.get("no_change"):
            return False
        path = selection.get("path")
        if path not in allowed:
            raise ValueError("optimizer selected a file outside the supplied list")
    target = root / path
    original = target.read_bytes()
    source = await ctx.storage.write("output/optimizer/source.md", original)
    result = await ask(phase="edit", path=path, files={"source.md": source})
    if result.get("no_change"):
        return False
    old, new = result.get("old"), result.get("new")
    if not isinstance(old, str) or not old or not isinstance(new, str) or old == new:
        raise ValueError("optimizer did not return a distinct replacement")
    if target.resolve() != target or target.read_bytes() != original or original.count(old.encode()) != 1:
        raise ValueError("stale or ambiguous optimizer edit")
    target.write_bytes(original.replace(old.encode(), new.encode(), 1))
    return True
