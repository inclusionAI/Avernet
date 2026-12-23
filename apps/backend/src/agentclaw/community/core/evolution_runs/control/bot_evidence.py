"""Owner-scoped evidence. Only content digests cross into the run journal."""

import asyncio
import json
import re

from .objects import digest, encode, require, segment
from .protocols import Failure


async def store_conversations(store, rid, cases, before, after):
    index = {}
    for case, parent, child in zip(cases, before, after, strict=True):
        if parent.case_id != case.case_id or child.case_id != case.case_id:
            raise ValueError("evaluation case mismatch")
        dialogue = {
            "evaluation_id": rid,
            "case_id": case.case_id,
            "prompts": list(case.turns),
        }
        for arm, outcome in (("baseline", parent), ("candidate", child)):
            answers = [
                m["content"] for m in outcome.transcript if m["role"] == "assistant"
            ]
            if not outcome.error and len(answers) != len(case.turns):
                raise ValueError("incomplete evaluation dialogue")
            dialogue[arm] = answers
        raw = encode(dialogue)
        sha = digest(raw)
        key = f"rsi/runs/{rid}/eval/conversations/{sha}.json"
        await asyncio.to_thread(store.write_bytes, key, raw)
        if await asyncio.to_thread(store.read_bytes, key) != raw:
            raise ValueError("conversation readback mismatch")
        index[case.case_id] = sha
    return index


def case_evidence(ctx, row, case):
    pair = row["payload"].get("bot_eval_pair") or {}
    cid = case["case_id"]
    sha = pair.get("conversation_sha256", {}).get(cid)
    if not sha:
        return case
    require(re.fullmatch("[0-9a-f]{64}", sha), "invalid_conversation", Failure.CONFLICT)
    rid = segment(row["id"])
    raw = ctx.registry.read(f"rsi/runs/{rid}/eval/conversations/{sha}.json")
    require(raw and digest(raw) == sha, "conversation_unavailable", Failure.UNAVAILABLE)
    data = json.loads(raw)
    require(
        data["evaluation_id"] == rid and data["case_id"] == cid,
        "invalid_conversation",
        Failure.CONFLICT,
    )
    # Never expose device/session metadata or intermediate reasoning.
    dialogue = {key: data[key] for key in ("prompts", "baseline", "candidate")}
    require(
        all(
            isinstance(values, list) and all(isinstance(v, str) for v in values)
            for values in dialogue.values()
        ),
        "invalid_conversation",
        Failure.CONFLICT,
    )
    return case | {"conversation": dialogue}


def strategy_output(ctx, row):
    p = row["payload"]
    root = "rsi/runs/" + segment(row["id"]) + "/"
    replies = []
    # The host owns these sequential receipts. Never treat sandbox-writable
    # output/agent responses as authenticated Bot answers.
    for slot in range(64):
        raw = ctx.registry.read(f"{root}strategy-chat/{slot}.result")
        if not raw:
            break
        item = json.loads(raw)
        require(
            isinstance(item, dict)
            and all(
                item.get(k) is None or isinstance(item[k], str)
                for k in ("content", "error")
            ),
            "invalid_strategy_reply",
            Failure.CONFLICT,
        )
        replies.append(
            {"slot": slot, "content": item.get("content"), "error": item.get("error")}
        )
    last = replies[-1] if replies else {}
    report = p.get("report_md")
    sha = p.get("report_sha256")
    if sha:
        raw = ctx.registry.read(root + "output/artifacts/report.md")
        require(
            raw and "sha256:" + digest(raw) == sha,
            "report_unavailable",
            Failure.UNAVAILABLE,
        )
        report = raw.decode("utf-8")
    return {
        "final_reply": last.get("content"),
        "error": last.get("error"),
        "replies": replies,
        "report_md": report,
        "summary": p.get("summary"),
    }
