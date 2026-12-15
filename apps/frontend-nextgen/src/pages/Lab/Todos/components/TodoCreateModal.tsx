import { Button } from '@/components/ui/Button';
import { Input } from '@/components/ui/Input';
import { Modal, ModalContent, ModalDescription, ModalFooter, ModalHeader, ModalTitle } from '@/components/ui/Modal';
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from '@/components/ui/Select';
import { Textarea } from '@/components/ui/Textarea';
import type { CreateTodoInput, TodoExecutor, TodoExecutorOption, TodoOwner } from '@/domain/todos/models';
import { getCapabilities } from '@/capabilities';
import { useEffect, useState } from 'react';
import { TodoExecutorSelect } from './TodoExecutorSelect';

interface TodoCreateModalProps {
  open: boolean;
  executorOptions: TodoExecutorOption[];
  owners: TodoOwner[];
  /** 当前登录操作人；每次打开弹窗都作为默认负责人，不在候选列表时回退首位。 */
  currentOwner?: TodoOwner;
  loading: boolean;
  onOpenChange: (open: boolean) => void;
  onSubmit: (input: Omit<CreateTodoInput, 'spaceId'>) => Promise<boolean>;
}

type ExecutionMode = 'team' | 'platform';

export function TodoCreateModal({
  open,
  executorOptions,
  owners,
  currentOwner,
  loading,
  onOpenChange,
  onSubmit,
}: TodoCreateModalProps) {
  const [executionMode, setExecutionMode] = useState<ExecutionMode>('team');
  const [title, setTitle] = useState('');
  const [description, setDescription] = useState('');
  const [executor, setExecutor] = useState<TodoExecutor | undefined>();
  const [ownerId, setOwnerId] = useState('');
  // 平台代理仅在非生产联调环境暴露；线上保持小队/手动执行流程。
  const showPlatformAuto = getCapabilities().getRuntimeEnvironment().value !== 'PROD';
  const platformAuto = showPlatformAuto && executionMode === 'platform';

  // 默认负责人优先当前登录者；若登录者不在空间成员候选中，回退首位可选负责人，避免卡死创建。
  const defaultOwnerId =
    currentOwner && owners.some((owner) => owner.userId === currentOwner.userId)
      ? currentOwner.userId
      : owners[0]?.userId ?? '';
  // 未手动选择时实时跟随默认值；手选值失效（如成员列表刷新）时也回到默认。
  const selectedOwnerId =
    ownerId && owners.some((owner) => owner.userId === ownerId) ? ownerId : defaultOwnerId;

  const closeModal = () => {
    // 关闭即清空手选，下次打开重新默认当前登录者，不跨弹窗持久保存。
    setOwnerId('');
    onOpenChange(false);
  };

  const handleOpenChange = (nextOpen: boolean) => {
    if (!nextOpen) setOwnerId('');
    onOpenChange(nextOpen);
  };

  useEffect(() => {
    if (!open) return;
    setExecutionMode('team');
    setTitle('');
    setDescription('');
    const firstExecutor = executorOptions[0];
    setExecutor(
      firstExecutor
        ? {
            type: firstExecutor.type,
            id: firstExecutor.id,
            ...(firstExecutor.revisionId ? { revisionId: firstExecutor.revisionId } : {}),
          }
        : undefined,
    );
    setOwnerId('');
  }, [open]);

  useEffect(() => {
    if (!open || executor || !executorOptions[0]) return;
    const first = executorOptions[0];
    setExecutor({ type: first.type, id: first.id, ...(first.revisionId ? { revisionId: first.revisionId } : {}) });
  }, [executor, executorOptions, open]);

  const submit = async () => {
    const owner = owners.find((item) => item.userId === selectedOwnerId);
    if (!title.trim() || (!platformAuto && !executor) || !owner) return;
    const success = await onSubmit({
      title: title.trim(),
      description: description.trim(),
      ...(platformAuto ? { mode: 'platform_auto' as const } : { executor }),
      owner,
    });
    if (success) closeModal();
  };

  return (
    <Modal open={open} onOpenChange={handleOpenChange}>
      <ModalContent size="lg" aria-describedby={undefined}>
        <ModalHeader>
          <ModalTitle>发起待办</ModalTitle>

          <ModalDescription>填写待办内容，选择执行模式和人工负责人。</ModalDescription>
        </ModalHeader>
        <div className="space-y-4">
          <label className="block space-y-1.5 text-sm font-medium text-foreground">
            <span>标题</span>
            <Input
              value={title}
              onChange={(event) => setTitle(event.target.value)}
              placeholder="一句话描述这个待办"
              autoFocus
            />
          </label>
          <label className="block space-y-1.5 text-sm font-medium text-foreground">
            <span>正文</span>
            <Textarea
              value={description}
              onChange={(event) => setDescription(event.target.value)}
              placeholder="详细描述、验收标准、上下文..."
              rows={5}
            />
          </label>
          <div className="space-y-1.5 text-sm font-medium text-foreground">
            <span>执行模式</span>
            <div className="flex gap-2" role="group" aria-label="执行模式">
              <Button
                type="button"
                variant="ghost"
                aria-pressed={executionMode === 'team'}
                onClick={() => setExecutionMode('team')}
                className={`h-auto min-w-0 flex-1 items-start justify-start whitespace-normal rounded-lg border px-3 py-2 text-left text-sm font-normal transition-all ${
                  executionMode === 'team'
                    ? 'border-primary bg-primary/5 ring-1 ring-primary text-foreground'
                    : 'border-border bg-card text-muted-foreground hover:bg-accent'
                }`}
              >
                <span className="min-w-0 space-y-0.5">
                  <span className="block font-medium">小队模式</span>
                  <span className="block text-xs text-muted-foreground">由用户指定小队执行该待办</span>
                </span>
              </Button>
              {showPlatformAuto ? (
                <Button
                  type="button"
                  variant="ghost"
                  aria-pressed={executionMode === 'platform'}
                  onClick={() => setExecutionMode('platform')}
                  className={`h-auto min-w-0 flex-1 items-start justify-start whitespace-normal rounded-lg border px-3 py-2 text-left text-sm font-normal transition-all ${
                    executionMode === 'platform'
                      ? 'border-primary bg-primary/5 ring-1 ring-primary text-foreground'
                      : 'border-border bg-card text-muted-foreground hover:bg-accent'
                  }`}
                >
                  <span className="min-w-0 space-y-0.5">
                    <span className="block font-medium">代理模式</span>
                    <span className="block text-xs text-muted-foreground">由平台代理用户执行该待办</span>
                  </span>
                </Button>
              ) : null}
            </div>
          </div>
          <div className="space-y-1.5 text-sm font-medium text-foreground">
            <span>执行方</span>
            {platformAuto ? null : (
              <TodoExecutorSelect options={executorOptions} value={executor} onChange={setExecutor} />
            )}
          </div>
          <label className="block space-y-1.5 text-sm font-medium text-foreground">
            <span>负责人</span>
            <Select value={selectedOwnerId || undefined} onValueChange={setOwnerId} disabled={owners.length === 0}>
              <SelectTrigger aria-label="选择负责人">
                <SelectValue placeholder={owners.length ? '请选择负责人' : '当前空间暂无可选成员'} />
              </SelectTrigger>
              <SelectContent>
                {owners.map((owner) => (
                  <SelectItem key={owner.userId} value={owner.userId}>
                    {owner.userName}
                  </SelectItem>
                ))}
              </SelectContent>
            </Select>
          </label>
        </div>
        <ModalFooter>
          <Button variant="outline" onClick={closeModal}>
            取消
          </Button>
          <Button
            loading={loading}
            disabled={!title.trim() || (!platformAuto && !executor) || !selectedOwnerId}
            onClick={() => void submit()}
          >
            创建待办
          </Button>
        </ModalFooter>
      </ModalContent>
    </Modal>
  );
}
