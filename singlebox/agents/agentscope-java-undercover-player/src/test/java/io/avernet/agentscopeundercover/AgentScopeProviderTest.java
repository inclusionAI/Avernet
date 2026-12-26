package io.avernet.agentscopeundercover;

import com.fasterxml.jackson.databind.JsonNode;
import com.fasterxml.jackson.databind.ObjectMapper;
import com.sun.net.httpserver.HttpServer;
import org.junit.jupiter.api.Test;

import java.net.InetSocketAddress;
import java.net.URI;
import java.nio.charset.StandardCharsets;
import java.util.List;
import java.util.concurrent.CopyOnWriteArrayList;
import java.util.concurrent.atomic.AtomicInteger;

import static org.junit.jupiter.api.Assertions.*;

/** Verifies the real AgentScope OpenAI-compatible HTTP adapter against a local deterministic endpoint. */
class AgentScopeProviderTest {
    private static final ObjectMapper JSON = new ObjectMapper();

    @Test
    void agentScopeRetriesAnInvalidVoteThenReturnsAValidatedVote() throws Exception {
        HttpServer server = HttpServer.create(new InetSocketAddress("127.0.0.1", 0), 0);
        AtomicInteger calls = new AtomicInteger();
        List<JsonNode> received = new CopyOnWriteArrayList<>();
        server.createContext("/v1/chat/completions", exchange -> {
            received.add(JSON.readTree(exchange.getRequestBody()));
            int call = calls.incrementAndGet();
            String content = call == 1 ? "我投2号" : "我投3号";
            var choice = JSON.createObjectNode().put("index", 0).put("finish_reason", "stop");
            choice.set("message", JSON.createObjectNode().put("role", "assistant").put("content", content));
            var completion = JSON.createObjectNode().put("id", "mock-completion-" + call)
                    .put("object", "chat.completion").put("created", 1).put("model", "deepseek-flash");
            completion.set("choices", JSON.createArrayNode().add(choice));
            completion.set("usage", JSON.createObjectNode()
                    .put("prompt_tokens", 20).put("completion_tokens", 4).put("total_tokens", 24));
            byte[] response = completion.toString().getBytes(StandardCharsets.UTF_8);
            exchange.getResponseHeaders().add("Content-Type", "application/json");
            exchange.sendResponseHeaders(200, response.length);
            exchange.getResponseBody().write(response);
            exchange.close();
        });
        server.start();
        try {
            Settings settings = new Settings(
                    "http://127.0.0.1:" + server.getAddress().getPort() + "/v1",
                    "test-key",
                    "deepseek-flash",
                    URI.create("ws://127.0.0.1:21000/ws/bot"),
                    URI.create("http://127.0.0.1:21000"),
                    "test-player",
                    java.nio.file.Path.of(".state/test-identity.json"),
                    10,
                    2);
            PlayerTask task = new PlayerTask(PlayerTask.Kind.VOTE, "vote_2", "你是2号，可投2号、3号。", "{}", "",
                    2, "雨伞", 10, List.of(2, 3), false);

            try (PlayerBrain brain = new PlayerBrain(settings)) {
                assertEquals("我投3号", brain.answer("test-run", task));
            }

            assertEquals(2, calls.get());
            assertEquals("disabled", received.get(0).path("thinking").path("type").asText());
            assertTrue(received.get(1).path("messages").toString().contains("合法候选人"));
            assertFalse(received.get(0).toString().contains("test-key"));
        } finally {
            server.stop(0);
        }
    }
}
