"""Guided, local timing for an existing six-seat Singlebox table."""
from http.client import HTTPException
import json
from pathlib import Path
import re
import subprocess
import sys
import time
from urllib.parse import quote
from uuid import uuid4

from evidence.check_exclusive import bcs_get


def notice(message):
    print(message, file=sys.stderr, flush=True)


def ask(prompt, choices=None):
    while True:
        notice(prompt)
        response = sys.stdin.readline()
        if not response:
            raise ValueError("Input ended before the exercise was confirmed.")
        value = response.strip()
        if choices is None or value in choices:
            return choices[value] if choices else value
        notice("请按提示输入选项。")


def safe_receipt(data):
    """Keep only typed public fields. Never export a session, URL, speech, log or exception."""
    if not isinstance(data, dict) or not isinstance(data.get("timing"), dict):
        raise ValueError("Missing timed BCS receipt")
    timing = data["timing"]
    stamps = ("session_created_at_ms", "run_created_at_ms", "run_completed_at_ms")
    start, submitted, end = (timing.get(key) for key in stamps)
    if (any(type(n) is not int for n in (start, submitted, end)) or not 0 < start <= submitted <= end
            or type(timing.get("elapsed_seconds")) not in (float, int)
            or timing["elapsed_seconds"] != (end - start) / 1000
            or timing.get("within_30_minutes") is not (end - start <= 1_800_000)):
        raise ValueError("Invalid BCS timing")
    run = data.get("run")
    if (not isinstance(run, str) or not re.fullmatch(r"sm-[a-f0-9]{8}(?:-[a-f0-9]{4}){3}-[a-f0-9]{12}", run)
            or type(data.get("speech_chars")) is not int or not 1 <= data["speech_chars"] <= 25
            or type(data.get("sdk_finals")) is not int or data["sdk_finals"] != 2
            or type(data.get("speech_violations")) is not int or data["speech_violations"] != 0
            or data.get("vote") not in ("我投1号", "我投2号", "我弃权")):
        raise ValueError("Unexpected exercise receipt")
    return dict(run=run, sdk_finals=2, speech_chars=data["speech_chars"], speech_violations=0,
                vote=data["vote"], timing={k: timing[k] for k in (*stamps, "elapsed_seconds", "within_30_minutes")})


def roster_active(profile, identities):
    """Read the original six identities from the manager's own BCS, without following redirects."""
    session = json.loads(profile.read_text(encoding="utf-8"))
    try:
        for bot in identities:
            data = bcs_get(session["bcs_url"], session["token"], "/bots/" + quote(bot, safe=""))
            if data["bot_uuid"] != bot or data["dynamic_status"]["status"] != "active":
                return False
        return True
    except (HTTPException, OSError, ValueError, KeyError, TypeError):
        return False


class Trial:
    def __init__(self):
        self.start = time.monotonic_ns()
        self.wall_start = time.time_ns()
        self.phase = "instructions"
        self.report = {"format": 2, "operator": "unconfirmed", "help": "unknown", "complete": False,
                       "elapsed_ms": {}, "wall_elapsed_ms": {}}

    def mark(self, event):
        self.report["elapsed_ms"][event] = (time.monotonic_ns() - self.start + 999_999) // 1_000_000
        self.report["wall_elapsed_ms"][event] = (time.time_ns() - self.wall_start + 999_999) // 1_000_000

    def check_table(self, data, port_open, manager, identities, gid, choose):
        ports = [data["port_start"] + i * data["port_step"] for i in range(len(data["bots"]))]
        if len(set(ports)) != 6 or not all(port_open(port) for port in ports):
            raise RuntimeError("请先启动原版六席，确认六个本地端口可连接。")
        self.report["six_ports_open"] = True
        self.ports = ports
        if choose:
            ask(f"输入 1 确认在空闲群 {gid} 练习，按 Ctrl-C 退出。", {"1": gid})
        self.manager = manager / ".bcs/session.json"
        self.identities = tuple(identities)
        if not roster_active(self.manager, self.identities):
            raise RuntimeError("BCS 未能确认原六席全部在线。请检查网关和主持登录状态后再试。")

    def received(self, result):
        self.report["receipt"] = safe_receipt(result)
        self.mark("first_receipt")
        self.phase = "restore"
        notice("已收到发言和投票回执，正在恢复原席并复查。若出现指导情况提问，请按实际情况回答。")

    def restored(self, port_open):
        if not all(port_open(port) for port in self.ports):
            raise RuntimeError("换席后未能确认六个端口。请检查六席状态。")
        self.report["six_ports_restored"] = True
        deadline = time.monotonic() + 25
        while not roster_active(self.manager, self.identities):
            if time.monotonic() >= deadline:
                raise RuntimeError("端口已打开，但 BCS 未能确认原六席全部在线。请检查网关和主持登录状态。")
            time.sleep(1)
        self.report["six_active_restored"] = True
        self.mark("restored")
        self.phase = "reread"
        return self.report["receipt"]["run"]

    def compare(self, repeat):
        if safe_receipt(repeat) != self.report["receipt"]:
            raise ValueError("The reread does not match the live receipt.")
        self.mark("verified")
        self.phase = "feedback"


def local_attempt(directory):
    """Conservative count for one local table. An unreadable record is never a fresh start."""
    count = 1
    for path in directory.glob("first-use-*.json"):
        try:
            saved = json.loads(path.read_text(encoding="utf-8"))
            if isinstance(saved, dict) and saved.get("operator") == "automation":
                continue
        except (OSError, ValueError):
            pass
        count += 1
    return count


def guided(practice, runtime, cli):
    directory = runtime / "undercover-openai-agents"
    directory.mkdir(parents=True, exist_ok=True)
    # The seat lock ends before feedback. Serialize the whole questionnaire, too.
    from practice_join import practice_lock
    with practice_lock(directory, ".first-use.lock"):
        _guided(practice, runtime, cli, directory)


def _guided(practice, runtime, cli, directory):
    path = directory / f"first-use-{uuid4().hex}.json"
    trial = Trial()
    report = trial.report
    try:
        notice("计时已开始。请在自己已就绪、没有对局的原版六席牌桌操作。")
        notice("将创建独立练习会话，调用牌桌模型，临时替换小满，发言投票后恢复并复查。")
        notice("不要粘贴密钥。可按 Ctrl-C 退出，失败或中断也会留下本地记录。")
        operators = {"1": "first_self_report", "2": "repeat", "3": "automation"}
        report["operator"] = (ask("1 首次阅读并操作  2 已读过或重试  3 自动化", operators)
                              if sys.stdin.isatty() else "automation")
        if report["operator"] != "automation":
            report["local_attempt"] = local_attempt(directory)
            if report["operator"] == "first_self_report" and report["local_attempt"] > 1:
                notice("此运行目录已有手动或未确认的尝试，本次按重试留档。")
                report["operator"] = "repeat"
        value = ask("粘贴本桌群 ID 或完整会话 ID。直接回车可确认唯一匹配的群。")
        group = value.partition(":")[0]
        if ((not group and (value or not sys.stdin.isatty())) or value.startswith(("-", "sk-")) or value.count(":") > 1 or value.endswith(":")
                or any(c.isspace() or not c.isprintable() or c in "/\\" for c in value)):
            raise ValueError("请从牌桌复制协作群 ID 或完整会话 ID。")
        trial.mark("input_ready")
        trial.phase = "select_group"
        practice(None, runtime, cli, table_model=True, group=group, trial=trial)
        if trial.phase != "feedback":
            raise RuntimeError("Missing restored-seat reread")
        report["help"] = "automated" if report["operator"] == "automation" else ask(
            "过程中是否接受他人或 AI 指导？1 没有  2 有  3 不确定", {"1": "none", "2": "assisted", "3": "unknown"})
        trial.phase = "timing"
        elapsed = local_interval(report, report["receipt"]["timing"])
        on_time = elapsed <= 1_800_000 and report["receipt"]["timing"]["within_30_minutes"]
        completed = dict(report, complete=True, within_30_minutes=on_time)
        result = review(completed)
        report.update(completed)
    finally:
        if not report["complete"]:
            report["incomplete_at"] = trial.phase
            trial.mark("stopped")
            if trial.phase in {"handoff", "exercise", "restore"}:
                notice("换席过程中断。请确认原版小满已恢复，再进行下一次操作。")
        pending = path.with_suffix(".tmp")
        with pending.open("x", encoding="utf-8") as output:
            output.write(json.dumps(report, ensure_ascii=False, indent=2) + "\n")
        pending.replace(path)
        notice(f"本机记录已保存到 {path}。请勿转发 JSON、截图或日志。")
    receipt = report["receipt"]
    notice(f"可复制反馈｜{result}，{receipt['sdk_finals']} 条回执，发言违规 {receipt['speech_violations']} 次，原六席已恢复，复查一致。")
    print(json.dumps(report, ensure_ascii=False))


def local_interval(record, timing):
    """Validate each clock separately. The monotonic clock can pause during VM suspension."""
    steps = ("input_ready", "first_receipt", "restored", "verified")
    duration = interval = 0
    clocks = [record.get("elapsed_ms")]
    if "format" in record or "wall_elapsed_ms" in record:  # Legacy records may have only one clock.
        clocks.append(record.get("wall_elapsed_ms"))
    for clock in clocks:
        if not isinstance(clock, dict) or set(clock) != set(steps):
            raise ValueError("Missing timing checkpoints")
        times = [clock[name] for name in steps]
        if any(type(t) is not int or t < 0 for t in times) or times != sorted(times):
            raise ValueError("Timing checkpoints out of order")
        duration = max(duration, times[-1])
        interval = max(interval, times[1] - times[0])
    # BCS may truncate the session creation time to the start of a second.
    if timing["run_completed_at_ms"] - timing["session_created_at_ms"] > interval + 1000:
        raise ValueError("BCS timing exceeds the local exercise interval")
    return duration


def review(record):
    """Recompute timing and classification. A self-report cannot identify its operator."""
    if not isinstance(record, dict) or type(record.get("complete")) is not bool:
        raise ValueError("Expected a first-use record")
    if not record["complete"]:
        phase = record.get("incomplete_at")
        clock = record.get("elapsed_ms")
        if (phase not in ("instructions", "setup", "select_group", "create_session", "install", "preflight",
                          "handoff", "exercise", "restore", "reread", "feedback", "timing")
                or not isinstance(clock, dict) or type(clock.get("stopped")) is not int
                or clock["stopped"] < 0 or "within_30_minutes" in record):
            raise ValueError("Invalid interrupted attempt")
        if "receipt" in record:
            safe_receipt(record["receipt"])
        return "未完成"
    if "incomplete_at" in record or record.get("six_ports_open") is not True:
        raise ValueError("Missing initial table check or incomplete exercise")
    receipt = safe_receipt(record.get("receipt"))
    elapsed = local_interval(record, receipt["timing"])
    on_time = elapsed <= 1_800_000 and receipt["timing"]["within_30_minutes"]
    if record.get("within_30_minutes") is not on_time:
        raise ValueError("Inconsistent 30-minute result")
    operator, help_used = record.get("operator"), record.get("help")
    if "six_ports_restored" in record and record["six_ports_restored"] is not True:
        raise ValueError("Missing post-restore port check")
    # Earlier exports predate the BCS status probe.
    if "format" in record or "six_active_restored" in record:
        if record.get("format") != 2 or record.get("six_active_restored") is not True or record.get("six_ports_restored") is not True:
            raise ValueError("Missing BCS registration after restoration")
    if operator == "automation" and help_used == "automated":
        label = "自动化"
    elif operator in ("first_self_report", "repeat") and help_used in ("none", "assisted", "unknown"):
        attempt = record.get("local_attempt")
        if (type(attempt) is not int or attempt < 1 or record.get("six_ports_restored") is not True
                or (operator == "first_self_report" and attempt != 1)):
            raise ValueError("Missing or inconsistent local attempt or restoration check")
        label = "首次操作（自报）" if operator == "first_self_report" else "已读或重试"
        label += {"none": "，无指导", "assisted": "，有指导", "unknown": "，指导情况未知"}[help_used]
    else:
        raise ValueError("Inconsistent operator and help fields")
    ballot = "弃权，未取得有效票" if receipt["vote"] == "我弃权" else "有效票"
    return f"{label}，复查用时 {elapsed / 1000:.3f} 秒，{'30 分钟内' if on_time else '超时'}，{ballot}"


def summary(directory):
    """Review all retained attempts on one workstation. No user identity is inferred."""
    counts = dict(attempts=0, unfinished=0, automated=0, unassisted_first=0, abstentions=0)
    seen, attempts = set(), set()
    for path in sorted(directory.glob("first-use-*.json")):
        row = json.loads(path.read_text(encoding="utf-8"))
        review(row)
        if "local_attempt" in row:
            number = row["local_attempt"]
            if type(number) is not int or number < 1 or number in attempts:
                raise ValueError("Invalid or repeated manual attempt number")
            attempts.add(number)
        counts["attempts"] += 1
        counts["automated"] += row.get("operator") == "automation"
        if "receipt" in row:
            run = row["receipt"]["run"]
            if run in seen:
                raise ValueError("Duplicate BCS run in first-use records")
            seen.add(run)
        if not row["complete"]:
            counts["unfinished"] += 1
            continue
        counts["abstentions"] += row["receipt"]["vote"] == "我弃权"
        counts["unassisted_first"] += (row["operator"] == "first_self_report" and row["help"] == "none"
                                       and row.get("six_active_restored") is True
                                       and row["within_30_minutes"] and row["receipt"]["vote"] != "我弃权")
    if not counts["attempts"] or counts["unassisted_first"] > 1:
        raise ValueError("Expected records from a single runtime directory")
    return counts


if __name__ == "__main__":
    import argparse

    parser = argparse.ArgumentParser(description="离线检查本地计时和自报分类。无法核实个人身份或替代 BCS 复查。")
    parser.add_argument("record", type=Path)
    args = parser.parse_args()
    try:
        if args.record.is_dir():
            print(json.dumps(summary(args.record), indent=2))
        else:
            print(review(json.loads(args.record.read_text(encoding="utf-8"))))
    except (OSError, ValueError) as error:
        parser.error(str(error))
