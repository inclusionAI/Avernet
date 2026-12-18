import ts from 'typescript';
import type { Plugin } from 'vite';

const styleId = 'virtual:panel-style/';

// Oxc handles styled-components whitespace. Share repeated literal declarations
// as build-time modules across themes. Leave each string, escape and dynamic
// expression intact. The UMD contains ordinary constants with no runtime loader.
function shareStyles(code: string, id: string) {
  if (!id.includes('/src/') || id.includes('/node_modules/') || !/\.tsx?$/.test(id)) return;
  if (!/from ['"]styled-components['"]/.test(code) || code.includes('__panelStyle')) return;
  const file = ts.createSourceFile(id, code, ts.ScriptTarget.Latest);
  const parts: ts.Node[] = [];
  function visit(node: ts.Node) {
    if (ts.isTaggedTemplateExpression(node) && /^(styled\b|css$)/.test(node.tag.getText(file))) {
      const t = node.template;
      if (ts.isTemplateExpression(t)) parts.push(t.head, ...t.templateSpans.map(s => s.literal));
      else parts.push(t);
    }
    ts.forEachChild(node, visit);
  }
  visit(file);
  // Only static, unescaped declaration bodies beginning at a boundary.
  const declaration = /(?<=[`;{}])[-a-z]+:[a-z0-9,.#() %_-]+;/gi;
  const counts = new Map<string, number>();
  for (const part of parts) {
    for (const value of part.getText(file).match(declaration) ?? []) {
      counts.set(value, (counts.get(value) ?? 0) + 1);
    }
  }
  const names = new Map<string, string>();
  let savings = 0;
  for (const [value, count] of counts) {
    // Account for the constant and each interpolation after minification.
    const bytes = count * (value.length - 5) - (value.length + 6);
    if (bytes <= 0) continue;
    savings += bytes;
    names.set(value, '__panelStyle' + names.size);
  }
  // Avoid changing small components to save a handful of bytes.
  if (savings < 128) return;
  for (const part of parts.sort((a, b) => b.end - a.end)) {
    const text = part.getText(file).replace(declaration, s => names.has(s) ? '${' + names.get(s) + '}' : s);
    code = code.slice(0, part.getStart(file)) + text + code.slice(part.end);
  }
  return Array.from(names, ([s, name]) =>
    'import ' + name + ' from "' + styleId + encodeURIComponent(s) + '";\n').join('') + code;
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

const styles: Plugin = {
  name: 'share-panel-literals',
  apply: 'build',
  enforce: 'post',
  transform: shareStyles,
  renderChunk: shareMemberNames,
  resolveId(id) {
    if (id.startsWith(styleId)) return '\0' + id;
  },
  load(id) {
    if (!id.startsWith('\0' + styleId)) return;
    return 'export default ' + JSON.stringify(decodeURIComponent(id.slice(styleId.length + 1)));
  },
};

export default ({ command }: { command: string }) => ({
  plugins: [styles],
  define: {
    'process.env.NODE_ENV': JSON.stringify('production'),
  },
  oxc: command === 'build' ? {
    jsx: { runtime: 'classic', pragma: 'panelElement', pragmaFrag: 'React.Fragment' },
    // Keep the host's React runtime and share its element factory across JSX call sites.
    jsxInject: "import hostReact from 'react'; const panelElement = hostReact.createElement",
    plugins: { styledComponents: { displayName: false, ssr: false, minify: true, pure: true } },
  } : { jsx: { runtime: 'automatic' } },
  build: {
    outDir: 'dist',
    emptyOutDir: true,
    lib: {
      entry: 'src/index.ts',
      name: 'bcsPanel',
      formats: ['umd'],
      fileName: () => 'index.umd.js',
    },
    rollupOptions: {
      external: ['react', 'react-dom'],
      output: {
        exports: 'named',
        globals: {
          react: 'React',
          'react-dom': 'ReactDOM',
        },
      },
    },
  },
});
