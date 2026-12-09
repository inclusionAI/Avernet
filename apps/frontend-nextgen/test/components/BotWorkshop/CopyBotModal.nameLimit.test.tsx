/** @jest-environment jsdom */

// 复制 Bot 的提交守卫与输入框共用 BOT_NAME_MAX_LEN:输入框允许的名称必须能提交,
// 超过上限的仍在调 onSubmit 前拦下。
import { expect, jest, test } from '@jest/globals';
import '@testing-library/jest-dom';
import { fireEvent, render, screen, waitFor } from '@testing-library/react';

import CopyBotModal from '@/components/BotWorkshop/CopyBotModal';
import { mapBotDto } from '@/services/botWorkshop/botMapper';
import { BOT_NAME_MAX_LEN } from '@/utils/botName';

jest.mock('@/hooks/useExcludeFileTree', () => {
  const excluded = new Set<string>();
  const pendingDirs = new Set<string>();
  const result = {
    resources: [],
    visibleTree: [],
    expanded: [],
    excluded,
    pendingDirs,
    loading: false,
    expand: async () => undefined,
    collapse: () => undefined,
    toggle: () => undefined,
  };
  return { useExcludeFileTree: () => result };
});

function renderAtConfirmStep() {
  const sourceBot = mapBotDto({ bot_id: 'bot-1', bot_name: '源 Bot', bot_desc: '描述', engine: 'openclaw' }).item;
  const onSubmit = jest.fn(async () => undefined);
  render(
    <CopyBotModal
      sourceBot={sourceBot}
      spaces={[]}
      copying={false}
      awaitingDetail={false}
      onClose={jest.fn()}
      onSubmit={onSubmit}
    />,
  );
  fireEvent.click(screen.getByRole('button', { name: '下一步' }));
  return onSubmit;
}

test('输入框允许的最长名称可以提交复制', async () => {
  const onSubmit = renderAtConfirmStep();
  const name = 'a'.repeat(BOT_NAME_MAX_LEN);
  fireEvent.change(screen.getByPlaceholderText('例如:项目知识助手'), { target: { value: name } });
  fireEvent.click(screen.getByRole('button', { name: '确认复制' }));

  await waitFor(() => expect(onSubmit).toHaveBeenCalledWith(expect.objectContaining({ name })));
});

test('超过上限的名称在提交前被拦下', () => {
  const onSubmit = renderAtConfirmStep();
  fireEvent.change(screen.getByPlaceholderText('例如:项目知识助手'), {
    target: { value: 'a'.repeat(BOT_NAME_MAX_LEN + 1) },
  });
  fireEvent.click(screen.getByRole('button', { name: '确认复制' }));

  expect(onSubmit).not.toHaveBeenCalled();
  expect(screen.getByText(`Bot 名称不能超过 ${BOT_NAME_MAX_LEN} 个字符`)).toBeInTheDocument();
});
