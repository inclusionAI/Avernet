package io.avernet.agentscopeundercover;

import com.fasterxml.jackson.databind.ObjectMapper;
import org.junit.jupiter.api.Test;

import static org.junit.jupiter.api.Assertions.*;

class TaskParserTest {
    private static final ObjectMapper JSON = new ObjectMapper();

    @Test
    void parsesSpeechTaskAndKeepsOnlyVisibleUpstream() {
        String text = "[State Machine Task]\nnode_id: speak_2\n\n[Input]\n"
                + "{\"alive\":[\"1号\",\"2号\",\"3号\"]}\n\n[Upstream Outputs]\n"
                + "1号：像下雨时会用。\n\n[Instruction]\n"
                + "你是2号，你的词是【雨伞】。第1轮发言，输出一句话，不超过25字。";

        PlayerTask task = TaskParser.parse(text, null);

        assertEquals(PlayerTask.Kind.SPEECH, task.kind());
        assertEquals("speak_2", task.nodeId());
        assertEquals(2, task.seat());
        assertEquals("雨伞", task.word());
        assertEquals("1号：像下雨时会用。", task.upstream());
        assertEquals("{\"alive\":[\"1号\",\"2号\",\"3号\"]}", task.publicInput());
    }

    @Test
    void filtersVoteCandidatesByAliveSeatsAndOwnSeat() {
        String text = "[State Machine Task]\nnode_id: vote_2\n\n[Input]\n"
                + "{\"alive\":[\"1号\",\"2号\",\"4号\"]}\n\n[Upstream Outputs]\n"
                + "\n\n[Instruction]\n你是2号，词是【雨伞】。\n可以投：1号、3号、4号；不能投自己。";

        PlayerTask task = TaskParser.parse(text, null);

        assertEquals(PlayerTask.Kind.VOTE, task.kind());
        assertEquals(java.util.List.of(1, 4), task.allowedTargets());
        assertTrue(task.allowAbstain());
    }

    @Test
    void parsesReadyTaskWithoutPrivateWord() {
        PlayerTask task = TaskParser.parse(
                "[State Machine Task]\nnode_id: vote_start\n\n[Input]\n{}\n\n[Upstream Outputs]\n"
                        + "\n\n[Instruction]\n投票开始，请大家投出一票。", null);

        assertEquals(PlayerTask.Kind.READY, task.kind());
        assertEquals(0, task.seat());
    }

    @Test
    void eulogyUsesOnlyTheSavedSessionPrivateWord() {
        PlayerTask previous = new PlayerTask(PlayerTask.Kind.SPEECH, "speak_2", "", "", "",
                2, "雨伞", 25, java.util.List.of(), true);

        PlayerTask task = TaskParser.parse("你在第2轮被投出局了。请说一句遗言，不超过60个字。", previous);

        assertEquals(PlayerTask.Kind.EULOGY, task.kind());
        assertEquals(2, task.seat());
        assertEquals("雨伞", task.word());
        assertEquals(60, task.maxChars());
    }

    @Test
    void rejectsMissingCanonicalSessionInformationElsewhereInRuntimeContract() {
        assertThrows(IllegalArgumentException.class, () -> TaskParser.parse(
                "[State Machine Task]\nnode_id: vote_2\n\n[Input]\n"
                        + "not-json\n\n[Upstream Outputs]\n\n[Instruction]\n你是2号，词是【雨伞】。",
                null));
    }
}
