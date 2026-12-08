import { aixUiPlugin, type MarkdownExtensionPlugin } from '@tc-chat/ui/es/MarkdownRender';

const componentAttribute = /(?:^|\s)component\s*=\s*(["'])(.*?)\1/i;
const escapeHtml = (text: string) => text.replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;');

/** A missed/rejected reference must never reach the SDK business-component loader. Legacy cards are unchanged. */
export const workflowRunAixUiPlugin: MarkdownExtensionPlugin = {
  ...aixUiPlugin,
  factory: async () =>
    (await aixUiPlugin.factory()).map((extension) => {
      if (extension.name !== 'aixui' || !('renderer' in extension) || typeof extension.renderer !== 'function')
        return extension;
      const render = extension.renderer;
      return {
        ...extension,
        renderer(token) {
          const attrs: unknown = token.attrs;
          if (
            typeof attrs === 'string' &&
            componentAttribute.exec(attrs)?.[2].toLowerCase() === 'workflow.workflowruncard'
          )
            return escapeHtml(token.raw);
          return render.call(this, token);
        },
      };
    }),
};
