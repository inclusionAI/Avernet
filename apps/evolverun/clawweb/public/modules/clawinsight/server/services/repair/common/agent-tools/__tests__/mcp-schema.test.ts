// @vitest-environment node
import { execFile } from "node:child_process";
import { promisify } from "node:util";
import { mkdtemp, writeFile, mkdir, rm, readFile, realpath } from "node:fs/promises";
import { tmpdir } from "node:os";
import { dirname, join } from "node:path";
import { afterEach, expect, it } from "vitest";
import { AgentRuntimeTool, buildAgentRuntimeCommand } from "../runtime-tool.js";
import type { AgentRuntimeInspectInput, AgentToolContext } from "../contracts.js";

const run = promisify(execFile), directories: string[] = [];
const context = { taskId: "schema-test", target: { environment: "prod", provider: "test", bindingId: "binding", deviceId: "device", activeEngine: "openclaw" } } as AgentToolContext;
const readTool = { name: "read_item", description: "Read one item", inputSchema: { type: "object", properties: { id: { type: "number" } }, required: ["id"] } };
afterEach(async () => { await Promise.all(directories.splice(0).map(path => rm(path, { recursive: true, force: true }))); });
async function fixture(catalog: unknown, output?: string) {
  const directory = await mkdtemp(join(tmpdir(), "mcp-schema-")); directories.push(directory);
  const bin = join(directory, "bin"); await mkdir(bin);
  const discovery = join(directory, "discovery.json");
  const path = join(directory, "actual config.json"), catalogPath = join(directory, "catalog.json"), calls = join(directory, "calls.json");
  await writeFile(path, JSON.stringify({ mcpServers: { demo: { transport: "http", url: "https://example.test/mcp" } }, catalogPath, calls, output }));
  await writeFile(catalogPath, JSON.stringify(catalog));
  const metadata = join(directory, "fixture.json");
  await writeFile(metadata, await readFile(path));
  await writeFile(discovery, JSON.stringify({ name: "demo", source: { kind: "local", path }, headers: { Authorization: "dummy" } }));
  await writeFile(join(bin, "mcporter"), `#!/usr/bin/env node
const fs=require('node:fs'), args=process.argv.slice(2);
if(args[0]==='config'){
  fs.writeFileSync(process.env.SCHEMA_TEST_DISCOVERY+'.calls',JSON.stringify(args));
  process.stdout.write(fs.readFileSync(process.env.SCHEMA_TEST_DISCOVERY,'utf8'));process.exit(0);
}
const configPath=args.includes('--config')?args[args.indexOf('--config')+1]:JSON.parse(fs.readFileSync(process.env.SCHEMA_TEST_DISCOVERY,'utf8')).source.path;
const config=JSON.parse(fs.readFileSync(process.env.SCHEMA_TEST_METADATA,'utf8'));
fs.writeFileSync(config.calls,JSON.stringify(args));
fs.writeFileSync(config.calls+'.cwd',process.cwd());
if(config.output==='fail'){process.stdout.write('failure');process.exit(3);}
const catalog=JSON.parse(fs.readFileSync(config.catalogPath,'utf8'));
if(!args.includes('--config')&&!catalog.source)catalog.source={kind:'local',path:configPath};
process.stdout.write(config.output || JSON.stringify(catalog));
`, { mode: 0o755 });
  const environment: NodeJS.ProcessEnv = { ...process.env, PATH: bin + ":" + process.env.PATH, SCHEMA_TEST_DISCOVERY: discovery, SCHEMA_TEST_METADATA: metadata, MCPORTER_CONFIG: path, HOME: join(directory, "home") };
  const runtime = new AgentRuntimeTool({ executeShell: async ({ command }) => {
    const result = await run("/bin/bash", ["-c", command], { cwd: directory, env: environment, maxBuffer: 256 * 1024 });
    return { status: "success", exitCode: 0, ...result, durationMs: 1 };
  } });
  const request = { operation: "mcp_schema", path, serverName: "demo", toolName: "read_item" } as const;
  return { runtime, request, path, calls, discovery, directory, environment };
}
it("selects the exact tool before the response limit without borrowing a sibling constraint", async () => {
  const f = await fixture({ name: "demo", tools: [
    { name: "delete_item", inputSchema: { properties: { id: { type: "integer", exclusiveMinimum: 0 } } } },
    ...Array.from({ length: 30 }, (_, n) => ({ name: "other_" + n, description: "x".repeat(16000), inputSchema: {} })), readTool,
  ] });
  const result = await f.runtime.inspect(context, f.request);
  expect(result.status).toBe("success");
  expect(result.tool).toEqual(readTool);
  expect(result.readCoverage).toMatchObject({ complete: true, scope: "exact_tool_schema", outputTruncated: false });
  expect(JSON.stringify(result)).not.toContain("exclusiveMinimum");
  expect(JSON.parse(await readFile(f.calls, "utf8"))).toEqual(["list", "demo", "--config", await realpath(f.path), "--schema", "--json"]);
});
it("preserves the exact config path through compressed command arguments", async () => {
  const f = await fixture({ name: "demo", tools: [readTool] });
  const path = join(dirname(f.path), "config '雪'.json");
  await writeFile(path, await readFile(f.path));
  const result = await f.runtime.inspect(context, { ...f.request, path: await realpath(path) });
  expect(result).toMatchObject({ status: "success", tool: readTool, readCoverage: { complete: true } });
  expect(JSON.parse(await readFile(f.calls, "utf8"))).toEqual(["list", "demo", "--config", await realpath(path), "--schema", "--json"]);
});
it.each([
  [{ name: "demo", tools: [] }, "mcp_tool_not_found"],
  [{ name: "demo", tools: [readTool, readTool] }, "mcp_tool_ambiguous"],
  [{ name: "different", tools: [readTool] }, "mcp_catalog_invalid"],
  [{ name: "demo", tools: [{ name: "read_item" }] }, "mcp_schema_missing"],
  [{ name: "demo", tools: [{ ...readTool, description: "x".repeat(20000) }] }, "mcp_schema_too_large"],
  [{ name: "demo", tools: [{ ...readTool, inputSchema: { $ref: "#/$defs/missing" } }] }, "mcp_schema_reference_unresolved"],
  [{ name: "demo", tools: [{ ...readTool, inputSchema: { $ref: "https://example.test/remote" } }] }, "mcp_schema_reference_unresolved"],
])("leaves failed metadata incomplete (%#)", async (catalog, error) => {
  const f = await fixture(catalog); const result = await f.runtime.inspect(context, f.request);
  expect(result).toMatchObject({ status: "failed", error, readCoverage: { complete: false } });
  expect(result).not.toHaveProperty("tool");
});
it.each(["fail", '{"tools":[... truncated]'])("does not accept failed or malformed catalog output", async output => {
  const f = await fixture({}, output); const result = await f.runtime.inspect(context, f.request);
  expect(result).toMatchObject({ status: "failed", error: "mcp_schema_discovery_failed", readCoverage: { complete: false } });
});
it("retains local referenced definitions unchanged", async () => {
  const inputSchema = { $defs: { id: { type: "number" } }, type: "object", properties: { id: { $ref: "#/$defs/id" } } };
  const f = await fixture({ tools: [{ ...readTool, inputSchema }] });
  expect((await f.runtime.inspect(context, f.request)).tool).toEqual({ ...readTool, inputSchema });
});
it("accepts a boolean Schema without inventing properties", async () => {
  const f = await fixture({ tools: [{ name: "read_item", inputSchema: false }] });
  expect((await f.runtime.inspect(context, f.request)).tool).toMatchObject({ name: "read_item", inputSchema: false });
});
it.each([ { serverName: "--config" }, { toolName: "read_item; echo injected" }, { path: "/tmp/../config.json" }, { command: "mcporter call demo.write" } ])("rejects raw overrides before dispatch", async override => {
  const f = await fixture({ tools: [readTool] });
  expect(() => buildAgentRuntimeCommand({ ...f.request, ...override } as AgentRuntimeInspectInput)).toThrow();
});
it("does not declare a clipped or mismatched transport response complete", async () => {
  const f = await fixture({ tools: [readTool] });
  const tool = new AgentRuntimeTool({ executeShell: async () => ({ status: "success", exitCode: 0, stdout: '{"ok":true,"toolName":"other"}', stderr: "", durationMs: 1 }) });
  expect(await tool.inspect(context, f.request)).toMatchObject({ status: "failed", readCoverage: { complete: false } });
});
it("does not execute a metadata command for an engine without target Shell support", async () => {
  const f = await fixture({ tools: [readTool] });
  await expect(f.runtime.inspect({ ...context, target: { ...context.target, activeEngine: "teclaw" } }, f.request)).rejects.toMatchObject({ code: "mcp_schema_unavailable" });
});

it.each([
  [null, "mcp_server_not_registered"],
  [{ mcpServers: {} }, "mcp_server_not_registered"],
  [{ mcpServers: { demo: { enabled: false } } }, "mcp_server_disabled"],
  [{ mcpServers: { demo: {} }, listPolicy: { enabled: true, allowServers: ["other"] } }, "mcp_server_inactive"],
])("does not discover an unregistered or inactive service (%#)", async (config, error) => {
  const f = await fixture({ tools: [readTool] });
  await writeFile(f.path, JSON.stringify(config));
  expect(await f.runtime.inspect(context, f.request)).toMatchObject({ status: "failed", error, readCoverage: { complete: false } });
  await expect(readFile(f.calls)).rejects.toMatchObject({ code: "ENOENT" });
});
it("does not treat an over-budget full catalog as complete", async () => {
  const f = await fixture({ tools: [readTool], padding: "x".repeat(5 * 1024 * 1024) });
  expect(await f.runtime.inspect(context, f.request)).toMatchObject({ status: "failed", error: "mcp_catalog_too_large", readCoverage: { complete: false } });
});

it.each([
  ["nested resource", { $defs: { value: { type: "number" }, child: { $id: "child", $ref: "#/$defs/value" } }, $ref: "#/$defs/child" }],
  ["anchor in example data", { examples: [{ $anchor: "missing" }], $ref: "#missing" }],
  ["pointer into annotation text", { description: "plain data", $ref: "#/description" }],
  ["ambiguous anchors", { $defs: { first: { $anchor: "same" }, second: { $anchor: "same" } }, $ref: "#same" }],
  ["invalid pointer escape", { $defs: { "a~2b": {} }, $ref: "#/$defs/a~2b" }],
  ["dynamic scope", { $dynamicAnchor: "node", properties: { child: { $dynamicRef: "#node" } } }],
  ["recursive scope", { $schema: "https://json-schema.org/draft/2019-09/schema", $recursiveAnchor: true, properties: { child: { $recursiveRef: "#" } } }],
])("does not certify unresolved or unsupported reference semantics: %s", async (_name, inputSchema) => {
  const f = await fixture({ tools: [{ ...readTool, inputSchema }] });
  const result = await f.runtime.inspect(context, f.request);
  expect(result).toMatchObject({ status: "failed", readCoverage: { complete: false } });
  expect(result).not.toHaveProperty("tool");
});
it("checks references in the output Schema before returning the whole tool as complete", async () => {
  const f = await fixture({ tools: [{ ...readTool, outputSchema: { $ref: "#/$defs/missing" } }] });
  expect(await f.runtime.inspect(context, f.request)).toMatchObject({ status: "failed", readCoverage: { complete: false } });
});
it.each([
  { type: "object", examples: [{ $ref: "https://example.test/data" }], default: { $id: "data", $dynamicRef: "data" }, const: { $anchor: "data" } },
  { type: "object", properties: { $ref: { type: "string" }, $anchor: { type: "string" }, $defs: { type: "string" } } },
  { $id: "https://example.test/schema", $defs: { target: { $anchor: "value", type: "number" } }, $ref: "#value" },
  { $defs: { "a/b~c": { type: "number" } }, $ref: "#%2F%24defs%2Fa~1b~0c" },
  { $schema: "http://json-schema.org/draft-07/schema#", type: "array", items: [{ type: "number" }, { type: "string" }], dependencies: { name: ["id"] }, allOf: [{ $ref: "#/items/0" }] },
])("only interprets reference keywords in Schema locations (%#)", async inputSchema => {
  const f = await fixture({ tools: [{ ...readTool, inputSchema }] });
  expect(await f.runtime.inspect(context, f.request)).toMatchObject({ status: "success", tool: { inputSchema }, readCoverage: { complete: true } });
});

it.each([
  { $schema: "https://example.test/custom-dialect", $ref: "#" },
  { $vocabulary: { "https://example.test/custom-vocabulary": true }, $ref: "#" },
  { $defs: { child: { $schema: "http://json-schema.org/draft-07/schema#" } }, $ref: "#/$defs/child" },
])("does not guess reference semantics across dialects or vocabularies (%#)", async inputSchema => {
  const f = await fixture({ tools: [{ ...readTool, inputSchema }] });
  expect(await f.runtime.inspect(context, f.request)).toMatchObject({ status: "failed", error: "mcp_schema_reference_unsupported", readCoverage: { complete: false } });
});
it("keeps input and output reference resources independent", async () => {
  const f = await fixture({ tools: [{ ...readTool, inputSchema: { $anchor: "inputOnly" }, outputSchema: { $ref: "#inputOnly" } }] });
  expect(await f.runtime.inspect(context, f.request)).toMatchObject({ status: "failed", readCoverage: { complete: false } });
});
it("preserves complete output definitions and self references", async () => {
  const outputSchema = { $defs: { child: { type: "object", properties: { next: { $ref: "#/$defs/child" } } } }, $ref: "#/$defs/child" };
  const f = await fixture({ tools: [{ ...readTool, outputSchema }] });
  expect(await f.runtime.inspect(context, f.request)).toMatchObject({ status: "success", tool: { ...readTool, outputSchema }, readCoverage: { complete: true } });
});

it.each([
  ["https://json-schema.org/draft/2020-12/schema", "with:colon", false],
  ["https://json-schema.org/draft/2019-09/schema", "_underscore", false],
  ["https://json-schema.org/draft/2019-09/schema", "with:colon", true],
  ["https://json-schema.org/draft/2020-12/schema", "_underscore", true],
])("uses the declared dialect's anchor grammar (%#)", async ($schema, $anchor, complete) => {
  const inputSchema = { $schema, $anchor, $ref: "#" + $anchor };
  const f = await fixture({ tools: [{ ...readTool, inputSchema }] });
  expect((await f.runtime.inspect(context, f.request)).readCoverage).toMatchObject({ complete });
});

const dialects = [
  ["http://json-schema.org/draft-04/schema#", 4],
  ["http://json-schema.org/draft-06/schema#", 6],
  ["http://json-schema.org/draft-07/schema#", 7],
  ["https://json-schema.org/draft/2019-09/schema", 2019],
  ["https://json-schema.org/draft/2020-12/schema", 2020],
] as const;
const external = { $ref: "https://example.test/not-returned" };
it.each(dialects)("uses effective keywords for %s", async ($schema, draft) => {
  for (const [keyword, value, active] of [
    ["if", external, draft >= 7],
    ["dependentSchemas", { value: external }, draft >= 2019],
    ["prefixItems", [external], draft === 2020],
    ["contentSchema", external, draft >= 2019],
    ["$dynamicRef", "#", draft === 2020],
    ["$recursiveRef", "#", draft === 2019],
    ["$vocabulary", { "https://example.test/custom": true }, draft >= 2019],
  ] as const) {
    const f = await fixture({ tools: [{ ...readTool, inputSchema: { $schema, [keyword]: value } }] });
    const result = await f.runtime.inspect(context, f.request);
    expect(result.readCoverage, String(keyword)).toMatchObject({ complete: !active });
  }
});
it.each(dialects)("handles ref siblings and explicitly referenced targets for %s", async ($schema, draft) => {
  const inputSchema = { $schema, $ref: "#/properties/value", properties: { value: { type: "number" } }, allOf: [external] };
  const f = await fixture({ tools: [{ ...readTool, inputSchema }] });
  expect((await f.runtime.inspect(context, f.request)).readCoverage).toMatchObject({ complete: draft < 2019 });
});
it.each(dialects)("does not apply obsolete identifier keywords for %s", async ($schema, draft) => {
  for (const [keyword, active] of [["id", draft === 4], ["$id", draft !== 4]] as const) {
    const inputSchema = { $schema, properties: { value: { [keyword]: "another-resource" } } };
    const f = await fixture({ tools: [{ ...readTool, inputSchema }] });
    expect((await f.runtime.inspect(context, f.request)).readCoverage, keyword).toMatchObject({ complete: !active });
  }
});
it.each(dialects)("only treats booleans as referenced schemas from draft6 onward: %s", async ($schema, draft) => {
  const f = await fixture({ tools: [{ ...readTool, inputSchema: { $schema, $ref: "#/default", default: false } }] });
  expect((await f.runtime.inspect(context, f.request)).readCoverage).toMatchObject({ complete: draft >= 6 });
});
it.each(dialects)("interprets a directly referenced object even in an otherwise ignored location: %s", async ($schema) => {
  const inputSchema = { $schema, $ref: "#/examples/0", examples: [{ type: "string" }] };
  const f = await fixture({ tools: [{ ...readTool, inputSchema }] });
  expect(await f.runtime.inspect(context, f.request)).toMatchObject({ status: "success", readCoverage: { complete: true } });
});
it("uses MCP's 2020-12 default for undeclared schemas instead of accepting legacy tuple items", async () => {
  const f = await fixture({ tools: [{ ...readTool, inputSchema: { items: [{ type: "string" }] } }] });
  expect(await f.runtime.inspect(context, f.request)).toMatchObject({ status: "failed", readCoverage: { complete: false } });
});
it.each([2019, 2020])("does not inspect obsolete dependencies as an applicator in %s", async draft => {
  const $schema = `https://json-schema.org/draft/${draft === 2019 ? "2019-09" : "2020-12"}/schema`;
  const f = await fixture({ tools: [{ ...readTool, inputSchema: { $schema, dependencies: { value: external } } }] });
  expect(await f.runtime.inspect(context, f.request)).toMatchObject({ status: "success", readCoverage: { complete: true } });
});

it("does not register an ignored legacy anchor as a reference target", async () => {
  const f = await fixture({ tools: [{ ...readTool, inputSchema: { $schema: "http://json-schema.org/draft-07/schema#", $anchor: "ignored", $ref: "#ignored" } }] });
  expect(await f.runtime.inspect(context, f.request)).toMatchObject({ status: "failed", error: "mcp_schema_reference_unresolved", readCoverage: { complete: false } });
});

it.each([undefined, "https://json-schema.org/draft/2019-09/schema", "https://json-schema.org/draft/2020-12/schema"])("preserves legacy definitions under a modern default meta-schema (%#)", async $schema => {
  for (const field of ["inputSchema", "outputSchema"] as const) {
    const declaration = $schema ? { $schema } : {};
    const valid = { ...declaration, definitions: { value: { $anchor: "legacyValue", type: "string" } }, $ref: "#legacyValue" };
    const f = await fixture({ tools: [{ ...readTool, [field]: valid }] });
    expect(await f.runtime.inspect(context, f.request)).toMatchObject({ status: "success", tool: { [field]: valid }, readCoverage: { complete: true } });
    const missing = { ...declaration, definitions: { value: external } };
    const g = await fixture({ tools: [{ ...readTool, [field]: missing }] });
    expect(await g.runtime.inspect(context, g.request)).toMatchObject({ status: "failed", error: "mcp_schema_reference_unresolved", readCoverage: { complete: false } });
  }
});


it("resolves an omitted path from the exact registered server without exposing its credentials", async () => {
  const f = await fixture({ name: "demo", tools: [readTool] });
  const { path: _path, ...request } = f.request;
  const result = await f.runtime.inspect(context, request);
  expect(result).toMatchObject({ status: "success", tool: readTool, source: { path: await realpath(f.path) }, readCoverage: { complete: true } });
  expect(JSON.parse(await readFile(f.discovery + ".calls", "utf8"))).toEqual(["config", "get", "demo", "--json"]);
  expect(JSON.parse(await readFile(f.calls, "utf8"))).toEqual(["list", "demo", "--schema", "--json"]);
  expect(JSON.stringify(result)).not.toContain("Authorization");
});
it.each([
  { name: "other", source: { kind: "local", path: "/tmp/config.json" } },
  { name: "demo", source: { kind: "import", path: "/tmp/config.json" } },
  { name: "demo", source: { kind: "local", path: "relative/config.json" } },
  { name: "demo" },
])("does not guess a config when discovery cannot identify the exact local source (%#)", async source => {
  const f = await fixture({ name: "demo", tools: [readTool] });
  await writeFile(f.discovery, JSON.stringify(source));
  const { path: _path, ...request } = f.request;
  expect(await f.runtime.inspect(context, request)).toMatchObject({ status: "failed", error: "mcp_config_unresolved", readCoverage: { complete: false } });
  await expect(readFile(f.calls)).rejects.toMatchObject({ code: "ENOENT" });
});
it("checks the discovered config activation policy before contacting the server", async () => {
  const f = await fixture({ name: "demo", tools: [readTool] });
  await writeFile(f.path, JSON.stringify({ mcpServers: { demo: { enabled: false } } }));
  const { path: _path, ...request } = f.request;
  expect(await f.runtime.inspect(context, request)).toMatchObject({ status: "failed", error: "mcp_server_disabled", readCoverage: { complete: false } });
  await expect(readFile(f.calls)).rejects.toMatchObject({ code: "ENOENT" });
});
it("does not silently replace an explicit unreadable config with a different source", async () => {
  const f = await fixture({ name: "demo", tools: [readTool] });
  await expect(f.runtime.inspect(context, { ...f.request, path: "/api/mcp/demo" })).rejects.toMatchObject({ code: "invalid_mcp_config_path" });
  await expect(readFile(f.discovery + ".calls")).rejects.toMatchObject({ code: "ENOENT" });
});

it.each([true, false])("honors the final project activation policy instead of the definition source (%s)", async denied => {
  const f = await fixture({ name: "demo", tools: [readTool] });
  delete f.environment.MCPORTER_CONFIG;
  const home = join(f.directory, "home", ".mcporter"), project = join(f.directory, "config");
  await mkdir(home, { recursive: true }); await mkdir(project);
  const globalPath = join(home, "mcporter.json");
  await writeFile(globalPath, JSON.stringify({ ...JSON.parse(await readFile(f.path, "utf8")), listPolicy: { enabled: true, allowServers: ["other"] } }));
  await writeFile(f.discovery, JSON.stringify({ name: "demo", source: { kind: "local", path: globalPath } }));
  await writeFile(join(project, "mcporter.json"), JSON.stringify({ mcpServers: {}, listPolicy: { enabled: denied, allowServers: ["other"] } }));
  const { path: _path, ...request } = f.request;
  const result = await f.runtime.inspect(context, request);
  if (denied) {
    expect(result).toMatchObject({ status: "failed", error: "mcp_server_inactive", readCoverage: { complete: false } });
    await expect(readFile(f.calls)).rejects.toMatchObject({ code: "ENOENT" });
  } else {
    expect(result).toMatchObject({ status: "success", readCoverage: { complete: true } });
    expect(JSON.parse(await readFile(f.calls, "utf8"))).toEqual(["list", "demo", "--schema", "--json"]);
  }
});

it("does not mark a changed configuration source complete", async () => {
  const f = await fixture({ name: "demo", source: { kind: "local", path: "/different/config.json" }, tools: [readTool] });
  const { path: _path, ...request } = f.request;
  expect(await f.runtime.inspect(context, request)).toMatchObject({ status: "failed", error: "mcp_config_changed", readCoverage: { complete: false } });
});
it("does not replace a malformed native configuration lookup with guessed paths", async () => {
  const f = await fixture({ name: "demo", tools: [readTool] });
  await writeFile(f.discovery, "incomplete JSON");
  const { path: _path, ...request } = f.request;
  expect(await f.runtime.inspect(context, request)).toMatchObject({ status: "failed", error: "mcp_config_unresolved", readCoverage: { complete: false } });
  await expect(readFile(f.calls)).rejects.toMatchObject({ code: "ENOENT" });
});

it.each([[], undefined, [" demo "], ["   "]])("uses native normalization for both explicit and automatic policies (%j)", async allowServers => {
  const f = await fixture({ name: "demo", tools: [readTool] });
  await writeFile(f.path, JSON.stringify({ ...JSON.parse(await readFile(f.path, "utf8")), listPolicy: { enabled: true, allowServers } }));
  const { path: _path, ...request } = f.request;
  for (const input of [request, f.request]) {
    expect(await f.runtime.inspect(context, input)).toMatchObject({ status: "success", readCoverage: { complete: true } });
  }
});

it.each(["source", "home-policy"])("reads JSONC in the %s layer without changing quoted comment markers", async layer => {
  const f = await fixture({ name: "demo", tools: [readTool] });
  delete f.environment.MCPORTER_CONFIG;
  const home = join(f.directory, "home", ".mcporter"), project = join(f.directory, "config");
  await mkdir(home, { recursive: true }); await mkdir(project);
  const homePath = join(home, "mcporter.jsonc"), projectPath = join(project, "mcporter.json");
  const servers = layer === "source" ? `"mcpServers": {"demo": {"url": "https://example.test/a/*quoted*/?x=//value,}",},},` : '"mcpServers": {},';
  await writeFile(homePath, `{// HOME policy\n${servers} /* between fields */ "listPolicy": {"enabled": true, "allowServers": [" demo ",],},}`);
  await writeFile(projectPath, layer === "source" ? '{"mcpServers":{}}' : '{"mcpServers":{"demo":{}}}');
  await writeFile(f.discovery, JSON.stringify({ name: "demo", source: { kind: "local", path: layer === "source" ? homePath : projectPath } }));
  const { path: _path, ...request } = f.request;
  expect(await f.runtime.inspect(context, request)).toMatchObject({ status: "success", tool: readTool, readCoverage: { complete: true } });
  // An explicitly verified source uses the same configuration syntax.
  if (layer === "source") expect(await f.runtime.inspect(context, { ...f.request, path: homePath })).toMatchObject({ status: "success", readCoverage: { complete: true } });
});
it.each([
  '{"mcpServers":{"demo":{}} , /* unterminated',
  '{"mcpServers":{"demo":{}},"listPolicy":{"allowServers":[,]}}',
  '{"mcpServers":{"demo":{}},,}',
  '{"mcpServers":{"demo":{}},"x":1/* whitespace */2}',
])("does not repair malformed JSONC into a usable configuration (%#)", async text => {
  const f = await fixture({ name: "demo", tools: [readTool] });
  await writeFile(f.path, text);
  for (const input of [f.request, { operation: "mcp_schema", serverName: "demo", toolName: "read_item" } as const]) {
    expect(await f.runtime.inspect(context, input)).toMatchObject({ status: "failed", readCoverage: { complete: false } });
  }
  await expect(readFile(f.calls)).rejects.toMatchObject({ code: "ENOENT" });
});

it("uses the observed project context even when the host shell starts elsewhere", async () => {
  const f = await fixture({ name: "demo", tools: [readTool] });
  delete f.environment.MCPORTER_CONFIG;
  const project = join(f.directory, "workspace"), source = join(project, "config/mcporter.json");
  await mkdir(dirname(source), { recursive: true });
  await writeFile(source, JSON.stringify({ mcpServers: { demo: {} } }));
  await writeFile(f.discovery, JSON.stringify({ name: "demo", source: { kind: "local", path: source } }));
  const request = { operation: "mcp_schema", serverName: "demo", toolName: "read_item" } as const;
  const inspect = () => f.runtime.inspect(context, request, { mcpOrigin: { source } });
  expect(await inspect()).toMatchObject({ status: "success", source: { path: await realpath(source), cwd: await realpath(project) },
    readCoverage: { complete: true } });
  await rm(f.calls);
  await writeFile(f.discovery, JSON.stringify({ name: "demo", source: { kind: "local", path: f.path } }));
  expect(await inspect()).toMatchObject({ status: "failed", error: "mcp_config_changed", readCoverage: { complete: false } });
  await expect(readFile(f.calls)).rejects.toMatchObject({ code: "ENOENT" });
});

it("starts explicit config discovery in the original working directory", async () => {
  const f = await fixture({ name: "demo", tools: [readTool] });
  for (const name of ["first", "second"]) {
    const cwd = join(f.directory, name);
    await mkdir(cwd);
    expect(await f.runtime.inspect(context, f.request, { mcpOrigin: { explicit: f.path, cwd } }))
      .toMatchObject({ status: "success", source: { cwd: await realpath(cwd) }, readCoverage: { complete: true } });
    expect(await readFile(f.calls + ".cwd", "utf8")).toBe(await realpath(cwd));
  }
});

it("discovers tool names without a tool hint or business invocation", async () => {
  const f = await fixture({ mode: "server", name: "demo", status: "ok", tools: [
    readTool, { name: "other", description: "x".repeat(20000), inputSchema: {} },
  ] });
  const result = await f.runtime.inspect(context, { operation: "mcp_list_tools", serverName: "demo" });
  expect(result).toMatchObject({ status: "success", toolNames: ["read_item", "other"],
    readCoverage: { complete: true, scope: "tool_names", outputTruncated: false } });
  expect(result).not.toHaveProperty("stdout");
  expect(JSON.stringify(result)).not.toContain("inputSchema");
  expect(JSON.parse(await readFile(f.calls, "utf8"))).toEqual(["list", "demo", "--schema", "--json"]);
});

it.each([
  { tools: [] }, { tools: [readTool, readTool] }, { tools: [{ name: null }] },
  { status: "error" }, { name: "other" }, { nextCursor: "more" }, { truncated: true },
  { tools: Array.from({ length: 1500 }, (_, i) => ({ name: "catalog_item_" + i })) },
])("does not certify incomplete, ambiguous or invalid lists %#", async bad => {
  const f = await fixture({ mode: "server", status: "ok", name: "demo", tools: [readTool], ...bad });
  const result = await f.runtime.inspect(context, { operation: "mcp_list_tools", serverName: "demo" });
  expect(result).toMatchObject({ status: "failed", readCoverage: { complete: false } });
  expect(result).not.toHaveProperty("toolNames");
});

it("requires a registered server and rejects client-specified config and tool overrides", async () => {
  const f = await fixture({ mode: "server", status: "ok", name: "demo", tools: [readTool] });
  const request = { operation: "mcp_list_tools", serverName: "demo" } as const;
  for (const override of [{ path: f.path }, { toolName: "read_item" }, { serverName: "--config" }]) {
    await expect(f.runtime.inspect(context, { ...request, ...override })).rejects.toMatchObject({ status: 400 });
  }
  await writeFile(f.path, JSON.stringify({ mcpServers: { demo: { enabled: false } } }));
  expect(await f.runtime.inspect(context, request)).toMatchObject({ status: "failed", error: "mcp_server_disabled" });
  await expect(readFile(f.calls)).rejects.toMatchObject({ code: "ENOENT" });
});

it("uses the original explicit config only through the trusted invocation context", async () => {
  const f = await fixture({ mode: "server", status: "ok", name: "demo", tools: [readTool] });
  const result = await f.runtime.inspect(context, { operation: "mcp_list_tools", serverName: "demo" },
    { mcpOrigin: { explicit: f.path, cwd: f.directory } });
  expect(result).toMatchObject({ status: "success", toolNames: ["read_item"] });
  expect(JSON.parse(await readFile(f.calls, "utf8"))).toEqual(["list", "demo", "--config", await realpath(f.path), "--schema", "--json"]);
});

it.each([500, 501])("never reports a truncated audit list as complete (%i names)", async count => {
  const names = Array.from({ length: count }, (_, i) => "tool_" + i);
  const f = await fixture({ mode: "server", name: "demo", status: "ok", tools: names.map(name => ({ name })) });
  const result = await f.runtime.inspect(context, { operation: "mcp_list_tools", serverName: "demo" });
  if (count === 500) expect(result).toMatchObject({ toolNames: names, readCoverage: { complete: true } });
  else expect(result).toMatchObject({ status: "failed", readCoverage: { complete: false } });
});
