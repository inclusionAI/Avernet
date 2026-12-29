import { deflateRawSync } from 'node:zlib';
import { readFileSync } from 'node:fs';
import { normalizePath } from 'vite';
import ts from 'typescript';

// 合并压缩 SVG 原文和 styled-components 的静态 CSS。插值仍由原组件在渲染时求值。
export function packStyles() {
  const id = 'virtual:panel-styles';
  let sourceRoot;
  const modules = new Map();
  const images = ['room-atlas', 'character-atlas', 'ui-atlas', 'knight-statue', 'speech-frame', 'speech-tail'];
  const fragments = [];
  return {
    name: 'panel-styles',
    apply: 'build',
    enforce: 'pre',
    configResolved({ root }) { sourceRoot = normalizePath(root) + '/src'; },
    buildStart() {
      modules.clear();
      fragments.length = 0;
      for (const name of images) {
        const file = sourceRoot + '/undercover-game/assets/' + name + '.svg';
        const index = fragments.push(readFileSync(file, 'utf8')) - 1;
        modules.set(file + '?raw', "import data from 'virtual:panel-styles';export default data[" + index + "];");
      }
      for (const file of ts.sys.readDirectory(sourceRoot, ['.ts', '.tsx']).sort()) {
        const source = readFileSync(file, 'utf8');
        if (!source.includes('styled-components')) continue;
        const tree = ts.createSourceFile(file, source, ts.ScriptTarget.Latest);
        const edits = [];
        function visit(node) {
          if (ts.isTaggedTemplateExpression(node) && /^(styled[.(]|css$)/.test(node.tag.getText(tree))) {
            const t = node.template;
            const chunks = ts.isTemplateExpression(t) ? [t.head, ...t.templateSpans.map(s => s.literal)] : [t];
            for (const chunk of chunks) {
              if (chunk.text.length < 24) continue;
              const start = chunk.getStart(tree) + 1;
              const end = chunk.end - (ts.isTemplateHead(chunk) || ts.isTemplateMiddle(chunk) ? 2 : 1);
              edits.push({ start, end, index: fragments.push(chunk.text) - 1 });
            }
          }
          ts.forEachChild(node, visit);
        }
        visit(tree);
        if (!edits.length) continue;
        let code = source;
        for (const { start, end, index } of edits.sort((a, b) => b.start - a.start)) {
          code = code.slice(0, start) + '${panelStyles[' + index + ']}' + code.slice(end);
        }
        modules.set(file, "import panelStyles from 'virtual:panel-styles';\n" + code);
      }
    },
    resolveId(name) { if (name === id) return '\0' + id; },
    load(name) {
      if (name !== '\0' + id) return;
      for (const file of modules.keys()) this.addWatchFile(file.replace(/\?raw$/, ''));
      const data = deflateRawSync(JSON.stringify(fragments), { level: 9 }).toString('base64');
      return `import { inflateSync, strFromU8 } from 'fflate';
        import { toByteArray } from 'base64-js';
        export default JSON.parse(strFromU8(inflateSync(toByteArray('${data}'))));`;
    },
    // 构建监听模式下，任一模块的样式变动都可能改变后续片段的索引。
    shouldTransformCachedModule({ id: file }) { return modules.has(file) || file === '\0' + id; },
    transform(_, file) { return modules.get(file); },
  };
}
