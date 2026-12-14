import { sessionIdParams, sessionIdPath } from '@/services/backendApi/bots/sessionIdTransport';
import { buildBotSessionFileContentUrl, listReady } from '@/services/backendApi/bots/botSessionFileController';
import { backendRequest } from '@/services/backendApi/httpClient';

jest.mock('@/services/backendApi/httpClient');

const params = { user_id: 'actor', owner_id: 'owner', stage: 'draft' as const, device_uuid: 'instance' };

test.each(['dingtalk:bot:g:cidABC/DEF+==:user', '会话/中文', 'a?b#c', 'a%2fb', 'a\\b', '.', '..'])(
  '路径传输可逆且不改变权限参数: %s', (id) => {
    const path = sessionIdPath(id);
    expect(path).toMatch(/^[A-Za-z0-9_-]+$/);
    expect(Buffer.from(path, 'base64url').toString('utf8')).toBe(id);
    expect(sessionIdParams(id, params)).toEqual({ ...params, session_id_encoding: 'base64url' });
    expect(params).not.toHaveProperty('session_id_encoding');
  },
);

test.each(['normal-session', 'agent:main:default:user:1', 'YWJj'])('普通 ID 保留现有请求形式: %s', (id) => {
  expect(sessionIdPath(id)).toBe(id);
  expect(sessionIdParams(id, params)).toBe(params);
});

test('会话文件列表和浏览器内容 URL 使用相同编码协议', async () => {
  const id = 'dingtalk:bot:g:cidABC/DEF==:user';
  const encoded = Buffer.from(id).toString('base64url');
  jest.mocked(backendRequest).mockResolvedValue({ data: { files: [] } });
  await listReady('bot', id, params);
  expect(backendRequest).toHaveBeenCalledWith(`/openapi/v1/bots/bot/sessions/${encoded}/files`, {
    method: 'GET', params: { ...params, session_id_encoding: 'base64url' },
  });
  const url = new URL(buildBotSessionFileContentUrl('bot', id, 'resource', params, 'attachment'), 'http://localhost');
  expect(url.pathname).toBe(`/openapi/v1/bots/bot/sessions/${encoded}/files/resource/content`);
  expect(url.searchParams.get('session_id_encoding')).toBe('base64url');
  expect(url.searchParams.get('user_id')).toBe('actor');
  expect(url.searchParams.get('owner_id')).toBe('owner');
  expect(url.searchParams.get('stage')).toBe('draft');
  expect(url.searchParams.get('device_uuid')).toBe('instance');
  expect(url.searchParams.get('disposition')).toBe('attachment');
});
