import ts from 'typescript';
import type { Plugin } from 'vite';

// Factor repeated static CSS declarations across all styled-components templates
// inside the UMD factory before Oxc minifies local bindings. Leave quoted CSS
// strings, escapes and dynamic expressions intact; no runtime loader is added.
function shareStylesInFactory(
  code: string,
  file: ts.SourceFile,
  factory: ts.FunctionExpression,
) {
  if (code.includes('__panelStyle')) return;
  const parts: ts.Node[] = [];
  function visit(node: ts.Node) {
    if (ts.isTaggedTemplateExpression(node) && !/^(?:String\.)?raw$/.test(node.tag.getText(file))) {
      const t = node.template;
      if (ts.isTemplateExpression(t)) parts.push(t.head, ...t.templateSpans.map(s => s.literal));
      else parts.push(t);
    }
    ts.forEachChild(node, visit);
  }
  visit(factory.body);
  // Skip quoted CSS strings; match only static, unescaped declaration bodies.
  const token = /"(?:\\.|[^"\\])*"|'(?:\\.|[^'\\])*'|((?<=[`;{}])(?:--|-webkit-|-moz-|[a-z])[-a-z]*:[a-z0-9,.#() %_-]+;)/gi;
  const counts = new Map<string, number>();
  for (const part of parts) {
    for (const match of part.getText(file).matchAll(token)) {
      const value = match[1];
      if (value) counts.set(value, (counts.get(value) ?? 0) + 1);
    }
  }
  const names = new Map<string, string>();
  for (const [value, count] of counts) {
    // Account for the constant and each ${xx} interpolation after minification.
    if (count * (value.length - 5) - (value.length + 6) <= 0) continue;
    names.set(value, '__panelStyle' + names.size);
  }
  if (!names.size) return;
  const first = factory.body.statements.find(s => !ts.isExpressionStatement(s) || !ts.isStringLiteral(s.expression));
  if (!first) return;
  for (const part of parts.sort((a, b) => b.end - a.end)) {
    const text = part.getText(file).replace(token, (full, decl: string | undefined) =>
      decl && names.has(decl) ? '${' + names.get(decl) + '}' : full);
    code = code.slice(0, part.getStart(file)) + text + code.slice(part.end);
  }
  const cursor = first.getStart(file);
  const definitions = Array.from(names, ([value, name]) => name + '=' + JSON.stringify(value));
  return code.slice(0, cursor) + 'const ' + definitions.join(',') + ';' + code.slice(cursor);
}

// Factor long, repeated member names inside the UMD factory before Oxc
// minifies local bindings. obj.key -> obj[k] retains both the receiver and
// the exact public key. Keep the loader, strings and property definitions intact.
function shareMemberNames(code: string) {
  if (code.includes('__panelKey')) return;
  const file = ts.createSourceFile('panel.js', code, ts.ScriptTarget.Latest);
  const entry = file.statements[0];
  if (!entry || !ts.isExpressionStatement(entry) || !ts.isCallExpression(entry.expression)) return;
  const factory = entry.expression.arguments[1];
  if (!factory || !ts.isFunctionExpression(factory)) return;
  const first = factory.body.statements.find(s => !ts.isExpressionStatement(s) || !ts.isStringLiteral(s.expression));
  if (!first) return;

  const uses = new Map<string, number>();
  const reads: { key: string; start: number; end: number }[] = [];
  function visit(node: ts.Node) {
    // Visit the receiver before its suffix so edits stay in source order.
    ts.forEachChild(node, visit);
    if (!ts.isPropertyAccessExpression(node) || !ts.isIdentifier(node.name)) return;
    const key = node.name.text;
    const start = node.name.getStart(file) - (node.questionDotToken ? 0 : 1);
    if (key.length <= 4 || (!node.questionDotToken && code[start] !== '.')) return;
    uses.set(key, (uses.get(key) ?? 0) + 1);
    reads.push({ key, start, end: node.end });
  }
  visit(factory.body);

  const names = new Map<string, string>();
  for (const [key, count] of uses) {
    // Budget four bytes for [xx] and the full key once. Ignore marginal wins.
    if (count * (key.length - 4) - key.length - 6 < 40) continue;
    names.set(key, '__panelKey' + names.size);
  }
  if (!names.size) return;
  // Insert after any directive prologue, inside the factory's private scope.
  let cursor = first.getStart(file);
  const definitions = Array.from(names, ([key, name]) => name + '=' + JSON.stringify(key));
  let output = code.slice(0, cursor) + 'const ' + definitions.join(',') + ';';
  for (const { key, start, end } of reads) {
    const name = names.get(key);
    if (!name) continue;
    output += code.slice(cursor, start) + '[' + name + ']';
    cursor = end;
  }
  return output + code.slice(cursor);
}

function shareLiterals(code: string) {
  const file = ts.createSourceFile('panel.js', code, ts.ScriptTarget.Latest);
  const entry = file.statements[0];
  if (entry && ts.isExpressionStatement(entry) && ts.isCallExpression(entry.expression)) {
    const factory = entry.expression.arguments[1];
    if (factory && ts.isFunctionExpression(factory)) {
      code = shareStylesInFactory(code, file, factory) ?? code;
    }
  }
  return shareMemberNames(code) ?? code;
}

export const panelLiterals: Plugin = {
  name: 'share-panel-literals',
  apply: 'build',
  enforce: 'post',
  renderChunk: shareLiterals,
};
