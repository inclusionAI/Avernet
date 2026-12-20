function minifyCssChunk(chunk: string): string {
  let out = '';
  let i = 0;
  let buf = '';
  const flush = () => {
    if (!buf) return;
    out += buf
      .replace(/\/\*[\s\S]*?\*\//g, '')
      .replace(/\s+/g, ' ')
      .replace(/\s*([{};>])\s*/g, '$1')
      .replace(/([:,(\[])\s+/g, '$1')
      .replace(/\s+([,)\]])/g, '$1')
      .replace(/\s+!important/g, '!important')
      .replace(/\[([a-zA-Z0-9_-]+)="([a-zA-Z_-][a-zA-Z0-9_-]*)"\]/g, '[$1=$2]')
      .replace(/(^|[: ,])0px\b/g, '$10')
      .replace(/#([0-9a-fA-F])\1([0-9a-fA-F])\2([0-9a-fA-F])\3(?![0-9a-fA-F])/g, '#$1$2$3')
      .replace(/;}/g, '}');
    buf = '';
  };
  while (i < chunk.length) {
    const ch = chunk[i];
    if (ch === '"' || ch === "'") {
      flush();
      const quote = ch;
      let j = i + 1;
      while (j < chunk.length) {
        if (chunk[j] === '\\') { j += 2; continue; }
        if (chunk[j] === quote) { j += 1; break; }
        j += 1;
      }
      out += chunk.slice(i, j);
      i = j;
    } else {
      buf += ch;
      i += 1;
    }
  }
  flush();
  return out;
}

function skipExpression(code: string, start: number): number {
  let i = start;
  let depth = 1;
  while (i < code.length && depth > 0) {
    const c = code[i];
    if (c === '\\') { i += 2; continue; }
    if (c === '"' || c === "'") {
      i += 1;
      while (i < code.length) {
        if (code[i] === '\\') { i += 2; continue; }
        if (code[i] === c) { i += 1; break; }
        i += 1;
      }
      continue;
    }
    if (c === '`') {
      i += 1;
      while (i < code.length) {
        if (code[i] === '\\') { i += 2; continue; }
        if (code[i] === '$' && code[i + 1] === '{') { i = skipExpression(code, i + 2); continue; }
        if (code[i] === '`') { i += 1; break; }
        i += 1;
      }
      continue;
    }
    if (c === '{') depth += 1;
    else if (c === '}') depth -= 1;
    i += 1;
  }
  return i;
}

function compactStyledCss(code: string): string {
  const tagRe = /(?:styled(?:\.\w+|\([^)]*\))|\bcss)(?:<[^`]*>)?`/g;
  let result = '';
  let last = 0;
  let match: RegExpExecArray | null;
  while ((match = tagRe.exec(code)) !== null) {
    const openTick = match.index + match[0].length - 1;
    result += code.slice(last, openTick + 1);
    let i = openTick + 1;
    let chunkStart = i;
    while (i < code.length) {
      if (code[i] === '\\') { i += 2; continue; }
      if (code[i] === '`') {
        result += minifyCssChunk(code.slice(chunkStart, i)) + '`';
        i += 1;
        break;
      }
      if (code[i] === '$' && code[i + 1] === '{') {
        result += minifyCssChunk(code.slice(chunkStart, i));
        const exprStart = i;
        i = skipExpression(code, i + 2);
        result += code.slice(exprStart, i);
        chunkStart = i;
        continue;
      }
      i += 1;
    }
    last = i;
    tagRe.lastIndex = i;
  }
  return result + code.slice(last);
}

export default {
  plugins: [
    {
      name: 'compact-styled-css',
      enforce: 'pre',
      transform(code: string, id: string) {
        if (!id.includes('/src/') && !id.includes('\\src\\')) return null;
        if (!/\.(?:ts|tsx)$/.test(id) || !code.includes('styled-components')) return null;
        const next = compactStyledCss(code);
        return next === code ? null : { code: next, map: null };
      },
    },
  ],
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
