package io.avernet.agentscopeundercover;

import com.fasterxml.jackson.core.JsonProcessingException;
import com.fasterxml.jackson.databind.JsonNode;
import com.fasterxml.jackson.databind.ObjectMapper;

import java.util.ArrayList;
import java.util.List;
import java.util.regex.Matcher;
import java.util.regex.Pattern;

/** 解析 referee 现有的任务文本，只读取本节点可见输入。 */
public final class TaskParser {
    private static final ObjectMapper JSON = new ObjectMapper();
    private static final Pattern NODE_ID = Pattern.compile("^node_id: (\\S+)$", Pattern.MULTILINE);
    private static final Pattern SEAT = Pattern.compile("你是\\s*(\\d+)\\s*号");
    private static final Pattern WORD = Pattern.compile("(?:你的词是|词是)【([^】\\r\\n]+)】");
    private static final Pattern MAX_CHARS = Pattern.compile("不超过\\s*(\\d+)\\s*(?:个)?字");
    private static final Pattern TARGET = Pattern.compile("(\\d+)号");
    private static final Pattern ALIVE_SEAT = Pattern.compile("^(\\d+)号");

    private TaskParser() {}

    public static PlayerTask parse(String text, PlayerTask previousPrivateTask) {
        String normalized = unwrap(text);
        String nodeId = "";
        String instruction = normalized;
        String publicInput = "";
        String upstream = "";

        if (normalized.startsWith("[State Machine Task]\n")) {
            int delimiter = normalized.indexOf("\n\n[Input]\n");
            if (delimiter < 0) throw new IllegalArgumentException("Invalid task input envelope");
            String header = normalized.substring(0, delimiter);
            Matcher node = NODE_ID.matcher(header);
            if (!node.find()) throw new IllegalArgumentException("Missing state-machine node id");
            nodeId = node.group(1);

            String afterHeader = normalized.substring(delimiter + "\n\n[Input]\n".length());
            JsonAndEnd decoded = decodeJson(afterHeader);
            publicInput = compact(decoded.value());
            String tail = afterHeader.substring(decoded.end()).stripLeading();
            if (!tail.startsWith("[Upstream Outputs]")) {
                throw new IllegalArgumentException("Missing upstream-output section");
            }
            String body = tail.substring("[Upstream Outputs]".length());
            String instructionMarker = "\n\n[Instruction]\n";
            int marker = body.lastIndexOf(instructionMarker);
            if (marker < 0) throw new IllegalArgumentException("Missing node instruction");
            upstream = body.substring(0, marker).strip();
            instruction = body.substring(marker + instructionMarker.length());
        }

        if (nodeId.equals("vote_start")) {
            return new PlayerTask(PlayerTask.Kind.READY, nodeId, instruction,
                    publicInput, "", 0, "", 100, List.of(), true);
        }

        PlayerTask.Kind kind;
        if (nodeId.matches("speak_\\d+")) kind = PlayerTask.Kind.SPEECH;
        else if (nodeId.matches("vote_\\d+")) kind = PlayerTask.Kind.VOTE;
        else if (nodeId.isEmpty() && instruction.startsWith("你在第") && instruction.contains("被投出局了")) {
            kind = PlayerTask.Kind.EULOGY;
        } else {
            throw new IllegalArgumentException("Unsupported player task");
        }

        Matcher seatMatcher = SEAT.matcher(instruction);
        Matcher wordMatcher = WORD.matcher(instruction);
        int seat;
        String word;
        if (kind == PlayerTask.Kind.EULOGY) {
            if (previousPrivateTask == null) throw new IllegalArgumentException("Eulogy has no saved seat context");
            seat = previousPrivateTask.seat();
            word = previousPrivateTask.word();
        } else if (seatMatcher.find() && wordMatcher.find()) {
            seat = Integer.parseInt(seatMatcher.group(1));
            word = wordMatcher.group(1);
        } else {
            throw new IllegalArgumentException("Missing private seat information");
        }

        Matcher maxMatcher = MAX_CHARS.matcher(instruction);
        int maxChars = maxMatcher.find() ? Integer.parseInt(maxMatcher.group(1))
                : kind == PlayerTask.Kind.VOTE ? 10 : 25;
        if (maxChars < 1 || maxChars > 100) throw new IllegalArgumentException("Unsupported output length");

        List<Integer> allowed = kind == PlayerTask.Kind.VOTE
                ? parseTargets(instruction, publicInput, seat) : List.of();
        boolean allowAbstain = !instruction.contains("禁止弃权") && !instruction.contains("不能弃权");
        if (kind == PlayerTask.Kind.VOTE && allowed.isEmpty() && !allowAbstain) {
            throw new IllegalArgumentException("PK vote has no legal targets");
        }
        return new PlayerTask(kind, nodeId, instruction, publicInput, upstream, seat,
                word, maxChars, allowed, allowAbstain);
    }

    public static String textContent(JsonNode message) {
        JsonNode content = message.path("content");
        if (content.isTextual()) return content.asText();
        if (!content.isArray()) throw new IllegalArgumentException("Missing task text");
        List<String> pieces = new ArrayList<>();
        for (JsonNode block : content) {
            if (block.path("type").asText().equals("text") && block.path("text").isTextual()) {
                pieces.add(block.path("text").asText());
            }
        }
        if (pieces.isEmpty()) throw new IllegalArgumentException("Missing task text");
        return String.join("\n", pieces);
    }

    private static String unwrap(String text) {
        String value = text;
        String groupHeader = "[BCS Group Context]\n";
        if (value.startsWith(groupHeader)) {
            String marker = "\n\n[消息内容]\n";
            int split = value.indexOf(marker);
            if (split < 0) throw new IllegalArgumentException("Invalid group-context envelope");
            value = value.substring(split + marker.length());
        }
        return value.replaceFirst("^\\[from:[^\\]\\r\\n]*\\][ \\t]?", "");
    }

    private static List<Integer> parseTargets(String instruction, String publicInput, int seat) {
        Matcher candidate = Pattern.compile("^可以投[：:]([^；;\\r\\n]*)", Pattern.MULTILINE)
                .matcher(instruction);
        if (!candidate.find()) throw new IllegalArgumentException("Missing vote candidates");
        List<Integer> targets = new ArrayList<>();
        Matcher numbers = TARGET.matcher(candidate.group(1));
        while (numbers.find()) {
            int target = Integer.parseInt(numbers.group(1));
            if (target != seat && !targets.contains(target)) targets.add(target);
        }
        try {
            JsonNode input = JSON.readTree(publicInput);
            JsonNode alive = input.path("alive");
            if (!alive.isMissingNode()) {
                if (!alive.isArray()) throw new IllegalArgumentException("Invalid alive list");
                List<Integer> liveSeats = new ArrayList<>();
                for (JsonNode entry : alive) {
                    Matcher live = ALIVE_SEAT.matcher(entry.asText());
                    if (live.find()) liveSeats.add(Integer.parseInt(live.group(1)));
                }
                targets.removeIf(target -> !liveSeats.contains(target));
            }
        } catch (JsonProcessingException error) {
            throw new IllegalArgumentException("Invalid public task input", error);
        }
        return List.copyOf(targets);
    }

    private static JsonAndEnd decodeJson(String input) {
        try {
            var parser = JSON.getFactory().createParser(input);
            JsonNode value = JSON.readTree(parser);
            if (value == null) throw new IllegalArgumentException("Missing public task input");
            return new JsonAndEnd(value, Math.toIntExact(parser.getCurrentLocation().getCharOffset()));
        } catch (Exception error) {
            throw new IllegalArgumentException("Invalid public task input", error);
        }
    }

    private static String compact(JsonNode node) {
        try {
            return JSON.writeValueAsString(node);
        } catch (JsonProcessingException error) {
            throw new IllegalArgumentException("Cannot encode public task input", error);
        }
    }

    private record JsonAndEnd(JsonNode value, int end) {}
}
