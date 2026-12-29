import { Button } from '@/components/ui/Button';
import { Modal, ModalContent, ModalDescription, ModalTitle, ModalTrigger } from '@/components/ui/Modal';
import type { WorkflowAuthoringBaselineRecovery } from '@/domain/taskEscortParity/workflowAuthoringTypes';
import { useState } from 'react';
import { EditorCode } from './EditorPrimitives';

const reviewTitle = '核对并恢复保存基线';
const databaseLabel = '数据库草稿（JSON）';
const gitLabel = 'Git Pack 工作流 YAML';

export function EditorBaselineRecovery({ review, recovering, blocked, onConfirm }: {
  review: WorkflowAuthoringBaselineRecovery;
  recovering: boolean;
  blocked: boolean;
  onConfirm: (review: WorkflowAuthoringBaselineRecovery) => void;
}) {
  const [open, setOpen] = useState(false);
  return (
    <Modal open={open} onOpenChange={(next) => { if (!recovering) setOpen(next); }}>
      <div className="flex flex-wrap items-center gap-2 rounded-lg border border-destructive/30 bg-destructive/5 p-3">
        <p role="alert" className="m-0 flex-1 text-xs text-destructive">
          数据库草稿与 Git Pack 中的工作流内容不一致。核对并恢复基线前，不能保存或发布。
        </p>
        <ModalTrigger asChild>
          <Button size="sm" variant="outline" disabled={blocked || recovering}>查看差异并恢复</Button>
        </ModalTrigger>
      </div>
      <ModalContent size="xl" showClose={!recovering}>
        <ModalTitle>{reviewTitle}</ModalTitle>
        <ModalDescription>
          请核对下方两份已存储的内容。只有点击确认才会以数据库草稿为准，更新 Git Pack 中的工作流 YAML。
          此操作不会保存或覆盖当前页面的本地编辑，也不会发布工作流。
        </ModalDescription>
        <div className="grid min-w-0 gap-4 md:grid-cols-2 [&_pre]:max-h-[45vh]">
          <div className="min-w-0">
            <h3 className="text-xs font-medium">{databaseLabel}</h3>
            <EditorCode label={databaseLabel} text={review.databaseSpecJson} />
          </div>
          <div className="min-w-0">
            <h3 className="text-xs font-medium">{gitLabel}</h3>
            <EditorCode label={gitLabel} text={review.gitYaml} />
          </div>
        </div>
        <p className="m-0 text-xs text-muted-foreground">如果不应以数据库草稿为准，请取消并联系工作流负责人手动核对数据库与 Git。</p>
        {recovering && <p role="status" className="m-0 text-xs text-muted-foreground">正在恢复并验证保存基线，请勿离开…</p>}
        <footer className="flex flex-wrap justify-end gap-2">
          <Button variant="outline" disabled={recovering} onClick={() => setOpen(false)}>取消</Button>
          <Button disabled={blocked || recovering} onClick={() => onConfirm(review)}>确认以数据库草稿恢复</Button>
        </footer>
      </ModalContent>
    </Modal>
  );
}
