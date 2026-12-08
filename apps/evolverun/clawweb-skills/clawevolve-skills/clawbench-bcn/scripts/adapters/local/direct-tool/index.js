const { execFile } = require("node:child_process");
const path = require("node:path");
const { promisify } = require("node:util");
const execute = promisify(execFile);

module.exports = {
  id: "bench-direct",
  register(api) {
    api.registerTool({
      name: "bench_consult",
      description: "Ask a named teammate a question through BCS Direct and receive their actual reply.",
      parameters: {
        type: "object",
        properties: { peer: { type: "string" }, question: { type: "string" } },
        required: ["peer", "question"],
        additionalProperties: false,
      },
      async execute(callId, { peer, question }, signal) {
        const script = path.resolve(__dirname, "../direct_chat.py");
        try {
          const { stdout } = await execute(process.env.BENCH_PYTHON,
            [script, callId, peer, question], { signal, maxBuffer: 4 * 1024 * 1024 });
          const receipt = JSON.parse(stdout);
          return { content: [{ type: "text", text: receipt.answer }], details: receipt };
        } catch {
          throw new Error("BCS consultation failed or interrupted; no confirmed reply.");
        }
      },
    });
  },
};
