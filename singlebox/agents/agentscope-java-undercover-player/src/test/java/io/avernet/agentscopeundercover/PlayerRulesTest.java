package io.avernet.agentscopeundercover;

import org.junit.jupiter.api.Test;

import java.util.List;

import static org.junit.jupiter.api.Assertions.*;

class PlayerRulesTest {
    private static PlayerTask speech() {
        return new PlayerTask(PlayerTask.Kind.SPEECH, "speak_2", "", "", "", 2,
                "雨伞", 25, List.of(), true);
    }

    private static PlayerTask vote(boolean allowAbstain) {
        return new PlayerTask(PlayerTask.Kind.VOTE, "vote_2", "", "", "", 2,
                "雨伞", 10, List.of(1, 3), allowAbstain);
    }

    @Test
    void speechEnforcesSingleLineLengthAndLeakChecks() {
        assertNull(PlayerRules.validateSpeech("遇到天气变化时会拿出来。", speech()));
        assertNotNull(PlayerRules.validateSpeech("雨伞", speech()));
        assertNotNull(PlayerRules.validateSpeech("字数\n超限", speech()));
        assertNotNull(PlayerRules.validateSpeech("一二三四五六七八九十一二三四五六七八九十一二三四五六", speech()));
    }

    @Test
    void voteRequiresStrictFormatAndLegalTarget() {
        assertNull(PlayerRules.validateVote("我投3号", vote(true)));
        assertNull(PlayerRules.validateVote("我弃权", vote(true)));
        assertNotNull(PlayerRules.validateVote("投3", vote(true)));
        assertNotNull(PlayerRules.validateVote("我投2号", vote(true)));
        assertNotNull(PlayerRules.validateVote("我弃权", vote(false)));
    }
}
