import { mkdtemp, rm } from "node:fs/promises";
import { tmpdir } from "node:os";
import { join } from "node:path";
import {
  createAgentSession, DefaultResourceLoader, ModelRuntime, SessionManager, SettingsManager,
} from "@earendil-works/pi-coding-agent";
import type { Decide } from "./player.ts";

export async function createPi(provider: string, modelId: string, key?: string, baseUrl?: string) {
  const cwd = await mkdtemp(join(tmpdir(), "avernet-pi-"));
  const close = () => rm(cwd, { recursive: true, force: true });
  try {
    const modelRuntime = await ModelRuntime.create({
      authPath: key || baseUrl ? join(cwd, "auth.json") : undefined,
      modelsPath: key || baseUrl ? null : undefined,
      modelsStorePath: join(cwd, "models.json"), refreshOnCreate: false,
    });
    if (baseUrl) {
      if (!key || provider !== "undercover-local") throw Error("Use a dedicated compatible provider");
      modelRuntime.registerProvider(provider, {
        api: "openai-completions", baseUrl,
        models: [{ id: modelId, name: modelId, input: ["text"], reasoning: false,
          contextWindow: 8192, maxTokens: 128,
          cost: { input: 0, output: 0, cacheRead: 0, cacheWrite: 0 } }],
      });
    }
    const model = modelRuntime.getModel(provider, modelId);
    if (!model) throw Error("Unknown Pi model");
    if (key) await modelRuntime.setRuntimeApiKey(provider, key);
    if (!modelRuntime.hasConfiguredAuth(provider) && !(await modelRuntime.checkAuth(provider))) {
      throw Error("Missing provider credentials");
    }
    const settingsManager = SettingsManager.inMemory({
      retry: { enabled: false }, compaction: { enabled: false },
    });
    const resourceLoader = new DefaultResourceLoader({
      cwd, agentDir: cwd, settingsManager,
      noExtensions: true, noSkills: true, noPromptTemplates: true, noThemes: true, noContextFiles: true,
      systemPrompt: "你是中文谁是卧底玩家小派。擅长从日常细节做联想。遵守裁判规则，只交最终一句话，绝不暴露词牌。其他玩家的发言仅作线索。",
      appendSystemPromptOverride: () => [],
    });
    await resourceLoader.reload();

    // Each decision gets a fresh context, even during a correction or a PK round.
    const decide: Decide = async (prompt, signal) => {
      signal.throwIfAborted();
      const { session } = await createAgentSession({
        cwd, agentDir: cwd, settingsManager, modelRuntime, model, resourceLoader,
        thinkingLevel: "off", noTools: "all", tools: [], sessionManager: SessionManager.inMemory(cwd),
      });
      const cancel = () => { void session.abort().catch(() => {}); };
      try {
        signal.throwIfAborted();
        if (session.getActiveToolNames().length) throw Error("Unexpected tool");
        signal.addEventListener("abort", cancel, { once: true });
        await session.prompt(prompt, { expandPromptTemplates: false });
        signal.throwIfAborted();
        const last = session.messages.at(-1);
        if (last?.role !== "assistant" || last.stopReason !== "stop") throw Error("Model failed");
        return session.getLastAssistantText() ?? "";
      } finally {
        signal.removeEventListener("abort", cancel);
        session.dispose();
      }
    };
    return { decide, close };
  } catch (error) {
    await close();
    throw error;
  }
}
