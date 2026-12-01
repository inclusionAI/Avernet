/**
 * Verbatim text in a monospaced block.
 *
 * Payloads on the run detail page — an agent's output, its instruction, the run's
 * final answer — are data, not prose: they have to be shown exactly as stored,
 * with line breaks and indentation intact. A Markdown render would reinterpret
 * their punctuation as formatting, and a prose paragraph would collapse the
 * whitespace that makes a payload readable.
 */
export interface CodeBlockProps {
  value: string;
  /** CSS max-height; the block scrolls past it instead of pushing the layout. */
  maxHeight?: string;
}

export function CodeBlock({ value, maxHeight = '18rem' }: CodeBlockProps) {
  return (
    <pre
      className="m-0 w-full min-w-0 overflow-auto whitespace-pre rounded-lg bg-muted p-3 font-mono text-[11px] leading-5"
      style={{ maxHeight }}
    >
      <code>{value}</code>
    </pre>
  );
}