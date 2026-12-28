package io.avernet.agentscopeundercover;

import com.fasterxml.jackson.databind.JsonNode;
import com.fasterxml.jackson.databind.ObjectMapper;
import com.fasterxml.jackson.databind.node.ObjectNode;
import org.junit.jupiter.api.Test;

import java.util.List;
import java.util.LinkedHashMap;
import java.util.Map;
import java.util.concurrent.CopyOnWriteArrayList;
import java.util.concurrent.CountDownLatch;
import java.util.concurrent.TimeUnit;
import java.util.concurrent.atomic.AtomicInteger;

import static org.junit.jupiter.api.Assertions.*;

class BcnRuntimeTest {
    private static final ObjectMapper JSON = new ObjectMapper();
    private static final String SESSION = "grp-test:channel_webui_12345678";

    @Test
    void abortCancelsOnlyTheMatchingRunAndSuppressesLateResult() throws Exception {
        CopyOnWriteArrayList<ObjectNode> sent = new CopyOnWriteArrayList<>();
        CountDownLatch started = new CountDownLatch(1);
        AtomicInteger calls = new AtomicInteger();
        UndercoverPlayer player = new UndercoverPlayer() {
            @Override
            public String answer(String runId, PlayerTask task) {
                calls.incrementAndGet();
                started.countDown();
                try {
                    new CountDownLatch(1).await();
                    return "迟到的答案";
                } catch (InterruptedException error) {
                    Thread.currentThread().interrupt();
                    throw new IllegalStateException("cancelled", error);
                }
            }

            @Override
            public void cancel(String runId) {}

            @Override
            public void close() {}
        };
        try (BcnRuntime runtime = new BcnRuntime(player, sent::add, 10)) {
            runtime.dispatch(send("delivery-1", speechTask()));
            assertTrue(started.await(2, TimeUnit.SECONDS));
            runtime.dispatch(abort("abort-1", "delivery-1"));
            await(() -> sent.stream().anyMatch(frame -> frame.path("event").asText().equals("chat")
                    && frame.path("payload").path("state").asText().equals("aborted")));
            Thread.sleep(80);

            assertEquals(1, calls.get());
            assertEquals(1, sent.stream().filter(frame -> frame.path("event").asText().equals("chat")).count());
            assertTrue(sent.stream().anyMatch(frame -> frame.path("id").asText().equals("abort-1")
                    && frame.path("payload").path("aborted_run_ids").get(0).asText().equals("delivery-1")));
        }
    }

    @Test
    void duplicateDeliveryIsAcknowledgedButExecutedOnce() throws Exception {
        CopyOnWriteArrayList<ObjectNode> sent = new CopyOnWriteArrayList<>();
        AtomicInteger calls = new AtomicInteger();
        UndercoverPlayer player = new UndercoverPlayer() {
            @Override
            public String answer(String runId, PlayerTask task) {
                calls.incrementAndGet();
                return PlayerRules.READY_TEXT;
            }

            @Override
            public void cancel(String runId) {}

            @Override
            public void close() {}
        };
        try (BcnRuntime runtime = new BcnRuntime(player, sent::add, 10)) {
            runtime.dispatch(send("ready-1", "[State Machine Task]\nnode_id: vote_start\n\n"
                    + "[Input]\n{}\n\n[Upstream Outputs]\n\n[Instruction]\nready"));
            runtime.dispatch(send("ready-1", "[State Machine Task]\nnode_id: vote_start\n\n"
                    + "[Input]\n{}\n\n[Upstream Outputs]\n\n[Instruction]\nready"));
            await(() -> sent.stream().anyMatch(frame -> frame.path("payload").path("state").asText().equals("final")));

            assertEquals(1, calls.get());
            assertEquals(2, sent.stream().filter(frame -> frame.path("id").asText().equals("ready-1")).count());
            assertEquals(1, sent.stream().filter(frame -> frame.path("event").asText().equals("chat")).count());

            List<ObjectNode> frames = List.copyOf(sent);
            ObjectNode ack = frames.get(0);
            assertEquals("res", ack.path("type").asText());
            assertEquals("ready-1", ack.path("id").asText());
            assertTrue(ack.path("ok").asBoolean());
            assertEquals("ready-1", ack.path("payload").path("run_id").asText());
            ObjectNode finalEvent = frames.stream()
                    .filter(frame -> frame.path("payload").path("state").asText().equals("final"))
                    .findFirst().orElseThrow();
            assertEquals("ready-1", finalEvent.path("payload").path("runId").asText());
            assertTrue(frames.indexOf(ack) < frames.indexOf(finalEvent),
                    "The initial ACK must precede final even when the player returns immediately");
        }
    }

    @Test
    void rejectsMismatchedCanonicalSessionIdentifiers() {
        CopyOnWriteArrayList<ObjectNode> sent = new CopyOnWriteArrayList<>();
        UndercoverPlayer player = new NoopPlayer();
        try (BcnRuntime runtime = new BcnRuntime(player, sent::add, 10)) {
            ObjectNode frame = send("bad-session", "anything");
            frame.with("params").put("bcs_session_id", "different-session");
            runtime.dispatch(frame);
            assertEquals("invalid_request", sent.get(0).path("error").path("code").asText());
        }
    }

    @Test
    void privateSeatSurvivesSocketRuntimeReplacementForEulogy() throws Exception {
        Map<String, PrivateSeat> privateSeats = new LinkedHashMap<>(16, 0.75f, true);
        CopyOnWriteArrayList<PlayerTask> receivedTasks = new CopyOnWriteArrayList<>();
        UndercoverPlayer player = new UndercoverPlayer() {
            @Override
            public String answer(String runId, PlayerTask task) {
                receivedTasks.add(task);
                return task.kind() == PlayerTask.Kind.EULOGY ? "再见，各位。" : "天气变化时会带在身边。";
            }

            @Override public void cancel(String runId) {}
            @Override public void close() {}
        };
        CopyOnWriteArrayList<ObjectNode> firstFrames = new CopyOnWriteArrayList<>();
        try (BcnRuntime firstSocket = new BcnRuntime(player, firstFrames::add, 10, privateSeats)) {
            firstSocket.dispatch(send("speech-session", speechTask()));
            await(() -> firstFrames.stream().anyMatch(frame -> frame.path("payload").path("state").asText().equals("final")));
        }

        CopyOnWriteArrayList<ObjectNode> resumedFrames = new CopyOnWriteArrayList<>();
        try (BcnRuntime resumedSocket = new BcnRuntime(player, resumedFrames::add, 10, privateSeats)) {
            resumedSocket.dispatch(send("eulogy-session", "你在第2轮被投出局了。请说一句遗言，不超过60个字。"));
            await(() -> resumedFrames.stream().anyMatch(frame -> frame.path("payload").path("state").asText().equals("final")));
        }

        assertEquals(PlayerTask.Kind.EULOGY, receivedTasks.get(1).kind());
        assertEquals(2, receivedTasks.get(1).seat());
        assertEquals("雨伞", receivedTasks.get(1).word());
    }

    private static ObjectNode send(String id, String task) {
        ObjectNode frame = JSON.createObjectNode().put("type", "req").put("id", id).put("method", "chat.send");
        ObjectNode params = frame.putObject("params").put("session_key", SESSION)
                .put("bcs_session_id", SESSION);
        params.putObject("message").put("role", "user").putArray("content")
                .addObject().put("type", "text").put("text", task);
        return frame;
    }

    private static ObjectNode abort(String id, String runId) {
        ObjectNode frame = JSON.createObjectNode().put("type", "req").put("id", id).put("method", "chat.abort");
        frame.putObject("params").put("session_key", SESSION).put("run_id", runId);
        return frame;
    }

    private static String speechTask() {
        return "[State Machine Task]\nnode_id: speak_2\n\n[Input]\n{}\n\n"
                + "[Upstream Outputs]\n\n[Instruction]\n你是2号，你的词是【雨伞】。不超过25字。";
    }

    private static void await(Check check) throws InterruptedException {
        long until = System.nanoTime() + TimeUnit.SECONDS.toNanos(2);
        while (System.nanoTime() < until) {
            if (check.done()) return;
            Thread.sleep(10);
        }
        fail("Timed out waiting for expected BCN frame");
    }

    @FunctionalInterface
    private interface Check {
        boolean done();
    }

    private static final class NoopPlayer implements UndercoverPlayer {
        @Override public String answer(String runId, PlayerTask task) { return ""; }
        @Override public void cancel(String runId) {}
        @Override public void close() {}
    }
}
