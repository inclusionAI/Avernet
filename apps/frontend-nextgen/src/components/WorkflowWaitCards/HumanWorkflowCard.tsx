import { Button, Textarea } from '@/components/ui';
import type { HumanWaitCard } from '@/domain/workflowWaitCards';
import {
  buildWorkflowHumanCommand,
  HUMAN_TEXT_MAX_LENGTH,
  prepareWorkflowHumanCommand,
  type HumanCommandPreparation,
  type HumanInputValues,
} from '@/services/workspace/workflowHumanCardBridge';
import { extractErrorMessage } from '@/utils/requestErrorHandler';
import { MarkdownRenderer } from '@tc-chat/ui/es/MarkdownRender';
import { useEffect, useId, useRef, useState, type ChangeEvent, type FocusEvent } from 'react';
import { HumanCardFields } from './HumanCardFields';
import { WorkflowCardError, WorkflowCardFrame } from './WorkflowCardFrame';

const preparationLabels: Record<HumanCommandPreparation, string> = {
  filled: '命令已填入空输入框。待发送，不代表已确认。',
  copied: '命令已复制，原有草稿保持不变。待发送，不代表已确认。',
  manual: '请手动复制下方命令。待发送，不代表已确认。',
};

export function HumanWorkflowCard({ card }: { card: HumanWaitCard }) {
  const [values, setValues] = useState<HumanInputValues>({});
  const [note, setNote] = useState('');
  const [error, setError] = useState('');
  const [busy, setBusy] = useState(false);
  const [prepared, setPrepared] = useState<{ command: string; result: HumanCommandPreparation } | null>(null);
  const inFlight = useRef(false);
  const mounted = useRef(true);
  const noteId = useId();
  const commandId = useId();
  useEffect(() => {
    mounted.current = true;
    return () => {
      mounted.current = false;
    };
  }, []);
  const resetPreparation = () => {
    setPrepared(null);
    setError('');
  };
  async function prepare(action: HumanWaitCard['actions'][number]['action']) {
    if (inFlight.current || prepared) return;
    inFlight.current = true;
    setBusy(true);
    setError('');
    try {
      const command = buildWorkflowHumanCommand(card, action, values, note);
      const result = await prepareWorkflowHumanCommand(command);
      if (mounted.current) setPrepared({ command, result });
    } catch (cause) {
      if (mounted.current) setError(extractErrorMessage(cause, '命令准备失败，请重试'));
    } finally {
      inFlight.current = false;
      if (mounted.current) setBusy(false);
    }
  }
  return (
    <WorkflowCardFrame title={card.title} kind="human" status="待确认">
      {card.markdown ? (
        <div className="break-words text-foreground">
          <MarkdownRenderer content={card.markdown} />
        </div>
      ) : null}
      <HumanCardFields
        fields={card.fields}
        values={values}
        disabled={busy}
        onChange={(name, value) => {
          setValues((previous) => ({ ...previous, [name]: value }));
          resetPreparation();
        }}
      />
      <div className="space-y-1.5">
        <label htmlFor={noteId} className="text-xs font-medium">
          备注（选填）
        </label>
        <Textarea
          id={noteId}
          value={note}
          disabled={busy}
          maxLength={HUMAN_TEXT_MAX_LENGTH}
          placeholder={card.copy?.notePlaceholder || '补充说明（可选）'}
          onChange={(event: ChangeEvent<HTMLTextAreaElement>) => {
            setNote(event.target.value);
            resetPreparation();
          }}
        />
        <p className="text-xs text-muted-foreground">
          {note.length}/{HUMAN_TEXT_MAX_LENGTH}；完整命令过长时需缩短内容。
        </p>
      </div>
      {error ? <WorkflowCardError message={error} /> : null}
      <div className="flex flex-wrap gap-2">
        {card.actions.map((action) => (
          <Button
            key={action.action}
            size="sm"
            variant={action.action === 'reject' ? 'outline' : 'primary'}
            loading={busy}
            disabled={Boolean(prepared)}
            onClick={() => void prepare(action.action)}
          >
            {action.label}
          </Button>
        ))}
      </div>
      {prepared ? (
        <div className="space-y-2 rounded-lg border border-border bg-muted/40 p-3">
          <p role="status" className="text-xs text-primary">
            {preparationLabels[prepared.result]}
          </p>
          <label htmlFor={commandId} className="text-xs text-muted-foreground">
            待发送命令
          </label>
          <Textarea
            id={commandId}
            readOnly
            value={prepared.command}
            className="min-h-16 break-all font-mono text-xs"
            onFocus={(event: FocusEvent<HTMLTextAreaElement>) => event.target.select()}
          />
        </div>
      ) : null}
      <p className="break-all text-xs text-muted-foreground">
        请核对后在原会话 {card.sessionKey} 发送命令；此卡不会自动发送。等待是否仍有效及最终结果由后端校验。
      </p>
    </WorkflowCardFrame>
  );
}
