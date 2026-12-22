import { IconButton } from '@/components/ui';
import { getLanguageRenderer } from '@tc-chat/ui/es/MarkdownRender/plugins';
import { Check, Copy } from 'lucide-react';
import { isValidElement, type ReactNode, useEffect, useRef, useState } from 'react';
import { PrismAsync } from 'react-syntax-highlighter';
import { oneDark, oneLight } from 'react-syntax-highlighter/dist/esm/styles/prism';
import { useIsDark } from './useIsDark';

/** While a block is streaming, re-highlight only after the output has paused for this long. */
const STREAMING_HIGHLIGHT_DELAY_MS = 120;
/** Very long lines are skipped so highlighting cannot stall the conversation. */
const MAX_HIGHLIGHTED_LINE_LENGTH = 800;
/** Shared by the code block and the tool-step detail so both fold at the same height. */
export const MAX_BLOCK_HEIGHT = 480;
const COPIED_RESET_MS = 2000;
const CODE_FONT_FAMILY = 'Consolas, Monaco, "Andale Mono", "Ubuntu Mono", monospace';
const PRE_STYLE_KEY = 'pre[class*="language-"]';

export type CodeStreamStatus = 'loading' | 'done';

export interface CodeBlockProps {
  children?: ReactNode;
  className?: string;
  /** Fenced language, supplied by the Markdown renderer. */
  lang?: string;
  /** True for a fenced/indented block, false for inline code. */
  block?: boolean;
  streamStatus?: CodeStreamStatus;
}

const INLINE_CODE_STYLE: React.CSSProperties = {
  display: 'inline',
  paddingInline: '4px',
  marginInline: '4px',
  wordBreak: 'break-all',
  border: '1px solid #e7e9e8',
  backgroundColor: '#0000000f',
  color: 'inherit',
  borderRadius: '4px',
};

/** The Markdown renderer hands over React nodes; only their text is code. */
function extractText(node: ReactNode): string {
  if (typeof node === 'string' || typeof node === 'number') return String(node);
  if (Array.isArray(node)) return node.map(extractText).join('');
  if (isValidElement<{ children?: ReactNode }>(node)) return extractText(node.props.children);
  return '';
}

/**
 * Split streaming code into the part that is safe to highlight (complete lines that were already
 * present when the output last paused) and the unfinished tail, which stays plain until the next
 * pause. The tail must still render immediately so the streamed text never appears to stall.
 */
function splitStreaming(deferred: string, code: string, streaming: boolean) {
  if (!streaming) return { stable: code, tail: '' };
  const completeLineEnd = deferred.lastIndexOf('\n') + 1;
  const stable = completeLineEnd > 0 && code.startsWith(deferred) ? deferred.slice(0, completeLineEnd) : '';
  return { stable, tail: code.slice(stable.length) };
}

function PlainCode({ code }: { code: string }) {
  return (
    <pre className="m-0 whitespace-pre px-3 py-2" style={{ fontFamily: CODE_FONT_FAMILY }}>
      {code}
    </pre>
  );
}

function HighlightedCodeBlock({
  code,
  language,
  streamStatus,
}: {
  code: string;
  language: string | undefined;
  streamStatus: CodeStreamStatus;
}) {
  const dark = useIsDark();
  const streaming = streamStatus === 'loading';
  // A block that mounts mid-stream starts unhighlighted; settled (history) blocks highlight at once.
  const [deferred, setDeferred] = useState(() => (streaming ? '' : code));
  const [copied, setCopied] = useState(false);
  const scrollRef = useRef<HTMLDivElement>(null);

  useEffect(() => {
    if (!streaming) {
      setDeferred(code);
      return;
    }
    const timer = window.setTimeout(() => setDeferred(code), STREAMING_HIGHLIGHT_DELAY_MS);
    return () => window.clearTimeout(timer);
  }, [code, streaming]);

  // Keep a streaming block pinned to its newest line once it exceeds the height cap.
  useEffect(() => {
    const element = scrollRef.current;
    if (element && streaming) element.scrollTop = element.scrollHeight;
  }, [code, streaming]);

  const { stable, tail } = splitStreaming(deferred, code, streaming);
  const highlightable =
    Boolean(language) &&
    stable.length > 0 &&
    code.split('\n').every((line) => line.length <= MAX_HIGHLIGHTED_LINE_LENGTH);
  const theme = dark ? oneDark : oneLight;
  const preStyle = theme[PRE_STYLE_KEY];

  const handleCopy = async () => {
    try {
      await navigator.clipboard.writeText(code);
      setCopied(true);
      window.setTimeout(() => setCopied(false), COPIED_RESET_MS);
    } catch {
      // Clipboard access can be denied; nothing to recover to.
    }
  };

  const copyLabel = copied ? '已复制' : '复制';
  return (
    <div className="my-2 overflow-hidden rounded-lg border border-border" data-lang={language}>
      {language ? (
        <div className="flex min-h-[36px] items-center justify-between border-b border-border bg-muted px-3 text-xs text-muted-foreground">
          <span>{language}</span>
          <IconButton
            size="sm"
            label={copyLabel}
            onClick={handleCopy}
            className="text-muted-foreground hover:text-foreground"
            icon={copied ? <Check size={14} aria-hidden="true" /> : <Copy size={14} aria-hidden="true" />}
          />
        </div>
      ) : null}
      <div ref={scrollRef} className="overflow-auto" style={{ maxHeight: MAX_BLOCK_HEIGHT, background: language ? preStyle?.background : undefined }}>
        {highlightable ? (
          <div className="min-w-full px-3 py-2">
            <PrismAsync language={language} style={theme} customStyle={{ margin: 0, background: 'transparent' }}>
              {stable}
            </PrismAsync>
            {tail ? (
              <div className="whitespace-pre" style={{ fontFamily: CODE_FONT_FAMILY, color: preStyle?.color }}>
                {tail}
              </div>
            ) : null}
          </div>
        ) : (
          <PlainCode code={code} />
        )}
      </div>
    </div>
  );
}

/**
 * Fenced code block renderer: language title bar with a copy action, theme-aware highlighting,
 * and horizontal scrolling instead of forced wrapping. Unlabelled blocks stay plain. Inline code
 * keeps the default look. Languages with a dedicated renderer (mermaid, react render) are delegated.
 */
export function CodeBlock({ children, className, lang, block, streamStatus = 'done' }: CodeBlockProps) {
  if (!block) {
    return (
      <code className={className} style={INLINE_CODE_STYLE}>
        {children}
      </code>
    );
  }
  const language = lang?.trim().toLowerCase() || undefined;
  const Specialized = language ? getLanguageRenderer(language) : undefined;
  if (Specialized) {
    return (
      <Specialized lang={language} streamStatus={streamStatus}>
        {extractText(children)}
      </Specialized>
    );
  }
  return <HighlightedCodeBlock code={extractText(children)} language={language} streamStatus={streamStatus} />;
}

/** Replaces the default `<pre>` wrapper, which forces wrapped, clipped code. */
export function PlainPre({ children }: { children?: ReactNode }) {
  return <>{children}</>;
}
