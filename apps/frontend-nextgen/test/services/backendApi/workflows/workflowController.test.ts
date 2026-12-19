import { backendRequest } from '@/services/backendApi/httpClient';
import { listExecutableWorkflows } from '@/services/backendApi/workflows/workflowController';

jest.mock('@/services/backendApi/httpClient', () => ({
  backendRequest: jest.fn(),
}));

const mockedRequest = backendRequest as jest.Mock;

function response(data: unknown[], total = data.length) {
  return {
    schemaVersion: 'chat-executable-workflows/v1',
    data,
    pagination: { page: 1, pageSize: 50, total, totalPages: Math.ceil(total / 50) },
  };
}

const row = {
  workflowId: 'wf-support',
  title: '知识问答',
  packId: 'example-pack',
  command: 'support',
  updatedAt: 1796601600000,
};

describe('listExecutableWorkflows', () => {
  beforeEach(() => {
    mockedRequest.mockReset();
  });

  it('calls the executable API without injecting user_id and parses one validated row', async () => {
    mockedRequest.mockResolvedValue(response([row]));

    const page = await listExecutableWorkflows({ botRef: 'default:60001', page: 1, pageSize: 50, q: '  知识  ' });

    expect(mockedRequest).toHaveBeenCalledWith(
      '/api/workflows/executable',
      expect.objectContaining({
        method: 'GET',
        injectUserId: false,
        suppressErrorNotification: true,
        params: { botRef: 'default:60001', page: 1, pageSize: 50, q: '知识' },
      }),
    );
    expect(page.data[0]).toEqual(row);
    expect(page.pagination.total).toBe(1);
  });

  it('requests disabled grants only for configuration without changing the verified identity', async () => {
    mockedRequest.mockResolvedValue(response([row]));
    await listExecutableWorkflows({ botRef: 'default:60001', purpose: 'configuration' });
    expect(mockedRequest).toHaveBeenCalledWith(
      '/api/workflows/executable',
      expect.objectContaining({
        injectUserId: false,
        params: { botRef: 'default:60001', page: 1, pageSize: 50, purpose: 'configuration' },
      }),
    );
  });

  it('accepts a valid empty page with total and totalPages equal to zero', async () => {
    mockedRequest.mockResolvedValue({ ...response([], 0), pagination: { page: 1, pageSize: 50, total: 0, totalPages: 0 } });

    const page = await listExecutableWorkflows({ botRef: 'default:60001' });
    expect(page).toEqual({
      data: [],
      pagination: { page: 1, pageSize: 50, total: 0, totalPages: 0 },
    });
  });

  it('rejects malformed response arrays instead of returning an empty list', async () => {
    mockedRequest.mockResolvedValue([]);

    await expect(listExecutableWorkflows({ botRef: 'default:60001' })).rejects.toThrow('工作流接口响应格式无效');
  });

  it('rejects commands outside the menu grammar', async () => {
    mockedRequest.mockResolvedValue(response([{ ...row, command: "rf' --danger" }]));

    await expect(listExecutableWorkflows({ botRef: 'default:60001' })).rejects.toThrow('工作流命令格式无效');
    expect(listExecutableWorkflows).toBeDefined();
  });

  it('rejects invalid bot identities before sending a request', async () => {
    await expect(listExecutableWorkflows({ botRef: 'default' })).rejects.toThrow('Bot 身份格式无效');
    expect(mockedRequest).not.toHaveBeenCalled();
  });
});
