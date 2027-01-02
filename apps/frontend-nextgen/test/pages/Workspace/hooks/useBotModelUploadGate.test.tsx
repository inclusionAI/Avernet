/** @jest-environment jsdom */
import type { BotModelBadge } from '@/capabilities';
import { extendCapabilities } from '@/capabilities';
import { useBotModelUploadGate } from '@/pages/Workspace/hooks/useBotModelUploadGate';
import { clearBotModelCache } from '@/services/workspace/botModelCache';
import { botSessionService, type BotChatSessionView, type ChatBotView } from '@/services/workspace/botSessionService';
import { beforeEach, expect, it, jest } from '@jest/globals';
import '@testing-library/jest-dom';
import '@testing-library/jest-dom/jest-globals';
import { fireEvent, render, screen, waitFor } from '@testing-library/react';

jest.mock('@/services/workspace/botSessionService');

const mockedListModels = botSessionService.listModels as jest.Mock;
const mockedUpdateSessionModel = botSessionService.updateSessionModel as jest.Mock;

const bot: ChatBotView = {
  botId: 'managed-bot:2088',
  realBotId: 'managed-bot',
  ownerId: '2088',
  displayName: 'Managed Bot',
  online: true,
  chatable: true,
};

const session = (model: string): BotChatSessionView => ({
  sessionId: 'session-1',
  botId: bot.botId,
  title: 'Session',
  messageCount: 0,
  gmtModified: '',
  gmtCreate: '',
  model,
});

const models = [
  { modelId: 'glm-5', name: 'GLM-5', provider: 'antchat' },
  { modelId: 'kimi-k2.5', name: 'Kimi-K2.5', provider: 'antchat' },
  { modelId: 'kimi-k2.6', name: 'Kimi-K2.6', provider: 'antchat' },
];

function badgeFor(modelId: string): BotModelBadge | null {
  const shortId = (modelId.includes('/') ? modelId.split('/').pop() : modelId) ?? '';
  const normalized = shortId.toLowerCase().replace(/[^a-z0-9]/g, '');
  if (normalized === 'kimik25') return { labels: ['多模态'] };
  if (normalized === 'kimik26') return { labels: ['多模态', '试运行'] };
  if (normalized === 'glm5') return { labels: ['对话'] };
  return null;
}

function Harness({ activeModel, openUpload }: { activeModel: string; openUpload: () => void }) {
  const gate = useBotModelUploadGate(bot, session(activeModel), 'human_900003', jest.fn());
  return (
    <>
      <button type="button" onClick={() => gate.requestUpload(openUpload)}>upload</button>
      {gate.panelNode}
    </>
  );
}

beforeEach(() => {
  clearBotModelCache();
  mockedListModels.mockReset().mockResolvedValue({ ok: true, data: models });
  mockedUpdateSessionModel.mockReset().mockResolvedValue({
    ok: true,
    data: { ...session('kimi-k2.5') },
  });
  extendCapabilities({
    getModelBadge: (model) => ({ status: 'available', value: badgeFor(model.modelId) }),
  });
});

it('当前模型不支持多模态时弹出推荐面板并只列出多模态模型', async () => {
  render(<Harness activeModel="glm-5" openUpload={jest.fn()} />);
  fireEvent.click(screen.getByRole('button', { name: 'upload' }));

  expect(await screen.findByText('当前模型不支持图片输入')).toBeInTheDocument();
  expect(await screen.findByRole('button', { name: /Kimi-K2.5/ })).toBeInTheDocument();
  expect(screen.getByRole('button', { name: /Kimi-K2.6/ })).toBeInTheDocument();
  expect(screen.queryByRole('button', { name: /GLM-5/ })).not.toBeInTheDocument();
  expect(mockedListModels).toHaveBeenCalledTimes(1);
});

it('确认推荐模型后切换模型并继续上传', async () => {
  const openUpload = jest.fn();
  render(<Harness activeModel="glm-5" openUpload={openUpload} />);
  fireEvent.click(screen.getByRole('button', { name: 'upload' }));
  fireEvent.click(await screen.findByRole('button', { name: /Kimi-K2.5/ }));

  await waitFor(() => expect(mockedUpdateSessionModel).toHaveBeenCalled());
  expect(openUpload).toHaveBeenCalledTimes(1);
});

it('取消推荐面板不切换模型也不上传', async () => {
  const openUpload = jest.fn();
  render(<Harness activeModel="glm-5" openUpload={openUpload} />);
  fireEvent.click(screen.getByRole('button', { name: 'upload' }));
  fireEvent.click(await screen.findByRole('button', { name: '取消' }));

  await waitFor(() => expect(screen.queryByText('当前模型不支持图片输入')).not.toBeInTheDocument());
  expect(mockedUpdateSessionModel).not.toHaveBeenCalled();
  expect(openUpload).not.toHaveBeenCalled();
});

it('当前模型支持多模态时直接上传，不拉取列表也不弹面板', async () => {
  const openUpload = jest.fn();
  render(<Harness activeModel="kimi-k2.5" openUpload={openUpload} />);
  fireEvent.click(screen.getByRole('button', { name: 'upload' }));

  expect(openUpload).toHaveBeenCalledTimes(1);
  expect(screen.queryByText('当前模型不支持图片输入')).not.toBeInTheDocument();
  expect(mockedListModels).not.toHaveBeenCalled();
});

it('未配置能力标签的模型保留原有上传行为', async () => {
  const openUpload = jest.fn();
  render(<Harness activeModel="unknown-model-xyz" openUpload={openUpload} />);
  fireEvent.click(screen.getByRole('button', { name: 'upload' }));

  expect(openUpload).toHaveBeenCalledTimes(1);
  expect(screen.queryByText('当前模型不支持图片输入')).not.toBeInTheDocument();
});
