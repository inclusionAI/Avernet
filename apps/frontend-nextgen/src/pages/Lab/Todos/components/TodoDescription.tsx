import { SafeHtml, sanitizeMarkdownHtml } from '@/components/Common/RichContent';
import MarkdownIt from 'markdown-it';
import { useMemo } from 'react';

const markdown = new MarkdownIt({ html: false, breaks: true, linkify: true });

/** 将后端标准化后的安全 Markdown 渲染为待办描述，不直接执行来源 HTML。 */
export function TodoDescription({ content, clamped }: { content: string; clamped: boolean }) {
  const html = useMemo(
    () => sanitizeMarkdownHtml(markdown.render(content)),
    [content],
  );

  if (!content) {
    return <p className="m-0 text-sm leading-relaxed text-foreground">暂无描述</p>;
  }

  return (
    <SafeHtml
      html={html}
      className={[
        'prose prose-sm max-w-none break-words text-sm leading-relaxed text-foreground dark:prose-invert',
        'prose-headings:mb-2 prose-headings:mt-4 prose-headings:font-semibold prose-headings:first:mt-0',
        'prose-p:my-2 prose-li:my-0.5 prose-a:text-primary prose-a:no-underline hover:prose-a:underline',
        clamped ? 'line-clamp-6' : '',
      ].join(' ')}
    />
  );
}
