/**
 * JsonTreeView - 工作区 JSON 预览的可折叠层级树（只读）。
 *
 * 对象/数组节点可逐级独立收起/展开，默认全部展开以保留当前信息可见性；
 * 顶部提供「全部展开 / 全部收起」快捷操作。非法 JSON 回退为原始平铺文本，
 * 保持既有预览行为。
 */
import { Button } from '@/components/ui';
import { useCallback, useEffect, useMemo, useState } from 'react';

const ROOT_PATH = '$';
const INDENT_PX = 16;

type JsonContainer = Record<string, unknown> | unknown[];

const isContainer = (value: unknown): value is JsonContainer => value !== null && typeof value === 'object';

const isArrayContainer = (value: JsonContainer): value is unknown[] => Array.isArray(value);

const childEntries = (value: JsonContainer): Array<[string, unknown]> =>
  isArrayContainer(value)
    ? value.map((item, index) => [String(index), item] as [string, unknown])
    : Object.entries(value);

const childPath = (parentPath: string, key: string): string =>
  `${parentPath}/${key.replace(/~/g, '~0').replace(/\//g, '~1')}`;

const primitiveText = (value: unknown): string => (typeof value === 'string' ? JSON.stringify(value) : String(value));

const primitiveClassName = (value: unknown): string => {
  if (typeof value === 'string') return 'text-success';
  if (typeof value === 'number') return 'text-info';
  if (typeof value === 'boolean') return 'text-warning';
  return 'text-muted-foreground';
};

const containerSummary = (value: JsonContainer): string =>
  isArrayContainer(value) ? `[${value.length}]` : `{${Object.keys(value).length}}`;

/** 收集 JSON 中所有对象/数组节点的路径（用于「全部收起」）。 */
const collectContainerPaths = (value: unknown): string[] => {
  const paths: string[] = [];
  const stack: Array<{ path: string; node: unknown }> = [{ path: ROOT_PATH, node: value }];

  while (stack.length > 0) {
    const current = stack.pop();
    if (!current || !isContainer(current.node)) {
      continue;
    }
    paths.push(current.path);
    for (const [key, child] of childEntries(current.node)) {
      if (isContainer(child)) {
        stack.push({ path: childPath(current.path, key), node: child });
      }
    }
  }

  return paths;
};

interface JsonTreeNodeProps {
  label: string;
  value: unknown;
  path: string;
  depth: number;
  collapsed: Set<string>;
  onToggle: (path: string) => void;
}

function JsonTreeNode({ label, value, path, depth, collapsed, onToggle }: JsonTreeNodeProps) {
  const paddingLeft = depth * INDENT_PX;

  if (!isContainer(value)) {
    return (
      <div
        role="treeitem"
        aria-level={depth + 1}
        className="flex items-start gap-1 py-0.5 font-mono text-xs leading-6"
        style={{ paddingLeft }}
        data-testid="json-tree-primitive"
        data-node-path={path}
      >
        <span className="shrink-0 break-all text-foreground">{label}</span>
        <span className="shrink-0 text-muted-foreground">: </span>
        <span className={`break-all ${primitiveClassName(value)}`}>{primitiveText(value)}</span>
      </div>
    );
  }

  const container = value;
  const arrayNode = isArrayContainer(container);
  const entries = childEntries(container);
  const expanded = !collapsed.has(path);

  return (
    <div
      role="treeitem"
      aria-expanded={expanded}
      aria-level={depth + 1}
      className="py-0.5"
      data-testid="json-tree-node"
      data-node-type={arrayNode ? 'array' : 'object'}
      data-node-path={path}
    >
      <Button
        variant="ghost"
        size="sm"
        className="h-auto w-full items-start justify-start gap-1 rounded px-1 py-0 text-left font-mono text-xs font-normal leading-6 hover:bg-muted/40"
        aria-label={`${expanded ? '收起' : '展开'} ${label}`}
        data-testid="json-tree-toggle"
        style={{ paddingLeft }}
        onClick={() => onToggle(path)}
      >
        <span aria-hidden="true" className="mt-0.5 w-3 shrink-0 text-muted-foreground">
          {expanded ? '▾' : '▸'}
        </span>
        <span className="break-all text-foreground">{label}</span>
        <span className="shrink-0 text-muted-foreground">: </span>
        <span className="shrink-0 text-muted-foreground">{containerSummary(container)}</span>
      </Button>
      {expanded && entries.length > 0 ? (
        <div role="group">
          {entries.map(([key, child]) => (
            <JsonTreeNode
              key={key}
              label={arrayNode ? `[${key}]` : key}
              value={child}
              path={childPath(path, key)}
              depth={depth + 1}
              collapsed={collapsed}
              onToggle={onToggle}
            />
          ))}
        </div>
      ) : null}
      {expanded && entries.length === 0 ? (
        <div className="font-mono text-xs text-muted-foreground" style={{ paddingLeft: paddingLeft + INDENT_PX }}>
          {arrayNode ? '[]（空数组）' : '{}（空对象）'}
        </div>
      ) : null}
    </div>
  );
}

export interface JsonTreeViewProps {
  /** 原始 JSON 文本（单聊 hook 已对合法 JSON 做过缩进美化）。解析失败时回退为平铺文本。 */
  raw: string;
}

export function JsonTreeView({ raw }: JsonTreeViewProps) {
  const parsed = useMemo<{ ok: true; value: unknown } | { ok: false }>(() => {
    try {
      return { ok: true, value: JSON.parse(raw) };
    } catch {
      return { ok: false };
    }
  }, [raw]);

  const allContainerPaths = useMemo(() => (parsed.ok ? collectContainerPaths(parsed.value) : []), [parsed]);
  // 默认全部展开：折叠集合初始为空；原始文本变化时重置。
  const [collapsed, setCollapsed] = useState<Set<string>>(() => new Set());

  useEffect(() => {
    setCollapsed(new Set());
  }, [raw]);

  const handleToggle = useCallback((path: string) => {
    setCollapsed((previous) => {
      const next = new Set(previous);
      if (next.has(path)) {
        next.delete(path);
      } else {
        next.add(path);
      }
      return next;
    });
  }, []);

  const handleExpandAll = useCallback(() => {
    setCollapsed(new Set());
  }, []);

  const handleCollapseAll = useCallback(() => {
    setCollapsed(new Set(allContainerPaths));
  }, [allContainerPaths]);

  if (!parsed.ok) {
    return (
      <pre
        data-testid="json-tree-raw"
        className="m-0 whitespace-pre-wrap break-all font-mono text-xs leading-6 text-foreground"
      >
        {raw}
      </pre>
    );
  }

  return (
    <div className="text-xs">
      <div className="mb-2 flex flex-wrap items-center justify-end gap-2">
        <Button size="sm" variant="ghost" onClick={handleExpandAll}>
          全部展开
        </Button>
        <Button size="sm" variant="ghost" onClick={handleCollapseAll}>
          全部收起
        </Button>
      </div>
      <div role="tree" aria-label="JSON 预览" data-testid="json-tree">
        <JsonTreeNode
          label="根节点"
          value={parsed.value}
          path={ROOT_PATH}
          depth={0}
          collapsed={collapsed}
          onToggle={handleToggle}
        />
      </div>
    </div>
  );
}

export default JsonTreeView;
