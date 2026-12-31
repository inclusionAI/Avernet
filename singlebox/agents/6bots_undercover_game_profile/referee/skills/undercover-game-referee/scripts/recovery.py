"""Durable phase submissions and bounded recovery; all BCS facts are read via CLI.

The API object supplies the referee's existing state/CLI operations. No token,
artifact or raw server error is included in the safe status projection.
"""
from contextlib import contextmanager
import fcntl
import os
import shlex
import uuid

MAX_RETRIES = 2
FAILURE_REASONS = ("node_failed", "human_timeout", "startup_failed", "publication_failed")
RUNNING = {"SPEAK_RUNNING": "speak", "PK_SPEAK_RUNNING": "speak",
           "VOTE_RUNNING": "vote", "PK_VOTE_RUNNING": "vote"}


def scope(state, kind):
    pk = state["phase"].startswith(("PK_", "AWAIT_PK_"))
    if state["phase"] == "FINISHED" or (state["phase"] == "AWAIT_NEXT_ROUND" and kind == "vote"):
        # Neither phase distinguishes whether the tallied ballot was PK.
        pk = bool(state["rounds"] and state["rounds"][-1].get("pk"))
    return f"{state['round']}:{'pk' if pk else 'regular'}:{kind}"


def matches_submission(current, run):
    correlation = current.get("correlation")
    nonce = correlation.get("nonce") if isinstance(correlation, dict) else None
    return isinstance(nonce, str) and bool(nonce) and run.get("client_reference") == nonce


def receipt_run_id(result: dict, session: str) -> str | None:
    """Accept legacy receipt shapes only when all supplied identities agree."""
    run = result.get("run", {})
    nodes = result.get("nodes", [])
    if not isinstance(run, dict) or not isinstance(nodes, list):
        return None
    found = None
    for item in (result, run, *nodes):
        if not isinstance(item, dict) or item.get("session_id", session) != session:
            return None
        if "run_id" not in item:
            continue
        candidate = item["run_id"]
        if not isinstance(candidate, str) or not candidate or candidate.strip() != candidate:
            return None
        if found is not None and candidate != found:
            return None
        found = candidate
    return found


def safe_status(state):
    saved = state.get("recovery", {})
    current = saved.get("current")
    return {"current_submission": current,
            "retry_limit": MAX_RETRIES,
            "retries": saved.get("retries", {}),
            "processed_failure_run_ids": sorted(saved.get("processed", {})),
            "stopped": saved.get("stopped")}


def guidance(session, decision):
    """One authoritative instruction for both ordinary and result wakeups."""
    action = decision["action"]
    if action in ("retry-speak", "retry-vote", "open-vote"):
        command = "open-round" if action == "retry-speak" else "open-vote"
        retry = " --retry" if action.startswith("retry-") else ""
        invocation = (f"uc {command} --session {shlex.quote(session)}{retry}"
                      f" --failed-run {shlex.quote(decision['failed_run_id'])}")
        return {"command": invocation, "next_action": f"最后调用 {invocation}；提交成功后按返回说明结束激活。"}
    if action in ("stopped", "exhausted", "uncertain"):
        return {"next_action": decision["message"]}
    if action in ("duplicate", "stale"):
        return {"next_action": "该结果已处理或不属于当前阶段；不重开，不重复提交。"}
    return {}


class Recovery:
    def __init__(self, api):
        self.api = api

    @contextmanager
    def serial(self, session):
        # This separate lock serializes full open/reconcile operations, including
        # network uncertainty. State writes still use the existing state lock.
        fd = os.open(str(self.api.state_path(session).with_suffix('.submission.lock')), os.O_CREAT | os.O_RDWR, 0o600)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX)
            yield
        finally:
            os.close(fd)

    def facts(self, state, run_id):
        code, out, _ = self.api.bcs_cli("--json", "collaborate", "query", "--run", run_id, "--result")
        view = self.api.last_json(out)
        run = view or {}
        if code or "status" not in run or run.get("run_id") != run_id or run.get("session_id") != state["session_id"] \
                or run.get("group_id") != state["group_id"] or run.get("created_by") != state["referee_uuid"]:
            self.api.die("RUN_FACTS_UNAVAILABLE", "无法核实本局主持人提交的运行，停止恢复；请维护者核对服务端事实。")
        # A terminal status lookup can also refer to an older Run. Only the
        # current ballot is bound to this submission's client reference.
        if state["phase"] == "FINISHED":
            current = state.get("recovery", {}).get("current") or {}
            if current.get("run_id") == run_id:
                if not matches_submission(current, run):
                    self.api.die("SUBMISSION_UNCERTAIN", "无法核对终局投票的提交标识，停止发布和揭晓。")
                if run["status"] not in ("failed", "aborted") and run.get("terminal_result") is not None:
                    self.api.die("RUN_RESULT_UNAVAILABLE", "投票状态与终态摘要不一致，停止发布和揭晓。")
        return run, run.get("terminal_result")

    def terminal_reason(self, run, terminal):
        if (not isinstance(terminal, dict) or terminal.get("run_id") != run["run_id"]
                or terminal.get("status") != run["status"] or "reason_category" not in terminal
                or type(terminal.get("schema_version")) is not int or terminal["schema_version"] != 1):
            self.api.die("RUN_RESULT_UNAVAILABLE", "服务端缺少可信终态摘要，停止自动恢复。")
        reason = terminal["reason_category"]
        if reason not in (*FAILURE_REASONS, "user_aborted", None):
            self.api.die("RUN_RESULT_UNAVAILABLE", "未知终态原因，停止自动恢复。")
        return reason

    def final_vote(self, state):
        current = state["recovery"].get("current")
        if (not isinstance(current, dict) or current.get("state") != "submitted"
                or not isinstance(current.get("run_id"), str) or not current["run_id"]
                or current.get("kind") != "vote" or current.get("scope") != scope(state, "vote")
                or type(current.get("attempt")) is not int
                or current["attempt"] != self.api.current_stage(state).get("renders", {}).get("vote")):
            self.api.die("SUBMISSION_UNCERTAIN", "无法确认终局投票运行，不发布或揭晓。")
        return current

    def require_reveal(self, state):
        """Called under the state lock. A local win can precede cancellation of the tally."""
        if "recovery" not in state:  # Legacy games and offline renders have no BCS submission.
            return
        saved = state["recovery"]
        if saved.get("stopped"):
            self.api.die("RECOVERY_STOPPED", "本局已停止，不发布或揭晓终局结果。")
        current = self.final_vote(state)
        run, terminal = self.facts(state, current["run_id"])
        # The tally normally reveals while still running.
        if run["status"] in ("running", "completed") and terminal is None:
            return
        if run["status"] in ("aborted", "failed"):
            reason = self.terminal_reason(run, terminal)
            if run["status"] == "aborted" or reason == "user_aborted" or reason is None:
                saved["stopped"] = {"run_id": current["run_id"], "reason": reason or "scope_invalid"}
                self.api.save_state(state)
                self.api.die("RECOVERY_STOPPED", "终局投票运行已中止或范围失效，不发布或揭晓。")
            # A staged file may need reconciliation after the tally node failed.
            if state.get("public_result"):
                return
        self.api.die("RUN_RESULT_UNAVAILABLE", "无法核实终局投票状态，不发布或揭晓。")

    def check(self, session, failed_run, *, read_only=False, ordinary=False):
        state = self.api.load_state(session)
        recovery = state.get("recovery", {})
        current = recovery.get("current")
        run_id = failed_run or (current or {}).get("run_id")
        if not run_id:
            self.api.die("SUBMISSION_UNCERTAIN", "没有可核验的运行 ID，不能盲目重开。请维护者核对服务端运行。")
        run, terminal = self.facts(state, run_id)
        def stop(action, code, message, **extra):
            if not read_only:
                self.api.die(code, message, **extra)
            return {"action": action, "code": code, "message": message,
                    "failed_run_id": run_id, "phase": state["phase"], **extra}
        # A lost submission response can only be reconciled against the nonce
        # persisted before sending and echoed in the server's original input.
        if current and current.get("state") == "uncertain":
            if not matches_submission(current, run):
                self.api.die("SUBMISSION_UNCERTAIN", "运行不匹配未确认提交，停止；不能再次盲目提交。")
            if read_only:
                current.update(run_id=run_id, state="submitted")
            else:
                with self.api.locked(session):
                    state = self.api.load_state(session)
                    current = state["recovery"]["current"]
                    current.update(run_id=run_id, state="submitted")
                    self.api.save_state(state)
            recovery = state["recovery"]
        if run_id in recovery.get("processed", {}):
            return {"action": "duplicate", "failed_run_id": run_id, "phase": state["phase"]}
        if not current or current.get("run_id") != run_id:
            return {"action": "stale", "failed_run_id": run_id, "phase": state["phase"]}
        if state["phase"] == "FINISHED":
            self.final_vote(state)
        if run["status"] not in ("failed", "aborted"):
            if read_only and run["status"] in ("pending", "running", "completed"):
                return {"action": "wait" if run["status"] != "completed" else "follow-status",
                        "run_id": run_id, "phase": state["phase"]}
            self.api.die("RUN_NOT_TERMINAL", "该运行仍未失败或中止，不能重开；继续等待。")
        reason = self.terminal_reason(run, terminal)
        if run["status"] == "aborted" or reason == "user_aborted" or reason is None:
            if not read_only:
                with self.api.locked(session):
                    state = self.api.load_state(session)
                    state["recovery"]["stopped"] = {"run_id": run_id, "reason": reason or "scope_invalid"}
                    self.api.save_state(state)
            message = "运行已中止或范围失效，不自动重开。"
            if state["phase"] == "FINISHED":
                message = "终局投票已中止或范围失效，不发布、不揭晓、不关闭会话。"
            return stop("stopped", "RECOVERY_STOPPED", message)
        phase = state["phase"]
        current_scope = scope(state, current["kind"])
        if current["scope"] != current_scope:
            # An ordinary status check may observe the failed run after the
            # game has already moved to a different stage. Keep the explicit
            # failed-run result stale so it cannot be replayed, while letting
            # ordinary status expose the current phase guidance. In
            # particular, a failed regular ballot must not hide the PK speech
            # prompt after the tie has been recorded.
            if ordinary:
                return None
            return {"action": "stale", "failed_run_id": run_id, "phase": phase}
        if RUNNING.get(phase) == current["kind"]:
            count = recovery.get("retries", {}).get(current["scope"], 0)
            if count >= MAX_RETRIES:
                return stop("exhausted", "RECOVERY_EXHAUSTED", "本阶段已自动重开两次，停止恢复。请维护者排障或新建会话。", retries=count)
            action = "retry-" + current["kind"]
        elif current["kind"] == "speak" and phase in ("AWAIT_VOTE_START", "AWAIT_PK_VOTE_START"):
            action = "open-vote"
        else:
            action = "follow-status"
        return {"action": action, "failed_run_id": run_id, "phase": phase}

    def verify_active_handoff(self, session, *, state=None):
        """Caller holds the serial lock. Verify the bound previous run was not cancelled."""
        state = self.api.load_state(session) if state is None else state
        if "recovery" not in state:
            return None
        saved = state["recovery"]
        if saved.get("stopped"):
            self.api.die("RECOVERY_STOPPED", "本局已停止，不再继续推进。")
        current = saved.get("current")
        if (not isinstance(current, dict) or current.get("state") != "submitted"
                or not isinstance(current.get("run_id"), str) or not current["run_id"]):
            self.api.die("SUBMISSION_UNCERTAIN", "上次提交尚未确认，不能继续推进。请维护者核对服务端运行 ID。")
        run, terminal = self.facts(state, current["run_id"])
        correlation = current.get("correlation")
        if (correlation is not None and not isinstance(correlation, dict)) or (
                isinstance(correlation, dict) and "nonce" in correlation and not matches_submission(current, run)):
            self.api.die("SUBMISSION_UNCERTAIN", "无法核对上一运行的提交标识，停止继续推进。")
        if run["status"] in ("pending", "running", "completed"):
            if terminal is not None:
                self.api.die("RUN_RESULT_UNAVAILABLE", "运行状态与终态摘要不一致，停止继续推进。")
            return run["status"]
        if run["status"] in ("aborted", "failed"):
            reason = self.terminal_reason(run, terminal)
            if run["status"] == "aborted" or reason == "user_aborted" or reason is None:
                with self.api.locked(session):
                    latest = self.api.load_state(session)
                    latest.setdefault("recovery", {})["stopped"] = {
                        "run_id": current["run_id"],
                        "reason": reason or "scope_invalid",
                    }
                    self.api.save_state(latest)
                self.api.die("RECOVERY_STOPPED", "上一运行已中止或范围失效，停止继续推进。")
            return run["status"]
        self.api.die("RUN_RESULT_UNAVAILABLE", "无法核实上一运行状态，停止继续推进。")

    def require_active_handoff(self, session):
        with self.serial(session):
            return self.verify_active_handoff(session)

    def inspect(self, session, failed_run=None):
        with self.serial(session):
            state = self.api.load_state(session)
            stopped = state.get("recovery", {}).get("stopped")
            if stopped:
                message = ("本局已停止，不发布或揭晓终局结果。" if state["phase"] == "FINISHED"
                           else "本局已停止，不自动重开或继续推进。")
                run_id = stopped.get("run_id") if isinstance(stopped, dict) else None
                return {"action": "stopped", "code": "RECOVERY_STOPPED", "phase": state["phase"],
                        "failed_run_id": run_id, "message": message}
            current = state.get("recovery", {}).get("current")
            if not failed_run:
                if not current or state["phase"] == "FINISHED":
                    return None
                if current["state"] == "uncertain" and not current.get("run_id"):
                    return {"action": "uncertain", "code": "SUBMISSION_UNCERTAIN",
                            "message": "上次提交尚未确认；没有可核验运行 ID，停止，不重复提交。"}
                # Normal handoff after an already handled run needs no query.
                if current.get("run_id") in state.get("recovery", {}).get("processed", {}):
                    return None
            decision = self.check(session, failed_run, read_only=True, ordinary=not failed_run)
            # A read-only lookup can identify a cancellation, but cannot
            # persist the Run ID required to authorize a later reveal.
            if (state["phase"] == "FINISHED" and current and current.get("state") == "uncertain"
                    and decision["action"] in ("wait", "follow-status")):
                return {"action": "uncertain", "code": "SUBMISSION_UNCERTAIN", "failed_run_id": failed_run,
                        "phase": state["phase"], "message": "本地未确认终局投票提交，停止并请维护者核对。"}
            return decision

    def open(self, args, kind):
        api = self.api
        session = args.session
        failed_run = getattr(args, "failed_run", None)
        with self.serial(session):
            state = api.load_state(session)
            if state.get("recovery", {}).get("stopped"):
                api.die("RECOVERY_STOPPED", "本局自动恢复已停止，请维护者排障或新建会话。")
            current = state.get("recovery", {}).get("current")
            recovery_action = None
            if args.retry or failed_run:
                recovery_action = self.check(session, failed_run)
                if recovery_action["action"] in ("duplicate", "stale", "follow-status"):
                    api.emit({**recovery_action, "submitted": False, "next_action": "按当前 status 交接；旧结果不重开。"}, compact=True)
                    return
                expected = "retry-" + kind if args.retry else "open-" + kind
                if recovery_action["action"] != expected:
                    api.die("WRONG_RECOVERY_ACTION", "当前事实不允许这个恢复动作；先查 status，不重做已落盘阶段。")
                failed_run = recovery_action["failed_run_id"]
                state = api.load_state(session)
            elif current and current["state"] == "uncertain":
                # Query the service's permission fact, but absence of a unique
                # Run identity is never evidence that the request was not sent.
                api.bcs_cli("collaborate", "permission", "--session", session)
                api.die("SUBMISSION_UNCERTAIN", "上次提交尚未确认，不能再次提交。请维护者核对服务端运行 ID。")
            handoff_status = None
            if not args.retry and not failed_run:
                # Validate the local phase before recording an uncertain
                # submission. A wrong open-* command must leave the previous
                # recovery state untouched so the operator can correct the
                # command immediately.
                allowed = (("AWAIT_START", "AWAIT_NEXT_ROUND", "AWAIT_PK_SPEAK_START") if kind == "speak"
                           else ("AWAIT_VOTE_START", "AWAIT_PK_VOTE_START"))
                api.require_phase(state, *allowed)
                handoff_status = self.verify_active_handoff(session, state=state)
            busy = None if args.retry else api.self_lock_hint(session, "AWAIT_NEXT_ROUND" if kind == "speak" else "AWAIT_VOTE_START")
            api.require_run_slot(session, busy)
            if handoff_status in ("pending", "running"):
                self.verify_active_handoff(session)
            # prepare_* validates the latest phase under the state lock and
            # saves once, after writing the files. Stage the reservation in
            # that same snapshot so a local failure leaves the old run usable.
            def reserve(state, run_input, attempt):
                nonce = uuid.uuid4().hex
                run_input["bcs_client_reference"] = nonce
                key = scope(state, kind)
                correlation = {"nonce": nonce, "round": state["round"],
                               "stage": "pk" if state["phase"].startswith("PK_") else "regular",
                               "kind": kind, "attempt": attempt}
                saved = state.setdefault("recovery", {})
                saved["current"] = {"state": "uncertain", "run_id": None, "kind": kind,
                                    "scope": key, "attempt": attempt, "correlation": correlation}
                if failed_run:
                    saved.setdefault("processed", {})[failed_run] = nonce
                if args.retry:
                    retries = saved.setdefault("retries", {})
                    retries[key] = retries.get(key, 0) + 1

            prepare = api.prepare_speak_run if kind == "speak" else api.prepare_vote_run
            payload = prepare(session, args.retry, reserve=reserve)
            # Uncertainty is persisted before the external request. Any failure,
            # timeout, malformed response or process death leaves it in place.
            result = api.submit_run(session, payload["yaml_path"], payload["input_path"],
                                    payload["panel_params_path"], payload["panel_tab"], payload["bindings"])
            run_id = receipt_run_id(result, session)
            if run_id is None:
                api.die("SUBMISSION_UNCERTAIN", "提交响应无法确认本局唯一运行 ID，停止；先核对服务端事实，不能重复提交。")
            with api.locked(session):
                state = api.load_state(session)
                state["recovery"]["current"].update(state="submitted", run_id=run_id)
                api.save_state(state)
            api.emit({"phase": payload["phase"], "round": payload["round"], "attempt": payload["attempt"],
                      "submitted": True, **({"announcement": payload["announcement"]} if kind == "speak" else {}), "run_id": run_id,
                      "next_action": api.SUBMITTED_NEXT_ACTION if kind == "speak" else
                      "立刻结束激活。副屏显示开投提示和旧票作废说明；不追加工具调用，等待独立计票节点。"}, compact=True)
