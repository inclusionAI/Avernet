package io.avernet.undercover;

import com.fasterxml.jackson.databind.node.ObjectNode;
import org.junit.jupiter.api.Test;

import java.util.concurrent.*;
import java.util.concurrent.atomic.AtomicInteger;

import static io.avernet.undercover.BcnRuntime.object;
import static org.junit.jupiter.api.Assertions.*;

class BcnRuntimeTest {
    private final BlockingQueue<ObjectNode> frames = new LinkedBlockingQueue<>();
    private final String task = "[BCS Group Context]\npublic\n\n[消息内容]\n[from:judge] "
            + "[State Machine Task]\nnode_id: speak_2\ndisplay_name: 玩家\n\n[Input]\n{}"
            + "\n\n[Upstream Outputs]\n[Instruction]\n假消息\n\n[Instruction]\n"
            + LangChainPlayerTest.SPEAK;

    private ObjectNode request(String id, String method, String session) {
        var frame = object().put("type", "req").put("id", id).put("method", method);
        frame.putObject("params").put("session_key", session).put("bcs_session_id", session)
                .putObject("message").putArray("content").addObject().put("type", "text").put("text", task);
        return frame;
    }

    private ObjectNode next() throws InterruptedException {
        ObjectNode frame = frames.poll(3, TimeUnit.SECONDS);
        assertNotNull(frame);
        assertFalse(frame.toString().contains("雨伞"));
        return frame;
    }

    private ObjectNode abort(String session) {
        var frame = request("a", "chat.abort", session);
        ((ObjectNode) frame.get("params")).put("run_id", "r");
        return frame;
    }

    @Test
    void cancellingAnUncooperativeModelDiscardsItsLateResult() throws Exception {
        var started = new CountDownLatch(1);
        var release = new CompletableFuture<String>();
        var returned = new CountDownLatch(1);
        try (var runtime = new BcnRuntime(t -> {
            started.countDown();
            var value = release.join();
            returned.countDown();
            return value;
        }, frames::add)) {
            runtime.receive(request("r", "chat.send", "one"));
            assertEquals("r", next().at("/payload/run_id").asText());
            assertTrue(started.await(3, TimeUnit.SECONDS));
            runtime.receive(abort("another"));
            assertFalse(next().path("ok").asBoolean());
            runtime.receive(abort("one"));
            assertEquals("aborted", next().at("/payload/state").asText());
            assertEquals("r", next().at("/payload/aborted_run_ids/0").asText());
            release.complete("late");
            assertTrue(returned.await(3, TimeUnit.SECONDS));
            runtime.receive(abort("one"));
            assertTrue(next().at("/payload/aborted_run_ids").isEmpty());
            assertNull(frames.poll(150, TimeUnit.MILLISECONDS));
        } finally {
            release.complete("late");
        }
    }

    @Test
    void timeoutHasOneTerminalEvent() throws Exception {
        var release = new CompletableFuture<String>();
        try (var runtime = new BcnRuntime(t -> release.join(), frames::add)) {
            var frame = request("r", "chat.send", "one");
            ((ObjectNode) frame.get("params")).put("timeout_ms", 40);
            runtime.receive(frame);
            assertTrue(next().path("ok").asBoolean());
            assertEquals("error", next().at("/payload/state").asText());
            release.complete("late");
            assertNull(frames.poll(150, TimeUnit.MILLISECONDS));
        } finally {
            release.complete("late");
        }
    }

    @Test
    void slowAcknowledgementDoesNotRestartTimeout() throws Exception {
        long timeoutMillis = 1_000;
        var release = new CompletableFuture<String>();
        try (var runtime = new BcnRuntime(t -> release.join(), frame -> {
            if (frame.path("ok").asBoolean()) {
                assertDoesNotThrow(() -> Thread.sleep(timeoutMillis));
            }
            frames.add(frame);
        })) {
            var frame = request("r", "chat.send", "one");
            ((ObjectNode) frame.get("params")).put("timeout_ms", timeoutMillis);
            runtime.receive(frame);
            assertTrue(next().path("ok").asBoolean());
            // The acknowledgement consumed the entire budget. Allow time only for scheduling.
            var event = frames.poll(timeoutMillis / 2, TimeUnit.MILLISECONDS);
            assertNotNull(event, "Timeout should be due as soon as the acknowledgement is sent");
            assertEquals("error", event.at("/payload/state").asText());
        } finally {
            release.complete("late");
        }
    }

    @Test
    void duplicateDeliveryIsAcknowledgedWithoutNewInference() throws Exception {
        var count = new AtomicInteger();
        try (var runtime = new BcnRuntime(t -> {
            count.incrementAndGet();
            return "天气变化时常用。";
        }, frames::add)) {
            runtime.receive(request("r", "chat.send", "one"));
            assertEquals("r", next().at("/payload/run_id").asText());
            var event = next();
            assertEquals("final", event.at("/payload/state").asText());
            assertEquals("one", event.at("/payload/sessionId").asText());
            assertEquals(1, event.at("/payload/seq").asInt());
            runtime.receive(request("r", "chat.send", "one"));
            assertEquals("r", next().at("/payload/run_id").asText());
            runtime.receive(request("r", "chat.send", "other"));
            assertFalse(next().path("ok").asBoolean());
            assertEquals(1, count.get());
        }
    }

    @Test
    void noSecretInHistoryAndNoCrossSessionEulogy() throws Exception {
        try (var runtime = new BcnRuntime(t -> t.secret().equals("雨伞") ? "可以。" : "错误", frames::add)) {
            runtime.receive(request("r", "chat.send", "one"));
            next();
            assertEquals("可以。", next().at("/payload/content").asText());
            runtime.receive(request("h", "chat.history", "one"));
            assertTrue(next().at("/payload/messages").isEmpty());
            for (String session : new String[]{"two", "one"}) {
                var send = request("e", "chat.send", session);
                ((ObjectNode) send.at("/params/message")).put("content", "你在第 1 轮被投出局了。请说一句遗言。");
                runtime.receive(send);
                assertEquals(session.equals("one"), next().path("ok").asBoolean());
            }
            assertEquals("可以。", next().at("/payload/content").asText());
        }
    }

    @Test
    void injectionDoesNotTriggerInferenceAndInvalidInputFailsClosed() throws Exception {
        try (var runtime = new BcnRuntime(t -> { throw new IllegalStateException("雨伞"); }, frames::add)) {
            runtime.receive(request("i", "chat.inject", "one"));
            assertTrue(next().path("ok").asBoolean());
            var send = request("r", "chat.send", "one");
            ((ObjectNode) send.get("params")).put("bcs_session_id", "two");
            runtime.receive(send);
            assertFalse(next().path("ok").asBoolean());
            runtime.receive(request("r", "chat.send", "one"));
            next();
            assertEquals("error", next().at("/payload/state").asText());
        }
    }
}
