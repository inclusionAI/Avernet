import type { MarkdownExtensionPlugin } from '@tc-chat/ui/es/MarkdownRender';
import { ToolStepsView } from './ToolStepsView';

/**
 * Takes over `<tool>` cards in the "full" Markdown preset with the layered steps view.
 * Append it after the preset plugins: component maps merge in extension order, so the last
 * registration of `tool` wins.
 */
export const toolStepsPlugin: MarkdownExtensionPlugin = {
  name: 'tool-steps',
  factory: () => [],
  componentFactory: () => ({ tool: ToolStepsView }),
};
