/**
 * The definition editor: name, role, model, instructions and the capability
 * YAML, in one dialog.
 *
 * A presentation of the form state the library owns — it renders, and reports
 * edits back — because the same state is written by 指令 ⇄ SOUL.md syncing and
 * by the save path, and keeping it in one place is what stops the two views
 * disagreeing.
 */
import { Button } from '@/components/ui/Button';
import { Input } from '@/components/ui/Input';
import { Label } from '@/components/ui/Label';
import { Modal, ModalContent, ModalHeader, ModalTitle } from '@/components/ui/Modal';
import { Textarea } from '@/components/ui/Textarea';
import { ManifestEditor } from './ManifestEditor';
import { ModelSelector } from './ModelSelector';
import { MANIFEST_DOCS_URL } from '@/domain/agentswarm/manifest';
import {
  readManifestInstructions,
  syncManifestInstructions,
} from '@/domain/agentswarm/synthManifest';
import type { BotModelCatalog } from './useBotModelCatalog';
import type { ChatBotView } from '@/services/workspace/botSessionService';
import type { DefinitionForm } from './definitionForm';

export interface DefinitionEditorDialogProps {
  open: boolean;
  isNew: boolean;
  form: DefinitionForm;
  onFormChange: (form: DefinitionForm) => void;
  formError: string | null;
  busy: boolean;
  onSave: () => void;
  onClose: () => void;
  catalog: BotModelCatalog;
  botsLoading: boolean;
  catalogBot: ChatBotView | null;
}

export function DefinitionEditorDialog({
  open,
  isNew,
  form,
  onFormChange,
  formError,
  busy,
  onSave,
  onClose,
  catalog,
  botsLoading,
  catalogBot,
}: DefinitionEditorDialogProps) {
  return (
      <Modal open={open} onOpenChange={(next) => (next ? undefined : onClose())}>
        <ModalContent size="xl">
          <ModalHeader>
            <ModalTitle>{isNew ? '新建 Agent 定义' : '编辑 Agent 定义'}</ModalTitle>
          </ModalHeader>
          <div className="flex flex-col gap-4">
            <div className="space-y-2">
              <Label htmlFor="definition-name">
                名称 <span className="text-destructive">*</span>
              </Label>
              <Input
                id="definition-name"
                value={form.name}
                onChange={(event) => onFormChange({ ...form, name: event.target.value })}
              />
            </div>
            <div className="space-y-2">
              <Label htmlFor="definition-role">职责</Label>
              <Textarea
                id="definition-role"
                rows={2}
                value={form.role}
                onChange={(event) => onFormChange({ ...form, role: event.target.value })}
              />
            </div>
            <ModelSelector
              label="独立模型"
              inheritLabel="跟随默认 Bot"
              hint={
                botsLoading || catalog.loading
                  ? '正在读取执行 Bot 的模型目录…'
                  : catalog.error
                    ? `读取执行 Bot 的模型目录失败（${catalog.error}），可直接输入模型名称。`
                    : catalogBot
                      ? `可选模型来自执行 Bot「${catalogBot.displayName}」；选择「跟随默认 Bot」时该 Agent 使用所绑定 Bot 的模型。`
                      : '未找到可用的执行 Bot，可直接输入模型名称。'
              }
              customLabel="自定义模型"
              customPlaceholder="输入执行 Bot 可用的模型标识"
              models={catalog.models}
              value={form.model}
              onChange={(model) => onFormChange({ ...form, model })}
            />
            <div className="space-y-2">
              <Label htmlFor="definition-instructions">指令</Label>
              <Textarea
                id="definition-instructions"
                rows={4}
                value={form.instructions}
                onChange={(event) => {
                  // 指令 and the YAML's SOUL.md content are the same text, so the
                  // manifest follows this edit — carrying mcp/skills untouched.
                  const instructions = event.target.value;
                  onFormChange({
                    ...form,
                    instructions,
                    manifestDocument: syncManifestInstructions(form.manifestDocument, instructions),
                  });
                }}
              />
              <p className="m-0 text-xs leading-5 text-muted-foreground">
                具体行为要求，等同 YAML 中 SOUL.md 的 content；两处改任一处都会同步。
              </p>
            </div>
            {/* YAML is a first-class part of a definition: it decides the persona
                and tools. It is editable as a form or raw YAML — one document,
                two views — so editing a definition never silently drops it. */}
            <ManifestEditor
              value={form.manifestDocument}
              onChange={(manifestDocument) => {
                // The reverse direction: editing the YAML's SOUL.md writes the
                // same text back to 指令, so the two never disagree.
                const mirrored = readManifestInstructions(manifestDocument);
                onFormChange({
                  ...form,
                  manifestDocument,
                  instructions: mirrored === null ? form.instructions : mirrored,
                });
              }}
            />
            <p className="m-0 text-xs leading-5 text-muted-foreground">
              identity / mcp / skills / resources / engine_config / cli_tools 的完整语法见
              <a href={MANIFEST_DOCS_URL} target="_blank" rel="noreferrer" className="ml-1 text-primary hover:underline">
                配置清单规范
              </a>
              。留空则由「指令」生成 SOUL.md。
            </p>
            {/* A save refusal has to be readable at a glance: it sits under a
                tall form, and the user is looking for what went wrong. */}
            {formError ? (
              <p
                role="alert"
                className="m-0 rounded-md bg-destructive/5 px-3 py-2 text-sm font-semibold text-destructive"
              >
                {formError}
              </p>
            ) : null}
          </div>
          <div className="mt-4 flex justify-end gap-2">
            <Button type="button" variant="outline" onClick={onClose}>
              取消
            </Button>
            <Button type="button" disabled={busy} onClick={onSave}>
              {busy ? '保存中…' : '保存'}
            </Button>
          </div>
        </ModalContent>
      </Modal>
  );
}
