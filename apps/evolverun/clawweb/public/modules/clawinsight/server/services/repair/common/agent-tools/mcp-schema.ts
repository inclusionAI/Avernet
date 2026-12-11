import { agentToolValidation } from "./errors.js";
import type { AgentRuntimeInspectInput } from "./contracts.js";

type SchemaRequest = Extract<AgentRuntimeInspectInput, { operation: "mcp_schema" }>;
const namePattern = /^[A-Za-z0-9_][A-Za-z0-9_.:-]{0,255}$/u;
const outputLimit = 16 * 1024;

// Run metadata discovery in the frozen Bot, using its existing registered config.
// Selection happens before the runtime transport's stdout limit, not in the model.
const reader = String.raw`
const fs = require('node:fs');
const { execFileSync } = require('node:child_process');
const input = JSON.parse(process.argv[1]);
function fail(code) { process.stdout.write(JSON.stringify({ ok: false, error_code: code })); process.exit(0); }
let path, config;
try {
  path = fs.realpathSync(input.path);
  if (/^\/(proc|sys|dev)(\/|$)/.test(path) || !fs.statSync(path).isFile()) fail('mcp_config_unreadable');
  config = JSON.parse(fs.readFileSync(path, 'utf8'));
} catch { fail('mcp_config_unreadable'); }
const servers = config && typeof config === 'object' && (config.mcpServers || config.servers);
if (!servers || typeof servers !== 'object' || !Object.hasOwn(servers, input.serverName)) fail('mcp_server_not_registered');
if (servers[input.serverName]?.enabled === false) fail('mcp_server_disabled');
if (config.listPolicy?.enabled === true && (!Array.isArray(config.listPolicy.allowServers) || !config.listPolicy.allowServers.includes(input.serverName))) fail('mcp_server_inactive');
let catalog;
try {
  const text = execFileSync('mcporter', ['list', input.serverName, '--config', path, '--schema', '--json'],
    { encoding: 'utf8', timeout: 20000, maxBuffer: 4 * 1024 * 1024, stdio: ['ignore', 'pipe', 'pipe'] });
  catalog = JSON.parse(text);
} catch (error) {
  fail(error.code === 'ETIMEDOUT' ? 'mcp_schema_timeout' : error.code === 'ENOBUFS' ? 'mcp_catalog_too_large' : 'mcp_schema_discovery_failed');
}
if (!catalog || !Array.isArray(catalog.tools) || catalog.name && catalog.name !== input.serverName) fail('mcp_catalog_invalid');
const matches = catalog.tools.filter(tool => tool && tool.name === input.toolName);
if (!matches.length) fail('mcp_tool_not_found');
if (matches.length !== 1) fail('mcp_tool_ambiguous');
const selected = matches[0];
const schema = selected.inputSchema;
if (typeof schema !== 'boolean' && (!schema || typeof schema !== 'object' || Array.isArray(schema))) fail('mcp_schema_missing');
function walk(value, visit) {
  if (!value || typeof value !== 'object') return;
  visit(value);
  for (const child of Object.values(value)) walk(child, visit);
}
const anchors = new Set();
walk(schema, value => { if (typeof value.$anchor === 'string') anchors.add(value.$anchor); if (typeof value.$dynamicAnchor === 'string') anchors.add(value.$dynamicAnchor); });
function resolved(ref) {
  if (ref === '#') return true;
  if (typeof ref !== 'string' || !ref.startsWith('#')) return false;
  if (!ref.startsWith('#/')) return anchors.has(ref.slice(1));
  let value = schema;
  let parts;
  try { parts = decodeURIComponent(ref.slice(2)).split('/').map(part => part.replace(/~1/g, '/').replace(/~0/g, '~')); } catch { return false; }
  for (const part of parts) {
    if (!value || typeof value !== 'object' || !Object.hasOwn(value, part)) return false;
    value = value[part];
  }
  return true;
}
walk(schema, value => { for (const key of ['$ref', '$dynamicRef']) if (Object.hasOwn(value, key) && !resolved(value[key])) fail('mcp_schema_reference_unresolved'); });
const tool = { name: selected.name, description: selected.description || '', inputSchema: schema };
for (const key of ['annotations', 'outputSchema']) if (Object.hasOwn(selected, key)) tool[key] = selected[key];
const result = { ok: true, serverName: input.serverName, toolName: input.toolName, tool,
  source: { path, cwd: process.cwd(), kind: 'current_runtime_mcporter' } };
const text = JSON.stringify(result);
if (Buffer.byteLength(text, 'utf8') > 16384) fail('mcp_schema_too_large');
process.stdout.write(text);
`;

export function buildMcpSchemaCommand(request: SchemaRequest): string {
  if (typeof request.path !== "string" || !request.path.startsWith("/") || request.path.length > 1024
    || /[\r\n\0]/u.test(request.path) || request.path.split("/").some(part => part === "." || part === "..")) {
    agentToolValidation("invalid_mcp_config_path", "MCP Schema 读取需要已核实的配置文件绝对路径");
  }
  if (typeof request.serverName !== "string" || !namePattern.test(request.serverName)
    || typeof request.toolName !== "string" || !namePattern.test(request.toolName)) {
    agentToolValidation("invalid_mcp_tool_name", "需要实际注册的 MCP 服务名和精确工具名");
  }
  const quote = (value: string) => `'${value.replaceAll("'", `'"'"'`)}'`;
  return `node -e ${quote(reader)} ${quote(JSON.stringify({ path: request.path, serverName: request.serverName, toolName: request.toolName }))}`;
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
  const tool = result.tool as Record<string, unknown> | undefined;
  if (result.serverName !== request.serverName || result.toolName !== request.toolName || tool?.name !== request.toolName
    || !(typeof tool.inputSchema === "boolean" || tool.inputSchema && typeof tool.inputSchema === "object" && !Array.isArray(tool.inputSchema))) {
    return failed("mcp_schema_output_invalid");
  }
  return { ...metadata, serverName: request.serverName, toolName: request.toolName, tool, source: result.source,
    readCoverage: { complete: true, scope: "exact_tool_schema", outputTruncated: false } };
}
