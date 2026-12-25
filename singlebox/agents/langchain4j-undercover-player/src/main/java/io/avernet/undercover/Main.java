package io.avernet.undercover;

import com.fasterxml.jackson.databind.JsonNode;
import com.fasterxml.jackson.databind.ObjectMapper;
import com.fasterxml.jackson.databind.node.ObjectNode;
import dev.langchain4j.model.openai.OpenAiChatModel;

import java.io.IOException;
import java.net.URI;
import java.net.http.HttpClient;
import java.net.http.HttpRequest;
import java.net.http.HttpResponse;
import java.net.http.WebSocket;
import java.nio.charset.StandardCharsets;
import java.nio.file.Files;
import java.nio.file.Path;
import java.nio.file.StandardOpenOption;
import java.nio.file.attribute.PosixFilePermissions;
import java.time.Duration;
import java.util.Set;
import java.util.concurrent.*;

import static io.avernet.undercover.BcnRuntime.object;

public final class Main {
    private static final ObjectMapper JSON = new ObjectMapper();
    private static final Duration CONNECT = Duration.ofSeconds(15);

    private static String required(String key) {
        String value = System.getenv(key);
        if (value == null || value.isBlank()) {
            throw new IllegalArgumentException("Missing " + key);
        }
        return value;
    }

    static URI endpoint(String raw) {
        var uri = URI.create(raw);
        boolean local = Set.of("localhost", "127.0.0.1", "[::1]").contains(uri.getHost());
        if (uri.getUserInfo() != null || uri.getQuery() != null || uri.getFragment() != null
                || !("https".equals(uri.getScheme()) || local && "http".equals(uri.getScheme()))) {
            throw new IllegalArgumentException("Use HTTPS or a local HTTP service");
        }
        return uri;
    }

    public static void main(String[] args) throws Exception {
        URI api = endpoint(required("PLAYER_BCS_API_URL"));
        URI modelUrl = endpoint(required("PLAYER_MODEL_BASE_URL"));
        var model = OpenAiChatModel.builder().apiKey(required("PLAYER_API_KEY"))
                .baseUrl(modelUrl.toString()).modelName(required("PLAYER_MODEL"))
                .timeout(Duration.ofSeconds(25)).maxRetries(0).build();
        var player = new LangChainPlayer(model);
        var client = HttpClient.newBuilder().connectTimeout(CONNECT).build();
        var identity = Path.of(".state", "identity.json");
        URI socket = URI.create(api.resolve("/ws/bot").toString().replaceFirst("^http", "ws"));
        var inbox = new Inbox();
        WebSocket ws = client.newWebSocketBuilder().connectTimeout(CONNECT).buildAsync(socket, inbox).join();
        try (var runtime = new BcnRuntime(task -> player.answer(task.turn(), task.instruction(),
                task.history(), task.upstream()), inbox::send)) {
            onboard(client, api, handshake(socket, identity, inbox));
            System.out.println("LangChain4j player ready");
            long next = System.nanoTime() + TimeUnit.MINUTES.toNanos(1);
            while (true) {
                long remaining = next - System.nanoTime();
                if (remaining <= 0) {
                    inbox.send(request("hb-" + System.nanoTime(), "bot.status", object()));
                    next = System.nanoTime() + TimeUnit.MINUTES.toNanos(1);
                    continue;
                }
                JsonNode frame = inbox.poll(remaining);
                if (frame == null) {
                    continue;
                }
                if ("res".equals(frame.path("type").asText()) && !frame.path("ok").asBoolean()) {
                    throw new IOException("BCN control request failed");
                }
                runtime.receive(frame);
            }
        } finally {
            ws.abort();
        }
    }

    private static ObjectNode request(String id, String method, ObjectNode params) {
        return object().put("type", "req").put("method", method).put("id", id).set("params", params);
    }

    private static String handshake(URI socket, Path file, Inbox inbox) throws IOException, InterruptedException {
        var params = object().put("protocol_version", 3).put("client_kind", "langchain4j-undercover");
        String saved = null;
        if (Files.exists(file)) {
            var data = JSON.readTree(Files.readString(file));
            saved = data.path("token").asText();
            if (!socket.toString().equals(data.path("endpoint").asText()) || saved.isBlank()) {
                throw new IOException("Check the local identity file and BCN endpoint");
            }
            params.put("token", saved);
        }
        inbox.send(request("connect", "bot.connect", params));
        var reply = inbox.poll(CONNECT.toNanos());
        if (reply == null || !"res".equals(reply.path("type").asText())
                || !"connect".equals(reply.path("id").asText()) || !reply.path("ok").asBoolean()) {
            throw new IOException("BCN handshake failed");
        }
        var payload = reply.path("payload");
        var caps = payload.path("capabilities");
        String token = payload.path("token").asText("");
        if (payload.path("protocol_version").asInt() != 3 || token.isBlank()
                || payload.path("bot_uuid").asText("").isBlank()
                || !caps.path("unified_run_events").asBoolean() || !caps.path("canonical_session_id").asBoolean()
                || saved != null && !saved.equals(token)) {
            throw new IOException("Incompatible BCN version or identity");
        }
        if (saved == null) {
            Files.createDirectories(file.getParent());
            if (file.getFileSystem().supportedFileAttributeViews().contains("posix")) {
                Files.createFile(file, PosixFilePermissions.asFileAttribute(PosixFilePermissions.fromString("rw-------")));
            } else {
                Files.createFile(file);
            }
            Files.writeString(file, object().put("endpoint", socket.toString()).put("token", token).toString(),
                    StandardOpenOption.WRITE);
        }
        return token;
    }

    private static void onboard(HttpClient client, URI api, String token) throws IOException, InterruptedException {
        var profile = object().put("name", "LangChain4j玩家").put("summary", "谁是卧底逻辑型玩家");
        profile.putArray("skills");
        profile.putArray("domains");
        profile.putArray("scopes");
        var request = HttpRequest.newBuilder(api.resolve("/bots/onboard")).timeout(CONNECT)
                .header("Authorization", "Bearer " + token).header("Content-Type", "application/json")
                .POST(HttpRequest.BodyPublishers.ofString(profile.toString(), StandardCharsets.UTF_8)).build();
        var response = client.send(request, HttpResponse.BodyHandlers.ofString());
        if (response.statusCode() / 100 != 2 || !JSON.readTree(response.body()).path("onboarded").asBoolean()) {
            throw new IOException("BCN onboarding failed");
        }
    }

    private static final class Inbox implements WebSocket.Listener {
        private final BlockingQueue<String> frames = new ArrayBlockingQueue<>(64);
        private final StringBuilder text = new StringBuilder();
        private volatile WebSocket socket;

        @Override
        public void onOpen(WebSocket ws) {
            socket = ws;
            ws.request(1);
        }

        @Override
        public CompletionStage<?> onText(WebSocket ws, CharSequence chunk, boolean last) {
            text.append(chunk);
            if (text.length() > 1_048_576 || last && !frames.offer(text.toString())) {
                ws.abort();
                disconnect();
                return null;
            }
            if (last) {
                text.setLength(0);
            }
            ws.request(1);
            return null;
        }

        synchronized void send(ObjectNode frame) {
            try {
                socket.sendText(frame.toString(), true).orTimeout(5, TimeUnit.SECONDS).join();
            } catch (RuntimeException failure) {
                disconnect();
                throw failure;
            }
        }

        JsonNode poll(long nanos) throws InterruptedException, IOException {
            String raw = frames.poll(nanos, TimeUnit.NANOSECONDS);
            if (raw == null) {
                return null;
            }
            if (raw.isEmpty()) {
                throw new IOException("BCN disconnected; restart the player to resume its identity");
            }
            return JSON.readTree(raw);
        }

        private void disconnect() {
            frames.clear();
            frames.offer("");
        }

        @Override
        public CompletionStage<?> onClose(WebSocket ws, int code, String reason) {
            disconnect();
            return null;
        }

        @Override
        public void onError(WebSocket ws, Throwable error) {
            disconnect();
        }
    }
}
