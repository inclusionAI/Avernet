/** @jest-environment jsdom */
import { act, renderHook } from '@testing-library/react';
import { usePublishExcludeTree } from '@/hooks/usePublishExcludeTree';

const mockResources = [
  { path: 'repo', parentPath: '', name: 'repo', type: 'folder' },
  { path: 'repo/file', parentPath: 'repo', name: 'file', type: 'file' },
  { path: 'private', parentPath: '', name: 'private', type: 'folder' },
];
const mockTree = { resources: mockResources, expanded: ['repo'], pendingDirs: new Set(), loading: false };
jest.mock('@/hooks/useResourceLazyTree', () => ({ useResourceLazyTree: () => mockTree }));

it.each(['aicoding', 'claude_code'])('%s defaults are checked but not saved as user exclusions', (engine) => {
  const rules = ['workspace/repo/'];
  const { result } = renderHook(() => usePublishExcludeTree('bot', 'owner', engine, rules));
  act(() => result.current.applySnapshot([]));
  expect(result.current.checkState('workspace/repo', 'folder')).toBe('checked');
  expect(result.current.isDefaultExcluded('workspace/repo/file', 'file')).toBe(true);
  act(() => {
    result.current.toggle('workspace/repo', 'folder');
    result.current.toggle('workspace/repo/file', 'file');
    result.current.toggle('workspace/private', 'folder');
  });
  expect([...result.current.draftPaths]).toEqual(['workspace/private']);
  expect([...result.current.savedPaths]).toEqual([]);
});
