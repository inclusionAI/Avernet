const { execFile } = require("node:child_process");
const path = require("node:path");
const { promisify } = require("node:util");
const execute = promisify(execFile);

async function consult(config, callId, peer, question, signal) {
  // Use the configured absolute helper path even when OpenClaw relocates the plugin.
  const env = { ...process.env, BOT_DATA_DIR: config.profile, BCS_IGNORE_CREDENTIALS: "1" };
  delete env.BCN_BOT_TOKEN;
  delete env.BCN_AUTH_MODE;
  try {
    const { stdout } = await execute(config.python,
      [config.helper, config.directory, "consult", callId, peer, question], { env, signal, maxBuffer: 4 * 1024 * 1024 });
    const receipt = JSON.parse(stdout);
    return { content: [{ type: "text", text: receipt.answer }], details: receipt };
  } catch {
    // Do not expose subprocess stderr, paths, or credentials to the model.
    throw new Error("BCS consultation failed or interrupted; no confirmed reply.");
  }
}

module.exports = {
  id: "bench-direct",
  register(api) {
    const config = api.pluginConfig;
    // Catalog loading can happen in a host with no per-process Bench environment.
    if (!config || ![config.python, config.helper, config.directory, config.profile].every(value =>
      typeof value === "string" && path.isAbsolute(value))) return;
    const peers = config.peers;
    if (!Array.isArray(peers) || !peers.length) return;
    api.registerTool({
      name: "bench_consult",
      description: "Ask a named teammate through BCS Direct and receive their actual reply.",
      parameters: {
        type: "object",
        properties: {
          peer: {
            type: "string",
            enum: peers.map(p => p.alias),
            description: peers.map(p => [p.alias, p.name, p.summary].filter(Boolean).join(" — ")).join("\n"),
          },
          question: { type: "string" },
        },
        required: ["peer", "question"],
        additionalProperties: false,
      },
      execute(callId, { peer, question }, signal) {
        return consult(config, callId, peer, question, signal);
      },
    });
  },
};
