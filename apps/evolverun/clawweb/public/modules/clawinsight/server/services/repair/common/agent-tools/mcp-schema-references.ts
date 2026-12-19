type SchemaProfile = {
  maps: string[]; singles: string[]; arrays: string[]; tuples: boolean; booleans: boolean;
  refSiblings: boolean; id: string; dependencies: boolean; unsupported: string[]; anchor?: RegExp;
};
export class SchemaReferenceError extends Error {}
function fail(code: string): never { throw new SchemaReferenceError(code); }

// A bounded root-local reference check, not a general-purpose JSON Schema validator.
// Data in examples/default/const/enum is not a schema or an anchor registry.
export function checkReferences(root: unknown) {
  const object = (value: unknown): value is Record<string, unknown> => !!value && typeof value === 'object' && !Array.isArray(value);
  // No declaration uses MCP's default, 2020-12. Unknown dialects are not guessed.
  const declared = object(root) ? root.$schema : undefined;
  const match = typeof declared === 'string' && /^https?:\/\/json-schema\.org\/(?:draft-(0[467])|draft\/(2019-09|2020-12))\/schema#?$/.exec(declared);
  if (declared !== undefined && !match) fail('mcp_schema_reference_unsupported');
  const version = match ? match[1] || match[2] : '2020-12';
  const legacy: SchemaProfile = { maps: ['definitions', 'properties', 'patternProperties'],
    singles: ['additionalProperties', 'additionalItems', 'not'], arrays: ['allOf', 'anyOf', 'oneOf'],
    tuples: true, booleans: true, refSiblings: false, id: '$id', dependencies: true, unsupported: [] };
  const draft6 = { ...legacy, singles: [...legacy.singles, 'contains', 'propertyNames'] };
  const draft7 = { ...draft6, singles: [...draft6.singles, 'if', 'then', 'else'] };
  // Modern default metaschemas retain definitions as a compatibility alias of $defs.
  const draft2019 = { ...draft7, maps: ['$defs', 'definitions', 'properties', 'patternProperties', 'dependentSchemas'],
    singles: [...draft7.singles, 'unevaluatedProperties', 'unevaluatedItems', 'contentSchema'],
    refSiblings: true, dependencies: false, anchor: /^[A-Za-z][A-Za-z0-9._:-]*$/,
    unsupported: ['$recursiveRef', '$recursiveAnchor', '$vocabulary'] };
  const profiles: Record<string, SchemaProfile> = {
    '04': { ...legacy, booleans: false, id: 'id' }, '06': draft6, '07': draft7,
    '2019-09': draft2019,
    '2020-12': { ...draft2019, tuples: false,
      singles: draft2019.singles.filter(key => key !== 'additionalItems'), arrays: [...draft2019.arrays, 'prefixItems'],
      anchor: /^[A-Za-z_][A-Za-z0-9._-]*$/, unsupported: ['$dynamicRef', '$dynamicAnchor', '$vocabulary'] },
  };
  const profile = profiles[version], visited = new Set<string>(), anchors = new Set<string>(), references: unknown[] = [], anchorRefs: string[] = [];
  const escape = (token: string) => token.replace(/~/g, '~0').replace(/\//g, '~1');
  function visit(value: unknown, pointer: string) {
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
    const id = value[profile.id];
    if (Object.hasOwn(value, profile.id) && (typeof id !== 'string'
      || id.split('#').slice(1).some(Boolean))) fail('mcp_schema_reference_unsupported');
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
      target = (target as Record<string, unknown>)[token];
    }
    visit(target, '#/' + decoded.map(escape).join('/'));
  }
  for (const anchor of anchorRefs) if (!anchors.has(anchor)) fail('mcp_schema_reference_unresolved');
}
