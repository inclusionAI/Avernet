/**
 * bcn hostDir —— BCN 0.2 方言目录钉板（hostIsolation 同款，spec D1/D2）。
 * ============================================================================
 * 钉 bcn/ 新路径三件事：
 *   · 目录成员知情清单（增删须过评审——translate/provider/recovery 等
 *     后续任务组文件须先入清单再落盘，防止静默逃逸出新文件）；
 *   · 禁词：@alipay（开源核树零 SDK 依赖，check-open-core 封禁面）与
 *     @avernet/a2a-chat-client 深引（复用只许包名顶/子两级出口，与宿主
 *     三件套同规则）；
 *   · 防逃逸：相对 import 闭包不得越出本目录（无 ../ 上引、闭包成员
 *     只见清单内文件——bcn 是自持 island，跨目录依赖一律经 port/config
 *     注入或 namespaced import，不走文件系统越界）。
 */
import { readFileSync } from 'node:fs';
import { join } from 'node:path';

const SRC = join(__dirname, '..', '..', '..', '..', 'src', 'adapters', 'a2a', 'bcn');

/** bcn 目录知情清单（openspec change add-bcn-a2a-chat-provider 消费契约面） */
const BCN_FILES = [
  'card.ts', 'dialect.ts', 'index.ts', 'metadata.ts', 'model.ts', 'port.ts',
  'provider.ts', 'recovery.ts', 'transport.ts', 'translate.ts',
] as const;

/**
 * 禁词：开源核零真 SDK 依赖 + 旧包深引。只打语法面（import/import() 消费点），
 * 注释里的出处引用（model.ts 头注提及 SDK 包名）不在此列——那是 SSOT 文档面，
 * 真依赖面由本钉板 + check-open-core（package.json/lock）双闸把守。
 */
const FORBIDDEN = [
  "from '@alipay",
  'from "@alipay',
  "import('@alipay",
  'import("@alipay',
  '@avernet/a2a-chat-client/src/',
] as const;

/** 提取单个文件里的相对 import（./x 形态；extensionless 按约定解析 .ts） */
function relativeSpecs(file: string): string[] {
  const src = readFileSync(join(SRC, file), 'utf8');
  const out: string[] = [];
  for (const m of src.matchAll(/from\s+['"](\.[^'"]*)['"]/g)) out.push(m[1]);
  return out;
}

it('bcn 目录成员 = 知情清单（新文件必须先入清单再落盘）', () => {
  // eslint-disable-next-line @typescript-eslint/no-require-imports -- 目录探测
  const onDisk: string[] = require('node:fs').readdirSync(SRC);
  expect(onDisk.filter((f) => f.endsWith('.ts')).sort()).toEqual(
    [...BCN_FILES].sort(),
  );
});

it('bcn 文件无禁词（@alipay SDK / 旧包私有路径深引）', () => {
  for (const file of BCN_FILES) {
    const src = readFileSync(join(SRC, file), 'utf8');
    const hits = FORBIDDEN.filter((needle) => src.includes(needle));
    expect(hits).toEqual([]);
  }
});

it('防逃逸：相对 import 闭包只见清单成员（无 "../" 上引）', () => {
  for (const file of BCN_FILES) {
    const src = readFileSync(join(SRC, file), 'utf8');
    expect(src.includes("'../")).toBe(false);
    expect(src.includes('"../')).toBe(false);
    // BFS：沿 './x' 相对 import 展开的闭包只见 BCN_FILES 成员
    const seen = new Set<string>([file]);
    const queue: string[] = [file];
    while (queue.length > 0) {
      const cur = queue.shift()!;
      for (const spec of relativeSpecs(cur)) {
        const dep = spec.replace(/^\.\//, '') + '.ts';
        expect((BCN_FILES as readonly string[]).includes(dep)).toBe(true);
        if (!seen.has(dep)) {
          seen.add(dep);
          queue.push(dep);
        }
      }
    }
  }
});
