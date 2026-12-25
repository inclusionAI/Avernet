package io.avernet.undercover;

import com.fasterxml.jackson.databind.JsonNode;
import com.fasterxml.jackson.databind.ObjectMapper;

import java.io.IOException;
import java.util.HashSet;
import java.util.Set;
import java.util.regex.Pattern;

record NodeTask(PlayerTurn turn, String instruction, String history, String upstream) {
    private static final Pattern HEADER = Pattern.compile(
            "\\A\\[State Machine Task]\\nnode_id: (\\S+)\\ndisplay_name: [^\\n]*\\n\\n\\[Input]\\n");
    private static final String OUTPUTS = "\n\n[Upstream Outputs]";
    private static final String RULES = "\n\n[Instruction]\n";
    private static final ObjectMapper JSON = new ObjectMapper();

    static NodeTask decode(JsonNode content, String previousWord) {
        String text = messageText(content);
        if (text.startsWith("[BCS Group Context]\n")) {
            String delimiter = "\n\n[消息内容]\n";
            int end = text.indexOf(delimiter);
            if (end < 0) {
                throw new IllegalArgumentException("Missing content");
            }
            text = text.substring(end + delimiter.length());
        }
        text = text.replaceFirst("^\\[from:[^\\]\\r\\n]*][ \\t]?", "");
        if (text.matches("(?s)^你在第\\s*\\d+\\s*轮被投出局了。.*") && previousWord != null) {
            return new NodeTask(new PlayerTurn.Speech(previousWord, 35), text, "", "");
        }
        if (text.matches("(?s)^第 \\d+ 轮结束了，本轮没有人出局。\\n下一轮由你第一个发言。.*")) {
            return new NodeTask(new PlayerTurn.Ready(), text, "", "");
        }
        var header = HEADER.matcher(text);
        int outputs = text.indexOf(OUTPUTS);
        int rules = text.lastIndexOf(RULES);
        if (!header.find() || outputs < header.end() || rules < outputs + OUTPUTS.length()) {
            throw new IllegalArgumentException("Invalid task envelope");
        }
        String history = text.substring(header.end(), outputs);
        JsonNode input;
        try {
            input = JSON.reader().with(com.fasterxml.jackson.databind.DeserializationFeature.FAIL_ON_TRAILING_TOKENS)
                    .readTree(history);
        } catch (IOException invalid) {
            throw new IllegalArgumentException("Invalid public input");
        }
        String instruction = text.substring(rules + RULES.length());
        if (!input.isObject()) {
            throw new IllegalArgumentException("Expected public game state");
        }
        var turn = PlayerTurn.parse(header.group(1), instruction);
        if (turn instanceof PlayerTurn.Vote vote && input.has("alive")) {
            if (!input.get("alive").isArray()) {
                throw new IllegalArgumentException("Malformed living seats");
            }
            Set<Integer> targets = new HashSet<>();
            for (var entry : input.get("alive")) {
                String label = entry.asText();
                int end = label.indexOf('号');
                if (end > 0) {
                    targets.add(Integer.valueOf(label.substring(0, end)));
                }
            }
            targets.retainAll(vote.candidates());
            if (targets.isEmpty() && vote.pk()) {
                throw new IllegalArgumentException("No living PK candidates");
            }
            turn = new PlayerTurn.Vote(Set.copyOf(targets), vote.pk());
        }
        return new NodeTask(turn, instruction, history, text.substring(outputs + OUTPUTS.length(), rules).strip());
    }

    String secret() {
        var seat = PlayerTurn.SEAT.matcher(instruction);
        if (turn instanceof PlayerTurn.Vote && seat.find()) {
            return seat.group(2);
        }
        return turn instanceof PlayerTurn.Speech speech ? speech.word() : null;
    }

    private static String messageText(JsonNode content) {
        if (content.isTextual()) {
            return content.textValue();
        }
        if (!content.isArray()) {
            throw new IllegalArgumentException("Expected message content");
        }
        var lines = new java.util.StringJoiner("\n");
        for (var block : content) {
            if ("text".equals(block.path("type").asText()) && block.path("text").isTextual()) {
                lines.add(block.get("text").textValue());
            }
        }
        return lines.toString();
    }

    @Override
    public String toString() {
        return "NodeTask[redacted]";
    }
}
