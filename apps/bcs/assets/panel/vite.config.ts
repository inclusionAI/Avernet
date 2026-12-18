import ts from 'typescript';

// Compact formatting in styled-components templates before they become JS strings.
// Leave expressions, selector spaces and other template literals alone.
function compactStyles(code: string, id: string) {
  if (!/\.tsx?$/.test(id) || !code.includes("from 'styled-components'")) return;
  const file = ts.createSourceFile(id, code, ts.ScriptTarget.Latest);
  const edits: ts.Node[] = [];
  function visit(node: ts.Node) {
    if (ts.isTaggedTemplateExpression(node) && /^(styled\b|css$)/.test(node.tag.getText(file))) {
      const t = node.template;
      if (ts.isTemplateExpression(t)) edits.push(t.head, ...t.templateSpans.map(s => s.literal));
      else edits.push(t);
    }
    ts.forEachChild(node, visit);
  }
  visit(file);
  for (const part of edits.sort((a, b) => b.end - a.end)) {
    // The leading brace can be the end of an interpolation, not a CSS block.
    const raw = part.getText(file);
    const text = raw[0] + raw.slice(1).replace(/\n\s*/g, ' ').replace(/([;{},:]) +/g, '$1');
    code = code.slice(0, part.getStart(file)) + text + code.slice(part.end);
  }
  return code;
}

export default {
  plugins: [{ name: 'compact-styles', apply: 'build', enforce: 'pre', transform: compactStyles }],
  define: {
    'process.env.NODE_ENV': JSON.stringify('production'),
  },
  esbuild: {
    jsx: 'transform',
    // Keep the host's React runtime and share its element factory across JSX call sites.
    jsxFactory: 'panelElement',
    jsxInject: "import hostReact from 'react'; const panelElement = hostReact.createElement",
    jsxFragment: 'React.Fragment',
  },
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
};
