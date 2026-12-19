import type { MarkdownExtensionPlugin } from '@tc-chat/ui/es/MarkdownRender';
import { CodeBlock, PlainPre } from './CodeBlock';

/**
 * Takes over fenced code blocks in the "full" Markdown preset. Append it after the preset plugins:
 * component maps are merged in extension order, so the last registration of `code` wins.
 */
export const codeBlockPlugin: MarkdownExtensionPlugin = {
  name: 'code-block',
  factory: () => [],
  componentFactory: () => ({ pre: PlainPre, code: CodeBlock }),
};
