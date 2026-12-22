"""Per-session state, locking, seat and stage identity for the referee CLI."""
from __future__ import annotations

import argparse
import json
import os
import re
import sys
import tempfile
import uuid
from contextlib import contextmanager
from pathlib import Path
from typing import Any

STATE_VERSION = 7

# 发言提交后没有主持人入口任务；只播报公开开场并释放当前激活。
SUBMITTED_NEXT_ACTION = "原样播报 announcement 后结束激活；不追加工具调用，不宣称任何玩家已经完成。"

PHASES = (
    "AWAIT_START",
    "SPEAK_RUNNING",
    "AWAIT_VOTE_START",
    "VOTE_RUNNING",
    "AWAIT_PK_SPEAK_START",
    "PK_SPEAK_RUNNING",
    "AWAIT_PK_VOTE_START",
    "PK_VOTE_RUNNING",
    "AWAIT_NEXT_ROUND",
    "FINISHED",
)

NEXT_ACTION = {
    "AWAIT_PK_SPEAK_START": "常规投票平票。计票节点只报 PK 名单后结束；开票稿回灌后 open-round 开始本轮 PK 发言，不派遗言。",
    "PK_SPEAK_RUNNING": "等 PK 发言汇总节点；只收 PK 玩家发言，调 speeches-set。",
    "AWAIT_PK_VOTE_START": "PK 发言汇总节点念稿后结束；回灌后 open-vote 开始 PK 投票。",
    "PK_VOTE_RUNNING": "等全体存活玩家 PK 投票收齐，在计票节点调 votes-set。",
    "AWAIT_START": "开第一轮：先用工具调用前的消息告诉人类座位和 human_word，然后最后调用 open-round；不要把发牌告知留到提交后的最终回复。",
    "SPEAK_RUNNING": "等发言协作把汇总节点派给你；拿到全部发言后调 speeches-set。",
    "AWAIT_VOTE_START": "**如果这次激活是「本轮发言汇总」节点：念完汇总稿就结束激活，不要在那里开投。**你正占着协作槽位，在那个节点里跑 open-vote 一定失败，重试会卡死整局。其余情况（汇总稿的回灌、人类说话）：直接开投，不用等人类说话，跑 open-vote。",
    "VOTE_RUNNING": "等投票协作把计票节点派给你；计票节点上调 votes-set。运行超时未回就走卡住诊断。",
    "AWAIT_NEXT_ROUND": "pending_ping 非空（有 Bot 出局，要念遗言）：派出遗言任务，"
    "等它的回执把你叫醒，再 open-round。"
    "pending_ping 为空（平票，或出局的是人类）：**不要派任何任务**，直接 open-round——"
    "开票稿的回灌就是这一步的唤醒源，bcs_assign_task 会打断你自己这次激活。",
    "FINISHED": "本局已经结束、真相也公布过了。只说一句「本局已结束，新建会话再来一局」，"
    "**不要再 reveal、不要 bcs_task_complete**。仅维护者确认故障已修复并明确要求重试关闭当前会话时，调用 finish --session；其余情况不调脚本。"
    "如果你是刚被一个新会话叫醒的，那说明 --session 传错了：新会话应该看到 NO_GAME。",
}

SPEECH_MAX_CHARS = 25
# 投票只交票号：「我投4号」5 字、「我弃权」3 字。理由是泄露渠道——一条理由本质上
# 是「拿我的词去比对他的话」的结果，念出来就等于广播自己那个词的一个属性。
VOTE_MAX_CHARS = 10
MASK = "○"

# SELF_INJECT_NOTE：派遗言的状态与回执可能回灌到主持人当前会话。
# 只在上一运行结束后派遗言，并作为最后一个工具调用；提交后不派看门狗。
# 旧实现曾由主持人执行 speak_open/vote_open，现已移除该自派入口路径。

# 节点超时与重试。
#
# Bot 的会话通道是串行的：同一时刻只跑一个激活，其余排队。通道偶尔会在一次激活
# 结束后没有及时释放，节点任务就会一直排在队里不动，直到 Bot 侧的自愈把通道抢
# 回来——那个自愈窗口是分钟级的。所以节点超时必须明显大于它，否则 BCS 先判超时、
# 自愈后到，节点产物变成没人认领的孤儿。
#
# max_attempts 固定为 1：重试对「通道堵住」这类故障毫无作用，只会让同一个节点排
# 两份，排空时还可能逆序执行，在群里留下重复播报和空回复。真正的瞬时失败由 Bot
# 侧自己重试。
BOT_NODE_TIMEOUT_MS = 420_000
# 玩家节点开始后，BCS 最多等 15 秒让尚未接单的离线玩家重连。接单后仍用原节点期限。
WS_WORKER_WAIT_MS = 15_000
# 裁判的通道最挤：人类的自由聊天、节点任务、以及它自己 final_output 的回灌都走
# 这一条，所以派给裁判的节点额外放宽。
CONTENDED_NODE_TIMEOUT_MS = 600_000
HUMAN_NODE_TIMEOUT_MS = 900_000
NODE_MAX_ATTEMPTS = 1

# 发言轮收尾和「自动开投」之间只隔几秒：汇总稿回灌唤醒裁判的实测延迟是 3–7 秒，
# 而那时发言运行可能刚好还没释放协作槽位。与其让裁判自己「等几秒再试一次」——每
# 试一次就是一个来回、一段群里的无关文字——不如在脚本里退避重试。
RUN_SLOT_RETRIES = 3
RUN_SLOT_WAIT_S = 4

# 遗言的字数上限。20 字只够喊一句冤，装不下「我怀疑几号 + 他哪句话不对」，
# 而遗言是整局唯一一条只流向人类玩家的线索通道，值得给足位置。
EULOGY_MAX_CHARS = 35

DEFAULT_CONFIG = {
    "players": 6,
    "undercover": 1,
    "difficulty": "medium",
    "max_rounds": 6,
    "reveal_role": False,
}


# --------------------------------------------------------------------------
# 路径与原子读写
# --------------------------------------------------------------------------

def game_dir() -> Path:
    base = os.environ.get("BOT_DATA_DIR") or os.environ.get("OPENCLAW_DATA_DIR")
    if not base:
        base = str(Path.home() / ".openclaw")
    d = Path(base) / "undercover-game"
    d.mkdir(parents=True, exist_ok=True)
    return d


def skill_dir() -> Path:
    return Path(__file__).resolve().parent.parent


def state_path(session_id: str) -> Path:
    safe = re.sub(r"[^A-Za-z0-9_.-]", "_", session_id)
    return game_dir() / f"{safe}.json"


def work_dir(session_id: str) -> Path:
    safe = re.sub(r"[^A-Za-z0-9_.-]", "_", session_id)
    d = game_dir() / "work" / safe
    d.mkdir(parents=True, exist_ok=True)
    return d


# 一局的入口和出口。这几条命令**永远不许**去猜会话：
#
#   一个协作群可以连着开好几个会话，每个会话是独立的一局，而状态文件是按 session
#   落盘的。新会话刚建起来时它还没有自己的状态文件，这时磁盘上「唯一那一局」恰恰
#   是上一局——2026-08-28 那次就是这么炸的：主持人在新会话里跑了一条不带 --session
#   的 status，认到上一局的状态、读到 FINISHED，接着 reveal 把上一局的词和身份念进
#   了新会话，最后还调 bcs_task_complete 把这个刚建的会话关掉了。
#
# 认错局的代价在这几条上也最大：status 让主持人以为本局已结束，reveal / my-word 直接
# 把答案念出来，begin / init 会往错的地方写。所以它们必须显式给 --session。
SESSION_REQUIRED_COMMANDS = ("status", "begin", "init", "reveal", "publish-result", "finish", "my-word")


def known_states() -> list[tuple[str, str, Path]]:
    """(session_id, phase, 状态文件)，最近改动的排在前面。

    文件名是把 session_id 里的 ':' 换掉之后的安全名，反推不回来，所以真正的
    session_id 从文件内容里读。
    """
    out: list[tuple[str, str, Path]] = []
    for f in game_dir().glob("*.json"):
        if f.name.startswith("."):
            continue
        try:
            data = json.loads(f.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        sid = str(data.get("session_id") or "")
        if sid:
            out.append((sid, str(data.get("phase") or ""), f))
    out.sort(key=lambda item: item[2].stat().st_mtime, reverse=True)
    return out


def session_from_env() -> str | None:
    """运行时如果把会话 ID 放进了环境变量，那是权威来源。"""
    for key in ("BCS_SESSION_ID", "BCS_GROUP_SESSION_ID", "OPENCLAW_SESSION_ID", "BCN_SESSION_ID"):
        v = (os.environ.get(key) or "").strip()
        # 会话 ID 形如 bcs_grp_xxxx:yyyy；不带冒号的多半是群号或别的东西，宁可不要。
        if v and ":" in v:
            return v
    return None


def resolve_session(explicit: str | None, command: str) -> str:
    """把 --session 解析出来。

    分两档，因为「省掉参数」的价值和「认错局」的代价在不同命令上完全不一样：

    - 入口/出口命令（见 SESSION_REQUIRED_COMMANDS）：必须显式给。它们是新会话里
      第一条会被调用的命令，而新会话恰恰是最容易认错局的时刻。
    - 进入本函数前，重开和节点产物已强制核对显式会话。其余中途的命令可以省。它们不可能是一个新会话
      的第一条命令，而且只会落到**本机唯一一局还没结束的游戏**上；有两局同时在跑
      就报错让调用方说清楚。这一档保住的是每轮两三个来回——提交类命令必须是激活的
      最后一个动作，在它前面插一次参数报错，本轮开场就晚一个来回。
    """
    if explicit and explicit.strip():
        return explicit.strip()
    env = session_from_env()
    if env:
        return env
    if command in SESSION_REQUIRED_COMMANDS:
        die(
            "NO_SESSION",
            f"`{command}` 必须显式给 --session：它是一局的入口/出口，认错局的代价最大。"
            "会话 ID 在把你叫醒的 GroupContext 里，形如 bcs_grp_xxxx:yyyy——从那里抄，"
            "不要从别处猜，也不要沿用上一局的。",
            command=f'uc {command} --session "<GroupContext 里的会话 ID>"',
        )
    live = [(sid, phase) for sid, phase, _ in known_states() if phase != "FINISHED"]
    if len(live) == 1:
        return live[0][0]
    if len(live) > 1:
        die(
            "AMBIGUOUS_SESSION",
            "这台机器上不止一局还在进行中，认不出你说的是哪一局。"
            "把 GroupContext 里的会话 ID 用 --session 传进来。",
            sessions=[sid for sid, _ in live],
        )
    die(
        "NO_SESSION",
        "没给 --session，而且本机没有正在进行中的局。"
        "把 GroupContext 里那个形如 bcs_grp_xxxx:yyyy 的会话 ID 用 --session 传进来。",
    )
    raise AssertionError("unreachable")


def resolve_group(explicit: str | None, session_id: str) -> str:
    """--group 也变成可选的：会话 ID 的冒号前半段就是群号。"""
    if explicit and explicit.strip():
        return explicit.strip()
    head = session_id.split(":", 1)[0].strip()
    if head:
        return head
    die("NO_GROUP", f"从会话 ID「{session_id}」里推不出群号，请用 --group 显式给一个。")
    raise AssertionError("unreachable")


class JsonArgumentParser(argparse.ArgumentParser):
    """argparse 默认把 usage 打到 stderr 再退 2。

    裁判的每一次命令输出都会被转发成群里的事件，一坨 usage 转储既占屏又泄露流程
    细节；而且模型在那个当口需要的不是 usage，是一条能直接重跑的命令。所以这里把
    参数错误也变成脚本自己的 JSON，并把已经认出来的会话 ID 一起递回去。
    """

    def error(self, message: str) -> None:  # type: ignore[override]
        die(
            "BAD_ARGS",
            f"参数不对：{message}。`--session` 从 GroupContext 里抄（形如 bcs_grp_xxxx:yyyy）；"
            "`--group` 可以省，脚本会从会话 ID 冒号前半段推出来。",
            command=(self.prog or "undercover.py").split()[-1],
            usage=self.format_usage().strip(),
        )


@contextmanager
def locked(session_id: str):
    """整个读-改-写序列持锁，避免并发激活互相覆盖。"""
    lock_file = state_path(session_id).with_suffix(".lock")
    fd = os.open(str(lock_file), os.O_CREAT | os.O_RDWR, 0o600)
    try:
        try:
            import fcntl

            fcntl.flock(fd, fcntl.LOCK_EX)
        except (ImportError, OSError):
            die("LOCK_UNAVAILABLE", "无法锁定本局，停止操作以免重复提交。")
        yield
    finally:
        os.close(fd)


def load_state(session_id: str) -> dict[str, Any]:
    p = state_path(session_id)
    if not p.exists():
        die("NO_STATE", f"没有找到这一局的状态文件：{p}。如果是新的一局，先跑 init。")
    try:
        state = json.loads(p.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        die("BAD_STATE", f"状态文件无法解析：{exc}。不要凭记忆继续，向人类说明并停下。")
        raise AssertionError("unreachable")
    # 文件名是清洗过的安全名（':' 也会被换掉），所以两个长得像的会话理论上能撞进
    # 同一个文件。这条自检几乎不花钱，却能把「我操作的是不是这一局」变成硬事实。
    got = str(state.get("session_id") or "")
    if got != session_id:
        die(
            "STATE_SESSION_MISMATCH",
            f"这个状态文件属于另一局（{got}），不是你要的 {session_id}。"
            "不要继续，先确认 --session 传对了。",
        )
    return state


def save_state(state: dict[str, Any]) -> None:
    p = state_path(state["session_id"])
    fd, tmp = tempfile.mkstemp(dir=str(p.parent), prefix=".state-", suffix=".json")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump(state, fh, ensure_ascii=False, indent=2)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp, p)
    except BaseException:
        if os.path.exists(tmp):
            os.unlink(tmp)
        raise


# 本次进程操作的是哪一局。emit / die 都会把它带出去：认错局这件事必须在群里看得见，
# 而不是等到主持人念出上一局的答案才被发现。
CURRENT_SESSION: str | None = None


def die(code: str, message: str, **extra: Any) -> None:
    payload: dict[str, Any] = {"ok": False, "error": code}
    if CURRENT_SESSION:
        payload["session"] = CURRENT_SESSION
    payload.update({"message": message, **extra})
    json.dump(payload, sys.stdout, ensure_ascii=False)
    sys.stdout.write("\n")
    sys.exit(2)


def emit(payload: dict[str, Any], compact: bool = False) -> None:
    """命令输出也是公开的。

    Bot 的每一次工具调用和它的输出都会被转发成群里的事件，所以一条 40 行的状态
    JSON 和一段废话一样占屏。默认输出因此尽量短，详细版只在明确要的时候给。
    """
    head: dict[str, Any] = {"ok": True}
    if CURRENT_SESSION:
        head["session"] = CURRENT_SESSION
    payload = {**head, **payload}
    json.dump(payload, sys.stdout, ensure_ascii=False, indent=None if compact else 2)
    sys.stdout.write("\n")


def ping_dispatch(ping: dict[str, Any]) -> str:
    # Old profiles persisted rendered=True before calling the assignment tool.
    return ping.get("dispatch_status", "unconfirmed" if ping.get("rendered") else "ready")


def reserve_eulogy(state: dict[str, Any]) -> None:
    """Fence concurrent renders before exposing the message to the caller."""
    state.pop("settled_run", None)
    state["pending_ping"].update(rendered=True, dispatch_status="unconfirmed", dispatch_id=uuid.uuid4().hex)
    save_state(state)


def _unconfirmed_eulogy(state: dict[str, Any]) -> dict[str, Any]:
    ping = state.get("pending_ping") or {}
    if (state["phase"] != "AWAIT_NEXT_ROUND" or state.get("terminal_run") or state.get("pending_submission")
            or state.get("current_run") or ping.get("kind") != "eulogy" or ping_dispatch(ping) != "unconfirmed"):
        die("STALE_PING", "当前没有待核实的遗言派发，未改动本局。")
    return ping


def cmd_resolve_ping(args: argparse.Namespace) -> None:
    """Local operator only. An ordinary activation cannot supply the outcome."""
    if not sys.stdin.isatty() or not sys.stderr.isatty():
        die("CONSOLE_REQUIRED", "仅供维护者在本机交互终端核实遗言派发，群消息不能确认。")
    with locked(args.session):
        state = load_state(args.session)
        ping = _unconfirmed_eulogy(state)
    # The assignment is a separate, final tool call. Never hold the game
    # lock while the operator checks its outcome, or infer failure on timeout.
    print(f"会话 {ascii(args.session)}，第 {state['round']} 轮，{ping['seat']} 号遗言。"
          "确认已派发输入 sent。仅在原激活已结束、核实未派发且无在途任务时输入 not-sent。"
          "不确定请直接回车。", file=sys.stderr, flush=True)
    try:
        outcome = input().strip()
    except EOFError:
        outcome = ""
    if outcome not in ("sent", "not-sent"):
        die("UNCONFIRMED_PING", "派发结果未核实，不重复派发。")
    with locked(args.session):
        current = load_state(args.session)
        current_ping = _unconfirmed_eulogy(current)
        if current["round"] != state["round"] or current_ping != ping:
            die("STALE_PING", "待核实的遗言已变化，未改动本局。")
        current_ping.update(dispatch_status=outcome, rendered=outcome == "sent")
        save_state(current)
    emit({"ping_dispatch": outcome})


def require_phase(state: dict[str, Any], *allowed: str) -> None:
    if state["phase"] not in allowed:
        die(
            "WRONG_PHASE",
            f"当前阶段是 {state['phase']}，这个命令只能在 {'/'.join(allowed)} 阶段用。"
            f" 下一步应该是：{NEXT_ACTION.get(state['phase'], '先跑 status')}",
        )


# --------------------------------------------------------------------------
# 座位辅助
# --------------------------------------------------------------------------

def seat_of(state: dict[str, Any], seat: int) -> dict[str, Any]:
    for s in state["seats"]:
        if s["seat"] == seat:
            return s
    die("NO_SEAT", f"没有 {seat} 号座位。")
    raise AssertionError("unreachable")


def alive_seats(state: dict[str, Any]) -> list[dict[str, Any]]:
    return [s for s in state["seats"] if s["alive"]]


def label_of(state: dict[str, Any], seat: int) -> str:
    """念稿用的称呼：名字后面永远跟着号数。

    人类玩家在副屏里投的是号码，在群里听到的却是名字——中间那次映射一直是他自己
    在做。所以事实层直接把成品给出来，主持稿里每个人第一次出现就用这个。
    """
    s = seat_of(state, seat)
    return f"{s['display']}（{s['seat']}号）"


def public_name(state: dict[str, Any], seat: int) -> str:
    """写给 Bot 看时的称呼：人类座位不能叫「你」。"""
    s = seat_of(state, seat)
    return "人类玩家" if s["kind"] == "human" else s["display"]


def current_round(state: dict[str, Any]) -> dict[str, Any]:
    return state["rounds"][-1]


def is_pk(state: dict[str, Any]) -> bool:
    return bool(state["rounds"] and current_round(state).get("pk"))


def current_stage(state: dict[str, Any]) -> dict[str, Any]:
    rnd = current_round(state)
    return rnd["pk"] if is_pk(state) else rnd


def speech_seats(state: dict[str, Any]) -> list[dict[str, Any]]:
    living = sorted(alive_seats(state), key=lambda seat: seat["seat"])
    return [seat for seat in living if seat["seat"] in current_stage(state)["order"]] if is_pk(state) else living


def require_submission(state: dict[str, Any], args: argparse.Namespace, kind: str) -> None:
    if state.get("pending_submission") or state.get("terminal_run"):
        die("STALE_ATTEMPT", "运行已结束或正在核对新提交，不能写入这份产物。")
    stage = "pk" if is_pk(state) else "regular"
    if getattr(args, "stage", "regular") != stage:
        die("WRONG_STAGE", "提交不属于当前常规/PK 阶段，请使用当前节点指令。")
    attempt = getattr(args, "attempt", None)
    expected = current_stage(state).get("renders", {}).get(kind, 1)
    if attempt != expected:
        die("STALE_ATTEMPT", "提交不属于当前运行尝试，请使用当前节点指令。")
    round_number = getattr(args, "round", None)
    if round_number != state["round"]:
        die("STALE_ROUND", "提交不属于当前轮，请使用当前节点指令。")
    if active := state.get("current_run"):
        if any(active.get(k) != v for k, v in run_scope(state, kind).items()):
            die("STALE_ATTEMPT", "本地运行与当前阶段不一致，停止写入。")


def run_scope(state: dict[str, Any], kind: str) -> dict[str, Any]:
    return {
        "round": state["round"], "stage": "pk" if is_pk(state) else "regular",
        "kind": kind, "attempt": current_stage(state)["renders"][kind],
    }


def submission_scope(state: dict[str, Any], kind: str) -> str:
    stage = "pk" if is_pk(state) else "regular"
    attempt = current_stage(state).get("renders", {}).get(kind, 1)
    return f"--round {state['round']} --stage {stage} --attempt {attempt}"


def actor_id_for(seat: dict[str, Any], state: dict[str, Any]) -> str:
    return state["human_actor_id"] if seat["kind"] == "human" else seat["bot_uuid"]
