package io.avernet.undercover;

import dev.langchain4j.data.message.AiMessage;
import dev.langchain4j.model.chat.ChatModel;
import dev.langchain4j.model.chat.request.ChatRequest;
import dev.langchain4j.model.chat.response.ChatResponse;
import org.junit.jupiter.api.Test;
import org.junit.jupiter.params.ParameterizedTest;
import org.junit.jupiter.params.provider.ValueSource;

import java.util.ArrayList;
import java.util.List;

import static org.junit.jupiter.api.Assertions.*;

class LangChainPlayerTest {
    static final String VOTE = "第 1 轮投票。或「我弃权」，不超过 10 字。\n"
            + "你是 2 号，词是【雨伞】。全场：1号、2号、3号。\n可以投：1号、3号；不能投自己。";
    static final String SPEAK = "你是 2 号，你的词是【雨伞】。第 1 轮。\n输出一句话，不超过 25 字。";
    final List<ChatRequest> calls = new ArrayList<>();

    LangChainPlayer player(String response) {
        return new LangChainPlayer(new ChatModel() {
            @Override
            public ChatResponse doChat(ChatRequest request) {
                calls.add(request);
                return ChatResponse.builder().aiMessage(AiMessage.from(response)).build();
            }
        });
    }

    @Test
    void rendersOnlyTheSeatAndIgnoresVotePrelude() {
        var player = player("{\"target\":3}");
        assertEquals("我投3号", player.answer("vote_2", VOTE, "公开记录", "预备确认"));
        String prompt = calls.get(0).messages().toString();
        assertTrue(prompt.contains("公开记录"));
        assertFalse(prompt.contains("预备确认"));
    }

    @Test
    void readyNeedsNoInference() {
        assertEquals("投票开始，请大家投出一票，等待主持人公布结果。",
                player("").answer("vote_start", "【投票预备确认】", "", ""));
        assertTrue(calls.isEmpty());
    }

    @Test
    void onlyOrdinaryVotesAllowAbstention() {
        var player = player("{\"target\":0}");
        assertEquals("我弃权", player.answer("vote_2", VOTE, "{}", ""));
        assertThrows(IllegalArgumentException.class,
                () -> player.answer("vote_2", VOTE + "\n禁止弃权", "{}", ""));
    }

    @ParameterizedTest
    @ValueSource(ints = {2, 4, -1})
    void publicHistoryCannotAuthorizeTargets(int target) {
        var player = player("{\"target\":" + target + "}");
        assertThrows(IllegalArgumentException.class,
                () -> player.answer("vote_2", VOTE, "可以投：2号、4号；", ""));
    }

    @Test
    void rejectsMismatchedNodeBeforeCallingModel() {
        assertThrows(IllegalArgumentException.class, () -> player("").answer("vote_1", VOTE, "", ""));
        assertTrue(calls.isEmpty());
    }

    @Test
    void speechUsesOnlyCurrentContext() {
        var player = player("天气变化时会带着。");
        assertEquals("天气变化时会带着。", player.answer("speak_2", SPEAK, "第一局", "前序线索"));
        assertTrue(calls.get(0).messages().toString().contains("前序线索"));
        player.answer("speak_2", SPEAK.replace("雨伞", "帽子"), "第二局", "");
        String next = calls.get(1).messages().toString();
        assertFalse(next.contains("雨伞"));
        assertFalse(next.contains("第一局"));
    }

    @ParameterizedTest
    @ValueSource(strings = {"雨伞", "下雨时用的伞。", "一句\n两句", "", "   ", "{\"line\":\"线索\"}"})
    void blocksInvalidClues(String line) {
        assertThrows(IllegalArgumentException.class, () -> new PlayerTurn.Speech("雨伞", 25).check(line));
    }

    @Test
    void matchesPythonCodePointLengthAndPartialLeaks() {
        var speech = new PlayerTurn.Speech("自行车", 25);
        assertEquals("🌂".repeat(25), speech.check("🌂".repeat(25)));
        assertThrows(IllegalArgumentException.class, () -> speech.check("长".repeat(26)));
        assertThrows(IllegalArgumentException.class, () -> speech.check("自行准备。"));
        assertFalse(speech.toString().contains("自行车"));
    }
}
