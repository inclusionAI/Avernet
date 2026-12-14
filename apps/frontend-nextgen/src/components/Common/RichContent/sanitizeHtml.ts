// @asset-migrated: teamclaw 自研资产
/**
 * Markdown HTML 净化：MarkdownCell 等用 markdown-it 渲染后的 HTML 串经 DOMPurify 白名单净化，
 * 剥离 script / 事件处理器(on*) / 危险协议(javascript:、vbscript:、data:)，为受约束的 React 渲染提供纵深防御。
 * 满足安全扫描 XssRiskJsFunctionUsing 误报条件 3（对渲染内容做安全防护/编码转义）。
 */
import DOMPurify from 'dompurify';

const MARKDOWN_HTML_ALLOWED_TAGS = [
  'a',
  'p',
  'br',
  'hr',
  'h1',
  'h2',
  'h3',
  'h4',
  'h5',
  'h6',
  'ul',
  'ol',
  'li',
  'strong',
  'em',
  'del',
  'ins',
  'sub',
  'sup',
  'code',
  'pre',
  'blockquote',
  'img',
  'span',
  'div',
  'table',
  'thead',
  'tbody',
  'tr',
  'th',
  'td',
];

const MARKDOWN_HTML_ALLOWED_ATTR = ['href', 'src', 'alt', 'title', 'class'];

/** 语法高亮唯一允许保留的 class：highlight.js token 与 markdown-it 语言标识。 */
export const MARKDOWN_HIGHLIGHT_CLASS_RE =
  /^(?:hljs-[a-z0-9_-]+|language-[a-z0-9_+#.-]+)$/i;

/** GFM 表格对齐是 markdown-it 唯一会输出的 style，其它 style 一律剥离。 */
const TABLE_ALIGN_DECLARATION_RE = /^text-align\s*:\s*(left|center|right)$/i;

/** 从 style 中仅提取合法的 text-align，其它声明全部丢弃。 */
function sanitizeTableAlignStyle(value: string | null): string | undefined {
  if (!value) return undefined;
  for (const declaration of value.split(';')) {
    const match = declaration.trim().match(TABLE_ALIGN_DECLARATION_RE);
    if (match) return `text-align:${match[1].toLowerCase()}`;
  }
  return undefined;
}

/** 从 class 属性中仅保留固定前缀的语法高亮类，其余类名丢弃。 */
export function sanitizeMarkdownClassName(value: string | null): string {
  if (!value) return '';
  return value
    .split(/\s+/)
    .filter((token) => token && MARKDOWN_HIGHLIGHT_CLASS_RE.test(token))
    .join(' ');
}

function sanitizeMarkdownAttributes(root: ParentNode): void {
  root.querySelectorAll('[class]').forEach((element) => {
    const kept = sanitizeMarkdownClassName(element.getAttribute('class'));
    if (kept) element.setAttribute('class', kept);
    else element.removeAttribute('class');
  });
  root.querySelectorAll('[style]').forEach((element) => {
    const tagName = element.tagName.toLowerCase();
    const alignStyle = tagName === 'th' || tagName === 'td'
      ? sanitizeTableAlignStyle(element.getAttribute('style'))
      : undefined;
    if (alignStyle) {
      element.setAttribute('style', alignStyle);
    } else {
      element.removeAttribute('style');
    }
  });
}

/** 对 markdown-it 渲染产物做白名单净化，返回可安全注入 innerHTML 的 HTML 串。 */
export function sanitizeMarkdownHtml(html: string): string {
  const fragment = DOMPurify.sanitize(html, {
    ALLOWED_TAGS: MARKDOWN_HTML_ALLOWED_TAGS,
    ALLOWED_ATTR: [...MARKDOWN_HTML_ALLOWED_ATTR, 'style'],
    ALLOW_DATA_ATTR: false,
    RETURN_DOM_FRAGMENT: true,
  }) as unknown as DocumentFragment;
  sanitizeMarkdownAttributes(fragment);
  const container = document.createElement('div');
  container.appendChild(fragment);
  return container.innerHTML;
}

/**
 * 富文本发布说明的白名单净化：保留常见排版与链接/图片属性，移除脚本与事件注入面。
 * style 属性经 DOMPurify 透传后，由 SafeHtml richText 模式做二道裁决（颜色/字号取值白名单），双道防线。
 */
export function sanitizeRichHtml(html: string): string {
  return DOMPurify.sanitize(html, {
    ALLOWED_TAGS: [...MARKDOWN_HTML_ALLOWED_TAGS, 'b', 'i', 'u', 's', 'small', 'mark', 'figure', 'figcaption'],
    ALLOWED_ATTR: ['href', 'src', 'alt', 'title', 'style'],
    ALLOW_DATA_ATTR: false,
  });
}
