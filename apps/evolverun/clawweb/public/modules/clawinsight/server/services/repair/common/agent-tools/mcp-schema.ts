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
// A bounded root-local reference check, not a JSON Schema dialect evaluator.
// Data in examples/default/const/enum is not a schema or an anchor registry.
function checkReferences(root) {
  if (typeof root !== 'boolean' && (!root || typeof root !== 'object' || Array.isArray(root))) fail('mcp_schema_missing');
  const locations = new Map(), anchors = new Set(), references = [];
  const legacyDraft = objectSchema => /^https?:\/\/json-schema\.org\/draft-0[467]\/schema#?$/.test(objectSchema?.$schema);
  const anchorPattern = /draft\/2019-09\/schema#?$/.test(root?.$schema) ? /^[A-Za-z][A-Za-z0-9._:-]*$/ : /^[A-Za-z_][A-Za-z0-9._-]*$/;
  const escape = token => token.replace(/~/g, '~0').replace(/\//g, '~1');
  const object = value => value && typeof value === 'object' && !Array.isArray(value);
  function visit(value, pointer) {
    if (typeof value !== 'boolean' && !object(value)) return;
    locations.set(pointer, value);
    if (!object(value)) return;
    if ((pointer !== '#' && ['$id', 'id', '$schema'].some(key => Object.hasOwn(value, key)))
      || ['$dynamicRef', '$dynamicAnchor', '$recursiveRef', '$recursiveAnchor', '$vocabulary'].some(key => Object.hasOwn(value, key))) fail('mcp_schema_reference_unsupported');
    if (Object.hasOwn(value, '$schema') && !/^https?:\/\/json-schema\.org\/(?:draft-0[467]|draft\/(?:2019-09|2020-12))\/schema#?$/.test(value.$schema)) fail('mcp_schema_reference_unsupported');
    for (const key of ['$id', 'id']) if (Object.hasOwn(value, key)
      && (typeof value[key] !== 'string' || value[key].split('#').slice(1).some(Boolean))) fail('mcp_schema_reference_unsupported');
    if (Object.hasOwn(value, '$anchor')) {
      if (legacyDraft(root)) fail('mcp_schema_reference_unsupported');
      const anchor = value.$anchor;
      if (typeof anchor !== 'string' || !anchorPattern.test(anchor) || anchors.has(anchor)) fail('mcp_schema_reference_unresolved');
      anchors.add(anchor);
    }
    if (Object.hasOwn(value, '$ref')) references.push(value.$ref);
    for (const key of ['$defs', 'definitions', 'properties', 'patternProperties', 'dependentSchemas', 'dependencies']) {
      if (object(value[key])) for (const [name, child] of Object.entries(value[key])) visit(child, pointer + '/' + key + '/' + escape(name));
    }
    for (const key of ['allOf', 'anyOf', 'oneOf', 'prefixItems', 'items']) {
      if (Array.isArray(value[key])) value[key].forEach((child, index) => visit(child, pointer + '/' + key + '/' + index));
    }
    for (const key of ['additionalProperties', 'unevaluatedProperties', 'propertyNames', 'items', 'additionalItems', 'contains', 'unevaluatedItems', 'not', 'if', 'then', 'else', 'contentSchema']) {
      if (!Array.isArray(value[key])) visit(value[key], pointer + '/' + key);
    }
  }
  visit(root, '#');
  for (const ref of references) {
    if (typeof ref !== 'string' || !ref.startsWith('#')) fail('mcp_schema_reference_unresolved');
    let fragment;
    try { fragment = decodeURIComponent(ref.slice(1)); } catch { fail('mcp_schema_reference_unresolved'); }
    if (!fragment) continue;
    if (!fragment.startsWith('/')) {
      if (!anchors.has(fragment)) fail('mcp_schema_reference_unresolved');
      continue;
    }
    const tokens = fragment.slice(1).split('/');
    if (tokens.some(token => /~(?:[^01]|$)/.test(token))) fail('mcp_schema_reference_unresolved');
    const pointer = '#/' + tokens.map(token => escape(token.replace(/~1/g, '/').replace(/~0/g, '~'))).join('/');
    if (!locations.has(pointer)) fail('mcp_schema_reference_unresolved');
  }
}
checkReferences(schema);
if (Object.hasOwn(selected, 'outputSchema')) checkReferences(selected.outputSchema);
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
