package io.avernet.agentscopeundercover;

import com.fasterxml.jackson.databind.ObjectMapper;
import com.fasterxml.jackson.databind.node.ObjectNode;

import java.io.IOException;
import java.nio.file.Files;
import java.nio.file.Path;
import java.nio.file.StandardCopyOption;
import java.nio.file.attribute.PosixFilePermission;
import java.util.Set;

/** Stores only the BCN bot token and binds it to the selected WebSocket endpoint. */
public final class IdentityStore {
    private static final ObjectMapper JSON = new ObjectMapper();
    private final Path path;
    private final String endpoint;

    public IdentityStore(Path path, String endpoint) {
        this.path = path;
        this.endpoint = endpoint;
    }

    public String loadToken() throws IOException {
        if (!Files.exists(path)) return null;
        ObjectNode saved = (ObjectNode) JSON.readTree(path.toFile());
        if (!endpoint.equals(saved.path("endpoint").asText())) {
            throw new IllegalStateException("Saved identity belongs to another BCN endpoint");
        }
        String token = saved.path("token").asText();
        if (token.isBlank()) throw new IllegalStateException("Saved BCN identity is invalid");
        return token;
    }

    public void save(String token, String botUuid) throws IOException {
        Path parent = path.toAbsolutePath().getParent();
        Files.createDirectories(parent);
        Path temporary = Files.createTempFile(parent, ".identity-", ".tmp");
        try {
            setPrivatePermissions(temporary);
            ObjectNode saved = JSON.createObjectNode();
            saved.put("endpoint", endpoint);
            saved.put("token", token);
            saved.put("bot_uuid", botUuid);
            JSON.writeValue(temporary.toFile(), saved);
            try {
                Files.move(temporary, path, StandardCopyOption.ATOMIC_MOVE,
                        StandardCopyOption.REPLACE_EXISTING);
            } catch (IOException noAtomicMove) {
                Files.move(temporary, path, StandardCopyOption.REPLACE_EXISTING);
            }
            setPrivatePermissions(path);
        } finally {
            Files.deleteIfExists(temporary);
        }
    }

    private static void setPrivatePermissions(Path target) {
        try {
            Files.setPosixFilePermissions(target, Set.of(
                    PosixFilePermission.OWNER_READ, PosixFilePermission.OWNER_WRITE));
        } catch (UnsupportedOperationException | IOException ignored) {
            // Windows ACLs remain controlled by the account that owns the file.
        }
    }
}
