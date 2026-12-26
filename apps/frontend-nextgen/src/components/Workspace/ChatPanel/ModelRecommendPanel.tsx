import {
  Badge,
  Button,
  Modal,
  ModalContent,
  ModalDescription,
  ModalFooter,
  ModalHeader,
  ModalTitle,
} from '@/components/ui';
import { modelBadgeTone } from '@/components/Workspace/ChatPanel/modelBadgeTone';
import { getModelBadgeLabels } from '@/domain/modelCapability';
import type { BotModelView } from '@/services/workspace/botSessionService';
import { cn } from '@/utils/cn';
import { Bot } from 'lucide-react';

interface ModelRecommendPanelProps {
  open: boolean;
  /** 已过滤的支持多模态模型列表。 */
  models: BotModelView[];
  /** 正在切换的模型 id；切换中禁用重复点击。 */
  selectingModelId?: string | null;
  onOpenChange: (open: boolean) => void;
  onSelect: (modelId: string) => void;
}

/**
 * 上传入口模型推荐面板：当前模型不支持多模态视觉输入时，引导用户切换到可用多模态模型；
 * 切换成功后由调用方继续原有的图片/文件上传流程，取消则不上传、不切模型。
 */
export function ModelRecommendPanel({
  open,
  models,
  selectingModelId,
  onOpenChange,
  onSelect,
}: ModelRecommendPanelProps) {
  return (
    <Modal open={open} onOpenChange={onOpenChange}>
      <ModalContent size="md" data-testid="model-recommend-panel">
        <ModalHeader>
          <ModalTitle>当前模型不支持图片输入</ModalTitle>
          <ModalDescription>切换到以下支持多模态的模型后，即可上传图片或文件。</ModalDescription>
        </ModalHeader>
        <div className="max-h-72 space-y-1 overflow-y-auto" aria-label="多模态模型推荐">
          {models.map((model) => {
            const labels = getModelBadgeLabels(model.badge);
            return (
              <Button
                key={model.modelId}
                variant="ghost"
                onClick={() => onSelect(model.modelId)}
                disabled={!!selectingModelId}
                loading={selectingModelId === model.modelId}
                className={cn(
                  'flex h-auto w-full items-center justify-start gap-2 rounded-md px-3 py-2 text-left text-sm font-normal',
                  'text-foreground hover:bg-muted',
                )}
              >
                <Bot className="h-4 w-4 flex-none text-muted-foreground" />
                <span className="min-w-0 flex-1 truncate">{model.name}</span>
                <span className="flex flex-none items-center gap-1">
                  {labels.map((label) => (
                    <Badge key={label} tone={modelBadgeTone(label)}>
                      {label}
                    </Badge>
                  ))}
                </span>
              </Button>
            );
          })}
        </div>
        <ModalFooter>
          <Button variant="ghost" onClick={() => onOpenChange(false)} disabled={!!selectingModelId}>
            取消
          </Button>
        </ModalFooter>
      </ModalContent>
    </Modal>
  );
}
