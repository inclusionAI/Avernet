/**
 * pptxPreview — 客户端 .pptx 解析渲染(无外部服务、无后端依赖)
 *
 * change add-pptx-session-file-preview:自老前端(open-claw → ocb apps/frontend
 * src/utils/pptxPreview.ts,change add-ppt-pptx-file-support)原样移植,会话文件
 * 预览 pptx 分支共用。设计取舍承自老版,线上已验证。
 *
 * fetch blob → 懒加载 fflate 解 ZIP → DOMParser 解 slides XML → 抽文本/图片/坐标(EMU→px)
 * → 组装 HTML 文档,喂 <iframe srcDoc sandbox> 渲染。
 *
 * 设计取舍:浏览器无原生 PPT 渲染;Office Online/Google Viewer 需公网无鉴权 URL 且会把
 * 文件内容发往微软/谷歌(合规风险),会话文件在鉴权代理后亦不可达。故走客户端解析。
 * 保真度有限:文本 / 图片 / 基础形状(绝对定位);复杂图表/动画/SmartArt/母版简化或忽略。
 * 字号取首个 a:rPr sz(百分之一磅 → px);形状无 xfrm(占位符继承母版)退为流式文本。
 *
 * .ppt(老版 OLE 二进制)无法客户端解析 —— previewKind 返回 null 退下载,不进本模块。
 *
 * fflate 懒加载(~8KB gzip,符合性能规约;仅 office 预览触发,不入主 bundle)。
 * 本模块为叶子工具(无 React/无 store/无副作用),纯函数 + 一个异步编排,供两侧预览组件复用。
 */

/** EMU(English Metric Unit)→ px:914400 EMU = 1 inch = 96 px → 1 px = 9525 EMU */
export function emuToPx(emu: number): number {
  return emu / 9525;
}

/** 图片扩展名 → MIME(pptx media 常见格式) */
const IMG_MIME: Record<string, string> = {
  png: 'image/png',
  jpg: 'image/jpeg',
  jpeg: 'image/jpeg',
  gif: 'image/gif',
  bmp: 'image/bmp',
  svg: 'image/svg+xml',
};

/** Uint8Array → base64(分块避免 String.fromCharCode 栈溢出) */
function bytesToBase64(bytes: Uint8Array): string {
  let bin = '';
  const chunk = 0x8000;
  for (let i = 0; i < bytes.length; i += chunk) {
    bin += String.fromCharCode(...bytes.subarray(i, i + chunk));
  }
  return btoa(bin);
}

/** HTML 文本转义(文本内容入 HTML,防注入/破版式) */
function escapeHtml(s: string): string {
  return s.replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;');
}

/**
 * 从单张 slide XML 抽取纯文本(a:p 段落,a:t 文本块拼接)。
 * 纯函数(入参 XML 串,DOMParser 解析),可单测;渲染管线内复用同一实现。
 */
export function extractTextFromSlideXml(slideXml: string): string {
  const doc = new DOMParser().parseFromString(slideXml, 'application/xml');
  const paragraphs = doc.getElementsByTagName('a:p');
  const lines: string[] = [];
  for (let i = 0; i < paragraphs.length; i++) {
    const runs = paragraphs[i].getElementsByTagName('a:t');
    let line = '';
    for (let j = 0; j < runs.length; j++) {
      line += runs[j].textContent ?? '';
    }
    lines.push(line);
  }
  return lines.join('\n');
}

/** 读取 a:xfrm(坐标/尺寸,EMU→px)。缺 xfrm 返回全 0(占位符继承母版,退流式)。 */
function readXfrm(node: Element): {
  x: number;
  y: number;
  cx: number;
  cy: number;
} {
  const xfrm = node.getElementsByTagName('a:xfrm')[0];
  const off = xfrm?.getElementsByTagName('a:off')[0];
  const ext = xfrm?.getElementsByTagName('a:ext')[0];
  const num = (el: Element | undefined, attr: string) =>
    el ? parseInt(el.getAttribute(attr) ?? '0', 10) || 0 : 0;
  return {
    x: emuToPx(num(off, 'x')),
    y: emuToPx(num(off, 'y')),
    cx: emuToPx(num(ext, 'cx')),
    cy: emuToPx(num(ext, 'cy')),
  };
}

/** 读取首个 a:rPr sz(百分之一磅 → px,pt × 4/3)。无则 undefined。 */
function readFontSize(node: Element): number | undefined {
  const rpr = node.getElementsByTagName('a:rPr')[0];
  const sz = rpr?.getAttribute('sz');
  if (!sz) return undefined;
  return (parseInt(sz, 10) / 100) * (4 / 3);
}

/** 解析 slideN.xml.rels → { rId → target(相对路径,如 ../media/image1.png) } */
function parseRels(relsXml: string | undefined): Record<string, string> {
  const map: Record<string, string> = {};
  if (!relsXml) return map;
  const doc = new DOMParser().parseFromString(relsXml, 'application/xml');
  const rels = doc.getElementsByTagName('Relationship');
  for (let i = 0; i < rels.length; i++) {
    const id = rels[i].getAttribute('Id');
    const target = rels[i].getAttribute('Target');
    if (id && target) map[id] = target;
  }
  return map;
}

/** rels 相对路径(自 baseDir)→ zip 内绝对路径,消 '..' 段 */
function resolveRelPath(baseDir: string, rel: string): string {
  const parts = (baseDir + rel).split('/');
  const stack: string[] = [];
  for (const p of parts) {
    if (p === '..') stack.pop();
    else if (p === '.' || p === '') continue;
    else stack.push(p);
  }
  return stack.join('/');
}

interface SlideShape {
  text: string;
  x: number;
  y: number;
  cx: number;
  cy: number;
  fontSize?: number;
}

interface SlideImage {
  dataUrl: string;
  x: number;
  y: number;
  cx: number;
  cy: number;
}

/** 元素内 a:p/a:t 文本(段落拼换行)—— extractTextFromSlideXml 的元素版本,渲染管线复用 */
function extractParagraphText(el: Element): string {
  const ps = el.getElementsByTagName('a:p');
  let text = '';
  for (let j = 0; j < ps.length; j++) {
    const ts = ps[j].getElementsByTagName('a:t');
    let line = '';
    for (let k = 0; k < ts.length; k++) line += ts[k].textContent ?? '';
    if (line) text += (text ? '\n' : '') + line;
  }
  return text;
}

/** 解析单张 slide + 其 rels → 形状(文本)/图片列表 */
function parseSlide(
  slideXml: string,
  rels: Record<string, string>,
  files: Record<string, Uint8Array>,
): { shapes: SlideShape[]; images: SlideImage[] } {
  const doc = new DOMParser().parseFromString(slideXml, 'application/xml');
  const shapes: SlideShape[] = [];
  const images: SlideImage[] = [];

  const sps = doc.getElementsByTagName('p:sp');
  for (let i = 0; i < sps.length; i++) {
    const text = extractParagraphText(sps[i]);
    if (!text) continue;
    const { x, y, cx, cy } = readXfrm(sps[i]);
    shapes.push({ text, x, y, cx, cy, fontSize: readFontSize(sps[i]) });
  }

  const pics = doc.getElementsByTagName('p:pic');
  for (let i = 0; i < pics.length; i++) {
    const blip = pics[i].getElementsByTagName('a:blip')[0];
    const embed = blip?.getAttribute('r:embed');
    if (!embed) continue;
    const rel = rels[embed];
    if (!rel) continue;
    const absPath = resolveRelPath('ppt/slides/', rel);
    const bytes = files[absPath] ?? files[rel];
    if (!bytes) continue;
    const ext = absPath.split('.').pop()?.toLowerCase() ?? '';
    const mime = IMG_MIME[ext] ?? 'application/octet-stream';
    const { x, y, cx, cy } = readXfrm(pics[i]);
    images.push({
      dataUrl: `data:${mime};base64,${bytesToBase64(bytes)}`,
      x,
      y,
      cx,
      cy,
    });
  }

  return { shapes, images };
}

/** 取 presentation.xml 的 sldSz → 幻灯片尺寸(px)。缺省 10in × 7.5in(4:3)。 */
function getSlideSize(presentationXml: string | undefined): {
  cx: number;
  cy: number;
} {
  const defaultCx = emuToPx(9144000); // 10in
  const defaultCy = emuToPx(6858000); // 7.5in
  if (!presentationXml) return { cx: defaultCx, cy: defaultCy };
  const doc = new DOMParser().parseFromString(
    presentationXml,
    'application/xml',
  );
  const sz = doc.getElementsByTagName('p:sldSz')[0];
  return {
    cx: sz?.getAttribute('cx')
      ? emuToPx(parseInt(sz.getAttribute('cx')!, 10))
      : defaultCx,
    cy: sz?.getAttribute('cy')
      ? emuToPx(parseInt(sz.getAttribute('cy')!, 10))
      : defaultCy,
  };
}

/** 枚举 ppt/slides/slideN.xml,按 N 升序(文件名序 = 多数演示文稿放映序) */
function listSlidePaths(files: Record<string, Uint8Array>): string[] {
  return Object.keys(files)
    .filter((p) => /^ppt\/slides\/slide\d+\.xml$/.test(p))
    .sort((a, b) => {
      const na = parseInt(a.match(/slide(\d+)\.xml/)![1], 10);
      const nb = parseInt(b.match(/slide(\d+)\.xml/)![1], 10);
      return na - nb;
    });
}

interface ParsedSlide {
  shapes: SlideShape[];
  images: SlideImage[];
}

/** px 坐标 → 相对幻灯片盒的百分比(两位小数);total<=0 防除零回 0。 */
function pctOf(value: number, total: number): string {
  const v = total > 0 ? (value / total) * 100 : 0;
  return (Math.round(v * 100) / 100).toString();
}

/**
 * 组装完整 HTML 文档(幻灯片流式渲染,纵向堆叠)。
 *
 * 2026-12-22 验收反馈改版:不再构建期定宽缩放(760 定宽在窄面板下产生 iframe 内
 * 横向滚动、无法完整展示),改以「幻灯片盒 width:100%/max-width/aspect-ratio + 坐标
 * 百分比 + 字号 cqw」表达——幻灯片随面板宽度等比缩放,任意宽度完整展示且
 * `margin:0 auto` 水平居中;cqw 依赖 container queries(2022 年后主流浏览器全绿),
 * 降级仅字号回退默认,内容仍完整可读。
 */
function buildHtmlDoc(
  slideSize: { cx: number; cy: number },
  slides: ParsedSlide[],
  fileName: string,
): string {
  // 上限沿用老版 760 底宽(防超宽面板过度放大);窄于自然尺寸则跟随面板收缩。
  const capW = Math.min(Math.round(slideSize.cx > 0 ? slideSize.cx : 760), 760) || 760;

  const slidesHtml = slides
    .map((s) => {
      const imgs = s.images
        .map((im) => {
          return `<img src="${im.dataUrl}" style="position:absolute;left:${pctOf(im.x, slideSize.cx)}%;top:${pctOf(im.y, slideSize.cy)}%;width:${pctOf(im.cx, slideSize.cx)}%;height:${pctOf(im.cy, slideSize.cy)}%;object-fit:contain;" />`;
        })
        .join('');
      const shapes = s.shapes
        .map((sh) => {
          // 字号换算 cqw(容器宽的百分之一):随幻灯片盒宽等比缩放,替代旧定值 px 缩放。
          const fs =
            sh.fontSize && slideSize.cx > 0
              ? `font-size:${Math.round((sh.fontSize / slideSize.cx) * 10000) / 100}cqw;`
              : '';
          return `<div style="position:absolute;left:${pctOf(sh.x, slideSize.cx)}%;top:${pctOf(sh.y, slideSize.cy)}%;width:${pctOf(sh.cx, slideSize.cx)}%;height:${pctOf(sh.cy, slideSize.cy)}%;${fs}overflow:hidden;white-space:pre-wrap;word-break:break-word;color:#1e293b;">${escapeHtml(
            sh.text,
          )}</div>`;
        })
        .join('');
      return `<div class="slide" style="container-type:inline-size;position:relative;width:100%;max-width:${capW}px;aspect-ratio:${Math.round(slideSize.cx)} / ${Math.round(slideSize.cy)};background:#fff;margin:0 auto 20px;overflow:hidden;box-shadow:0 1px 3px rgba(15,23,42,0.12);">${imgs}${shapes}</div>`;
    })
    .join('');

  const emptyNote =
    slides.length === 0
      ? `<p style="text-align:center;color:#94a3b8;padding:40px 0;">该演示文稿未解析出幻灯片内容,请下载后查看。</p>`
      : '';

  return `<!doctype html><html><head><meta charset="utf-8" /><title>${escapeHtml(
    fileName,
  )}</title><style>body{margin:0;padding:20px;background:#f8fafc;font-family:-apple-system,BlinkMacSystemFont,'Segoe UI','PingFang SC','Microsoft YaHei',sans-serif;}</style></head><body>${emptyNote}${slidesHtml}</body></html>`;
}

/**
 * 渲染 .pptx Blob → HTML 文档串(喂 <iframe srcDoc>)。
 *
 * 懒加载 fflate 解 ZIP;DOMParser 解 XML;文本/图片/坐标抽出后缩放组装。
 * 失败(zip 损坏 / 非 pptx)抛 Error,调用方 catch 显错误态 + 重试。
 *
 * @param blob .pptx 文件字节(来自内容链 fetch)
 * @param fileName 文件名(入 HTML title,调试/无障碍)
 */
export async function renderPptxHTML(
  blob: Blob,
  fileName: string,
): Promise<string> {
  const buf = new Uint8Array(await blob.arrayBuffer());
  const { unzipSync } = await import('fflate');
  const files = unzipSync(buf);

  const decode = (path: string) =>
    files[path] ? new TextDecoder().decode(files[path]) : undefined;

  const slideSize = getSlideSize(decode('ppt/presentation.xml'));
  const slidePaths = listSlidePaths(files);
  if (slidePaths.length === 0) {
    // 无 slides:仍产出提示文档(非抛错),让用户看到"解析不到幻灯片"而非报错
    return buildHtmlDoc(slideSize, [], fileName);
  }

  const slides: ParsedSlide[] = slidePaths.map((sp) => {
    const relsPath = sp.replace('ppt/slides/', 'ppt/slides/_rels/') + '.rels';
    return parseSlide(decode(sp) ?? '', parseRels(decode(relsPath)), files);
  });

  return buildHtmlDoc(slideSize, slides, fileName);
}
