package io.avernet.agentscopeundercover;

import com.fasterxml.jackson.databind.JsonNode;
import com.fasterxml.jackson.databind.ObjectMapper;
import com.fasterxml.jackson.databind.node.ArrayNode;
import com.fasterxml.jackson.databind.node.ObjectNode;

import java.io.IOException;
import java.net.http.HttpClient;
import java.net.http.HttpRequest;
import java.net.http.HttpResponse;
import java.net.http.WebSocket;
import java.util.LinkedHashMap;
import java.util.Map;
import java.time.Duration;
import java.util.concurrent.CompletableFuture;
import java.util.concurrent.CountDownLatch;
import java.util.concurrent.Executors;
import java.util.concurrent.ScheduledExecutorService;
import java.util.concurrent.TimeUnit;
import java.util.concurrent.atomic.AtomicReference;
import java.util.logging.Level;
import java.util.logging.Logger;

/** Owns BCN V3 socket handshake, onboarding, heartbeat and reconnect loop. */
public final class BcnConnection {
    private static final Logger LOG = Logger.getLogger(BcnConnection.class.getName());
    private static final ObjectMapper JSON = new ObjectMapper();

    private final Settings settings;
    private final PlayerBrain brain;
    private final IdentityStore identity;
    private final HttpClient http = HttpClient.newBuilder().connectTimeout(Duration.ofSeconds(15)).build();
    private final Map<String, PrivateSeat> privateSeats = new LinkedHashMap<>(16, 0.75f, true);

    public BcnConnection(Settings settings, PlayerBrain brain) {
        this.settings = settings;
        this.brain = brain;
        this.identity = new IdentityStore(settings.identityFile(), settings.bcsWebSocketUrl().toString());
    }

    public void run() throws InterruptedException {
        long delaySeconds = 1;
        while (!Thread.currentThread().isInterrupted()) {
            try {
                once();
                delaySeconds = 1;
            } catch (InterruptedException interrupted) {
                Thread.currentThread().interrupt();
                break;
            } catch (Exception exception) {
                LOG.log(Level.WARNING, "BCN connection ended; retrying with backoff");
            }
            TimeUnit.SECONDS.sleep(delaySeconds);
            delaySeconds = Math.min(delaySeconds * 2, 30);
        }
    }

    private void once() throws Exception {
        String savedToken = identity.loadToken();
        CountDownLatch disconnected = new CountDownLatch(1);
        CompletableFuture<JsonNode> handshake = new CompletableFuture<>();
        AtomicReference<BcnRuntime> runtime = new AtomicReference<>();
        AtomicReference<WebSocket> socketRef = new AtomicReference<>();
        SerialSender sender = new SerialSender(socketRef);
        WebSocket.Listener listener = new WebSocket.Listener() {
            private final StringBuilder fragments = new StringBuilder();

            @Override
            public void onOpen(WebSocket webSocket) {
                socketRef.set(webSocket);
                webSocket.request(1);
                ObjectNode params = JSON.createObjectNode()
                        .put("protocol_version", 3)
                        .put("client_kind", "agentscope-java-undercover");
                if (savedToken != null) params.put("token", savedToken);
                sender.send(request("connect", "bot.connect", params));
            }

            @Override
            public CompletableFuture<?> onText(WebSocket webSocket, CharSequence data, boolean last) {
                fragments.append(data);
                webSocket.request(1);
                if (!last) return CompletableFuture.completedFuture(null);
                String frameText = fragments.toString();
                fragments.setLength(0);
                try {
                    JsonNode frame = JSON.readTree(frameText);
                    if (frame.path("type").asText().equals("res")
                            && frame.path("id").asText().equals("connect")) {
                        handshake.complete(frame);
                    } else {
                        BcnRuntime active = runtime.get();
                        if (active != null) active.dispatch(frame);
                    }
                } catch (Exception error) {
                    LOG.log(Level.WARNING, "Ignoring invalid BCN frame");
                }
                return CompletableFuture.completedFuture(null);
            }

            @Override
            public CompletableFuture<?> onClose(WebSocket webSocket, int statusCode, String reason) {
                disconnected.countDown();
                return CompletableFuture.completedFuture(null);
            }

            @Override
            public void onError(WebSocket webSocket, Throwable error) {
                disconnected.countDown();
                handshake.completeExceptionally(error);
            }
        };

        WebSocket webSocket = http.newWebSocketBuilder()
                .connectTimeout(Duration.ofSeconds(15))
                .buildAsync(settings.bcsWebSocketUrl(), listener)
                .get(15, TimeUnit.SECONDS);
        JsonNode connected;
        try {
            connected = handshake.get(15, TimeUnit.SECONDS);
        } catch (Exception error) {
            webSocket.abort();
            throw error;
        }
        if (!connected.path("ok").asBoolean()) {
            webSocket.abort();
            String code = connected.path("error").path("code").asText();
            throw new IllegalStateException(code.equals("already_connected")
                    ? "Previous BCN connection is still active" : "BCN handshake was rejected");
        }
        JsonNode payload = connected.path("payload");
        JsonNode capabilities = payload.path("capabilities");
        if (payload.path("protocol_version").asInt() != 3
                || !capabilities.path("unified_run_events").asBoolean()
                || !capabilities.path("canonical_session_id").asBoolean()) {
            webSocket.abort();
            throw new IllegalStateException("BCN V3 capabilities are required");
        }
        String token = payload.path("token").asText();
        String botUuid = payload.path("bot_uuid").asText();
        if (token.isBlank() || botUuid.isBlank() || (savedToken != null && !savedToken.equals(token))) {
            webSocket.abort();
            throw new IllegalStateException("BCN returned an invalid or replaced bot identity");
        }
        identity.save(token, botUuid);
        onboard(token);

        BcnRuntime activeRuntime = new BcnRuntime(brain, sender::send,
                settings.timeoutSeconds(), privateSeats);
        runtime.set(activeRuntime);
        try (ScheduledExecutorServiceAdapter heartbeat = new ScheduledExecutorServiceAdapter()) {
            heartbeat.scheduleAtFixedRate(() -> sender.send(request(
                    "status-" + System.nanoTime(), "bot.status", JSON.createObjectNode())),
                    60, 60, TimeUnit.SECONDS);
            LOG.info("AgentScope Java player connected; engine ready");
            disconnected.await();
        } finally {
            runtime.set(null);
            activeRuntime.close();
            try {
                webSocket.sendClose(WebSocket.NORMAL_CLOSURE, "reconnecting").get(3, TimeUnit.SECONDS);
            } catch (Exception ignored) {
                webSocket.abort();
            }
        }
    }

    private void onboard(String token) throws IOException, InterruptedException {
        ObjectNode body = JSON.createObjectNode()
                .put("name", settings.playerName())
                .put("summary", "AgentScope Java 谁是卧底玩家")
                .set("skills", JSON.createArrayNode());
        body.set("domains", JSON.createArrayNode());
        body.set("scopes", JSON.createArrayNode());
        HttpRequest request = HttpRequest.newBuilder(settings.bcsApiUrl().resolve("/bots/onboard"))
                .timeout(Duration.ofSeconds(15))
                .header("Authorization", "Bearer " + token)
                .header("Content-Type", "application/json")
                .POST(HttpRequest.BodyPublishers.ofString(body.toString()))
                .build();
        HttpResponse<String> response = http.send(request, HttpResponse.BodyHandlers.ofString());
        if (response.statusCode() < 200 || response.statusCode() >= 300) {
            throw new IOException("BCN onboarding failed with HTTP " + response.statusCode());
        }
        JsonNode result = JSON.readTree(response.body());
        if (!result.path("onboarded").asBoolean()) throw new IOException("BCN onboarding did not complete");
    }

    private static ObjectNode request(String id, String method, ObjectNode params) {
        ObjectNode frame = JSON.createObjectNode().put("type", "req").put("id", id).put("method", method);
        frame.set("params", params);
        return frame;
    }

    /** Serializes calls to the JDK WebSocket's one-message-at-a-time send API. */
    private static final class SerialSender {
        private final AtomicReference<WebSocket> socket;
        private CompletableFuture<?> tail = CompletableFuture.completedFuture(null);

        private SerialSender(AtomicReference<WebSocket> socket) {
            this.socket = socket;
        }

        synchronized void send(ObjectNode frame) {
            WebSocket webSocket = socket.get();
            if (webSocket == null) return;
            String text = frame.toString();
            tail = tail.handle((ignored, error) -> null)
                    .thenCompose(ignored -> webSocket.sendText(text, true));
        }
    }

    private static final class ScheduledExecutorServiceAdapter implements AutoCloseable {
        private final ScheduledExecutorService executor = Executors.newSingleThreadScheduledExecutor(runnable -> {
            Thread thread = new Thread(runnable, "agentscope-player-heartbeat");
            thread.setDaemon(true);
            return thread;
        });

        void scheduleAtFixedRate(Runnable task, long initial, long period, TimeUnit unit) {
            executor.scheduleAtFixedRate(task, initial, period, unit);
        }

        @Override
        public void close() {
            executor.shutdownNow();
        }
    }
}
