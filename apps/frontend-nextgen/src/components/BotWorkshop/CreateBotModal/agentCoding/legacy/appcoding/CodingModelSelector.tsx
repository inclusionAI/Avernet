import { Button } from '@/components/ui/Button';
import { getModelProviderLabel, groupModelsByProvider } from '@/domain/codingModelProviders';
import { cn } from '@/utils/cn';
import { Check, ChevronDown, ChevronRight, X } from 'lucide-react';
import React from 'react';
import type { ModelOption } from './CodingModelConfigField';
import { isCodefuseAuthPlaceholder } from './compat/codefuse';
import {
  getCodingRuntimeGroupDisplayName,
  getCodingRuntimeGroupIcon,
  getModelRuntime,
  getRuntimeIcon,
} from './compat/runtime';
import { ProviderCatalogHint } from './ProviderCatalogHint';
interface CodingModelSelectorProps {
  disabled: boolean;
  selectedModel: ModelOption | null;
  selectedRuntime: string;
  isResolvingInitialModel: boolean;
  showDropdown: boolean;
  setShowDropdown: (value: boolean) => void;
  groupedEntries: [string, ModelOption[]][];
  activeRuntimeGroup: string | null;
  setActiveRuntimeGroup: (value: string) => void;
  hasCodefuseAuthPlaceholder: boolean;
  botId?: string;
  onSelect: (model: ModelOption) => void;
  onClear: () => void;
  onAuthorize: () => void;
}
export function CodingModelSelector({
  disabled,
  selectedModel,
  selectedRuntime,
  isResolvingInitialModel,
  showDropdown,
  setShowDropdown,
  groupedEntries,
  activeRuntimeGroup,
  setActiveRuntimeGroup,
  hasCodefuseAuthPlaceholder,
  botId,
  onSelect,
  onClear,
  onAuthorize,
}: CodingModelSelectorProps) {
  const displayName = (model: ModelOption) => {
    const name = model.displayName || model.display_name || model.name || model.id;
    return name;
  };
  const renderModelOption = (model: ModelOption) => {
    const selected = selectedModel?.id === model.id && getModelRuntime(selectedModel) === getModelRuntime(model);
    const runtime = getModelRuntime(model);
    const RuntimeIcon = getRuntimeIcon(runtime);
    const option = (
      <Button
        key={`${runtime}:${model.id}`}
        type="button"
        variant="ghost"
        onClick={() => onSelect(model)}
        disabled={disabled}
        className={cn(
          'h-auto min-h-0 w-full cursor-pointer justify-start rounded-none border-0 border-t border-divider bg-transparent px-3 py-2.5 text-left text-[13px] font-medium shadow-none transition-colors',
          selected ? 'bg-primary/10 text-primary' : 'text-foreground hover:bg-muted',
        )}
      >
        <RuntimeIcon size={14} className={selected ? 'text-primary' : 'text-muted-foreground/80'} />
        <div className="min-w-0 flex-1">
          <div className="flex items-center gap-1.5">
            <span className="truncate text-[13px] !font-medium">
              {model.displayName || model.display_name || model.name || model.id}
            </span>
            {getModelProviderLabel(model) ? (
              <span className="rounded-full bg-muted px-1.5 py-0.5 text-[10px] font-medium text-muted-foreground">
                {getModelProviderLabel(model)}
              </span>
            ) : null}
          </div>
          {model.description ? <p className="mt-0.5 truncate text-xs text-muted-foreground/80">{model.description}</p> : null}
        </div>
        {selected ? <Check size={14} className="shrink-0 text-primary" /> : null}
      </Button>
    );
    return model.upstream_provider_id ? (
      <ProviderCatalogHint
        key={`${runtime}:${model.id}`}
        label={`${getModelProviderLabel(model)} / ${displayName(model)} · ${model.id}`}
      >
        {option}
      </ProviderCatalogHint>
    ) : (
      option
    );
  };
  const authPanel = (
    <div className="px-3 py-2">
      <Button
        type="button"
        variant="default"
        size="sm"
        className="justify-start border border-dashed border-input bg-muted font-medium text-muted-foreground shadow-none hover:border-primary/30 hover:bg-primary/10 hover:shadow-none"
        onClick={onAuthorize}
        disabled={!botId}
      >
        更多模型请授权 CodeFuse
      </Button>
    </div>
  );
  const providerOptions = (models: ModelOption[]) => (
    <>
      {groupModelsByProvider(models.filter((model) => !isCodefuseAuthPlaceholder(model))).map((group) => (
        <div key={group.key} role="group" aria-label={group.label}>
          <div className="truncate bg-muted px-3 py-1.5 text-xs font-medium text-muted-foreground">{group.label}</div>
          {group.models.map(renderModelOption)}
        </div>
      ))}
      {models.some(isCodefuseAuthPlaceholder) ? authPanel : null}
    </>
  );
  return (
    <div className="relative">
      <Button
        type="button"
        variant="ghost"
        onClick={() => !disabled && setShowDropdown(!showDropdown)}
        disabled={disabled}
        className={cn(
          'flex h-auto min-h-0 w-full cursor-pointer items-center justify-between rounded-lg border border-input bg-background px-3 py-2 text-sm font-normal shadow-none transition-colors',
          disabled
            ? 'cursor-not-allowed bg-muted text-muted-foreground/80'
            : 'hover:border-primary/30 focus:outline-none focus:ring-1 focus:ring-[#3b82f6]',
        )}
      >
        <span className="flex min-w-0 items-center gap-2">
          {React.createElement(getRuntimeIcon(selectedModel ? selectedRuntime : ''), {
            size: 14,
            className: selectedModel ? 'text-primary' : 'text-muted-foreground/80',
          })}
          {selectedModel ? (
            <>
              <span className="truncate">{displayName(selectedModel)}</span>
              <span className="shrink-0 rounded-full bg-muted px-1.5 py-0.5 text-[10px] text-muted-foreground">
                {getModelProviderLabel(selectedModel)}
              </span>
            </>
          ) : isResolvingInitialModel ? (
            <span className="text-muted-foreground/80">模型列表加载中...</span>
          ) : (
            <span className="text-muted-foreground/80">请选择默认模型</span>
          )}
        </span>
        {selectedModel && !disabled ? (
          <span
            role="button"
            tabIndex={0}
            onClick={(event) => {
              event.stopPropagation();
              onClear();
            }}
            onKeyDown={(event) => {
              if (event.key !== 'Enter' && event.key !== ' ') return;
              event.preventDefault();
              event.stopPropagation();
              onClear();
            }}
            className="flex-shrink-0 rounded p-0.5 text-muted-foreground/80 transition-colors hover:bg-muted hover:text-muted-foreground"
            aria-label="清空选择"
          >
            <X size={12} />
          </span>
        ) : (
          <ChevronDown className={cn('h-4 w-4 text-muted-foreground/80 transition-transform', showDropdown && 'rotate-180')} />
        )}
      </Button>
      {showDropdown && !disabled ? (
        <div className="absolute z-50 mt-1 max-h-80 w-full overflow-hidden rounded-lg border border-input bg-background shadow-lg">
          {groupedEntries.length > 0 ? (
            <div className="flex max-h-80 min-h-[120px] overflow-hidden">
              <div className="min-h-0 w-44 shrink-0 max-h-80 overflow-y-auto overscroll-contain border-r border-divider bg-muted/70">
                {groupedEntries.map(([runtime, runtimeModels]) => {
                  const active = activeRuntimeGroup === runtime;
                  const count = runtimeModels.filter((model) => !!model.id).length;
                  const Icon = getCodingRuntimeGroupIcon(runtime);
                  return (
                    <Button
                      key={runtime}
                      type="button"
                      variant="ghost"
                      onMouseEnter={() => setActiveRuntimeGroup(runtime)}
                      onClick={() => setActiveRuntimeGroup(runtime)}
                      className={cn(
                        'h-auto min-h-0 w-full cursor-pointer justify-start rounded-none border-0 px-2.5 py-2 text-left text-xs font-semibold shadow-none transition-colors',
                        active
                          ? 'bg-background text-primary !font-semibold shadow-[0_1px_2px_rgba(15,23,42,0.04)] hover:bg-background hover:text-primary'
                          : 'text-muted-foreground hover:bg-background/70 hover:text-muted-foreground',
                      )}
                    >
                      <Icon size={13} className={active ? 'text-primary' : 'text-muted-foreground/80'} />
                      <span className="flex-1 whitespace-nowrap">{getCodingRuntimeGroupDisplayName(runtime)}</span>
                      <span className="text-[10px] text-muted-foreground/80">{count || '需授权'}</span>
                      <ChevronRight className="h-3 w-3 text-muted-foreground/80" />
                    </Button>
                  );
                })}
              </div>
              <div className="min-h-0 min-w-0 flex-1 max-h-80 overflow-y-auto overscroll-contain">
                {providerOptions(
                  groupedEntries.find(([runtime]) => runtime === activeRuntimeGroup)?.[1] ||
                    groupedEntries[0]?.[1] ||
                    [],
                )}
              </div>
            </div>
          ) : hasCodefuseAuthPlaceholder ? (
            authPanel
          ) : (
            <div className="px-3 py-6 text-center text-sm text-muted-foreground/80">暂无可用模型</div>
          )}
        </div>
      ) : null}
    </div>
  );
}
