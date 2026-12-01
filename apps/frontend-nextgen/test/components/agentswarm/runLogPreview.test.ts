/**
 * The collapsed preview projection for 指令/输出 rows.
 *
 * A payload that opens with a blank line used to render an empty preview, which
 * read as a broken row instead of a hidden one. Both call sites (the run log and
 * the agent detail pane) now share this one definition so they cannot disagree.
 */
import { PREVIEW_MAX_CHARS, firstContentLine, payloadPreview } from '@/components/agentswarm/runLog';

describe('firstContentLine（首个有内容的行）', () => {
  test('开头有空行时跳过它们，取第一行正文', () => {
    expect(firstContentLine('\n\nhello world')).toBe('hello world');
  });

  test('只有空白的载荷没有预览', () => {
    expect(firstContentLine('   \n\t\n')).toBeUndefined();
  });

  test('单行载荷原样返回并去首尾空白', () => {
    expect(firstContentLine('  only line  ')).toBe('only line');
  });

  test('首行有内容时不受后续行影响', () => {
    expect(firstContentLine('first\nsecond')).toBe('first');
  });

  test('空值与 null 等价', () => {
    expect(firstContentLine('')).toBeUndefined();
    expect(firstContentLine(null)).toBeUndefined();
    expect(firstContentLine(undefined)).toBeUndefined();
  });
});

describe('payloadPreview（已解析载荷的预览）', () => {
  test('字符串载荷取首个非空行', () => {
    expect(payloadPreview('\n\nprose')).toBe('prose');
  });

  test('结构化载荷预览为紧凑 JSON，而不是 `{`', () => {
    // 曾经取美化 JSON 的首行，任何对象都只显示一个字面量 `{`。
    expect(payloadPreview({ text: 'value' })).toBe('{"text":"value"}');
  });

  test('紧凑 JSON 保持键顺序，嵌套结构不换行', () => {
    expect(payloadPreview({ text: 'a', steps: [1, 2] }))
      .toBe('{"text":"a","steps":[1,2]}');
  });

  test('超长紧凑 JSON 被截断并以省略号结尾', () => {
    const big = { text: 'v'.repeat(500) };
    const preview = payloadPreview(big) as string;
    expect(preview.length).toBeLessThanOrEqual(PREVIEW_MAX_CHARS + 1);
    expect(preview.endsWith('…')).toBe(true);
    expect(preview.startsWith('{"text":"')).toBe(true);
  });

  test('超长字符串载荷同样被截断', () => {
    const preview = payloadPreview('w'.repeat(400)) as string;
    expect(preview.length).toBeLessThanOrEqual(PREVIEW_MAX_CHARS + 1);
    expect(preview.endsWith('…')).toBe(true);
  });

  test('未超过上限的载荷不加省略号', () => {
    // 恰好等于上限：不截断，也不留省略号
    const exact = 'e'.repeat(PREVIEW_MAX_CHARS);
    expect(payloadPreview(exact)).toBe(exact);
  });

  test('纯空白载荷没有预览', () => {
    expect(payloadPreview('  \n ')).toBeUndefined();
  });
});