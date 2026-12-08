import type { BotHealthCheckTarget, BotHealthPatch, BotHealthPatchPreview } from '@/domain/botHealthCheck';
import { botHealthCheckService } from '@/services/botHealthCheck';
import { useEffect, useRef, useState } from 'react';
import { toast } from 'sonner';

export interface BotHealthPatchFixRequest {
  patch: BotHealthPatch;
  preview?: BotHealthPatchPreview;
  error?: string;
}

export function useBotHealthPatchFix(
  target: BotHealthCheckTarget | undefined,
  refresh: (target: BotHealthCheckTarget) => Promise<void>,
) {
  const [patchFix, setPatchFix] = useState<BotHealthPatchFixRequest | null>(null);
  const [applying, setApplying] = useState(false);
  const [draftId, setDraftId] = useState<string>();
  const generation = useRef(0);
  const submitting = useRef(false);

  useEffect(() => {
    setPatchFix(null);
    setDraftId(undefined);
    setApplying(false);
    submitting.current = false;
    return () => {
      generation.current++;
    };
  }, [target]);

  function closePatchFix() {
    if (submitting.current) return;
    generation.current++;
    setPatchFix(null);
  }

  async function openPatchFix(patch: BotHealthPatch) {
    if (!target || submitting.current) return;
    const id = ++generation.current;
    setPatchFix({ patch });
    try {
      const preview = await botHealthCheckService.previewPatch(target, patch.patch_id);
      if (id === generation.current) setPatchFix({ patch, preview });
    } catch (err) {
      if (id === generation.current)
        setPatchFix({
          patch,
          error: err instanceof Error ? err.message : patch.is_applied ? '修复记录加载失败' : '补丁预览失败',
        });
    }
  }

  async function confirmPatchFix() {
    if (!target || !patchFix?.preview || patchFix.patch.is_applied || submitting.current) return false;
    const id = generation.current;
    const { patch, preview } = patchFix;
    submitting.current = true;
    setApplying(true);
    setPatchFix({ patch, preview });
    try {
      let publishId = draftId ?? target.context.botPublishId;
      if (target.isPublishedService && !draftId) {
        publishId = await botHealthCheckService.createRepairDraft(target);
        if (id !== generation.current) return false;
        setDraftId(publishId);
      }
      const result = await botHealthCheckService.applyPatch(target, patch.patch_id, publishId);
      if (!result.success) throw new Error(result.err_msg || '应用补丁失败');
    } catch (err) {
      if (id === generation.current)
        setPatchFix({ patch, preview, error: err instanceof Error ? err.message : '应用补丁失败' });
      return false;
    } finally {
      if (id === generation.current) {
        submitting.current = false;
        setApplying(false);
      }
    }
    if (id !== generation.current) return false;
    setPatchFix(null);
    toast.success(`「${patch.name}」修复完成`);
    await refresh(target);
    return true;
  }

  const draftNotice = target?.isPublishedService
    ? draftId
      ? '补丁将应用到已创建的升级草稿。'
      : '当前为已发布版本。确认后将创建升级草稿，并在草稿中应用补丁。'
    : undefined;
  return {
    patchFix,
    previewLoading: Boolean(patchFix && !patchFix.preview && !patchFix.error),
    applying,
    draftNotice,
    openPatchFix,
    closePatchFix,
    confirmPatchFix,
  };
}
