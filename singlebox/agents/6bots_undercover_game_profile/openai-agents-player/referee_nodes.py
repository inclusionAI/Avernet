"""Project original BCN node inputs into the original referee CLI and its public receipts."""
import json
import re


def submission(body, node):
    action, parent = {"collect": ("speeches-set", "speak"), "tally": ("votes-set", "vote")}[node]
    parts = re.split(r"(?m)^(\[(?:Input|Upstream Outputs|Instruction)\])$", body)
    if parts[1::2] != ["[Input]", "[Upstream Outputs]", "[Instruction]"]:
        return
    inputs, parents, instruction = parts[2::2]
    try:
        facts = json.loads(inputs)
    except ValueError:
        return
    scope = re.findall(r"undercover\.py " + action + r" --session '<当前会话ID>' --round ([1-9]\d*)"
                       r" --stage (regular|pk) --attempt ([1-9]\d*) --json '<JSON>'", instruction)
    if len(scope) != 1 or not isinstance(facts, dict) or facts.get("game") != "谁是卧底":
        return
    round_no, stage, attempt = scope[0]
    if type(facts.get("round")) is not int or str(facts["round"]) != round_no:
        return
    # BCN separates direct parents with a blank line. Preserve each artifact, including
    # multiline HumanInput JSON. The referee also validates the complete seat set and attempt.
    labeled = re.split(r"(?:\A|\n\n)\[" + parent + r"_([1-9]\d*)\]\n", parents.strip("\n"))
    if labeled[0] or len(labeled) < 3:
        return
    records = {}
    for seat, artifact in zip(labeled[1::2], labeled[2::2]):
        if seat in records or not artifact.strip() or re.search(r"(?m)^\[(?:speak|vote)_\d+\]$", artifact):
            return
        records[seat] = artifact
    return action, ["--round", round_no, "--stage", stage, "--attempt", attempt,
                    "--json", json.dumps(records, ensure_ascii=False)]


def public_summary(node, receipt):
    phase = receipt.get("phase")
    number = receipt.get("round")
    if type(number) is not int:
        return
    if node == "collect" and phase in ("AWAIT_VOTE_START", "AWAIT_PK_VOTE_START"):
        entries = receipt.get("speeches")
        if not valid_entries(entries):
            return
        stage = " PK" if phase == "AWAIT_PK_VOTE_START" else ""
        lines = [f"第 {number} 轮{stage}发言汇总"]
        for item in entries:
            violation = "（违规，已遮蔽）" if item.get("violation") else ""
            lines.append(f'{item["label"]}：「{item["text"]}」{violation}')
        return "\n".join([*lines, "接下来自动开投，请在副屏投票。"])
    if node == "tally" and (phase, receipt.get("verdict")) in (
            ("AWAIT_PK_SPEAK_START", "pk"), ("AWAIT_NEXT_ROUND", "continue")):
        entries = receipt.get("votes")
        if not valid_entries(entries):
            return
        lines = [f"第 {number} 轮开票", *(f'{v["label"]}：{v["text"]}' for v in entries)]
        if phase == "AWAIT_PK_SPEAK_START":
            candidates = receipt.get("pk_candidates")
            if not isinstance(candidates, list) or len(candidates) < 2 or not all(type(i) is int for i in candidates):
                return
            lines.append("最高票并列，进入 PK：" + "、".join(f"{n}号" for n in candidates) + "。")
        elif isinstance(receipt.get("eliminated"), dict) and isinstance(receipt["eliminated"].get("label"), str):
            lines.append(f'本轮出局：{receipt["eliminated"]["label"]}。')
        elif receipt.get("tie") is True:
            lines.append("本轮无人出局。")
        else:
            return
        return "\n".join(lines)


def valid_entries(entries):
    return isinstance(entries, list) and bool(entries) and all(
        isinstance(v, dict) and isinstance(v.get("label"), str) and isinstance(v.get("text"), str) for v in entries)
