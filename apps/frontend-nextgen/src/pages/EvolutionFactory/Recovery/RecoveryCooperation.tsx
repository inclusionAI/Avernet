import type { ReactNode } from 'react';
import { MarkdownReport } from '../OutputPrimitives';

export function RecoveryDisclosure({ title, content }: { title: string; content?: string | null }) {
  if (!content?.trim()) return null;
  return (
    <details className="mt-2">
      <summary className="cursor-pointer text-[13px] text-muted-foreground hover:text-foreground">{title}</summary>
      <div className="mt-2">
        <MarkdownReport content={content} />
      </div>
    </details>
  );
}

export function RecoveryCooperation({
  title,
  notice,
  children,
}: {
  title: string;
  notice?: ReactNode;
  children?: ReactNode;
}) {
  return (
    <section className="min-w-0 rounded-lg border border-border bg-card p-4" aria-label={title}>
      <h3 className="mb-2 text-sm font-semibold text-foreground">{title}</h3>
      {notice}
      {children}
    </section>
  );
}
