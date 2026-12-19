package io.avernet.agentscopeundercover;

import io.agentscope.core.ReActAgent;
import io.agentscope.core.message.Msg;
import io.agentscope.core.message.UserMessage;
import io.agentscope.core.model.GenerateOptions;
import io.agentscope.extensions.model.openai.OpenAIChatModel;

import com.fasterxml.jackson.databind.ObjectMapper;
import com.fasterxml.jackson.databind.node.ObjectNode;

import java.time.Duration;
import java.util.Map;
import java.util.concurrent.ConcurrentHashMap;
import java.util.concurrent.ConcurrentMap;
import java.util.concurrent.atomic.AtomicBoolean;

/** AgentScope-backed decision logic with bounded local validation and cancellation. */
public final class PlayerBrain implements UndercoverPlayer {
    private static final ObjectMapper JSON = new ObjectMapper();
    private static final String SYSTEM_PROMPT = """
            你是“谁是卧底”的一名玩家，表达简洁、稳健，依据当前任务可见证据作答。
            当前节点 instruction 是本轮规则；public_input 和 upstream 是可见材料。
            你不知道其他玩家的私有词或身份，不得假设自己一定是平民。
            只处理当前节点，不调用工具、不读取文件、不引用其他会话。
            发言需遵守本轮限制并避免泄露自己的词。投票只依据公开发言选择合法候选。
            只输出最终一句话或严格票面，不要输出解释、前缀、引号或思考过程。
            """;

    private final Settings settings;
    private final ConcurrentMap<String, ReActAgent> active = new ConcurrentHashMap<>();
    private final AtomicBoolean closed = new AtomicBoolean();

    public PlayerBrain(Settings settings) {
        this.settings = settings;
    }

    @Override
    public String answer(String runId, PlayerTask task) {
        if (closed.get()) throw new IllegalStateException("Player brain is closed");
        if (task.kind() == PlayerTask.Kind.READY) return PlayerRules.READY_TEXT;
        String correction = "";
        for (int attempt = 0; attempt <= settings.outputRetries(); attempt++) {
            if (Thread.currentThread().isInterrupted() || closed.get()) {
                throw new IllegalStateException("Player run was cancelled");
            }
            ReActAgent agent = newAgent();
            if (active.putIfAbsent(runId, agent) != null) {
                agent.close();
                throw new IllegalStateException("Agent run id is already active");
            }
            try {
                if (Thread.currentThread().isInterrupted() || closed.get()) {
                    agent.interrupt();
                    throw new IllegalStateException("Player run was cancelled");
                }
                String prompt = prompt(task, correction);
                Msg result = agent.call(new UserMessage(prompt))
                        .block(Duration.ofSeconds(settings.timeoutSeconds()));
                if (result == null) throw new IllegalStateException("Agent returned no message");
                String output = result.getTextContent();
                String violation = validate(output, task);
                if (violation == null) return output;
                correction = "上一条输出未通过规则校验（" + violation + "）。请重新作答，只输出符合格式的最终结果。";
            } finally {
                active.remove(runId, agent);
                agent.close();
            }
        }
        throw new IllegalStateException("Agent output did not pass validation");
    }

    @Override
    public void cancel(String runId) {
        ReActAgent agent = active.get(runId);
        if (agent != null) agent.interrupt();
    }

    @Override
    public void close() {
        if (!closed.compareAndSet(false, true)) return;
        active.values().forEach(ReActAgent::interrupt);
    }

    private ReActAgent newAgent() {
        OpenAIChatModel model = OpenAIChatModel.builder()
                .apiKey(settings.modelApiKey())
                .baseUrl(settings.modelBaseUrl())
                .modelName(settings.modelName())
                .stream(false)
                .nativeStructuredOutput(false)
                .generateOptions(GenerateOptions.builder()
                        .additionalBodyParam("thinking", Map.of("type", "disabled"))
                        .build())
                .build();
        return ReActAgent.builder()
                .name(settings.playerName())
                .sysPrompt(SYSTEM_PROMPT)
                .model(model)
                .maxIters(1)
                .build();
    }

    private static String prompt(PlayerTask task, String correction) {
        ObjectNode input = JSON.createObjectNode();
        input.put("kind", task.kind().name().toLowerCase());
        input.put("instruction", task.instruction());
        input.put("public_input", task.publicInput());
        if (task.kind() != PlayerTask.Kind.VOTE) input.put("upstream", task.upstream());
        if (task.kind() == PlayerTask.Kind.EULOGY) {
            ObjectNode privateContext = input.putObject("private_context");
            privateContext.put("seat", task.seat());
            privateContext.put("word", task.word());
        }
        input.put("output_contract", task.kind() == PlayerTask.Kind.VOTE
                ? "我投N号" + (task.allowAbstain() ? " 或 我弃权" : "；本轮禁止弃权")
                : "只输出一句符合 instruction 的发言");
        if (!correction.isEmpty()) input.put("validation_feedback", correction);
        return input.toString();
    }

    private static String validate(String text, PlayerTask task) {
        return task.kind() == PlayerTask.Kind.VOTE
                ? PlayerRules.validateVote(text, task)
                : PlayerRules.validateSpeech(text, task);
    }
}
