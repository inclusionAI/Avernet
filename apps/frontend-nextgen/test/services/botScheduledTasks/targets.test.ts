import { backendRequest, BackendRequestError } from '@/services/backendApi/httpClient';
import { createRoutineClient, mapManagedRoutine } from '@/services/botScheduledTasks/service';
import {
  addressFromKey,
  createRequestTargets,
  routineKey,
  validateCreateTarget,
  routineInstanceMode,
  type RoutineContext,
  type RoutineTarget,
} from '@/services/botScheduledTasks/types';
import { describeFailure } from '@/services/botScheduledTasks/results';
import { estimateNextRun } from '@/services/botScheduledTasks/nextRun';
jest.mock('@/services/backendApi/httpClient', () => {
  const actual = jest.requireActual('@/services/backendApi/httpClient');
  return { ...actual, backendRequest: jest.fn() };
});
const request = backendRequest as jest.Mock;
const scope = { botId: 'bot/a', userId: 'admin', entityId: 'owner' };
const client = () => createRoutineClient(scope.botId, scope.entityId, scope.userId);
const context: RoutineContext = {
  bot_id: 'bot/a',
  bot_name: 'Bot',
  owner_id: 'owner',
  bot_type: 'service',
  engine: 'openclaw',
  caller_mode: false,
  supported: true,
  can_manage: true,
  environments: (['draft', 'verify', 'online'] as const).map((stage) => ({
    runtime_stage: stage,
    instances: ['uuid', 'uuid-2'],
  })),
};
const dto = {
  routine_id: 'job/a',
  bot_id: '',
  owner_id: 'owner',
  name: 'Daily',
  trigger: { type: 'schedule' as const, cron: '0 9 * * *' },
  command: 'Summarize',
  enabled: true,
  timezone: 'UTC',
  model: null,
  timeout_secs: 1800,
  runtime_stage: 'verify' as const,
  device_uuid: 'uuid',
  operator_id: 'caller',
};
const form = {
  name: 'Daily',
  command: 'Summarize',
  cron: '0 9 * * *',
  enabled: true,
  timezone: 'UTC',
  timeoutSecs: 1800,
  runtime_stage: 'verify' as const,
  device_uuid: 'uuid',
};
const ok = (data: unknown, code = 200000) => ({ code, message: 'OK', data, request_id: 'trace' });
beforeEach(() => request.mockReset());
test('default aggregate list keeps stage/operator absent and trusts server total', async () => {
  request.mockResolvedValue(
    ok({ total: 89, items: [dto], failed_targets: [{ runtime_stage: 'online', reason: 'instances_query_timeout' }] }),
  );
  const result = await client().list({}, 3, 20);
  expect(request).toHaveBeenCalledWith(
    '/openapi/v1/bots/bot%2Fa/routines',
    expect.objectContaining({
      method: 'GET',
      params: { user_id: 'admin', entity_id: 'owner', page: 3, page_size: 20 },
    }),
  );
  expect(result.total).toBe(89);
  expect(result.failed_targets).toHaveLength(1);
  expect(result.items[0].bot_id).toBe('bot/a');
});
test('empty partial failure is preserved and classified without internal error text', async () => {
  request.mockResolvedValue(
    ok({ total: 0, items: [], failed_targets: [{ reason: 'new_reason', runtime_stage: 'online' }] }),
  );
  const result = await client().list();
  expect(result.items).toEqual([]);
  expect(result.failed_targets).toHaveLength(1);
  expect(describeFailure(result.failed_targets[0])).toContain('目标暂不可用');
});
test('create uses nested trigger, identity query, and body-only target', async () => {
  request.mockResolvedValue(ok(dto, 201000));
  await client().save(context, form);
  const [url, options] = request.mock.calls[0];
  expect(url).toBe('/openapi/v1/bots/bot%2Fa/routines');
  expect(options.method).toBe('POST');
  expect(options.params).toEqual({ user_id: 'admin', entity_id: 'owner' });
  expect(options.data).toMatchObject({
    trigger: { type: 'schedule', cron: '0 9 * * *' },
    runtime_stage: 'verify',
    device_uuid: 'uuid',
  });
  for (const field of ['schedule', 'user_id', 'owner_id', 'entity_id', 'bot_id', 'operator_id'])
    expect(options.data).not.toHaveProperty(field);
});
test('personal create does not add targets; Teclaw online omits UUID; Caller is online only', () => {
  expect(validateCreateTarget({ ...context, bot_type: 'personal' }, form, 'actor')).toEqual({});
  // call_type 缺失时必须与 metadata「已按 Owner 模式继续」同口径：回落 Owner 放行。
  expect(validateCreateTarget({ ...context, caller_mode: undefined }, form, 'actor')).toEqual({
    runtime_stage: 'verify',
    device_uuid: 'uuid',
  });
  expect(validateCreateTarget({ ...context, engine: 'teclaw' }, { ...form, runtime_stage: 'online' }, 'actor')).toEqual(
    { runtime_stage: 'online' },
  );
  expect(() => validateCreateTarget({ ...context, caller_mode: true }, form, 'actor')).toThrow('Caller');
  expect(
    validateCreateTarget({ ...context, caller_mode: true }, { ...form, runtime_stage: 'online' }, 'actor'),
  ).toMatchObject({ operator_id: 'actor' });
});
test('PATCH/run/history/delete retain the row target and use documented methods', async () => {
  request.mockImplementation((url) =>
    Promise.resolve(
      ok(
        url.endsWith('/runs')
          ? { total: 0, items: [], failed_targets: [] }
          : url.endsWith('/run')
          ? { run_id: 'run', routine_id: dto.routine_id, status: 'completed', started_at: null, finished_at: null }
          : { ...dto, deleted: true },
      ),
    ),
  );
  const task = mapManagedRoutine(dto, scope);
  await client().save(context, form, task);
  await client().toggle(context, task);
  await client().run(context, task);
  await client().runs(context, task, 2, 10);
  await client().remove(context, task);
  expect(request.mock.calls.map(([, options]) => options.method)).toEqual(['PATCH', 'PATCH', 'POST', 'GET', 'DELETE']);
  for (const [url, options] of request.mock.calls) {
    expect(url).toContain('/job%2Fa');
    expect(options.params).toMatchObject({
      user_id: 'admin',
      entity_id: 'owner',
      runtime_stage: 'verify',
      device_uuid: 'uuid',
      operator_id: 'caller',
    });
    expect(options.params).not.toHaveProperty('force');
    expect(options.params).not.toHaveProperty('owner_id');
  }
  expect(request.mock.calls[1][1].data).toEqual({ enabled: false });
  expect(request.mock.calls[2][1].data).toBeUndefined();
  expect(request.mock.calls[3][1].params).toMatchObject({ page: 2, page_size: 10 });
});
test('stage-only published edits/deletes are blocked; toggle handles batch', async () => {
  const task = mapManagedRoutine({ ...dto, device_uuid: undefined, operator_id: undefined }, scope);
  await expect(client().save(context, form, task)).rejects.toThrow('只能启停');
  await expect(client().remove(context, task)).rejects.toThrow('明确的实例');
  request.mockResolvedValue(
    ok({
      results: [{ runtime_stage: 'verify', device_uuid: 'a', success: true, routine: dto, run: null, reason: null }],
      succeeded: 1,
      failed: 0,
      failed_targets: [],
    }),
  );
  const result = await client().toggle(context, task);
  expect(result.batch?.results).toHaveLength(1);
  expect(request.mock.calls[0][1].data).toEqual({ enabled: false });
});
test.each([
  ['completed', 'success'],
  ['failed', 'error'],
  ['unknown', 'warning'],
  ['future-status', 'warning'],
])('trigger status %s yields %s', async (status, level) => {
  request.mockResolvedValue(
    ok({ run_id: 'run', routine_id: dto.routine_id, status, started_at: null, finished_at: null }),
  );
  expect((await client().run(context, mapManagedRoutine(dto, scope))).level).toBe(level);
});
test('history preserves duplicate run IDs', async () => {
  request.mockResolvedValue(
    ok({
      total: 2,
      items: [
        { run_id: 'same', routine_id: 'job', status: 'ok', started_at: '2026-11-02T01:00:00Z', finished_at: null },
        { run_id: 'same', routine_id: 'job', status: 'skipped', started_at: '2026-11-02T01:00:00Z', finished_at: null },
      ],
      failed_targets: [],
    }),
  );
  const history = await client().runs(context, mapManagedRoutine(dto, scope));
  expect(history.items.map((item) => item.status)).toEqual(['ok', 'skipped']);
  expect(history.total).toBe(2);
});
test('keys include owner/bot/target, and deep links retain the same address', () => {
  const row = mapManagedRoutine(dto, scope);
  expect(row.key).toBe(routineKey({ ...row, owner_id: 'other' }, scope));
  expect(row.key).not.toBe(routineKey(row, { ...scope, entityId: 'other-entity' }));
  expect(addressFromKey(row.key, scope)).toMatchObject({
    id: dto.routine_id,
    device_uuid: 'uuid',
    operator_id: 'caller',
  });
  expect(addressFromKey(row.key, { ...scope, botId: 'other' })).toBeUndefined();
});
test('six-digit errors keep trace ID and a failed write is never replayed', async () => {
  request.mockResolvedValue({ code: 409000, data: null, message: 'Conflict', request_id: 'trace-409' });
  await expect(client().save(context, form)).rejects.toMatchObject({ requestId: 'trace-409', status: 409 });
  expect(request).toHaveBeenCalledTimes(1);
  request.mockReset();
  request.mockRejectedValue(
    new BackendRequestError('Timeout', { apiPath: '/routines', status: 504, data: { request_id: 'trace-timeout' } }),
  );
  await expect(client().run(context, mapManagedRoutine(dto, scope))).rejects.toThrow('不要重复提交');
  expect(request).toHaveBeenCalledTimes(1);
});
test('metadata uses published Bot APIs rather than custom targets endpoint', async () => {
  request.mockImplementation((url) =>
    Promise.resolve(
      ok(
        url.endsWith('/editors')
          ? { items: [{ user_id: 'admin', role: 'admin' }] }
          : {
              bot_id: 'bot/a',
              bot_name: 'Bot',
              owner_entity_id: 'owner',
              bot_type: 'service',
              engine: 'openclaw',
              call_type: 'caller',
            },
      ),
    ),
  );
  const result = await client().context();
  expect(result).toMatchObject({ caller_mode: true, can_manage: true });
  expect(request.mock.calls.every(([url]) => !url.includes('/api/cron'))).toBe(true);
  expect(request.mock.calls.every(([url]) => !url.endsWith('/caller-context'))).toBe(true);
});

test('an explicit list target survives missing DTO target fields, without inventing aggregate targets', async () => {
  request.mockResolvedValue(
    ok({
      total: 1,
      items: [{ ...dto, runtime_stage: null, device_uuid: null, operator_id: null }],
      failed_targets: [],
    }),
  );
  const result = await client().list({ runtime_stage: 'online', device_uuid: 'chosen' });
  expect(result.items[0]).toMatchObject({ runtime_stage: 'online', device_uuid: 'chosen' });
  expect(result.items[0].operator_id).toBeUndefined();
  const aggregate = await client().list();
  expect(aggregate.items[0].runtime_stage).toBeUndefined();
});
test('an HTTP-success error envelope still preserves uncertainty and never retries', async () => {
  request.mockResolvedValue({ code: 504000, message: 'Timeout', data: null, request_id: 'trace-504' });
  await expect(client().run(context, mapManagedRoutine(dto, scope))).rejects.toThrow('不要重复提交');
  expect(request).toHaveBeenCalledTimes(1);
});

test('personal Bots never read any lock endpoint', async () => {
  await expect(client().getLock({ ...context, bot_type: 'personal' })).rejects.toThrow('个人 Bot');
  expect(request).not.toHaveBeenCalled();
});
test('service lock reads continue using the OpenAPI endpoint and verified owner', async () => {
  request.mockResolvedValue(ok({ locked: false, need_lock: true }));
  await client().getLock(context);
  expect(request).toHaveBeenCalledWith(
    '/openapi/v1/bots/bot%2Fa/edit-lock',
    expect.objectContaining({ method: 'GET', params: { user_id: 'admin', owner_id: 'owner' } }),
  );
});

describe('next scheduled execution is an explicitly local estimate', () => {
  const task = { cron: '0 9 * * *', timezone: 'Asia/Shanghai', enabled: true };
  test.each([
    ['0 9 * * *', 'Asia/Shanghai', '2026-11-03T00:30:00Z', '2026-11-03T01:00:00.000Z'],
    ['*/30 * * * *', 'UTC', '2026-11-03T00:30:00Z', '2026-11-03T01:00:00.000Z'],
    ['0 */6 * * *', 'UTC', '2026-11-03T01:00:00Z', '2026-11-03T06:00:00.000Z'],
    ['0 18 * * 1-5', 'Asia/Shanghai', '2026-11-06T10:00:00Z', '2026-11-09T10:00:00.000Z'],
    ['0 0 1 * *', 'UTC', '2026-10-31T23:59:00Z', '2026-11-01T00:00:00.000Z'],
    ['0 3 * * *', 'America/New_York', '2026-03-08T06:59:00Z', '2026-03-08T07:00:00.000Z'],
    ['0 9 29 2 *', 'Asia/Shanghai', '2026-11-03T00:00:00Z', '2028-02-29T01:00:00.000Z'],
  ])('%s in %s handles time boundaries', (cron, timezone, now, expected) => {
    expect(estimateNextRun({ ...task, cron, timezone }, Date.parse(now))).toBe(expected);
  });
  test.each([
    { ...task, enabled: false },
    { ...task, cron: '' },
    { ...task, cron: 'bad cron' },
    { ...task, cron: '* * * * * *' },
    { ...task, cron: '0 0 30 2 *' },
    { ...task, timezone: '' },
    { ...task, timezone: 'Invalid/Zone' },
  ])('disabled or incomplete/invalid schedules have no estimated time', (input) => {
    expect(estimateNextRun(input, Date.parse('2026-11-03T00:00:00Z'))).toBeUndefined();
  });
});

describe('instance selection follows the number of distinct reported UUIDs', () => {
  const instanceContext = (instances: string[], caller = false, engine = 'openclaw'): RoutineContext => ({
    ...context,
    caller_mode: caller,
    engine,
    environments: context.environments.map((env) => ({ ...env, instances })),
  });
  test('one UUID hides selection and omits even a stale form UUID from create', async () => {
    request.mockResolvedValue(ok(dto, 201000));
    const single = instanceContext(['uuid']);
    expect(routineInstanceMode(single, 'verify')).toBe('single');
    await client().save(single, { ...form, device_uuid: 'stale-other-instance' });
    expect(request.mock.calls[0][1].data).not.toHaveProperty('device_uuid');
    expect(request.mock.calls[0][1].data).not.toHaveProperty('operator_id');
  });
  test('multiple UUIDs require an explicit instance from the selected environment', () => {
    expect(routineInstanceMode(context, 'verify')).toBe('multiple');
    expect(() => validateCreateTarget(context, { runtime_stage: 'verify' }, 'admin')).toThrow('请选择');
    expect(() => validateCreateTarget(context, { runtime_stage: 'verify', device_uuid: 'foreign' }, 'admin')).toThrow(
      '请选择',
    );
    expect(validateCreateTarget(context, form, 'admin')).toEqual({ runtime_stage: 'verify', device_uuid: 'uuid' });
  });
  test('duplicate UUIDs and empty IDs do not turn a single instance into multiple', () => {
    expect(routineInstanceMode(instanceContext(['uuid', 'uuid', '', ' ']), 'verify')).toBe('single');
  });
  test('no UUIDs defers instance resolution to the backend, never silently picks one', () => {
    const missing = instanceContext([]);
    expect(routineInstanceMode(missing, 'verify')).toBe('defer');
    expect(routineInstanceMode(missing, 'draft')).toBe('defer');
    expect(routineInstanceMode(missing, 'online')).toBe('defer');
    // 未取得清单时不携带 device_uuid：后端按 stage 解析 binding，不活跃时返回阶段化发布提示。
    expect(validateCreateTarget(missing, { ...form, device_uuid: undefined }, 'admin')).toEqual({
      runtime_stage: 'verify',
    });
    expect(validateCreateTarget(missing, { runtime_stage: 'draft' }, 'admin')).toEqual({ runtime_stage: 'draft' });
  });
  test.each([false, true])('Caller=%s single-instance creation omits UUID', async (caller) => {
    const single = instanceContext(['uuid'], caller);
    request.mockResolvedValue(ok(dto, 201000));
    await client().save(single, { ...form, runtime_stage: 'online', operator_id: 'stale-other-caller' });
    const body = request.mock.calls[0][1].data;
    expect(body).not.toHaveProperty('device_uuid');
    expect(body.operator_id).toBe(caller ? 'admin' : undefined);
  });
  test('instance mode is scoped to the chosen environment', () => {
    const mixed: RoutineContext = {
      ...context,
      environments: [
        { runtime_stage: 'draft', instances: ['draft'] },
        { runtime_stage: 'online', instances: ['online-1', 'online-2'] },
      ],
    };
    expect(routineInstanceMode(mixed, 'draft')).toBe('single');
    expect(routineInstanceMode(mixed, 'online')).toBe('multiple');
    expect(() => validateCreateTarget(mixed, { runtime_stage: 'online', device_uuid: 'draft' }, 'admin')).toThrow(
      '请选择',
    );
  });
  test('Teclaw online is instance-free regardless of reported count', () => {
    const teclaw = instanceContext(['one', 'two'], true, 'teclaw');
    expect(routineInstanceMode(teclaw, 'online')).toBe('none');
    expect(validateCreateTarget(teclaw, { runtime_stage: 'online', device_uuid: 'one' }, 'admin')).toEqual({
      runtime_stage: 'online',
      operator_id: 'admin',
    });
  });
  test('existing task updates keep the original UUID when the Bot now has one instance', async () => {
    request.mockResolvedValue(ok(dto));
    const original = mapManagedRoutine(dto, scope);
    await client().save(instanceContext(['another']), { ...form, device_uuid: undefined }, original);
    expect(request.mock.calls[0][1].params).toMatchObject({
      runtime_stage: 'verify',
      device_uuid: 'uuid',
      operator_id: 'caller',
    });
  });
});

describe('multi-instance create expands one request per selected instance', () => {
  test('create targets carry one device_uuid per selected instance', () => {
    expect(createRequestTargets(context, { runtime_stage: 'verify', device_uuids: ['uuid', 'uuid-2'] }, 'admin')).toEqual([
      { runtime_stage: 'verify', device_uuid: 'uuid' },
      { runtime_stage: 'verify', device_uuid: 'uuid-2' },
    ]);
  });
  test('selection is deduped and filtered against the confirmed instance list', () => {
    expect(
      createRequestTargets(context, { runtime_stage: 'verify', device_uuids: ['uuid', 'uuid', 'foreign'] }, 'admin'),
    ).toEqual([{ runtime_stage: 'verify', device_uuid: 'uuid' }]);
    expect(() => createRequestTargets(context, { runtime_stage: 'verify', device_uuids: ['foreign'] }, 'admin')).toThrow(
      '请选择',
    );
  });
  test('legacy single device_uuid still yields one create target', () => {
    expect(createRequestTargets(context, { runtime_stage: 'verify', device_uuid: 'uuid-2' }, 'admin')).toEqual([
      { runtime_stage: 'verify', device_uuid: 'uuid-2' },
    ]);
  });
  test('Caller mode carries operator_id on every per-instance target', () => {
    const targets: RoutineTarget[] = createRequestTargets(
      { ...context, caller_mode: true },
      { runtime_stage: 'online', device_uuids: ['uuid', 'uuid-2'] },
      'admin',
    );
    expect(targets).toHaveLength(2);
    for (const target of targets) expect(target).toMatchObject({ runtime_stage: 'online', operator_id: 'admin' });
  });
  test('multi create posts once per instance and reports aggregate success', async () => {
    request.mockResolvedValueOnce(ok(dto, 201000)).mockResolvedValueOnce(ok({ ...dto, routine_id: 'job/b' }, 201000));
    const result = await client().save(context, { ...form, device_uuids: ['uuid', 'uuid-2'] });
    expect(request).toHaveBeenCalledTimes(2);
    expect(request.mock.calls[0][1].data).toMatchObject({ runtime_stage: 'verify', device_uuid: 'uuid' });
    expect(request.mock.calls[1][1].data).toMatchObject({ runtime_stage: 'verify', device_uuid: 'uuid-2' });
    for (const [, options] of request.mock.calls) expect(options.data).not.toHaveProperty('device_uuids');
    expect(result).toMatchObject({ level: 'success', message: '任务已在 2 个实例上创建' });
    expect(result.routine).toBeUndefined();
  });
  test('a failed instance does not block others and the failure is listed for retry', async () => {
    request
      .mockResolvedValueOnce(ok(dto, 201000))
      .mockResolvedValue({ code: 500000, message: '实例不可用', data: null, request_id: 'trace-500' });
    const result = await client().save(context, { ...form, device_uuids: ['uuid', 'uuid-2'] });
    expect(request).toHaveBeenCalledTimes(2);
    expect(result.level).toBe('error');
    expect(result.message).toContain('已创建 1/2 个实例');
    expect(result.message).toContain('uuid-2（实例不可用');
    expect(result.message).toContain('无需重复勾选');
  });
});


test('legacy Owner links keep owner_id for list and Caller metadata after handoff', async () => {
  request.mockImplementation(async (url: string) => ok(
    url.endsWith('/routines') ? { total: 0, items: [] }
      : url.endsWith('/editors') ? { items: [] }
      : {
          bot_id: 'bot',
          owner_id: 'new-owner',
          entity_id: 'original',
          bot_type: 'service',
          engine: 'teclaw',
          call_type: 'owner',
        },
  ));
  const legacy = createRoutineClient('bot', undefined, 'collaborator', undefined, 'new-owner');
  await legacy.list({ runtime_stage: 'online' });
  await legacy.context();
  for (const [, options] of request.mock.calls) {
    expect(options.params).toMatchObject({ user_id: 'collaborator', owner_id: 'new-owner' });
    expect(options.params).not.toHaveProperty('entity_id');
  }
});

test('stable entity takes precedence and current Owner is used only for lock ownership', async () => {
  request.mockResolvedValue(ok({ total: 0, items: [] }));
  const handedOff = createRoutineClient('bot', 'original', 'collaborator', undefined, 'new-owner');
  await handedOff.list({ runtime_stage: 'online' });
  expect(request.mock.calls[0][1].params).toMatchObject({ entity_id: 'original', user_id: 'collaborator' });
  expect(request.mock.calls[0][1].params).not.toHaveProperty('owner_id');
  await handedOff.getLock({ bot_type: 'service', owner_id: 'new-owner' });
  expect(request.mock.calls[1][1].params).toEqual({ user_id: 'collaborator', owner_id: 'new-owner' });
});


test.each([
  { ...scope, entityId: 'original' },
  { botId: scope.botId, userId: 'collaborator', ownerId: 'new-owner' },
])('handoff detail keys use the address scope independently of current Owner: %j', (addressScope) => {
  const row = mapManagedRoutine({ ...dto, owner_id: 'new-owner' }, addressScope);
  expect(row.owner_id).toBe('new-owner');
  expect(addressFromKey(row.key, addressScope)?.id).toBe(dto.routine_id);
  expect(addressFromKey(row.key, { ...addressScope, entityId: 'another-bot-entity' })).toBeUndefined();
});

// 列表回包没有 operator_id 时，仍按原草稿实例查询，不填充 Owner/执行者。
test.each([undefined, 'current-owner'])(
  'draft history queries the listed instance with operator %s',
  async (operator) => {
    const task = mapManagedRoutine({ ...dto, runtime_stage: 'draft', operator_id: operator }, scope);
    request.mockResolvedValue(
      ok({ total: 1, items: [{ run_id: 'manual:job:1', routine_id: 'job', status: 'ok' }], failed_targets: [] }),
    );
    const result = await client().runs(context, task);
    expect(result.items).toHaveLength(1);
    expect(request).toHaveBeenCalledTimes(1);
    expect(request).toHaveBeenCalledWith(
      expect.stringMatching(/\/runs$/),
      expect.objectContaining({
        method: 'GET',
        params: expect.objectContaining({ runtime_stage: 'draft', device_uuid: 'uuid', page: 1, page_size: 20 }),
      }),
    );
    const params = request.mock.calls[0][1].params;
    expect(params.operator_id).toBe(operator);
  },
);
