/**
 * PublishExcludeModal — 发布文件排除配置弹窗（build-ignore 规则管理）
 *
 * 交互模型对齐老版 open-claw PublishExcludeModal（本地草稿 + 一次性保存）：
 *  - 打开即 GET 首包（内部 ops 路由）播草种子 + 懒加载文件树根目录；
 *  - 勾选 / 取消勾选仅更新本地草稿，保存前不发请求；
 *  - 「保存」把草稿与服务端快照做差分，串行 POST add / remove，每条响应用
 *    data.paths 整表替换（权威集合）；失败中断链、保留已成功项、不自动重试
 *    （接入文档 §2/§6）；
 *  - 行尾 pills：系统目录/系统文件（禁选）与已排除（服务端已落库）；
 *  - 树未渲染到的深层路径进底部「额外排除路径」区（X 移除 / 将取消排除 + Undo2 撤销）；
 *  - 规则影响下一次构建，不删草稿文件、不动已发布实例（文案已表达）。
 *
 * 与试运行预检弹窗解耦：规则保存成功经 onRulesSaved 通知父级重查 effective 数量。
 * I/O 一律经 Service/Hook 分层（TC-G002），toast 收敛在本组件。
 */
import { ExtraExcludePaths } from './ExtraExcludePaths';
import { PublishExcludeTree } from './PublishExcludeTree';
import { useDirectoryFileCounts } from '@/hooks/useDirectoryFileCounts';
import { usePublishExcludeTree } from '@/hooks/usePublishExcludeTree';
import { usePublishIgnoreRules } from '@/hooks/usePublishIgnoreRules';
import type { BotDomain } from '@/services/botWorkshop';
import { isDirtyIgnorePaths } from '@/services/botWorkshop/buildIgnorePaths';
import { cn } from '@/utils/cn';
import { AlertCircle, Loader2 } from 'lucide-react';
import { useCallback, useEffect, useMemo } from 'react';
import { toast } from 'sonner';
import { Button } from '@/components/ui/Button';
import { Modal, ModalContent } from '@/components/ui/Modal';

export interface PublishExcludeModalProps {
  open: boolean;
  bot: BotDomain;
  /** 规则保存成功后的通知（父级试运行预检弹窗据此重查 effective 数量） */
  onRulesSaved: () => void;
  onClose: () => void;
}

export function PublishExcludeModal({ open, bot, onRulesSaved, onClose }: PublishExcludeModalProps) {
  const rules = usePublishIgnoreRules();
  const counts = useDirectoryFileCounts();
  /** 引擎解析口径：规则首包的 engine_type 优先（后端按当前构建引擎解析），页面态兜底；
   *  partial cast 的 Bot 对象可能缺 runtime，取 engine 时防御性可选链 */
  const effectiveEngineType = rules.snapshot?.engineType ?? bot.runtime?.engine;
  const tree = usePublishExcludeTree(open ? bot.id : undefined, open ? bot.ownerId : undefined, effectiveEngineType, rules.snapshot?.defaultExcludes);

  const interactionDisabled = rules.isUpdating;

  // 打开即拉规则首包（契约 entity_id 必填；缺失由入口在打开前阻断，这里兜底重查时不发）
  useEffect(() => {
    if (open && bot.entityId) {
      void rules.load(bot.id, bot.entityId);
    }
    // bot 引用随列表变化，预检身份只受 id/entityId 影响
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [open, bot.id, bot.entityId]);

  // 服务端快照（GET 首包 / 保存链逐条响应）→ 草稿种子 / saved 双同步；
  // reset（关闭）时 snapshot 置空 → 草稿一并清空
  useEffect(() => {
    if (open) {
      tree.applySnapshot(rules.snapshot?.paths ?? []);
    }
    // applySnapshot 稳定引用；快照对象是唯一驱动
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [open, rules.snapshot]);

  // 关闭时作废在途请求并清空本地态（树由 sourceBotId=undefined 自动复位）
  useEffect(() => {
    if (open) return;
    rules.reset();
    counts.reset();
    // reset/applySnapshot 稳定引用
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [open]);

  /** 树中已渲染行（规则键集合）：额外路径区以此来判定"树里看不到" */
  const renderedRuleKeys = useMemo(
    () => new Set(tree.visibleTree.map(({ item }) => item.path)),
    [tree.visibleTree],
  );

  /** 额外排除路径：saved ∪ draft 中未在当前树渲染的项（用户没展开到也能管理，不丢失） */
  const extraRulePaths = useMemo(() => {
    const union = new Set<string>([...tree.savedPaths, ...tree.draftPaths]);
    return [...union].filter((ruleKey) => !renderedRuleKeys.has(ruleKey) && !tree.isDefaultExcluded(ruleKey, 'folder')).sort();
  }, [tree.savedPaths, tree.draftPaths, renderedRuleKeys, tree.isDefaultExcluded]);

  const savedPaths = useMemo(() => rules.snapshot?.paths ?? [], [rules.snapshot]);
  const isDirty = useMemo(
    () => isDirtyIgnorePaths(savedPaths, [...tree.draftPaths]),
    [savedPaths, tree.draftPaths],
  );

  const handleCount = useCallback(
    (ruleKey: string) => {
      counts.ensureCount(bot.id, bot.ownerId, ruleKey);
    },
    [counts, bot.id, bot.ownerId],
  );

  const busy = rules.isUpdating;

  const handleSave = async () => {
    // 草稿未播种子（GET 首包在途/失败）时禁存，防把整表规则当差分误删
    if (!isDirty || busy || rules.isLoading || tree.loading) return;
    const result = await rules.save({
      botId: bot.id,
      entityId: bot.entityId,
      ownerId: bot.ownerId,
      target: [...tree.draftPaths],
    });
    if (result.ok) {
      // 老版语义：无差分「规则未变化」也按成功收尾（正常入口被 isDirty 守卫，此处兜并发窗）；
      // no-diff 结果以 changed:false 变体承载（成功链变体只带 snapshot）
      toast.success('changed' in result ? '规则未变化' : '已保存发布文件排除规则');
      onRulesSaved();
      onClose();
      return;
    }
    // 失败：草稿/列表保持原状，靠用户手动重试（不自动补偿写）
    toast.error(`保存中断：${result.errorText}`, {
      description: result.failedRuleKey ? `失败路径：${result.failedRuleKey}` : undefined,
    });
  };

  const loadingTree = rules.isLoading || tree.loading;

  return (
    <Modal open={open} onOpenChange={(next) => (!next ? onClose() : undefined)}>
      <ModalContent size="lg" className="gap-4">
        <div className="space-y-1.5">
          <h2 className="text-base font-semibold">发布文件排除</h2>
          <p className="text-sm text-muted-foreground">勾选需在发布时跳过的文件 / 文件夹：</p>
        </div>

        {rules.error ? (
          <div className="flex items-center gap-2 rounded-md border border-destructive/30 bg-destructive/5 px-3 py-2 text-xs text-destructive">
            <AlertCircle className="size-3.5 shrink-0" aria-hidden />
            查询排除规则失败：{rules.error}
            <Button
              type="button"
              variant="ghost"
              size="sm"
              className="ml-auto shrink-0 text-destructive hover:underline"
              onClick={() => bot.entityId && void rules.load(bot.id, bot.entityId)}
            >
              重试
            </Button>
          </div>
        ) : null}

        <div className="max-h-96 overflow-y-auto rounded-md border border-input">
          {loadingTree ? (
            <div className="flex items-center justify-center py-6 text-sm text-muted-foreground">
              <Loader2 className="mr-1.5 size-4 animate-spin" aria-hidden />
              正在加载资源目录…
            </div>
          ) : (
            <PublishExcludeTree
              visibleTree={tree.visibleTree}
              expandedRuleKeys={tree.expandedRuleKeys}
              pendingRuleDirs={tree.pendingRuleDirs}
              error={tree.error}
              interactionDisabled={interactionDisabled}
              draftPaths={tree.draftPaths}
              savedPaths={tree.savedPaths}
              checkState={tree.checkState}
              isProtected={tree.isProtected}
              isDefaultExcluded={tree.isDefaultExcluded}
              counts={counts.counts}
              onExpand={(ruleKey) => void tree.expand(ruleKey)}
              onCollapse={tree.collapse}
              onToggle={tree.toggle}
              onCount={handleCount}
            />
          )}
          <ExtraExcludePaths
            paths={extraRulePaths}
            savedPaths={tree.savedPaths}
            draftPaths={tree.draftPaths}
            disabled={busy}
            onRemove={tree.removeFromDraft}
            onRestore={tree.restoreToDraft}
          />
        </div>

        <div className="rounded-md border border-input bg-muted/40 px-3 py-2 text-xs text-muted-foreground">
          「已排除文件」将会跳过其全部子内容，不会发布到预发和生产态bot，减少发布耗时。
        </div>

        <div className="flex flex-col-reverse gap-2 sm:flex-row sm:justify-end">
          <Button variant="ghost" size="default" onClick={onClose} disabled={busy}>
            取消
          </Button>
          <Button
            variant="primary"
            size="default"
            onClick={() => void handleSave()}
            disabled={!isDirty || busy || loadingTree}
            className={cn(!isDirty && 'opacity-60')}
          >
            {busy ? <Loader2 className="mr-1 size-4 animate-spin" aria-hidden /> : null}
            保存
          </Button>
        </div>
      </ModalContent>
    </Modal>
  );
}

export default PublishExcludeModal;
