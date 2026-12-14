import { brotliCompressSync } from "node:zlib";
import { agentToolValidation } from "./errors.js";
import type { AgentRuntimeInspectInput } from "./contracts.js";

type SchemaRequest = Extract<AgentRuntimeInspectInput, { operation: "mcp_schema" }>;
const namePattern = /^[A-Za-z0-9_][A-Za-z0-9_.:-]{0,255}$/u;
const outputLimit = 16 * 1024;

const discoverConfig = String.raw`
if (requestedPath === undefined) {
  try {
    const entry = JSON.parse(execute(['config', 'get', input.serverName, '--json'], 65536));
    const source = entry?.source;
    if (entry?.name !== input.serverName || source?.kind !== 'local' || typeof source.path !== 'string'
      || !source.path.startsWith('/') || source.path.length > 1024 || /[\r\n\0]/.test(source.path)
      || source.path.split('/').some(part => part === '.' || part === '..')) fail('mcp_config_unresolved');
    requestedPath = source.path;
  } catch { fail('mcp_config_unresolved'); }
}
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
const matches = catalog.tools.filter(tool => tool && tool.name === input.toolName);
if (!matches.length) fail('mcp_tool_not_found');
if (matches.length !== 1) fail('mcp_tool_ambiguous');
const selected = matches[0];
const schema = selected.inputSchema;
if (typeof schema !== 'boolean' && (!schema || typeof schema !== 'object' || Array.isArray(schema))) fail('mcp_schema_missing');
// A bounded root-local reference check, not a general-purpose JSON Schema validator.
// Data in examples/default/const/enum is not a schema or an anchor registry.
function checkReferences(root) {
  const object = value => value && typeof value === 'object' && !Array.isArray(value);
  // No declaration uses MCP's default, 2020-12. Unknown dialects are not guessed.
  const declared = object(root) ? root.$schema : undefined;
  const match = typeof declared === 'string' && /^https?:\/\/json-schema\.org\/(?:draft-(0[467])|draft\/(2019-09|2020-12))\/schema#?$/.exec(declared);
  if (declared !== undefined && !match) fail('mcp_schema_reference_unsupported');
  const version = declared === undefined ? '2020-12' : match[1] || match[2];
  const legacy = { maps: ['definitions', 'properties', 'patternProperties'],
    singles: ['additionalProperties', 'additionalItems', 'not'], arrays: ['allOf', 'anyOf', 'oneOf'],
    tuples: true, booleans: true, refSiblings: false, id: '$id', dependencies: true, unsupported: [] };
  const draft6 = { ...legacy, singles: [...legacy.singles, 'contains', 'propertyNames'] };
  const draft7 = { ...draft6, singles: [...draft6.singles, 'if', 'then', 'else'] };
  // Modern default metaschemas retain definitions as a compatibility alias of $defs.
  const draft2019 = { ...draft7, maps: ['$defs', 'definitions', 'properties', 'patternProperties', 'dependentSchemas'],
    singles: [...draft7.singles, 'unevaluatedProperties', 'unevaluatedItems', 'contentSchema'],
    refSiblings: true, dependencies: false, anchor: /^[A-Za-z][A-Za-z0-9._:-]*$/,
    unsupported: ['$recursiveRef', '$recursiveAnchor', '$vocabulary'] };
  const profiles = {
    '04': { ...legacy, booleans: false, id: 'id' }, '06': draft6, '07': draft7,
    '2019-09': draft2019,
    '2020-12': { ...draft2019, tuples: false,
      singles: draft2019.singles.filter(key => key !== 'additionalItems'), arrays: [...draft2019.arrays, 'prefixItems'],
      anchor: /^[A-Za-z_][A-Za-z0-9._-]*$/, unsupported: ['$dynamicRef', '$dynamicAnchor', '$vocabulary'] },
  };
  const profile = profiles[version], visited = new Set(), anchors = new Set(), references = [], anchorRefs = [];
  const escape = token => token.replace(/~/g, '~0').replace(/\//g, '~1');
  function visit(value, pointer) {
    if (!object(value) && !(profile.booleans && typeof value === 'boolean')) fail('mcp_schema_invalid');
    if (visited.has(pointer)) return;
    visited.add(pointer);
    if (!object(value)) return;
    if (Object.hasOwn(value, '$ref')) {
      references.push(value.$ref);
      // Draft4/6/7 reference objects ignore siblings. Pointer targets there can
      // still be schemas, so resolve them from the original document on demand.
      if (!profile.refSiblings) return;
    }
    if ((pointer !== '#' && (Object.hasOwn(value, profile.id) || Object.hasOwn(value, '$schema')))
      || profile.unsupported.some(key => Object.hasOwn(value, key))) fail('mcp_schema_reference_unsupported');
    if (Object.hasOwn(value, profile.id) && (typeof value[profile.id] !== 'string'
      || value[profile.id].split('#').slice(1).some(Boolean))) fail('mcp_schema_reference_unsupported');
    if (profile.anchor && Object.hasOwn(value, '$anchor')) {
      const anchor = value.$anchor;
      if (typeof anchor !== 'string' || !profile.anchor.test(anchor) || anchors.has(anchor)) fail('mcp_schema_reference_unresolved');
      anchors.add(anchor);
    }
    for (const key of [...profile.maps, ...(profile.dependencies ? ['dependencies'] : [])]) {
      if (!Object.hasOwn(value, key)) continue;
      if (!object(value[key])) fail('mcp_schema_invalid');
      for (const [name, child] of Object.entries(value[key])) {
        if (key === 'dependencies' && Array.isArray(child)) continue;
        visit(child, pointer + '/' + key + '/' + escape(name));
      }
    }
    for (const key of profile.arrays) {
      if (!Object.hasOwn(value, key)) continue;
      if (!Array.isArray(value[key])) fail('mcp_schema_invalid');
      value[key].forEach((child, index) => visit(child, pointer + '/' + key + '/' + index));
    }
    for (const key of [...profile.singles, 'items']) {
      if (!Object.hasOwn(value, key)) continue;
      const child = value[key];
      if (key === 'items' && profile.tuples && Array.isArray(child)) {
        child.forEach((item, index) => visit(item, pointer + '/items/' + index));
      } else if (!profile.booleans && typeof child === 'boolean' && ['additionalItems', 'additionalProperties'].includes(key)) {
        // Draft4's control booleans are not standalone boolean schemas.
        continue;
      } else visit(child, pointer + '/' + key);
    }
  }
  visit(root, '#');
  for (let index = 0; index < references.length; index++) {
    const ref = references[index];
    if (typeof ref !== 'string' || ref !== '' && !ref.startsWith('#')) fail('mcp_schema_reference_unresolved');
    let fragment;
    try { fragment = decodeURIComponent(ref.slice(1)); } catch { fail('mcp_schema_reference_unresolved'); }
    if (!fragment) continue;
    if (!fragment.startsWith('/')) { anchorRefs.push(fragment); continue; }
    const tokens = fragment.slice(1).split('/');
    if (tokens.some(token => /~(?:[^01]|$)/.test(token))) fail('mcp_schema_reference_unresolved');
    const decoded = tokens.map(token => token.replace(/~1/g, '/').replace(/~0/g, '~'));
    let target = root;
    for (const token of decoded) {
      if (!target || typeof target !== 'object' || !Object.hasOwn(target, token)) fail('mcp_schema_reference_unresolved');
      target = target[token];
    }
    visit(target, '#/' + decoded.map(escape).join('/'));
  }
  for (const anchor of anchorRefs) if (!anchors.has(anchor)) fail('mcp_schema_reference_unresolved');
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
  if (request.path !== undefined && (typeof request.path !== "string" || !request.path.startsWith("/") || request.path.length > 1024
    || /[\r\n\0]/u.test(request.path) || request.path.split("/").some(part => part === "." || part === ".."))) {
    agentToolValidation("invalid_mcp_config_path", "path 仅接受已核实的 mcporter 配置文件绝对路径；可省略，由目标 mcporter 定位配置来源");
  }
  if (typeof request.serverName !== "string" || !namePattern.test(request.serverName)
    || typeof request.toolName !== "string" || !namePattern.test(request.toolName)) {
    agentToolValidation("invalid_mcp_tool_name", "需要实际注册的 MCP 服务名和精确工具名");
  }
  const quote = (value: string) => `'${value.replaceAll("'", `'"'"'`)}'`;
  // Compress the fixed program and arguments together before host user wrapping.
  // A single payload preserves headroom for long Unicode paths and tool names.
  const source = reader.replace("MCP_CONFIG_DISCOVERY;", request.path === undefined ? discoverConfig : "")
    .replace("MCP_CONFIG_POLICY;", request.path === undefined ? checkEffectivePolicy : "")
    .replace(/^\s*\/\/[^\n]*$/gm, ""); // Only fixed-source comments; user arguments stay separate JSON.
  const payload = brotliCompressSync(Buffer.from(JSON.stringify({ source,
    input: { path: request.path, serverName: request.serverName, toolName: request.toolName } }))).toString("base64");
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
  const tool = result.tool as Record<string, unknown> | undefined;
  if (result.serverName !== request.serverName || result.toolName !== request.toolName || tool?.name !== request.toolName
    || !(typeof tool.inputSchema === "boolean" || tool.inputSchema && typeof tool.inputSchema === "object" && !Array.isArray(tool.inputSchema))) {
    return failed("mcp_schema_output_invalid");
  }
  return { ...metadata, serverName: request.serverName, toolName: request.toolName, tool, source: result.source,
    readCoverage: { complete: true, scope: "exact_tool_schema", outputTruncated: false } };
}
