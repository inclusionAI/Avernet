import { aixUiPlugin, type MarkdownExtensionPlugin } from '@tc-chat/ui/es/MarkdownRender';
import { createElement } from 'react';

const tagAttribute = /([^\s=/"'<>]+)(?:\s*=\s*(?:"([^"]*)"|'([^']*)'|([^\s"'=<>`]+)))?/g;
const isReservedComponent = (value: unknown) =>
  typeof value === 'string' && value.trim().toLowerCase() === 'workflow.workflowruncard';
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
            Array.from(attrs.matchAll(tagAttribute)).some(([, name, doubleQuoted, singleQuoted, bare]) =>
              /^(?:data-)?component$/i.test(name) && isReservedComponent(doubleQuoted ?? singleQuoted ?? bare),
            )
          )
            return escapeHtml(token.raw);
          return render.call(this, token);
        },
      };
    }),
  componentFactory: async () => {
    const components = await aixUiPlugin.componentFactory?.();
    const AixUi = components?.aixui;
    if (!AixUi) return components ?? {};
    return {
      ...components,
      // HTML parsing can normalize attributes after the Markdown renderer has checked the raw token.
      aixui: (props: { component?: unknown; 'data-component'?: unknown }) =>
        isReservedComponent(props.component || props['data-component']) ? null : createElement(AixUi, props),
    };
  },
};
