import {
  bindingVersionPolicy,
  draftFrom,
  toConfig,
  type WorkflowBindingPermission,
  type WorkflowBindingReleases,
} from '@/domain/taskEscortWorkflowBinding';

const unconfigured: WorkflowBindingPermission = {
  canManageBinding: true,
  botType: 'service',
  workflowId: 'wf',
  botId: 'bot',
  botOwnerId: 'owner',
  id: 1,
  bindingRevision: null,
  versionMode: null,
  primaryReleaseId: null,
  bindingEnabled: null,
};
const active = { version: 2, deployNumber: 5, tagName: 'stable' };
const published = { ...active, releaseId: '90071992547409933', isActive: true };
const history = { active, options: [published] };
const follow = { enabled: true, mode: 'follow', releaseId: '' } as const;

test('a non-service binding defaults to follow, but no draft can create its own grant', () => {
  const personal = { ...unconfigured, botType: 'personal' as const };
  const policy = bindingVersionPolicy('non-service', personal, history);
  expect(draftFrom(personal, policy)).toEqual({ ...follow, enabled: false });
  expect(toConfig(follow, null, policy)).toBeNull();
});

test.each([
  ['member', { ...unconfigured, canManageBinding: false }],
  ['inconsistent Bot type', { ...unconfigured, botType: 'personal' as const }],
] as const)('a %s cannot produce either config even with a selectable release or empty history', (_, permission) => {
  const lock = { ...follow, mode: 'lock' as const, releaseId: published.releaseId };
  expect(toConfig(lock, permission, bindingVersionPolicy('service', permission, history))).toBeNull();
  const empty = { active: null, options: [] };
  expect(toConfig(follow, permission, bindingVersionPolicy('service', permission, empty))).toBeNull();
});

test.each<[string, WorkflowBindingReleases | null]>([
  ['unknown history', null],
  ['published but no active default', { active: null, options: [published] }],
  ['default outside the page', { active, options: [] }],
  ['version number only', { active, options: [{ ...published, deployNumber: 6 }] }],
  ['inconsistent active flag', { active, options: [{ ...published, isActive: false }] }],
  ['multiple active rows', { active, options: [published, { ...published, releaseId: '7' }] }],
])('service: no follow or guessed release with %s', (_, releases) => {
  const policy = bindingVersionPolicy('service', unconfigured, releases);
  const draft = draftFrom(unconfigured, policy);
  expect(draft).toEqual({ enabled: false, mode: 'lock', releaseId: '' });
  expect(toConfig(follow, unconfigured, policy)).toBeNull();
  expect(toConfig(draft, unconfigured, policy)).toBeNull();
});

test('service: only a successful empty release history allows follow', () => {
  const policy = bindingVersionPolicy('service', unconfigured, { active: null, options: [] });
  expect(draftFrom(unconfigured, policy).mode).toBe('follow');
  expect(toConfig(follow, unconfigured, policy)).toEqual({
    bindingEnabled: 1,
    versionMode: 'follow',
    primaryReleaseId: null,
  });
});

test('service: a filtered-out invalid pin is not proof of an unpublished workflow', () => {
  const broken = {
    ...unconfigured,
    versionMode: 'lock' as const,
    primaryReleaseId: published.releaseId,
    lockUnavailable: true,
  };
  const policy = bindingVersionPolicy('service', broken, { active: null, options: [published] });
  expect(policy.options).toEqual([]);
  expect(toConfig(follow, broken, policy)).toBeNull();
  expect(toConfig(draftFrom(broken, policy), broken, policy)).toBeNull();
});

test('service: active defaults never replace a retained, unavailable or missing pin', () => {
  const locked = { ...unconfigured, versionMode: 'lock' as const, primaryReleaseId: '42', bindingEnabled: 1 as const };
  expect(draftFrom(unconfigured, bindingVersionPolicy('service', unconfigured, history)).releaseId).toBe(
    published.releaseId,
  );
  for (const releases of [null, history, { active: null, options: [] }]) {
    const policy = bindingVersionPolicy('service', locked, releases);
    expect(toConfig(draftFrom(locked, policy), locked, policy)).toEqual({
      bindingEnabled: 1,
      versionMode: 'lock',
      primaryReleaseId: '42',
    });
    expect(toConfig(follow, locked, policy)).toBeNull();
  }
  for (const broken of [
    { ...locked, lockUnavailable: true },
    { ...locked, primaryReleaseId: null },
  ]) {
    const policy = bindingVersionPolicy('service', broken, history);
    expect(draftFrom(broken, policy).releaseId).toBe('');
    expect(toConfig(draftFrom(broken, policy), broken, policy)).toBeNull();
    expect(bindingVersionPolicy('service', broken, { active: null, options: [] }).allowFollow).toBe(false);
  }
});

test('service drafts retain a pending ID outside the page and require an enabled live lock for staging', () => {
  const live = {
    ...unconfigured,
    versionMode: 'lock' as const,
    primaryReleaseId: '28',
    bindingRevision: '7',
    bindingEnabled: 1 as const,
  };
  const staged = { ...live, pendingReleaseId: '32' };
  const policy = bindingVersionPolicy('service', staged, history);
  const draft = draftFrom(staged, policy);
  expect(draft.releaseId).toBe('32');
  expect(toConfig(draft, staged, policy)?.primaryReleaseId).toBe('32');
  expect(toConfig({ ...draft, releaseId: '28' }, staged, policy)?.primaryReleaseId).toBe('28');
  expect(toConfig({ ...draft, enabled: false }, staged, policy)).toBeNull();
  expect(toConfig({ ...draft, releaseId: published.releaseId }, { ...live, bindingEnabled: 0 }, policy)).toBeNull();
});
