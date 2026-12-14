// highlight.js 10.x 的类型声明只覆盖主入口；按需引入 lib/core 与单语言模块时补一份最小声明。
declare module 'highlight.js/lib/core' {
  type HighlightLanguage = (hljs?: unknown) => unknown;

  interface HighlightJsApi {
    registerLanguage(name: string, language: HighlightLanguage): void;
    getLanguage(name: string): unknown;
    highlight(
      code: string,
      options: { language: string; ignoreIllegals?: boolean },
    ): { value: string };
  }

  const hljs: HighlightJsApi;
  export = hljs;
}

declare module 'highlight.js/lib/languages/*' {
  const language: (hljs?: unknown) => unknown;
  export default language;
}
