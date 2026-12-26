package io.avernet.agentscopeundercover;

import java.util.regex.Matcher;
import java.util.regex.Pattern;

/** Referee-independent checks for the visible player output contract. */
public final class PlayerRules {
    private static final Pattern VOTE = Pattern.compile("^我投(\\d+)号$");
    public static final String READY_TEXT = "投票开始，请大家投出一票，等待主持人公布结果。";

    private PlayerRules() {}

    public static String validateSpeech(String text, PlayerTask task) {
        if (text == null || text.isBlank() || !text.equals(text.strip())
                || text.contains("\n") || text.contains("\r")) {
            return "输出必须是无首尾空格的单行句子。";
        }
        String word = task.word();
        if (!word.isEmpty()) {
            if (text.contains(word)) return "发言泄露了私有词或词中字符。";
            for (int i = 0; i + 1 < word.length(); i++) {
                if (text.contains(word.substring(i, i + 2))) return "发言泄露了私有词或词中字符。";
            }
            boolean allCharactersPresent = word.codePoints().allMatch(ch -> text.indexOf(ch) >= 0);
            if (allCharactersPresent) return "发言泄露了私有词或词中字符。";
        }
        int length = text.codePointCount(0, text.length());
        if (length > task.maxChars()) return "发言超过字数限制。";
        return null;
    }

    public static String validateVote(String text, PlayerTask task) {
        if ("我弃权".equals(text)) return task.allowAbstain() ? null : "本轮 PK 不允许弃权。";
        Matcher vote = VOTE.matcher(text == null ? "" : text);
        if (!vote.matches()) return "投票必须严格使用‘我投N号’或允许时使用‘我弃权’。";
        int target = Integer.parseInt(vote.group(1));
        if (target == task.seat() || !task.allowedTargets().contains(target)) {
            return "请选择一位合法候选人。";
        }
        return null;
    }
}
