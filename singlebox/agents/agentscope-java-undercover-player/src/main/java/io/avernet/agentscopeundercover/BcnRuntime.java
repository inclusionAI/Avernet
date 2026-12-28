package io.avernet.agentscopeundercover;

import com.fasterxml.jackson.databind.JsonNode;
import com.fasterxml.jackson.databind.ObjectMapper;
import com.fasterxml.jackson.databind.node.ArrayNode;
import com.fasterxml.jackson.databind.node.ObjectNode;

import java.util.LinkedHashMap;
import java.util.Map;
import java.util.concurrent.CompletableFuture;
import java.util.concurrent.ExecutorService;
import java.util.concurrent.Executors;
import java.util.concurrent.Future;
import java.util.concurrent.ScheduledExecutorService;
import java.util.concurrent.ScheduledFuture;
import java.util.concurrent.TimeUnit;

/** BCN V3 delivery adapter; it owns transport state, not game policy. */
public final class BcnRuntime implements AutoCloseable {
    @FunctionalInterface
    public interface FrameSender {
        void send(ObjectNode frame);
    }

    private static final ObjectMapper JSON = new ObjectMapper();
    private static final int MAX_RUNS = 1024;
    private static final int MAX_PRIVATE_SESSIONS = 1024;

    private final UndercoverPlayer brain;
    private final FrameSender sender;
    private final int maxTimeoutSeconds;
    private final ExecutorService workers = Executors.newCachedThreadPool(runnable -> {
        Thread thread = new Thread(runnable, "agentscope-player-run");
        thread.setDaemon(true);
        return thread;
    });
    private final ScheduledExecutorService timers = Executors.newSingleThreadScheduledExecutor(runnable -> {
        Thread thread = new Thread(runnable, "agentscope-player-timeout");
        thread.setDaemon(true);
        return thread;
    });
    private final Map<String, Run> runs = new LinkedHashMap<>();
    private final Map<String, PrivateSeat> privateSeats;
    private boolean closed;

    public BcnRuntime(UndercoverPlayer brain, FrameSender sender, int maxTimeoutSeconds) {
        this(brain, sender, maxTimeoutSeconds, new LinkedHashMap<>(16, 0.75f, true));
    }

    public BcnRuntime(UndercoverPlayer brain, FrameSender sender, int maxTimeoutSeconds,
                      Map<String, PrivateSeat> privateSeats) {
        this.brain = brain;
        this.sender = sender;
        this.maxTimeoutSeconds = maxTimeoutSeconds;
        this.privateSeats = privateSeats;
    }

    public void dispatch(JsonNode incoming) {
        if (!incoming.isObject() || !incoming.path("type").asText().equals("req")) return;
        String requestId = incoming.path("id").asText("");
        String method = incoming.path("method").asText("");
        JsonNode paramsNode = incoming.path("params");
        if (requestId.isBlank() || !paramsNode.isObject()) {
            error(requestId, "invalid_request", "Invalid request frame");
            return;
        }
        ObjectNode params = (ObjectNode) paramsNode;
        try {
            switch (method) {
                case "chat.send" -> start(requestId, params);
                case "chat.inject" -> {
                    session(params);
                    response(requestId, JSON.createObjectNode());
                }
                case "chat.abort" -> abort(requestId, params);
                case "chat.history" -> history(requestId, params);
                default -> error(requestId, "unknown_method", "Unsupported player method");
            }
        } catch (IllegalArgumentException | ClassCastException exception) {
            error(requestId, "invalid_request", "Invalid or unsupported player task");
        }
    }

    private void start(String requestId, ObjectNode params) {
        String session = session(params);
        Run run;
        PlayerTask task;
        synchronized (this) {
            if (closed) {
                error(requestId, "unavailable", "Player runtime is closed");
                return;
            }
            Run existing = runs.get(requestId);
            if (existing != null) {
                if (!existing.session.equals(session)) {
                    error(requestId, "invalid_request", "Delivery id belongs to another session");
                } else {
                    response(requestId, JSON.createObjectNode().put("run_id", requestId));
                }
                return;
            }
            evictCompletedRuns();
            if (runs.size() >= MAX_RUNS) {
                error(requestId, "unavailable", "Too many active player tasks");
                return;
            }
            PrivateSeat previous = privateSeats.get(session);
            task = TaskParser.parse(TaskParser.textContent(params.path("message")),
                    previous == null ? null : new PlayerTask(PlayerTask.Kind.SPEECH, "",
                            "", "", "", previous.seat(), previous.word(), 25,
                            java.util.List.of(), true));
            if (!task.word().isEmpty()) {
                if (!privateSeats.containsKey(session) && privateSeats.size() >= MAX_PRIVATE_SESSIONS) {
                    evictOldestInactivePrivateSeat();
                }
                if (!privateSeats.containsKey(session) && privateSeats.size() >= MAX_PRIVATE_SESSIONS) {
                    error(requestId, "unavailable", "Private session capacity reached");
                    return;
                }
                privateSeats.put(session, new PrivateSeat(task.seat(), task.word()));
            }
            run = new Run(session);
            runs.put(requestId, run);
            response(requestId, JSON.createObjectNode().put("run_id", requestId));
            int deadline = deadlineSeconds(params.path("timeout_ms"), maxTimeoutSeconds);
            run.timeout = timers.schedule(() -> timeout(requestId, run), deadline, TimeUnit.SECONDS);
            run.future = workers.submit(() -> execute(requestId, run, task));
        }
    }

    private void execute(String runId, Run run, PlayerTask task) {
        try {
            String answer = brain.answer(runId, task);
            terminal(runId, run, "final", JSON.createObjectNode()
                    .put("content", answer)
                    .put("stopReason", "complete"));
        } catch (RuntimeException exception) {
            terminal(runId, run, "error", JSON.createObjectNode()
                    .put("errorCode", "PLAYER_EXECUTION_FAILED")
                    .put("errorMessage", "Player model execution or output validation failed"));
        }
    }

    private void abort(String requestId, ObjectNode params) {
        String runId = params.path("run_id").asText("");
        String session = params.path("session_key").asText("");
        Run run;
        Future<?> work;
        synchronized (this) {
            run = runs.get(runId);
            if (run == null) {
                error(requestId, "not_found", "Unknown player run");
                return;
            }
            if (!run.session.equals(session)) {
                error(requestId, "invalid_request", "Run does not belong to session");
                return;
            }
            if (run.terminal) {
                response(requestId, JSON.createObjectNode()
                        .put("aborted", true).set("aborted_run_ids", JSON.createArrayNode()));
                return;
            }
            run.aborted = true;
            terminalLocked(runId, run, "aborted", JSON.createObjectNode().put("stopReason", "aborted"));
            work = run.future;
        }
        brain.cancel(runId);
        if (work != null) work.cancel(true);
        ArrayNode aborted = JSON.createArrayNode().add(runId);
        response(requestId, JSON.createObjectNode().put("aborted", true).set("aborted_run_ids", aborted));
    }

    private void timeout(String runId, Run run) {
        synchronized (this) {
            if (run.terminal || closed) return;
            run.aborted = true;
            ObjectNode fields = JSON.createObjectNode().put("errorCode", "PLAYER_TIMEOUT")
                    .put("errorMessage", "Player task exceeded its execution deadline");
            terminalLocked(runId, run, "error", fields);
        }
        brain.cancel(runId);
        if (run.future != null) run.future.cancel(true);
    }

    private void terminal(String runId, Run run, String state, ObjectNode fields) {
        synchronized (this) {
            if (closed || run.terminal || run.aborted) return;
            terminalLocked(runId, run, state, fields);
        }
    }

    private void terminalLocked(String runId, Run run, String state, ObjectNode fields) {
        if (run.terminal || closed) return;
        run.terminal = true;
        if (run.timeout != null) run.timeout.cancel(false);
        run.sequence++;
        ObjectNode payload = JSON.createObjectNode()
                .put("runId", runId)
                .put("sessionId", run.session)
                .put("seq", run.sequence)
                .put("ts", System.currentTimeMillis())
                .put("state", state);
        fields.fields().forEachRemaining(entry -> payload.set(entry.getKey(), entry.getValue()));
        ObjectNode frame = JSON.createObjectNode().put("type", "event").put("event", "chat");
        frame.set("payload", payload);
        frame.put("seq", run.sequence);
        sender.send(frame);
    }

    private void history(String requestId, ObjectNode params) {
        String key = params.path("session_key").asText("");
        if (key.isBlank()) throw new IllegalArgumentException("Missing session key");
        response(requestId, JSON.createObjectNode()
                .put("session_key", key).set("messages", JSON.createArrayNode()));
    }

    private static String session(ObjectNode params) {
        String key = params.path("session_key").asText("");
        String session = params.path("bcs_session_id").asText("");
        if (key.isBlank() || !key.equals(session)) {
            throw new IllegalArgumentException("BCN V3 requires matching canonical session identifiers");
        }
        return session;
    }

    private static int deadlineSeconds(JsonNode timeoutMs, int configuredMaximum) {
        if (!timeoutMs.isNumber() || timeoutMs.asLong() < 1) return configuredMaximum;
        return (int) Math.max(1, Math.min(configuredMaximum, (timeoutMs.asLong() + 999) / 1000));
    }

    private void evictCompletedRuns() {
        runs.entrySet().removeIf(entry -> entry.getValue().terminal
                && runs.size() >= MAX_RUNS - 1);
    }

    private void evictOldestInactivePrivateSeat() {
        String removable = privateSeats.keySet().stream()
                .filter(session -> runs.values().stream()
                        .noneMatch(run -> run.session.equals(session) && !run.terminal))
                .findFirst().orElse(null);
        if (removable != null) privateSeats.remove(removable);
    }

    private void response(String requestId, ObjectNode payload) {
        ObjectNode frame = JSON.createObjectNode().put("type", "res").put("id", requestId).put("ok", true);
        frame.set("payload", payload);
        sender.send(frame);
    }

    private void error(String requestId, String code, String message) {
        ObjectNode error = JSON.createObjectNode().put("code", code).put("message", message)
                .put("retryable", false).putNull("retry_after_ms");
        ObjectNode frame = JSON.createObjectNode().put("type", "res").put("id", requestId).put("ok", false);
        frame.set("error", error);
        sender.send(frame);
    }

    @Override
    public void close() {
        synchronized (this) {
            if (closed) return;
            closed = true;
            runs.forEach((runId, run) -> {
                if (!run.terminal) {
                    run.aborted = true;
                    if (run.timeout != null) run.timeout.cancel(false);
                    brain.cancel(runId);
                    if (run.future != null) run.future.cancel(true);
                }
            });
        }
        workers.shutdownNow();
        timers.shutdownNow();
    }

    private static final class Run {
        private final String session;
        private Future<?> future;
        private ScheduledFuture<?> timeout;
        private boolean terminal;
        private boolean aborted;
        private int sequence;

        private Run(String session) {
            this.session = session;
        }
    }

}
