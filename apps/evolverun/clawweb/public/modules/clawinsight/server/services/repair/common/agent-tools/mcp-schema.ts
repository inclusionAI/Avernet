import { createHash } from "node:crypto";
import { checkReferences, SchemaReferenceError } from "./mcp-schema-references.js";
import { brotliCompressSync } from "node:zlib";
import { agentToolValidation } from "./errors.js";
import type { AgentRuntimeInspectInput } from "./contracts.js";

type SchemaRequest = Extract<AgentRuntimeInspectInput, { operation: "mcp_schema" | "mcp_list_tools" }>;
const namePattern = /^[A-Za-z0-9_][A-Za-z0-9_.:-]{0,255}$/u;
const outputLimit = 16 * 1024;

export type McpSchemaOrigin = { cwd?: string; source?: string; explicit?: string };

const discoverConfig = String.raw`
try {
  if (input.source || input.cwd) {
    process.chdir(input.cwd || paths.dirname(paths.dirname(input.source)));
    if (requestedPath === undefined && process.env.MCPORTER_CONFIG) fail('mcp_config_unresolved');
  }
  if (requestedPath === undefined) {
    const entry = JSON.parse(execute(['config', 'get', input.serverName, '--json'], 65536));
    const source = entry?.source;
    if (entry?.name !== input.serverName || source?.kind !== 'local' || typeof source.path !== 'string'
      || !source.path.startsWith('/') || source.path.length > 1024 || /[\r\n\0]/.test(source.path)
      || source.path.split('/').some(part => part === '.' || part === '..')) fail('mcp_config_unresolved');
    if (input.sourceHash && require('node:crypto').createHash('sha256').update(source.path).digest('hex') !== input.sourceHash) fail('mcp_config_changed');
    if (input.source && fs.realpathSync(source.path) !== fs.realpathSync(input.source)) fail('mcp_config_changed');
    requestedPath = source.path;
  }
} catch { fail('mcp_config_unresolved'); }
`;
const checkEffectivePolicy = String.raw`
if (automatic) {
  try {
    // Native mcporter merges one HOME layer and the CWD layer, or one env override.
    // Keep that context for discovery; a definition source alone is not effective policy.
    const home = paths.join(os.homedir(), '.mcporter');
    const env = process.env.MCPORTER_CONFIG?.trim();
    const candidates = env ? [paths.resolve(env.replace(/^~(?=\/|$)/, os.homedir()))] :
      [[paths.join(home, 'mcporter.json'), paths.join(home, 'mcporter.jsonc')].find(p => fs.existsSync(p)), paths.resolve('config/mcporter.json')].filter(p => p && fs.existsSync(p));
    const layers = candidates.map(p => ({ path: fs.realpathSync(p), config: readConfig(p) }));
    if (!layers.some(layer => layer.path === path)) fail('mcp_config_unresolved');
    let policy;
    for (const layer of layers) if (layer.config.listPolicy) policy = layer.config.listPolicy;
    checkPolicy(policy);
  } catch { fail('mcp_config_unresolved'); }
}
`;

// Run metadata discovery in the frozen Bot, using its existing registered config.
// Selection happens before the runtime transport's stdout limit, not in the model.
const reader = String.raw`
const fs = require('node:fs');
const { execFileSync } = require('node:child_process');
const paths = require('node:path'), os = require('node:os');
const input = JSON.parse(process.argv[1]);
function fail(code) { process.stdout.write(JSON.stringify({ ok: false, error_code: code })); process.exit(0); }
function readConfig(path) {
  // Preserve strings and token boundaries while removing JSONC comments.
  const json = fs.readFileSync(path, 'utf8').replace(/"(?:\\[\s\S]|[^"\\])*"|\/\*[\s\S]*?\*\/|\/\/[^\r\n]*/g,
    token => token.startsWith('/') ? ' ' : token);
  return JSON.parse(json.replace(/"(?:\\[\s\S]|[^"\\])*"|,(\s*[}\]])/g, (token, ending, offset) =>
    ending && !/[,[{:]/.test(json.slice(0, offset).trimEnd().slice(-1)) ? ending : token));
}
function checkPolicy(policy) {
  const allow = Array.isArray(policy?.allowServers) ? policy.allowServers.filter(name => typeof name === 'string').map(name => name.trim()).filter(Boolean) : [];
  if (policy && policy.enabled !== false && allow.length && !allow.includes(input.serverName)) fail('mcp_server_inactive');
}
const deadline = Date.now() + 20000;
const execute = (args, maxBuffer) => execFileSync('mcporter', args,
  { encoding: 'utf8', timeout: Math.max(1, deadline - Date.now()), maxBuffer, stdio: ['ignore', 'pipe', 'pipe'] });
let requestedPath = input.path;
const automatic = requestedPath === undefined;
MCP_CONFIG_DISCOVERY;
let path, config;
try {
  path = fs.realpathSync(requestedPath);
  if (/^\/(proc|sys|dev)(\/|$)/.test(path) || !fs.statSync(path).isFile()) fail('mcp_config_unreadable');
  config = readConfig(path);
} catch { fail('mcp_config_unreadable'); }
MCP_CONFIG_POLICY;
const servers = config && typeof config === 'object' && (config.mcpServers || config.servers);
if (!servers || typeof servers !== 'object' || !Object.hasOwn(servers, input.serverName)) fail('mcp_server_not_registered');
if (servers[input.serverName]?.enabled === false) fail('mcp_server_disabled');
if (!automatic) checkPolicy(config.listPolicy);
let catalog;
try {
  const text = execute(['list', input.serverName, ...(automatic ? [] : ['--config', path]), '--schema', '--json'], 4 * 1024 * 1024);
  catalog = JSON.parse(text);
} catch (error) {
  fail(error.code === 'ETIMEDOUT' ? 'mcp_schema_timeout' : error.code === 'ENOBUFS' ? 'mcp_catalog_too_large' : 'mcp_schema_discovery_failed');
}
if (!catalog || !Array.isArray(catalog.tools) || catalog.name && catalog.name !== input.serverName) fail('mcp_catalog_invalid');
if (automatic) {
  try { if (catalog.source?.kind !== 'local' || fs.realpathSync(catalog.source.path) !== path) fail('mcp_config_changed'); }
  catch { fail('mcp_config_changed'); }
}
MCP_SELECT;
const text = JSON.stringify(result);
if (Buffer.byteLength(text, 'utf8') > 16384) fail('mcp_schema_too_large');
process.stdout.write(text);
`;

const listTools = String.raw`
if (catalog.name !== input.serverName || catalog.status !== 'ok' || catalog.mode !== 'server'
    || catalog.error || catalog.nextCursor || catalog.truncated) fail('mcp_catalog_invalid');
const toolNames = catalog.tools.map(tool => tool?.name);
if (!toolNames.length) fail('mcp_catalog_empty');
const result = { ok: true, serverName: input.serverName, toolNames,
  source: { path, cwd: process.cwd(), kind: 'current_runtime_mcporter' } };
`;

const selectTool = String.raw`
const matches = catalog.tools.filter(tool => tool && tool.name === input.toolName);
if (!matches.length) fail('mcp_tool_not_found');
if (matches.length !== 1) fail('mcp_tool_ambiguous');
const selected = matches[0];
const schema = selected.inputSchema;
if (typeof schema !== 'boolean' && (!schema || typeof schema !== 'object' || Array.isArray(schema))) fail('mcp_schema_missing');
const tool = { name: selected.name, description: selected.description || '', inputSchema: schema };
for (const key of ['annotations', 'outputSchema']) if (Object.hasOwn(selected, key)) tool[key] = selected[key];
const result = { ok: true, serverName: input.serverName, toolName: input.toolName, tool,
  source: { path, cwd: process.cwd(), kind: 'current_runtime_mcporter' } };
`;

export function buildMcpSchemaCommand(request: SchemaRequest, origin?: McpSchemaOrigin): string {
  const listing = request.operation === "mcp_list_tools";
  const configPath = listing ? origin?.explicit : request.path;
  if (listing && Object.keys(request).some(key => !["operation", "serverName", "clientRequestId", "purpose"].includes(key))) {
    agentToolValidation("invalid_mcp_list_arguments", "列举工具只接受已注册的服务名");
  }
  if (typeof configPath === "string" && /^\/api\/mcp(?:\/|$)/u.test(configPath)) {
    agentToolValidation("invalid_mcp_config_path", "API 地址不能作为配置文件；请省略 path 并读取原会话目录回执");
  }
  if (configPath !== undefined && (typeof configPath !== "string" || !configPath.startsWith("/") || configPath.length > 1024
    || /[\r\n\0]/u.test(configPath) || configPath.split("/").some(part => part === "." || part === ".."))) {
    agentToolValidation("invalid_mcp_config_path", "path 仅接受已核实的 mcporter 配置文件绝对路径；可省略，由目标 mcporter 定位配置来源");
  }
  if (typeof request.serverName !== "string" || !namePattern.test(request.serverName)
    || !listing && (typeof request.toolName !== "string" || !namePattern.test(request.toolName))) {
    agentToolValidation("invalid_mcp_tool_name", "需要实际注册的 MCP 服务名和精确工具名");
  }
  const quote = (value: string) => `'${value.replaceAll("'", `'"'"'`)}'`;
  // Compress the fixed program and arguments together before host user wrapping.
  // A single payload preserves headroom for long Unicode paths and tool names.
  const discovery = configPath === undefined ? discoverConfig : String.raw`
try { if (input.cwd) process.chdir(input.cwd); } catch { fail('mcp_config_unresolved'); }
`;
  const source = reader.replace("MCP_SELECT;", listing ? listTools : selectTool)
    .replace("MCP_CONFIG_DISCOVERY;", discovery)
    .replace("MCP_CONFIG_POLICY;", configPath === undefined ? checkEffectivePolicy : "")
    .replace(/^\s*\/\/[^\n]*$/gm, ""); // Only fixed-source comments; user arguments stay separate JSON.
  const payloadJson = JSON.stringify({ source,
    input: { path: configPath, source: origin?.cwd ? undefined : origin?.source, cwd: origin?.cwd,
      sourceHash: origin?.cwd && origin.source ? createHash("sha256").update(origin.source).digest("hex") : undefined, serverName: request.serverName, toolName: listing ? undefined : request.toolName } });
  // JSON Unicode escapes compress long paths without changing their contents.
  const asciiJson = payloadJson.replace(/[^\x00-\x7f]/g, char => "\\u" + char.charCodeAt(0).toString(16).padStart(4, "0"));
  const payload = brotliCompressSync(Buffer.from(asciiJson)).toString("base64");
  const loader = 'const payload=JSON.parse(require("node:zlib").brotliDecompressSync(Buffer.from(process.argv[1],"base64")).toString("utf8"));process.argv[1]=JSON.stringify(payload.input);eval(payload.source)';
  return `node -e ${quote(loader)} ${quote(payload)}`;
}

export function mcpSchemaResult(request: SchemaRequest, runtime: Record<string, unknown>): Record<string, unknown> {
  const { stdout, ...metadata } = runtime;
  const failed = (code: string) => ({ ...metadata, status: "failed", error: code, readCoverage: { complete: false } });
  if (runtime.status !== "success" || runtime.exitCode !== 0) return failed("mcp_schema_transport_failed");
  if (typeof stdout !== "string" || Buffer.byteLength(stdout, "utf8") > outputLimit) return failed("mcp_schema_output_invalid");
  let result: Record<string, unknown>;
  try { result = JSON.parse(stdout); } catch { return failed("mcp_schema_output_invalid"); }
  if (!result || typeof result !== "object" || result.ok !== true) {
    return failed(typeof result?.error_code === "string" ? result.error_code : "mcp_schema_output_invalid");
  }
  if (request.operation === "mcp_list_tools") {
    const names = result.toolNames;
    // redactEvidenceValue retains at most 500 array entries. Reject before persistence.
    if (Array.isArray(names) && names.length > 500) return failed("mcp_catalog_too_large");
    if (result.serverName !== request.serverName || !Array.isArray(names) || !names.length
      || names.some(name => typeof name !== "string" || !namePattern.test(name))
      || new Set(names).size !== names.length) return failed("mcp_catalog_invalid");
    return { ...metadata, serverName: request.serverName, toolNames: names, source: result.source,
      readCoverage: { complete: true, scope: "tool_names", outputTruncated: false } };
  }
  const tool = result.tool as Record<string, unknown> | undefined;
  if (result.serverName !== request.serverName || result.toolName !== request.toolName || tool?.name !== request.toolName
    || !(typeof tool.inputSchema === "boolean" || tool.inputSchema && typeof tool.inputSchema === "object" && !Array.isArray(tool.inputSchema))) {
    return failed("mcp_schema_output_invalid");
  }
  try {
    checkReferences(tool.inputSchema);
    if (Object.hasOwn(tool, "outputSchema")) checkReferences(tool.outputSchema);
  } catch (error) {
    return failed(error instanceof SchemaReferenceError ? error.message : "mcp_schema_invalid");
  }
  return { ...metadata, serverName: request.serverName, toolName: request.toolName, tool, source: result.source,
    readCoverage: { complete: true, scope: "exact_tool_schema", outputTruncated: false } };
}
