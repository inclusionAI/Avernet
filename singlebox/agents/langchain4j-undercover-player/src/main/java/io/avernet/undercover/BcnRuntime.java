package io.avernet.undercover;

import com.fasterxml.jackson.databind.JsonNode;
import com.fasterxml.jackson.databind.node.JsonNodeFactory;
import com.fasterxml.jackson.databind.node.ObjectNode;

import java.util.LinkedHashMap;
import java.util.Map;
import java.util.concurrent.*;
import java.util.function.Consumer;
import java.util.function.Function;

/** One socket owns its runs. State transitions and outbound frames are serialized. */
final class BcnRuntime implements AutoCloseable {
    private static final int CAPACITY = 512;
    private static final int MAX_ACTIVE = 4;
    private final Map<String, Run> runs = new LinkedHashMap<>();
    private final Map<String, String> words = new LinkedHashMap<>();
    private final Function<NodeTask, String> answer;
    private final Consumer<ObjectNode> send;
    private final ThreadPoolExecutor workers = new ThreadPoolExecutor(MAX_ACTIVE, MAX_ACTIVE,
            0, TimeUnit.SECONDS, new ArrayBlockingQueue<>(MAX_ACTIVE));
    private final ScheduledThreadPoolExecutor timer = new ScheduledThreadPoolExecutor(1);
    private boolean closed;

    private static final class Run {
        final String id;
        final String session;
        final long deadline;
        Future<?> work;
        Future<?> timeout;
        boolean done;

        Run(String id, String session, long millis) {
            this.id = id;
            this.session = session;
            this.deadline = System.nanoTime() + TimeUnit.MILLISECONDS.toNanos(millis);
        }
    }

    BcnRuntime(Function<NodeTask, String> answer, Consumer<ObjectNode> send) {
        this.answer = answer;
        this.send = send;
        timer.setRemoveOnCancelPolicy(true);
    }

    static ObjectNode object() {
        return JsonNodeFactory.instance.objectNode();
    }

    private static String required(JsonNode node, String field) {
        String value = node.path(field).textValue();
        if (value == null || value.isBlank()) {
            throw new IllegalArgumentException("Missing field");
        }
        return value;
    }

    private void respond(String id, ObjectNode payload) {
        send.accept(object().put("type", "res").put("id", id).put("ok", true).set("payload", payload));
    }

    private void reject(String id, String code) {
        send.accept(object().put("type", "res").put("id", id).put("ok", false)
                .set("error", object().put("code", code).put("message", "Player request rejected")
                        .put("retryable", false)));
    }

    synchronized void receive(JsonNode frame) {
        if (closed || !"req".equals(frame.path("type").asText())) {
            return;
        }
        String id = required(frame, "id");
        JsonNode params = frame.path("params");
        try {
            String session = required(params, "session_key");
            switch (required(frame, "method")) {
                case "chat.send", "chat.inject" -> {
                    if (!session.equals(required(params, "bcs_session_id"))) {
                        throw new IllegalArgumentException("Session mismatch");
                    }
                    if ("chat.inject".equals(frame.path("method").asText())) {
                        respond(id, object());
                    } else {
                        start(id, session, params);
                    }
                }
                case "chat.history" -> {
                    var empty = object().put("session_key", session);
                    empty.putArray("messages");
                    respond(id, empty);
                }
                case "chat.abort" -> abort(id, session, required(params, "run_id"));
                default -> reject(id, "unknown_method");
            }
        } catch (IllegalArgumentException badRequest) {
            reject(id, "invalid_request");
        }
    }

    private void start(String id, String session, JsonNode params) {
        Run existing = runs.get(id);
        if (existing != null) {
            if (!existing.session.equals(session)) {
                reject(id, "invalid_request");
            } else {
                respond(id, object().put("run_id", id));
            }
            return;
        }
        if (runs.values().stream().filter(r -> !r.done).count() >= MAX_ACTIVE) {
            reject(id, "unavailable");
            return;
        }
        long millis = Math.min(60_000, params.path("timeout_ms").asLong(60_000));
        if (millis <= 0) {
            reject(id, "invalid_request");
            return;
        }
        var task = NodeTask.decode(params.path("message").path("content"), words.get(session));
        if (runs.size() >= CAPACITY) {
            runs.values().stream().filter(r -> r.done).findFirst().ifPresent(r -> runs.remove(r.id));
        }
        var run = new Run(id, session, millis);
        try {
            run.work = workers.submit(() -> execute(run, task));
        } catch (RejectedExecutionException full) {
            reject(id, "unavailable");
            return;
        }
        runs.put(id, run);
        String seatWord = task.secret();
        if (seatWord != null) {
            words.put(session, seatWord);
            if (words.size() > CAPACITY) {
                words.remove(words.keySet().iterator().next());
            }
        }
        respond(id, object().put("run_id", id));
        long remaining = Math.max(0L, run.deadline - System.nanoTime());
        run.timeout = timer.schedule(() -> finish(run, "error", null), remaining, TimeUnit.NANOSECONDS);
    }

    private void execute(Run run, NodeTask task) {
        String result;
        try {
            result = answer.apply(task);
        } catch (RuntimeException failed) {
            // Model errors can contain prompt text or credentials.
            finish(run, "error", null);
            return;
        }
        finish(run, "final", result);
    }

    private void abort(String id, String session, String target) {
        Run run = runs.get(target);
        if (run == null) {
            reject(id, "not_found");
        } else if (!run.session.equals(session)) {
            reject(id, "invalid_request");
        } else {
            var payload = object().put("aborted", true);
            var ids = payload.putArray("aborted_run_ids");
            if (!run.done) {
                finish(run, "aborted", null);
                ids.add(target);
            }
            respond(id, payload);
        }
    }

    private synchronized void finish(Run run, String state, String content) {
        if (closed || run.done) {
            return;
        }
        run.done = true;
        run.timeout.cancel(false);
        if ("final".equals(state) && System.nanoTime() - run.deadline >= 0) {
            state = "error";
        }
        var payload = object().put("runId", run.id).put("sessionId", run.session)
                .put("seq", 1).put("ts", System.currentTimeMillis()).put("state", state);
        if ("final".equals(state)) {
            payload.put("content", content).put("stopReason", "complete");
        } else {
            run.work.cancel(true);
            workers.purge();
            if ("aborted".equals(state)) {
                payload.put("stopReason", "aborted");
            } else {
                payload.put("errorCode", "PLAYER_EXECUTION_FAILED")
                        .put("errorMessage", "Model timeout or invalid response");
            }
        }
        send.accept(object().put("type", "event").put("event", "chat").put("seq", 1)
                .set("payload", payload));
    }

    @Override
    public synchronized void close() {
        closed = true;
        timer.shutdownNow();
        workers.shutdownNow();
        words.clear();
        runs.clear();
    }
}
