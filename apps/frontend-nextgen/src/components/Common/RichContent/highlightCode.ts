import hljs from 'highlight.js/lib/core';
import bash from 'highlight.js/lib/languages/bash';
import css from 'highlight.js/lib/languages/css';
import go from 'highlight.js/lib/languages/go';
import java from 'highlight.js/lib/languages/java';
import javascript from 'highlight.js/lib/languages/javascript';
import json from 'highlight.js/lib/languages/json';
import markdown from 'highlight.js/lib/languages/markdown';
import python from 'highlight.js/lib/languages/python';
import rust from 'highlight.js/lib/languages/rust';
import sql from 'highlight.js/lib/languages/sql';
import typescript from 'highlight.js/lib/languages/typescript';
import xml from 'highlight.js/lib/languages/xml';
import yaml from 'highlight.js/lib/languages/yaml';

/** 代码块语言标识别名 → highlight.js 注册语言。 */
const LANGUAGE_ALIASES: Record<string, string> = {
  js: 'javascript',
  jsx: 'javascript',
  mjs: 'javascript',
  cjs: 'javascript',
  ts: 'typescript',
  tsx: 'typescript',
  py: 'python',
  sh: 'bash',
  shell: 'bash',
  zsh: 'bash',
  html: 'xml',
  htm: 'xml',
  svg: 'xml',
  yml: 'yaml',
  md: 'markdown',
};

const LANGUAGES = {
  bash,
  css,
  go,
  java,
  javascript,
  json,
  markdown,
  python,
  rust,
  sql,
  typescript,
  xml,
  yaml,
};

let languagesRegistered = false;

function ensureLanguages(): void {
  if (languagesRegistered) return;
  for (const [name, language] of Object.entries(LANGUAGES)) {
    hljs.registerLanguage(name, language);
  }
  languagesRegistered = true;
}

/** 归一化 Markdown 围栏上的语言标识（去掉 info string 里的附加参数并展开常见别名）。 */
export function normalizeHighlightLanguage(language: string): string {
  const token = language.trim().toLowerCase().split(/\s+/)[0] ?? '';
  return LANGUAGE_ALIASES[token] ?? token;
}

/**
 * markdown-it 的 highlight 回调。
 * 返回 highlight.js 生成的 `hljs-*` token 标记；空语言或未支持语言返回空串，
 * 由 markdown-it 走默认的 HTML 转义（等宽/背景样式由 .markdown-body 提供）。
 */
export function highlightCode(code: string, language: string): string {
  if (!code) return '';
  ensureLanguages();
  const normalized = normalizeHighlightLanguage(language);
  if (!normalized || !hljs.getLanguage(normalized)) return '';
  try {
    return hljs.highlight(code, { language: normalized, ignoreIllegals: true }).value;
  } catch {
    return '';
  }
}
