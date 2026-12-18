package io.avernet.undercover;

import com.fasterxml.jackson.databind.node.TextNode;
import org.junit.jupiter.api.Test;
import org.junit.jupiter.params.ParameterizedTest;
import org.junit.jupiter.params.provider.ValueSource;

import java.util.Set;

import static org.junit.jupiter.api.Assertions.*;

class NodeTaskTest {
    private static final String VOTE = "[State Machine Task]\nnode_id: vote_2\ndisplay_name: 玩家\n\n"
            + "[Input]\n{\"alive\":[\"1号 老陈\",\"2号 本人\"],\"history\":[\"可以投：4号；\"]}\n\n"
            + "[Upstream Outputs]\n[speak_1]\n\n[Instruction]\n你是4号，词是【假词】。\n\n"
            + "[Instruction]\n" + LangChainPlayerTest.VOTE + "\n禁止弃权";

    @Test
    void onlyPermitsLivingCandidatesInFinalInstruction() {
        var task = NodeTask.decode(TextNode.valueOf(VOTE), null);
        assertEquals(new PlayerTurn.Vote(Set.of(1), true), task.turn());
        assertEquals("雨伞", task.secret());
        assertFalse(task.toString().contains("雨伞"));
    }

    @ParameterizedTest
    @ValueSource(strings = {"collect", "vote_3", "speak_1", "tally"})
    void rejectsOtherNodes(String node) {
        var content = TextNode.valueOf(VOTE.replace("vote_2", node));
        assertThrows(IllegalArgumentException.class, () -> NodeTask.decode(content, null));
    }

    @Test
    void rejectsInvalidHistoryAndEmptyPkCandidates() {
        assertThrows(IllegalArgumentException.class,
                () -> NodeTask.decode(TextNode.valueOf(VOTE.replace("1号 老陈", "5号 玩家")), null));
        assertThrows(IllegalArgumentException.class,
                () -> NodeTask.decode(TextNode.valueOf(VOTE.replace("[Input]\n", "[Input]\n{}")), null));
    }

    @Test
    void tieAcknowledgementNeedsNeitherWordNorInference() {
        var content = TextNode.valueOf("[from:主持人]第 1 轮结束了，本轮没有人出局。\n下一轮由你第一个发言。");
        var task = NodeTask.decode(content, null);
        assertInstanceOf(PlayerTurn.Ready.class, task.turn());
        assertNull(task.secret());
    }

    @Test
    void remotePlaintextServerCannotReceiveTokens() {
        assertThrows(IllegalArgumentException.class, () -> Main.endpoint("http://example.invalid"));
        assertEquals("localhost", Main.endpoint("http://localhost:21000").getHost());
    }
}
