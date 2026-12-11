import { getPanelContent, registerPanelContent } from '@aix-chat/ui';
import React from 'react';
import { renderToStaticMarkup } from 'react-dom/server';
import { registerLegacyWorkflowCardFallbacks } from '../legacyWorkflowCards';

const mockPanelContents = new Map<
  string,
  React.ComponentType<{ payload?: unknown }>
>();

jest.mock(
  '@aix-chat/ui',
  () => ({
    getPanelContent: jest.fn((key: string) => mockPanelContents.get(key)),
    registerPanelContent: jest.fn(
      (key: string, component: React.ComponentType<{ payload?: unknown }>) => {
        mockPanelContents.set(key, component);
      },
    ),
  }),
  { virtual: true },
);

const workflowCardKeys = ['workflowWait.WaitCard', 'workflow.WorkflowRunCard'];
const RealCard = () => React.createElement('div', null, 'Real workflow card');

describe('legacy workflow card fallbacks', () => {
  beforeEach(() => {
    mockPanelContents.clear();
    jest.clearAllMocks();
  });

  it('registers only the two exact unsupported workflow component keys', () => {
    registerLegacyWorkflowCardFallbacks();

    expect([...mockPanelContents.keys()]).toEqual(workflowCardKeys);
    expect(registerPanelContent).toHaveBeenCalledTimes(2);
  });

  it.each([
    ['workflowWait.WaitCard', { kind: 'approval', runId: 'approval-run' }],
    ['workflowWait.WaitCard', { kind: 'human', runId: 'human-run' }],
    ['workflow.WorkflowRunCard', { runId: 'screenshot-run' }],
  ])('renders %s silently as null for payload %j', (key, payload) => {
    registerLegacyWorkflowCardFallbacks();
    const FallbackCard = mockPanelContents.get(key);

    expect(FallbackCard).toEqual(expect.any(Function));
    expect((FallbackCard as () => null)()).toBeNull();
    expect(
      renderToStaticMarkup(React.createElement(FallbackCard!, { payload })),
    ).toBe('');
  });

  it('is idempotent without replacing registered fallback components', () => {
    registerLegacyWorkflowCardFallbacks();
    const registered = [...mockPanelContents.entries()];

    registerLegacyWorkflowCardFallbacks();

    expect(registerPanelContent).toHaveBeenCalledTimes(2);
    for (const [key, component] of registered) {
      expect(getPanelContent(key)).toBe(component);
    }
  });

  it.each(workflowCardKeys)('preserves a real %s registered first', (key) => {
    registerPanelContent(key, RealCard);
    jest.mocked(registerPanelContent).mockClear();

    registerLegacyWorkflowCardFallbacks();

    expect(getPanelContent(key)).toBe(RealCard);
    expect(registerPanelContent).toHaveBeenCalledTimes(1);
    expect(registerPanelContent).not.toHaveBeenCalledWith(
      key,
      expect.anything(),
    );
  });

  it.each(workflowCardKeys)(
    'allows a later real %s to override the fallback and survive repeat setup',
    (key) => {
      registerLegacyWorkflowCardFallbacks();

      registerPanelContent(key, RealCard);
      registerLegacyWorkflowCardFallbacks();

      expect(getPanelContent(key)).toBe(RealCard);
      expect(registerPanelContent).toHaveBeenCalledTimes(3);
    },
  );

  it('leaves unrelated registrations and other unknown components untouched', () => {
    registerPanelContent('unrelated.ExistingCard', RealCard);

    registerLegacyWorkflowCardFallbacks();

    expect(getPanelContent('unrelated.ExistingCard')).toBe(RealCard);
    for (const key of [
      'unrelated.UnknownCard',
      'workflowWait.OtherCard',
      'workflowWait.waitCard',
      'workflowWait.WaitCardExtra',
      'workflow.OtherCard',
      'workflow.WorkflowRunCard.extra',
    ]) {
      expect(getPanelContent(key)).toBeUndefined();
    }
    expect([...mockPanelContents.keys()]).toEqual([
      'unrelated.ExistingCard',
      ...workflowCardKeys,
    ]);
  });

  it('does not suppress registry failures', () => {
    const error = new Error('Registry unavailable');
    jest.mocked(getPanelContent).mockImplementationOnce(() => {
      throw error;
    });

    expect(() => registerLegacyWorkflowCardFallbacks()).toThrow(error);
    expect(registerPanelContent).not.toHaveBeenCalled();
  });

  it('installs fallbacks at startup after extension registration and sealing', () => {
    const startupEvents: string[] = [];
    jest.doMock('@/components/ui/sonner', () => ({ Toaster: () => null }));
    jest.doMock(
      '@monaco-editor/loader',
      () => ({ __esModule: true, default: { config: jest.fn() } }),
      { virtual: true },
    );
    jest.doMock('@umijs/max', () => ({ history: { replace: jest.fn() } }), {
      virtual: true,
    });
    jest.doMock('@/styles/components.css', () => ({}));
    jest.doMock('@/utils/platform', () => ({ isBcnDomain: () => false }));
    jest.doMock('@/pages/Bootstrap', () => ({
      getInitialState: jest.fn(),
      render: jest.fn(),
    }));
    jest.doMock('@/requestConfig', () => ({ request: {} }));
    jest.doMock(
      '@ext',
      () => {
        startupEvents.push('extensions');
        expect(mockPanelContents.size).toBe(0);
        registerPanelContent(workflowCardKeys[0], RealCard);
        return {};
      },
      { virtual: true },
    );
    jest.doMock('@/capabilities', () => ({
      sealExtensions: () => {
        startupEvents.push('sealed');
        expect(mockPanelContents.has(workflowCardKeys[1])).toBe(false);
      },
    }));

    jest.isolateModules(() => {
      require('@/app');
    });

    expect(startupEvents).toEqual(['extensions', 'sealed']);
    expect(getPanelContent(workflowCardKeys[0])).toBe(RealCard);
    expect(getPanelContent(workflowCardKeys[1])).toEqual(expect.any(Function));
  });
});
