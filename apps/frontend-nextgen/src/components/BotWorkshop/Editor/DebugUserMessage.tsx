import { UserMessagePresentationHost } from '@/components/Workspace/UserMessagePresentationHost';
import { parseDebugChatMessageContent } from '@/services/botWorkshop/debugChatFiles';
import { workflowRunAixUiPlugin } from '@/components/Workspace/WorkflowRunCard/markdownPlugin';
import { AixPanelPreviewCard, hasAixPanelContent } from '@tc-chat/ui/es/AixPanelPreviewCard';
import { fileRefPlugin, MarkdownRenderer } from '@tc-chat/ui/es/MarkdownRender';
import { markdownPresets } from '@tc-chat/ui/es/MessageRenderer';
import { FileText } from 'lucide-react';

// 对齐 workspace 用户气泡的最终形态(SDK MessageRenderer openclaw preset TextRenderer):
// 正文走 markdown 链(markdownPresets.full + aixUi 插件 + fileRef → panel 轴标签被
// PanelComponentTrigger 吞为 null,气泡正文区为空),正文之后按 hasAixPanelContent
// 追加 AixPanelPreviewCard 源码摘要卡(标题 + 查看/收起源码 + 复制 + 点击重开副屏
// ——panel.handle 由调试列本地 ChatLayout root 提供)。aixUi 插件换用调试页同款
// wrapper:残留 workflowruncard 标签降级转义,与 assistant 侧一致。
const EXTENSIONS = [...markdownPresets.full, workflowRunAixUiPlugin, fileRefPlugin];

function DebugMessageContent({ content }: { content: string }) {
  const parsed = parseDebugChatMessageContent(content);
  return (
    <div className="space-y-1.5">
      {parsed.fileNames.map((name, index) => (
        <span
          key={`${name}-${index}`}
          className="flex w-fit max-w-full items-center gap-1.5 rounded-lg border border-border bg-muted px-2 py-1 text-xs"
        >
          <FileText className="size-3.5 shrink-0 text-muted-foreground" aria-hidden />
          <span className="truncate">{name}</span>
        </span>
      ))}
      {parsed.text ? (
        <div className="text-xs leading-5">
          <MarkdownRenderer
            content={parsed.text}
            extensions={EXTENSIONS}
          />
          {/* workspace TextRenderer 同款拼接:panel 轴标签后随源码摘要卡(非内联组件本体) */}
          {hasAixPanelContent(parsed.text) ? (
            <AixPanelPreviewCard content={parsed.text} />
          ) : null}
        </div>
      ) : null}
    </div>
  );
}

export function DebugUserMessage({ content }: { content: string }) {
  return (
    <UserMessagePresentationHost content={content}>
      {(text) => <DebugMessageContent content={text} />}
    </UserMessagePresentationHost>
  );
}
