package io.avernet.agentscopeundercover;

import java.net.URI;
import java.nio.file.Path;

/** Process configuration; secrets are read only at the composition root. */
public record Settings(
        String modelBaseUrl,
        String modelApiKey,
        String modelName,
        URI bcsWebSocketUrl,
        URI bcsApiUrl,
        String playerName,
        Path identityFile,
        int timeoutSeconds,
        int outputRetries) {

    public static Settings fromEnvironment() {
        String key = required("DEEPSEEK_API_KEY");
        String model = env("PLAYER_MODEL", "deepseek-flash");
        URI modelEndpoint = endpoint("PLAYER_MODEL_BASE_URL", "https://api.deepseek.com", "http", "https");
        URI ws = endpoint("PLAYER_BCS_WS_URL", "ws://127.0.0.1:21000/ws/bot", "ws", "wss");
        URI api = endpoint("PLAYER_BCS_API_URL", "http://127.0.0.1:21000", "http", "https");
        int timeout = positiveInt("PLAYER_TIMEOUT_SECONDS", 60, 120);
        int retries = positiveInt("PLAYER_OUTPUT_RETRIES", 2, 4);
        return new Settings(
                modelEndpoint.toString(),
                key,
                model,
                ws,
                api,
                env("PLAYER_NAME", "AgentScope Java 玩家"),
                Path.of(env("PLAYER_STATE_FILE", ".state/identity.json")),
                timeout,
                retries);
    }

    private static String required(String name) {
        String value = System.getenv(name);
        if (value == null || value.isBlank()) throw new IllegalArgumentException("Set " + name);
        return value;
    }

    private static String env(String name, String fallback) {
        String value = System.getenv(name);
        return value == null || value.isBlank() ? fallback : value;
    }

    private static URI endpoint(String name, String fallback, String... schemes) {
        URI value = URI.create(env(name, fallback));
        boolean valid = false;
        for (String scheme : schemes) valid |= scheme.equalsIgnoreCase(value.getScheme());
        if (!valid || value.getHost() == null || value.getUserInfo() != null
                || value.getQuery() != null || value.getFragment() != null) {
            throw new IllegalArgumentException("Invalid endpoint in " + name);
        }
        return value;
    }

    private static int positiveInt(String name, int fallback, int maximum) {
        String raw = System.getenv(name);
        if (raw == null || raw.isBlank()) return fallback;
        try {
            int value = Integer.parseInt(raw);
            if (value < 1 || value > maximum) throw new NumberFormatException();
            return value;
        } catch (NumberFormatException error) {
            throw new IllegalArgumentException(name + " must be between 1 and " + maximum);
        }
    }
}
