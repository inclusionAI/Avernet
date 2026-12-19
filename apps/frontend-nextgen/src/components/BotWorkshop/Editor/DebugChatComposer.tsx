import { ConversationComposerHost } from '@/components/Workspace/ConversationComposerHost';
import type { BotChatSessionView, ChatBotView } from '@/services/workspace/botSessionService';
import type { UseBotSessionFilesFeatureResult } from '@/pages/Workspace/hooks/useBotSessionFilesFeature';
import { ComposerCapabilitiesMenu } from '@/components/Workspace/TaskComposerMenu';
import type { SendFileRefs } from '@/pages/Workspace/hooks/useBotChat';
import { Sender } from '@tc-chat/ui/es/Sender';
import type { CommandConfig, FileChipConfig, SenderRef, SubmitContext } from '@tc-chat/ui/es/Sender';
import type { ReactNode, Ref, RefObject } from 'react';
import { useRef, useState } from 'react';

interface DebugChatComposerProps {
  bot: ChatBotView;
  session: BotChatSessionView | null;
  userId: string | null;
  isRequesting: boolean;
  /** 会话模型选择器放在发送按钮左侧，保持调试输入区操作聚合。 */
  modelSelector?: ReactNode;
  decorateCommands?: UseBotSessionFilesFeatureResult['decorateCommands'];
  command?: CommandConfig;
  fileChip?: FileChipConfig;
  senderRef?: RefObject<SenderRef | null>;
  onUpload?: () => void;
  /** 外部整体禁用输入区（如查看正式运行服务 Bot 时禁止在调试面板发言）。 */
  composerDisabled?: boolean;
  /** composerDisabled 生效时替换默认命令提示的指引文案。 */
  composerDisabledPlaceholder?: string;
  onSend: (content: string, options?: SendFileRefs) => void;
  onStop: () => void;
}

function toFileOptions(context: SubmitContext): SendFileRefs | undefined {
  if (!context.fileRefs?.length) return undefined;
  return {
    resourceReferences: context.fileRefs.map((file) => ({
      type: 'file',
      resource_id: file.resource_id,
      insert_id: file.insert_id,
    })),
    promptFileRefs: context.fileRefs.map((file) => ({
      resource_id: file.resource_id,
      insert_id: file.insert_id,
    })),
    fileRefDisplay: context.fileRefs.map((file) => ({
      insert_id: file.insert_id,
      name: file.display_name,
    })),
  };
}

export function DebugChatComposer({
  bot,
  session,
  userId,
  isRequesting,
  modelSelector,
  decorateCommands,
  command,
  fileChip,
  senderRef,
  onUpload,
  composerDisabled = false,
  composerDisabledPlaceholder,
  onSend,
  onStop,
}: DebugChatComposerProps) {
  const [draft, setDraft] = useState('');
  const localSenderRef = useRef<SenderRef | null>(null);
  const inputRef = senderRef ?? localSenderRef;
  const disabled = !session || !userId || isRequesting || composerDisabled;

  const send = (message: string, context: SubmitContext = { commands: [], mentions: [] }) => {
    const content = context.resolvedContent ?? message;
    if (disabled || !content.trim()) return;
    onSend(content, toFileOptions(context));
    setDraft('');
  };

  return (
    <div className="px-5 py-4">
      <ConversationComposerHost
        bot={bot}
        session={session}
        command={command}
        onSend={send}
        onInvokeCommand={(command) => {
          if (disabled) return;
          const sender = inputRef.current;
          if (!sender) return;
          const current = sender.getValue();
          const separator = current && !/\s$/.test(current) ? ' ' : '';
          sender.insert(`${separator}${command}`);
          sender.focus();
        }}
      >
        {(composer) => {
          const { header, onSend: submit } = decorateCommands?.(composer) ?? composer;
          return (
          <Sender
            ref={inputRef as Ref<SenderRef>}
            className="sender-shell w-full"
            value={draft}
            disabled={disabled}
            loading={isRequesting}
            submitType="enter"
            placeholder={composerDisabled && composerDisabledPlaceholder
              ? composerDisabledPlaceholder
              : bot.isFriendBot
                ? (fileChip ? '可使用 /file 引用文件' : '请输入你的问题或任务')
                : composer.placeholder ?? (fileChip
                ? '可使用 /file 引用文件、/skill 调用技能、/mcp 调用 MCP、/cli 调用 CLI、/clear 清空上下文'
                : '可使用 /skill 调用技能、/mcp 调用 MCP、/cli 调用 CLI、/clear 清空上下文')}
            command={composer.command}
            slots={{ header }}
            fileChip={fileChip}
            onChange={setDraft}
            onSubmit={submit}
            onCancel={onStop}
            toolbar={{
              left: (
                <ComposerCapabilitiesMenu
                  onUpload={onUpload}
                  disabled={disabled}
                  selections={[]}
                  showTaskEntries={false}
                  extraMenuRows={composer.extraMenuRows}
                />
              ),
              right: modelSelector,
            }}
          />
          );
        }}
      </ConversationComposerHost>
    </div>
  );
}
