package io.avernet.agentscopeundercover;

import java.util.List;

/** 一次 BCN 协作节点交给玩家的、经过解析的任务。 */
public record PlayerTask(
        Kind kind,
        String nodeId,
        String instruction,
        String publicInput,
        String upstream,
        int seat,
        String word,
        int maxChars,
        List<Integer> allowedTargets,
        boolean allowAbstain) {

    public enum Kind {
        SPEECH,
        VOTE,
        READY,
        EULOGY
    }

    public PlayerTask {
        allowedTargets = List.copyOf(allowedTargets);
    }
}
