"""Public history, text validation, speech collection and voting rules."""
from __future__ import annotations

import argparse
import json
import re
import shlex
from typing import Any

from uc_state import (
    EULOGY_MAX_CHARS, MASK, SPEECH_MAX_CHARS, VOTE_MAX_CHARS, actor_id_for, alive_seats,
    current_round, current_stage, die, emit, is_pk, label_of, load_state, public_name,
    require_phase, require_submission, seat_of,
)


def public_vote_history(state: dict[str, Any]) -> list[dict[str, Any]]:
    history = []
    for rnd in state["rounds"]:
        for stage, record in [("regular", rnd)] + ([("pk", rnd["pk"])] if rnd.get("pk") else []):
            if not record.get("tallied"):
                continue
            history.append({
                "round": rnd["round"], "stage": stage,
                "votes": [{"seatNumber": int(seat), "displayName": seat_of(state, int(seat))["display"],
                           "text": vote["display"]} for seat, vote in sorted(record["votes"].items(), key=lambda item: int(item[0]))],
                "counts": [{"seatNumber": int(seat), "votes": count} for seat, count in sorted(record["counts"].items(), key=lambda item: int(item[0]))],
            })
    return history


def public_history(state: dict[str, Any]) -> list[dict[str, Any]]:
    """给玩家看的公开发言史，只含可展示文本，不含词与身份。"""
    out = []
    for rnd in state["rounds"]:
        for stage, record in [("regular", rnd)] + ([("pk", rnd["pk"])] if rnd.get("pk") else []):
            if not record["speeches"]:
                continue
            entry = {
                "round": rnd["round"],
                "speeches": [{"seat": int(seat), "player": seat_of(state, int(seat))["display"], "text": rec["display"]}
                             for seat, rec in sorted(record["speeches"].items(), key=lambda kv: int(kv[0]))],
            }
            if stage == "pk":
                entry["stage"] = stage
            out.append(entry)
    return out


# --------------------------------------------------------------------------
# 违规检查与遮蔽
# --------------------------------------------------------------------------

# --------------------------------------------------------------------------
# 发言钝度
# --------------------------------------------------------------------------

# 泄词有两条路：字面上说出词（forbid_line 拦得住），和语义上把词描述到只对应一件
# 东西（脚本拦不住）。第二条才是实战里致命的那条——第一轮就下定义，卧底当场暴露，
# 一轮结束。
#
# 这里给的是一把玩家能自己算的尺子：把这句话念给局外人听，他能不能列出至少 N 样
# 符合的东西。N 按轮次收敛，信息就按轮次释放。
#
# 为什么必须收敛：投票只看历史发言，发言要是一直很钝，投票就退化成随机；6 人 1 个
# 卧底、每轮出局 1 个，第 4 轮结束只剩 2 人卧底就赢了，所以平民只有 4 轮时间，第 3
# 轮起必须放到能真正推理的程度。
#
# 起点从 5 下调到 4：实测第一轮六句全是纯感受（「一天不碰它我就浑身难受」「合上
# 之后会愣一会儿」），票型完全是噪声，第一轮白烧了一轮还冤杀了一个平民。真正卡死
# 第一轮的其实不是这个数字，是下面那份类目白名单——它把属性整类禁掉了，所以一起
# 松开：第一轮允许带一个属性，只是不许把用途和对象塞进同一句。
BLUNTNESS_LADDER = {1: 4, 2: 3}
BLUNTNESS_FLOOR = 2


def bluntness_n(rnd: int) -> int:
    return BLUNTNESS_LADDER.get(rnd, BLUNTNESS_FLOOR)


ANGLE_MENU = "什么时候会想到它 / 多久遇到一次 / 用完是什么感觉 / 一般放在哪儿 / 大概是什么样"


def bluntness_block(rnd: int, first: bool) -> str:
    """Release a fresh clue within the round-specific information limit."""
    n = bluntness_n(rnd)
    lines = [f"本轮钝度 {n}：描述至少适用于 {n} 样东西，不下定义、不用类目名词。"]
    if rnd == 1:
        lines.append(f"从「{ANGLE_MENU}」选一个角度。")
        lines.append("可带一个属性（形状/材质/大小/场合四选一）；用途和对象不能进同一句。")
    elif rnd == 2:
        lines.append(f"从「{ANGLE_MENU}」选一个角度，可加一个使用场合。")
    else:
        lines.append("本轮可以说用途，仍不能等价于词的定义。")
    lines.append("每轮补充一个符合自己词的真实线索，优先选自己和前序玩家尚未说过的角度；避免只说泛泛感受或换词复述。")
    lines.append("你是首发，给出一个可比较的宽泛特征。" if first else "参考前序发言避免重复，信息量以本轮钝度为准，不跟随别人一起说空话。")
    return "\n".join(lines)


def bigrams(word: str) -> list[str]:
    """词里全部连续两字片段；两字词返回它自己，一字词返回空。"""
    return [word[i : i + 2] for i in range(len(word) - 1)]


def check_text(state: dict[str, Any], seat: int, text: str, max_chars: int) -> tuple[str, str | None]:
    """返回 (可展示文本, 违规原因或 None)。

    泄词判定有三种，都精确、可复现，也和告诉玩家的规则一字不差：
      - 完整词语出现在文本里；
      - 词里任意连续两个字出现在文本里（说了大半个词）；
      - 词的每一个字都在文本里出现过（拆散了说全）。
    单个常用字命中不算违规，否则「其他人」这种话会被误判。
    对家的词只要完整出现也遮蔽，防止串词直接摊牌给人类。
    """
    own = seat_of(state, seat)["word"]
    other = state["words"]["undercover"] if own == state["words"]["civilian"] else state["words"]["civilian"]
    display = text
    reason = None

    if own and own in display:
        display = display.replace(own, MASK * len(own))
        reason = "说出了自己的词"
    elif own and any(g in display for g in bigrams(own)):
        for g in bigrams(own):
            display = display.replace(g, MASK * len(g))
        reason = "说出了自己词里连续的两个字"
    elif own and all(ch in display for ch in own):
        for ch in set(own):
            display = display.replace(ch, MASK)
        reason = "把自己的词拆开说了"

    if other and other in display:
        display = display.replace(other, MASK * len(other))
        reason = reason or "说出了对家的词"

    if reason is None and len(text) > max_chars:
        reason = f"超过 {max_chars} 字"

    return display, reason


# --------------------------------------------------------------------------
# 投票解析
# --------------------------------------------------------------------------

CN_DIGITS = {"零": 0, "一": 1, "二": 2, "两": 2, "三": 3, "四": 4, "五": 5, "六": 6, "七": 7, "八": 8, "九": 9}


def parse_vote(state: dict[str, Any], voter_seat: int | None, text: str) -> tuple[int | None, str | None]:
    target, note = parse_ballot(state, voter_seat, text)
    if is_pk(state):
        if note == "弃权":
            return None, "PK 禁止弃权"
        if target is not None and target not in current_stage(state)["order"]:
            return None, "投票目标不在 PK 名单"
    return target, note


def parse_ballot(state: dict[str, Any], voter_seat: int | None, text: str) -> tuple[int | None, str | None]:
    """Parse structured votes and exact actor IDs before legacy Bot text."""
    if not text or not text.strip():
        return None, "没有内容"
    stripped = text.strip()
    if stripped.startswith("{"):
        try:
            structured = json.loads(stripped)
        except (ValueError, TypeError):
            return None, "结构化投票格式错误"
        if not isinstance(structured, dict) or structured.get("kind") != "vote":
            return None, "结构化投票格式错误"
        allowed = {"kind", "target_actor_id", "abstain"}
        if set(structured) - allowed:
            return None, "结构化投票格式错误"
        has_target = "target_actor_id" in structured
        has_abstain = structured.get("abstain") is True
        if has_target == has_abstain:
            return None, "结构化投票必须二选一"
        if has_abstain:
            if structured != {"kind": "vote", "abstain": True}:
                return None, "结构化弃权格式错误"
            return None, "弃权"
        actor_id = structured.get("target_actor_id")
        if not isinstance(actor_id, str) or not actor_id.strip():
            return None, "结构化投票目标无效"
        for seat in alive_seats(state):
            if actor_id_for(seat, state) == actor_id.strip():
                if seat["seat"] == voter_seat:
                    return None, "投了自己"
                return int(seat["seat"]), None
        return None, "结构化投票目标无效"
    # Tally may strip the JSON envelope. IDs are opaque: never infer a seat
    # from their digits, including when the identified player cannot be voted for.
    for seat in state["seats"]:
        if actor_id_for(seat, state) == stripped:
            if seat["seat"] == voter_seat:
                return None, "投了自己"
            if not seat["alive"]:
                return None, "投票目标已出局"
            return int(seat["seat"]), None
    if re.search(r"弃权", text):
        return None, "弃权"
    living = {s["seat"] for s in alive_seats(state)}
    def acceptable(n: int) -> bool:
        return n in living and n != voter_seat
    for m in re.finditer(r"投[^0-9零一二两三四五六七八九]{0,4}([0-9]+|[零一二两三四五六七八九])", text):
        tok = m.group(1); n = int(tok) if tok.isdigit() else CN_DIGITS[tok]
        if acceptable(n): return n, None
    for seat in state["seats"]:
        if seat["display"] and seat["display"] in text and acceptable(seat["seat"]): return seat["seat"], None
    # Unrecognised ASCII identifier tokens are not numeric ballot text.
    if re.fullmatch(r"[A-Za-z0-9_:-]+", stripped) and re.search(r"[A-Za-z_:-]", stripped):
        return None, "投票目标无效"
    nums = set()
    for tok in re.findall(r"[0-9]+|[零一二两三四五六七八九]", text):
        n = int(tok) if tok.isdigit() else CN_DIGITS[tok]
        if acceptable(n): nums.add(n)
    if len(nums) == 1: return nums.pop(), None
    if voter_seat is not None and re.search(rf"投[^0-9]{{0,4}}{voter_seat}\b", text): return None, "投了自己"
    return None, "读不出投给谁"


def set_speeches(state: dict[str, Any], args: argparse.Namespace) -> dict[str, Any]:
    payload = json.loads(args.json)
    flags = {}
    for item in args.flag or []:
        seat, _, reason = item.partition("=")
        flags[int(seat)] = reason
    require_phase(state, "SPEAK_RUNNING", "PK_SPEAK_RUNNING")
    require_submission(state, args, "speak")
    rnd = current_stage(state)
    expected = set(rnd["order"])
    got = {int(k) for k in payload}
    if got != expected:
        die(
            "SPEECH_SET_MISMATCH",
            f"本轮应该有 {sorted(expected)} 号的发言，收到的是 {sorted(got)}。"
            "请把每个座位的原话都取全再提交。",
        )
    results = []
    for seat in rnd["order"]:
        raw = str(payload[str(seat)] if str(seat) in payload else payload[seat]).strip()
        display, reason = check_text(state, seat, raw, SPEECH_MAX_CHARS)
        if seat in flags and not reason:
            reason = flags[seat]
        rnd["speeches"][str(seat)] = {"raw": raw, "display": display, "violation": reason}
        results.append(
            {
                "seat": seat,
                "player": seat_of(state, seat)["display"],
                "label": label_of(state, seat),
                "kind": seat_of(state, seat)["kind"],
                "text": display,
                "violation": reason,
            }
        )
    state["phase"] = "AWAIT_PK_VOTE_START" if is_pk(state) else "AWAIT_VOTE_START"
    state.pop("current_run", None)

    return {
        "phase": state["phase"],
        "round": state["round"],
        "speeches": results,
        # 这条命令只可能在「本轮发言汇总」节点里跑，所以 next_action 不用
        # NEXT_ACTION 的通用文案——那句「直接开投」在这个节点里是有害的。
        "next_action": "念完汇总稿就**结束激活**。你此刻在发言运行的最后一个节点里、"
        "占着协作槽位，在这里跑 open-vote 一定失败，重试会卡死整局。",
        "note": "只使用 text 字段念稿，永远不要使用原始文本。"
        "每位玩家用 label 原样称呼（名字带号数）。"
        "念完不要再等人类说话——这段稿子发出去之后会把你自己叫醒一次，"
        "**开投是那一次激活的事，不是这一次**。",
    }


def choose_ping(state: dict[str, Any], eliminated_seat: int | None) -> dict[str, Any] | None:
    """选一个能把裁判叫醒去开下一轮的人。出局者优先（遗言），否则找下一轮首发。

    只有 kind == "eulogy" 会真的被派出去。standby（平票那种「预备任务」）仍然渲染，
    但 status 不再把它报给裁判——那一轮的唤醒源改用开票稿的回灌，裁判在那一拍直接
    open-round。理由见 cmd_status 里 pending_ping 那段注释。
    """
    if eliminated_seat is not None:
        s = seat_of(state, eliminated_seat)
        if s["kind"] == "bot":
            return {"kind": "eulogy", "seat": s["seat"], "bot_name": s["bot_name"], "player": s["display"]}
    for s in sorted(alive_seats(state), key=lambda x: x["seat"]):
        if s["kind"] == "bot":
            return {"kind": "standby", "seat": s["seat"], "bot_name": s["bot_name"], "player": s["display"]}
    return None


def set_votes(state: dict[str, Any], args: argparse.Namespace) -> dict[str, Any]:
    payload = json.loads(args.json)
    require_phase(state, "VOTE_RUNNING", "PK_VOTE_RUNNING")
    require_submission(state, args, "vote")
    pk = is_pk(state)
    rnd = current_stage(state)
    voters = current_round(state)["order"]
    expected = set(voters)
    got = {int(k) for k in payload}
    if got != expected:
        die(
            "VOTE_SET_MISMATCH",
            f"本轮应该有 {sorted(expected)} 号的投票，收到的是 {sorted(got)}。"
            "请把每个座位的原话都取全再提交。",
        )

    results = []
    counts: dict[int, int] = {}
    for seat in voters:
        raw = str(payload[str(seat)] if str(seat) in payload else payload[seat]).strip()
        _masked, reason = check_text(state, seat, raw, VOTE_MAX_CHARS)
        target, note = parse_vote(state, seat, raw)
        if reason and reason != f"超过 {VOTE_MAX_CHARS} 字":
            target, note = None, "投票内容违规，本票作废"
        # 票面一律规范化成票号，玩家写了什么原话都不往外传。
        #
        # 投票理由是泄露渠道——一条理由就是「拿我的词比对他的话」的结果，念出来
        # 等于广播自己那个词的属性。节点指令里已经要求只交票号，但指令是软的：
        # 只要有一个玩家多写了半句，主持稿就会把它念出去。所以在这里把渠道彻底
        # 关死——主持人拿不到原话，也就没得念、没得猜。
        if target is not None:
            display = f"我投{target}号"
        elif note == "弃权":
            display = "我弃权"
        else:
            display = "无效票"
        rnd["votes"][str(seat)] = {
            "raw": raw,
            "display": display,
            "target": target,
            "violation": reason,
            "note": note,
        }
        if target is not None:
            counts[target] = counts.get(target, 0) + 1
        results.append(
            {
                "seat": seat,
                "player": seat_of(state, seat)["display"],
                "label": label_of(state, seat),
                "text": display,
                "target_seat": target,
                "target_player": seat_of(state, target)["display"] if target else None,
                "target_label": label_of(state, target) if target else None,
                "violation": reason,
                "note": note,
            }
        )

    top = max(counts.values()) if counts else 0
    candidates = sorted(s for s, c in counts.items() if c == top) if top else []
    tie = len(candidates) != 1
    eliminated = None if tie else candidates[0]

    if eliminated is not None:
        s = seat_of(state, eliminated)
        s["alive"] = False
        s["eliminated_round"] = state["round"]
    rnd["counts"] = {str(k): v for k, v in counts.items()}
    rnd["eliminated"] = eliminated
    rnd["tie"] = tie
    rnd["tallied"] = True
    if pk:
        current_round(state)["eliminated"] = eliminated

    spies_alive = [s for s in alive_seats(state) if s["role"] == "undercover"]
    survivors = alive_seats(state)
    if len(candidates) > 1 and not pk:
        rnd["pk"] = {"order": candidates, "speeches": {}, "votes": {}, "counts": {},
                     "tie": False, "eliminated": None, "renders": {}}
        verdict, winner, reason = "pk", None, "最高票并列，进入 PK"
    elif not spies_alive:
        verdict, winner, reason = "finished", "civilian", "卧底已经全部出局"
    elif len(survivors) <= 2:
        verdict, winner, reason = "finished", "undercover", "场上只剩两个人，卧底还在"
    elif state["round"] >= state["config"]["max_rounds"]:
        verdict, winner, reason = "finished", "undercover", "轮数用完了还没抓到卧底"
    else:
        verdict, winner, reason = "continue", None, ""

    ping = None
    if verdict == "pk":
        state["pending_ping"] = None
        state["phase"] = "AWAIT_PK_SPEAK_START"
    elif verdict == "continue":
        ping = choose_ping(state, eliminated)
        state["pending_ping"] = ping
        state["phase"] = "AWAIT_NEXT_ROUND"
    else:
        state["result"] = {"winner": winner, "reason": reason, "round": state["round"]}
        state["phase"] = "FINISHED"
    state.pop("current_run", None)

    return {
        "phase": state["phase"],
        "round": state["round"],
        "votes": results,
        "counts": [
            {
                "seat": s,
                "player": seat_of(state, s)["display"],
                "label": label_of(state, s),
                "votes": c,
            }
            for s, c in sorted(counts.items(), key=lambda kv: (-kv[1], kv[0]))
        ],
        "tie": tie,
        "pk_candidates": candidates if verdict == "pk" else [],
        "eliminated": (
            {
                "seat": eliminated,
                "player": seat_of(state, eliminated)["display"],
                "label": label_of(state, eliminated),
            }
            if eliminated
            else None
        ),
        "alive": [
            {"seat": s["seat"], "player": s["display"], "label": label_of(state, s["seat"])}
            for s in alive_seats(state)
        ],
        "verdict": verdict,
        "winner": winner,
        "win_reason": reason,
        "ping": ping,
        "next_action": (
            f"本次刚判胜，真相尚未公布。保持在当前计票节点，先 reveal --session {shlex.quote(state['session_id'])}，"
            f"公布终局稿，再执行 uc finish --session {shlex.quote(state['session_id'])}。"
            "不要等待 ECHO，不调用 bcs_task_complete 或 bcs_route。"
            if verdict == "finished"
            else "报 PK 名单和开票稿后结束当前节点。回灌后 open-round 开始本轮 PK 发言。"
            if verdict == "pk"
            else (
                "念开票稿后结束当前节点。回灌后 render-ping 派遗言，回执后开下一轮。"
                if ping and ping["kind"] == "eulogy"
                else "念开票稿后结束当前节点。回灌后直接 open-round，不派预备任务。"
            )
        ),
        "note": "只使用 text 字段念稿——它已经规范化成票号，玩家的原话不会给你。"
        "每位玩家用 label / target_label 原样称呼（名字带号数）。"
        "不要替玩家编造或猜测投票理由。出局者身份不要公布，除非 verdict 是 finished。"
        "verdict=pk 时只公布 PK 名单，不淘汰；PK 计票仍平票或零有效票时本轮无人出局，不追加 PK。"
        "仅 verdict=continue 且 ping 为空、或 verdict=continue 且 kind 是 standby 时，**这一轮不派任何任务**："
        "开票稿会把你自己叫醒一次，那一拍直接 open-round。",
    }


def history_block(state: dict[str, Any]) -> str:
    """全场公开发言，逐条带轮次和座位号。写给已出局的玩家看，所以人类那一席叫「人类玩家」。"""
    lines = []
    for rnd in public_history(state):
        for sp in rnd["speeches"]:
            lines.append(
                f"第{rnd['round']}轮{' PK' if rnd.get('stage') == 'pk' else ''} {sp['seat']}号 {public_name(state, sp['seat'])}：「{sp['text']}」"
            )
    return "\n".join(lines)


def cmd_render_ping(args: argparse.Namespace) -> None:
    state = load_state(args.session)
    ping = state["pending_ping"]
    if not ping:
        die("NO_PING", "当前没有待发的遗言或预备任务。")
    if ping["kind"] == "eulogy":
        # 遗言是整局唯一一条只流向人类玩家的线索通道：Bot 收不到群广播，也看不到
        # 别人的任务回执，所以出局者的推理只会落到人类眼里，不会污染场上任何一个
        # Bot 的判断。以前这条任务只说「可以喊冤也可以放狠话」，配 20 字上限，交
        # 回来的就是「我跟你讲，这票投错人了」——一句纯情绪。现在给素材、规定形状。
        #
        # 泄词这条边界要靠措辞守：**不能把它自己的词写进这条任务正文**（forbid_line
        # 会把词原样拼出来，而这段文字要经过裁判的输出通道流进群里，人类看到出局者
        # 的词就等于知道了他是不是卧底）。所以只能用不点名的写法，再靠 mask 兜底。
        living = alive_seats(state)
        example_seat = living[0]["seat"] if living else ping["seat"]
        message = (
            f"你在第 {state['round']} 轮被投出局了。按规矩你可以留一句遗言，主持人会念给全场听。\n\n"
            "到目前为止全场说过的话：\n"
            f"{history_block(state)}\n\n"
            f"请说一句遗言，不超过 {EULOGY_MAX_CHARS} 个字，语气还是你自己的性格，"
            "但必须有内容：挑一个你最怀疑的座位号，说清是他哪句话让你在意——"
            "把那句话里的关键几个字点出来。\n"
            # 例子里的号数取一个还活着的座位，免得刚好指到收信人自己头上。
            f"例：「我最不放心 {example_seat} 号，『一只手拿着刚好』那句，跟前面几位不是一个路子。」\n\n"
            "三条硬规矩：\n"
            "1. 不许说出你自己那个词，也不许说它里面连续的两个字、或者把它拆开说全；"
            "不许用拼音、英文或谐音去指它。\n"
            "2. 不许说自己是不是卧底，也不许拿自己的词去和别人比——"
            "「跟我理解的不一样」「我的那个不是这样」这类话一个字都不能出现。"
            "你只能说别人的话和别人的话之间对不上。\n"
            "3. 只输出这一句遗言，不要解释、不要前缀。"
        )
    else:
        message = (
            f"第 {state['round']} 轮结束了，本轮没有人出局。\n"
            "下一轮由你第一个发言。收到请只回一句不超过 15 个字的话，表示你准备好了，"
            "符合你自己的性格。不要提词语、身份或任何推理。"
        )
    emit(
        {
            "kind": ping["kind"],
            "seat": ping["seat"],
            "target_bot": ping["bot_name"],
            "player": ping["player"],
            "label": label_of(state, ping["seat"]),
            "message": message,
            "note": "用 bcs_assign_task 把 message 原样发给 target_bot；它的回执会把你叫醒开下一轮。"
            + (
                "遗言回执拿到之后先过一道遮蔽再念："
                f"mask --seat {ping['seat']} --text '它的原话'，只念返回的 text。"
                "遗言里的怀疑是出局者的个人看法，转述就行，不要附和、不要评价。"
                if ping["kind"] == "eulogy"
                else ""
            ),
        }
    )


def cmd_my_word(args: argparse.Namespace) -> None:
    """人类玩家忘了自己的词。

    群聊是裁判和人类的私密双人频道，Bot 一个字都看不到，所以这条随时可以答，
    次数不限。给的永远只有人类自己那一个词。
    """
    state = load_state(args.session)
    human = next((s for s in state["seats"] if s["kind"] == "human"), None)
    if human is None:
        die("NO_HUMAN", "这一局没有人类玩家。")
    emit(
        {
            "phase": state["phase"],
            "human_seat": human["seat"],
            "human_word": human["word"],
            "alive": human["alive"],
            "note": "只说给人类玩家一个人听：「你是 N 号，你的词是【X】」。"
            "别的座位的词不在这里，也不要去猜。",
        },
        compact=True,
    )


def cmd_mask(args: argparse.Namespace) -> None:
    """把一句自由文本过一道泄词遮蔽。

    发言和投票都走协作节点，裁判在人类看到之前就能遮蔽；遗言不走节点，是公开的
    任务回执，以前这条路上没有任何机器兜底（文档里那句「唯一拦不住的是遗言」就
    是指它）。这条命令把同一套判定接到遗言上。
    """
    state = load_state(args.session)
    text, reason = check_text(state, args.seat, args.text, args.max_chars)
    emit(
        {
            "seat": args.seat,
            "label": label_of(state, args.seat),
            "text": text,
            "violation": reason,
            "note": "只念 text（遮蔽后的版本），永远不要念原话。violation 非空就顺口点一句踩线了。",
        },
        compact=True,
    )


def cmd_parse_vote(args: argparse.Namespace) -> None:
    state = load_state(args.session)
    target, note = parse_vote(state, args.voter, args.text)
    emit(
        {
            "target_seat": target,
            "target_player": seat_of(state, target)["display"] if target else None,
            "note": note,
        }
    )
