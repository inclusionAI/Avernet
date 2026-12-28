package io.avernet.undercover.player.run;

import java.util.concurrent.ConcurrentHashMap;
import java.util.concurrent.ConcurrentLinkedQueue;
import org.springframework.stereotype.Component;

@Component
public class RunRegistry {

    private static final int MAX_TOMBSTONES = 1_024;

    private final Object stateLock = new Object();
    private final ConcurrentHashMap<String, PlayerRun> activeRuns = new ConcurrentHashMap<>();
    private final ConcurrentHashMap<String, String> terminalSessions = new ConcurrentHashMap<>();
    private final ConcurrentLinkedQueue<String> tombstoneOrder = new ConcurrentLinkedQueue<>();

    // 注册一个新的运行：无活跃任务时创建并返回 CREATED；同 Session 重复时返回已有任务和 DUPLICATE；跨 Session 冲突时返回空任务和 CONFLICT。
    public RunRegistration register(String runId, String sessionKey, String sessionId) {
        PlayerRun candidate = new PlayerRun(runId, sessionKey, sessionId);
        synchronized (stateLock) {
            PlayerRun existing = activeRuns.get(runId);
            if (existing == null) {
                activeRuns.put(runId, candidate);
                return new RunRegistration(candidate, RegistrationStatus.CREATED);
            }
            if (existing.sessionKey().equals(sessionKey)) {
                return new RunRegistration(existing, RegistrationStatus.DUPLICATE);
            }
            return new RunRegistration(null, RegistrationStatus.CONFLICT);
        }
    }

    // 尝试将运行标记为终端状态，并从活动列表中移除。如果成功，则返回true；否则返回false。
    public boolean claimTerminal(PlayerRun run) {
        synchronized (stateLock) {
            return claimTerminalLocked(run);
        }
    }

    private boolean claimTerminalLocked(PlayerRun run) {
        if (activeRuns.get(run.runId()) != run) {
            return false;
        }
        if (!run.claimTerminal()) {
            return false;
        }
        // Tombstone first so abort() never observes neither an active run nor a terminal record.
        rememberTerminal(run.runId(), run.sessionKey());
        activeRuns.remove(run.runId(), run);
        return true;
    }

    // 尝试中止一个运行。返回中断结果类
    public AbortOutcome abort(String runId, String sessionKey) {
        synchronized (stateLock) {
            PlayerRun active = activeRuns.get(runId);
            // 活跃任务中存在 run
            if (active != null) {
                // sessionKey 不匹配，返回 SCOPE_MISMATCH
                if (!active.sessionKey().equals(sessionKey)) {
                    return new AbortOutcome(AbortStatus.SCOPE_MISMATCH, null);
                }
                // 获取终端状态，判断是否可以修改
                if (claimTerminalLocked(active)) {
                    return new AbortOutcome(AbortStatus.ABORTED, active);
                }
                // 已处于终端状态，返回 ALREADY_TERMINAL
                return new AbortOutcome(AbortStatus.ALREADY_TERMINAL, active);
            }

            // 活跃任务中不存在 run，换到墓碑任务中寻找
            String terminalSession = terminalSessions.get(runId);
            if (terminalSession == null) {
                return new AbortOutcome(AbortStatus.NOT_FOUND, null);
            }
            if (!terminalSession.equals(sessionKey)) {
                return new AbortOutcome(AbortStatus.SCOPE_MISMATCH, null);
            }
            return new AbortOutcome(AbortStatus.ALREADY_TERMINAL, null);
        }
    }

    // 记录终端会话，以便在后续的abort操作中验证。
    private void rememberTerminal(String runId, String sessionKey) {
        String previous = terminalSessions.put(runId, sessionKey);
        if (previous == null) {
            tombstoneOrder.add(runId);
        }
        while (terminalSessions.size() > MAX_TOMBSTONES) {
            String oldest = tombstoneOrder.poll();
            if (oldest == null) {
                break;
            }
            terminalSessions.remove(oldest);
        }
    }

    public record RunRegistration(PlayerRun run, RegistrationStatus status) {
    }

    public enum RegistrationStatus {
        CREATED,
        DUPLICATE,
        CONFLICT
    }

    public record AbortOutcome(AbortStatus status, PlayerRun run) {
    }

    public enum AbortStatus {
        ABORTED,
        ALREADY_TERMINAL,
        NOT_FOUND,
        SCOPE_MISMATCH
    }
}
