package io.avernet.undercover;

import java.util.Set;
import java.util.regex.Matcher;
import java.util.regex.Pattern;
import java.util.stream.Collectors;

/** Only referee instructions can set the seat, secret and permitted targets. */
sealed interface PlayerTurn {
    Pattern SEAT = Pattern.compile("你是\\s*(\\d+)\\s*号，(?:你的)?词是【([^】\\r\\n]+)】");
    Pattern LIMIT = Pattern.compile("不超过\\s*(\\d+)\\s*(?:个)?字");
    Pattern CANDIDATES = Pattern.compile("(?m)^可以投[：:]((?:\\d+号(?:、\\d+号)*)?)[；;]");
    Pattern NUMBER = Pattern.compile("\\d+");

    static PlayerTurn parse(String nodeId, String instruction) {
        if (nodeId.equals("vote_start") && instruction.startsWith("【投票预备确认】")) {
            return new Ready();
        }
        Matcher seat = SEAT.matcher(instruction);
        if (!seat.find()) {
            throw new IllegalArgumentException("Missing referee seat");
        }
        int self = Integer.parseInt(seat.group(1));
        if (nodeId.equals("speak_" + self)) {
            Matcher limit = LIMIT.matcher(instruction);
            if (!limit.find() || Integer.parseInt(limit.group(1)) > 25) {
                throw new IllegalArgumentException("Missing speech limit");
            }
            return new Speech(seat.group(2), Integer.parseInt(limit.group(1)));
        }
        if (nodeId.equals("vote_" + self)) {
            Matcher candidates = CANDIDATES.matcher(instruction);
            if (!candidates.find()) {
                throw new IllegalArgumentException("Missing vote candidates");
            }
            Set<Integer> targets = NUMBER.matcher(candidates.group(1)).results()
                    .map(match -> Integer.parseInt(match.group()))
                    .filter(n -> n > 0 && n != self)
                    .collect(Collectors.toUnmodifiableSet());
            boolean pk = instruction.contains("禁止弃权") || instruction.contains("不能弃权");
            if (pk && targets.isEmpty()) {
                throw new IllegalArgumentException("Missing PK targets");
            }
            return new Vote(targets, pk);
        }
        throw new IllegalArgumentException("Unsupported task or seat mismatch");
    }

    record Ready() implements PlayerTurn {}

    record Vote(Set<Integer> candidates, boolean pk) implements PlayerTurn {
        String ballot(Integer target) {
            if (!pk && Integer.valueOf(0).equals(target)) {
                return "我弃权";
            }
            if (target == null || !candidates.contains(target)) {
                throw new IllegalArgumentException("Illegal vote");
            }
            return "我投" + target + "号";
        }
    }

    record Speech(String word, int limit) implements PlayerTurn {
        public Speech {
            if (word.isBlank() || limit < 1 || limit > 35) {
                throw new IllegalArgumentException("Invalid speech constraints");
            }
        }

        String check(String line) {
            if (line == null || line.isBlank() || !line.equals(line.strip()) || line.startsWith("{")
                    || line.matches("(?s).*\\R.*") || line.codePointCount(0, line.length()) > limit) {
                throw new IllegalArgumentException("Expected one short line");
            }
            // Match the referee's two-character and scattered-character checks.
            int[] chars = word.codePoints().toArray();
            for (int i = 1; i < chars.length; i++) {
                if (line.contains(new String(chars, i - 1, 2))) {
                    throw new IllegalArgumentException("Consecutive secret characters");
                }
            }
            if (word.codePoints().allMatch(c -> line.indexOf(c) >= 0)) {
                throw new IllegalArgumentException("Secret disclosed");
            }
            return line;
        }

        @Override
        public String toString() {
            return "Speech[limit=" + limit + "]";
        }
    }
}
