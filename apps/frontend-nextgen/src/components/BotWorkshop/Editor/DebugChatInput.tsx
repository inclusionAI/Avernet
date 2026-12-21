import { DebugChatComposer } from '@/components/BotWorkshop/Editor/DebugChatComposer';
import type { UseBotSessionFilesFeatureResult } from '@/pages/Workspace/hooks/useBotSessionFilesFeature';
import type { ComponentProps } from 'react';
import { useEffect, useRef } from 'react';

type Props = Pick<ComponentProps<typeof DebugChatComposer>,
  'bot' | 'session' | 'userId' | 'isRequesting' | 'modelSelector' | 'composerDisabled'
  | 'composerDisabledPlaceholder' | 'onSend' | 'onStop'
>;

/** Panel keys this entire input scope, including the release upload/file overlays. */
export function DebugChatInput({ files, ...props }: Props & { files: UseBotSessionFilesFeatureResult }) {
  const cancelUploads = useRef(files.cancelUploads);
  cancelUploads.current = files.cancelUploads;
  useEffect(() => () => cancelUploads.current(), []);

  return (
    <>
      <DebugChatComposer
        {...props}
        decorateCommands={files.decorateCommands}
        command={files.command}
        fileChip={files.filesSupported ? files.fileChip : undefined}
        senderRef={files.senderRef}
        onUpload={files.filesSupported ? files.openUpload : undefined}
      />
    </>
  );
}
