// 数据导入页 · 二维码导入（第三 Tab）：微信扫码（QRV1 单码 / QRV2 分片收集）与
// 非微信环境手动粘贴兜底，提交 POST /data/import-qrcode 后展示结果卡。
//
// 用例都从界面出发断言（点 Tab → 选项目 → 扫码/粘贴 → 校验请求体与结果卡），
// 不直接测内部函数；wx.scanQRCode 与后端请求均以 mock 替代。
import type { ReactNode } from 'react';
import { describe, it, expect, vi, beforeEach } from 'vitest';
import { render, screen, fireEvent, waitFor, act } from '@testing-library/react';

const { mockRequest, mockNavigate } = vi.hoisted(() => ({
  mockRequest: vi.fn(),
  mockNavigate: vi.fn(),
}));

vi.mock('@/api/client', async (importOriginal) => ({
  ...(await importOriginal<typeof import('@/api/client')>()),
  createRequest: () => mockRequest,
}));

vi.mock('@/shared/utils/wechatJsSdk', () => ({
  initWechatJsSdk: vi.fn(async () => true),
}));

vi.mock('tdesign-mobile-react', () => ({
  Toast: vi.fn(),
  Loading: () => null,
  Popup: ({ children, visible }: { children?: ReactNode; visible?: boolean }) =>
    visible ? <div data-testid="popup">{children}</div> : null,
}));

vi.mock('react-router-dom', () => ({ useNavigate: () => mockNavigate }));

import DataImport from '../admin/DataImport';
import { useAuthStore } from '@/stores/auth';
import { Toast } from 'tdesign-mobile-react';
import { initWechatJsSdk } from '@/shared/utils/wechatJsSdk';

// 真 auth store：permissions 含 admin 即「能看全部项目」，与线上 hasPermission 同一套判定
useAuthStore.setState({ username: 'admin', permissions: ['admin'] });

const PROJECTS = [{ id: 'P-0001', project_code: 'P-0001', name: '演示项目' }];

// 前端只校验 QRV1| 前缀，不解码内容（解码在后端），样例文本足够驱动流程
const QRV1_PAYLOAD = 'QRV1|H4sIAAAAAAAAA6tWKkktLlFQslIqS8wpTdVRKs5JLEkFAAAAAA==';

const IMPORT_OK = {
  success: true,
  message: '二维码数据导入成功',
  project: 'P-0001',
  indicator: 'GroupEfficiency',
  chunk_count: 1,
  chunks: [{ start_time: '2026-10-20 00:00:00', end_time: '2026-10-20 23:59:59' }],
};

// 捕获 wx.scanQRCode 收到的参数，测试里手动触发 success 回调（等价于真实扫到码）
interface ScanOpts {
  needResult: 1;
  scanType: string[];
  success: (res: { resultStr?: string }) => void;
}
let scanQueue: ScanOpts[] = [];

beforeEach(() => {
  vi.clearAllMocks();
  scanQueue = [];
  // 清除上次用例遗留的导入成功状态（页面持久化在 sessionStorage，返回恢复场景依赖它）
  sessionStorage.clear();
  // 默认模拟微信内置浏览器（iPhone）：扫码用例依赖 window.wx 可用；
  // 非微信环境用例内部再覆盖 UA 为 Safari
  Object.defineProperty(navigator, 'userAgent', {
    value: 'Mozilla/5.0 (iPhone; CPU iPhone OS 16_0) MicroMessenger/8.0.40',
    configurable: true,
  });
  // window.wx 上挂 scanQRCode：initWechatJsSdk 被 mock 成恒成功，组件随后取用该 API
  (window as unknown as { wx?: { scanQRCode?: (opts: ScanOpts) => void } }).wx = {
    scanQRCode: (opts: ScanOpts) => {
      scanQueue.push(opts);
    },
  };
  mockRequest.mockImplementation(async (url: string) => {
    if (url === '/projects/' || url === '/projects/me') return PROJECTS;
    if (url === '/data/import-qrcode') return IMPORT_OK;
    if (url === '/transport-efficiency/import/json') return { message: '导入成功', summary: { total_tasks: 1 }, robots: [] };
    throw new Error(`未预期的请求: ${url}`);
  });
});

/** 打开项目选择弹层并选中「演示项目」（等价于用户在 Popup 上点选） */
const pickProject = async () => {
  await waitFor(() => expect(screen.getByText('请选择项目')).toBeTruthy());
  fireEvent.click(screen.getByText('请选择项目'));
  fireEvent.click(screen.getByText('演示项目'));
};

/** 点「扫描二维码」并让微信扫码回调返回 text（等价于真实扫到一张码） */
const scanAndReturn = async (text: string) => {
  const btn = screen.getByRole('button', { name: '扫描二维码' });
  // 上一次扫描的 finally 可能还没解除按钮 disabled，等可用再点，避免点击被吞
  await waitFor(() => expect((btn as HTMLButtonElement).disabled).toBe(false));
  fireEvent.click(btn);
  const before = scanQueue.length;
  await waitFor(() => expect(scanQueue.length).toBe(before + 1));
  await act(async () => {
    scanQueue[scanQueue.length - 1].success({ resultStr: text });
  });
};

/** 取提交给 /data/import-qrcode 的请求体 */
const importedBody = () => {
  const call = mockRequest.mock.calls.find(([url]) => url === '/data/import-qrcode');
  return call ? JSON.parse((call[1] as { body: string }).body) : null;
};

describe('数据导入页 · 二维码导入', () => {
  it('三个导入 Tab 并列，二维码 Tab 内有扫码入口与手动粘贴兜底', async () => {
    render(<DataImport />);
    // 等项目列表异步加载完成（useEffect 里的 GET /projects/），避免 act 警告
    await waitFor(() => expect(screen.getByText('请选择项目')).toBeTruthy());
    expect(screen.getByRole('button', { name: '文件导入' })).toBeTruthy();
    expect(screen.getByRole('button', { name: 'JSON导入' })).toBeTruthy();
    fireEvent.click(screen.getByRole('button', { name: '二维码导入' }));
    expect(screen.getByRole('button', { name: '扫描二维码' })).toBeTruthy();
    expect(screen.getByRole('button', { name: '无法扫码？手动粘贴二维码内容' })).toBeTruthy();
  });

  it('未选择项目时也能扫码导入：请求体 project 传空串，由后端回退数据包内项目', async () => {
    render(<DataImport />);
    fireEvent.click(screen.getByRole('button', { name: '二维码导入' }));
    // 切到二维码 Tab 会预热一次签名（initWechatJsSdk），此后点扫码不再触发
    await waitFor(() => expect(initWechatJsSdk).toHaveBeenCalledTimes(1));

    await scanAndReturn(QRV1_PAYLOAD);

    await waitFor(() => expect(importedBody()).toBeTruthy());
    expect(importedBody()).toMatchObject({
      project: '',
      payload: QRV1_PAYLOAD,
      fragments: null,
    });
    await waitFor(() => expect(screen.getByText(/二维码数据导入成功/)).toBeTruthy());
  });

  it('微信扫码得到 QRV1 单码：直接提交导入，成功后展示结果卡', async () => {
    render(<DataImport />);
    await pickProject();
    fireEvent.click(screen.getByRole('button', { name: '二维码导入' }));

    await scanAndReturn(QRV1_PAYLOAD);

    await waitFor(() => expect(importedBody()).toBeTruthy());
    expect(importedBody()).toMatchObject({
      project: 'P-0001',
      payload: QRV1_PAYLOAD,
      fragments: null,
    });

    await waitFor(() => expect(screen.getByText(/二维码数据导入成功/)).toBeTruthy());
    // 结果卡信息行：指标标签与导入条目数（文件名称/大小无值时不展示）
    expect(screen.getByText('指标标签')).toBeTruthy();
    expect(screen.getByText('GroupEfficiency')).toBeTruthy();
    expect(screen.getByText('导入条目数')).toBeTruthy();
    expect(screen.getByText('1')).toBeTruthy();
  });

  it('QRV2 分片逐片扫码：显示收集进度，集齐后自动提交全部片段', async () => {
    render(<DataImport />);
    await pickProject();
    fireEvent.click(screen.getByRole('button', { name: '二维码导入' }));

    // 第 1 片：显示收集进度，未集齐不发请求
    await scanAndReturn('QRV2|1/2|QRV1|AAAA');
    await waitFor(() => expect(screen.getByText(/已收集 1\/2 片/)).toBeTruthy());
    expect(mockRequest.mock.calls.some(([url]) => url === '/data/import-qrcode')).toBe(false);

    // 第 2 片：集齐自动提交（按片号排序的 fragments）
    await scanAndReturn('QRV2|2/2|BBBB');
    await waitFor(() => expect(importedBody()).toBeTruthy());
    const body = importedBody();
    expect(body.payload).toBeNull();
    expect(body.fragments).toEqual(['QRV2|1/2|QRV1|AAAA', 'QRV2|2/2|BBBB']);
  });

  it('非微信环境兜底：手动粘贴单码导入', async () => {
    render(<DataImport />);
    await pickProject();
    fireEvent.click(screen.getByRole('button', { name: '二维码导入' }));

    fireEvent.click(screen.getByRole('button', { name: '无法扫码？手动粘贴二维码内容' }));
    fireEvent.change(screen.getByPlaceholderText(/粘贴扫码得到的文本/), {
      target: { value: QRV1_PAYLOAD },
    });
    fireEvent.click(screen.getByRole('button', { name: '导入粘贴内容' }));

    await waitFor(() => expect(importedBody()).toBeTruthy());
    expect(importedBody()).toMatchObject({
      project: 'P-0001',
      payload: QRV1_PAYLOAD,
      fragments: null,
    });
  });

  it('非微信浏览器点扫码：提示改用微信/手动粘贴并自动展开粘贴框，不报导入失败', async () => {
    Object.defineProperty(navigator, 'userAgent', {
      value:
        'Mozilla/5.0 (iPhone; CPU iPhone OS 16_6) AppleWebKit/605.1.15 (KHTML, like Gecko) Version/16.6 Mobile/15E148 Safari/604.1',
      configurable: true,
    });
    render(<DataImport />);
    await pickProject();
    fireEvent.click(screen.getByRole('button', { name: '二维码导入' }));
    fireEvent.click(screen.getByRole('button', { name: '扫描二维码' }));

    await waitFor(() => expect(vi.mocked(Toast)).toHaveBeenCalled());
    expect(vi.mocked(Toast).mock.calls[0][0]).toMatchObject({
      theme: 'warning',
    });
    // 自动展开手动粘贴框；不调起 wx.scanQRCode；点扫码不再额外发起签名（预热已调过一次）
    expect(screen.getByPlaceholderText(/粘贴扫码得到的文本/)).toBeTruthy();
    expect(scanQueue.length).toBe(0);
    expect(initWechatJsSdk).toHaveBeenCalledTimes(1);
    expect(screen.queryByText(/导入失败/)).toBeNull();
  });

  it('后端解码失败时展示错误卡，不谎报成功', async () => {
    mockRequest.mockImplementation(async (url: string) => {
      if (url === '/projects/' || url === '/projects/me') return PROJECTS;
      if (url === '/data/import-qrcode') {
        return { success: false, message: '二维码数据解压失败' };
      }
      throw new Error(`未预期的请求: ${url}`);
    });
    render(<DataImport />);
    await pickProject();
    fireEvent.click(screen.getByRole('button', { name: '二维码导入' }));

    await scanAndReturn(QRV1_PAYLOAD);

    await waitFor(() => expect(screen.getByText('二维码数据解压失败')).toBeTruthy());
    expect(screen.queryByText(/二维码数据导入成功/)).toBeNull();
  });

  it('导入成功后点击「查看该项目搬运效率分析」跳转到对应项目的分析页', async () => {
    render(<DataImport />);
    await pickProject();
    fireEvent.click(screen.getByRole('button', { name: '二维码导入' }));
    await scanAndReturn(QRV1_PAYLOAD);
    await waitFor(() => expect(screen.getByText(/二维码数据导入成功/)).toBeTruthy());

    fireEvent.click(screen.getByRole('button', { name: /查看该项目搬运效率分析/ }));
    expect(mockNavigate).toHaveBeenCalledWith('/admin/project-detail/P-0001/transport-efficiency');
  });

  it('未选择项目导入成功后，跳转用数据包内项目解析分析页', async () => {
    render(<DataImport />);
    fireEvent.click(screen.getByRole('button', { name: '二维码导入' }));
    await waitFor(() => expect(initWechatJsSdk).toHaveBeenCalledTimes(1));
    await scanAndReturn(QRV1_PAYLOAD);
    await waitFor(() => expect(screen.getByText(/二维码数据导入成功/)).toBeTruthy());

    fireEvent.click(screen.getByRole('button', { name: /查看该项目搬运效率分析/ }));
    // IMPORT_OK.project = 'P-0001'，项目列表中 project_code 同值 → 解析出跳转 id
    expect(mockNavigate).toHaveBeenCalledWith('/admin/project-detail/P-0001/transport-efficiency');
  });

  it('跳转分析页返回（重新挂载）后恢复导入成功状态', async () => {
    const first = render(<DataImport />);
    await pickProject();
    fireEvent.click(screen.getByRole('button', { name: '二维码导入' }));
    await scanAndReturn(QRV1_PAYLOAD);
    await waitFor(() => expect(screen.getByText(/二维码数据导入成功/)).toBeTruthy());

    // 跳转分析页：本页卸载（模拟）→ 返回：重新挂载
    first.unmount();
    render(<DataImport />);

    // 成功结果卡仍在，且恢复到二维码 Tab（扫描入口可见）
    await waitFor(() => expect(screen.getByText(/二维码数据导入成功/)).toBeTruthy());
    expect(screen.getByRole('button', { name: '扫描二维码' })).toBeTruthy();
  });
});

describe('数据导入页 · JSON 导入（项目可选）', () => {
  it('未选择项目且 JSON 无 project 字段：提示先选项目或提供 project', async () => {
    render(<DataImport />);
    fireEvent.click(screen.getByRole('button', { name: 'JSON导入' }));
    fireEvent.change(screen.getByPlaceholderText('{"summary": {...}, "robots": [...]}'), {
      target: { value: '{"summary": {"总任务数": 10}}' },
    });
    fireEvent.click(screen.getByRole('button', { name: '导入JSON数据' }));

    await waitFor(() => expect(vi.mocked(Toast)).toHaveBeenCalled());
    expect(vi.mocked(Toast).mock.calls[0][0]).toMatchObject({
      message: '请先选择项目，或在 JSON 数据中提供 project 字段',
      theme: 'warning',
    });
    expect(mockRequest.mock.calls.some(([url]) => url === '/transport-efficiency/import/json')).toBe(false);
  });

  it('未选择项目但 JSON 顶层带 project：以该 project 提交并展示成功反馈', async () => {
    render(<DataImport />);
    fireEvent.click(screen.getByRole('button', { name: 'JSON导入' }));
    fireEvent.change(screen.getByPlaceholderText('{"summary": {...}, "robots": [...]}'), {
      target: { value: '{"project": "P-0001", "summary": {"总任务数": 10}}' },
    });
    fireEvent.click(screen.getByRole('button', { name: '导入JSON数据' }));

    await waitFor(() => {
      const call = mockRequest.mock.calls.find(([url]) => url === '/transport-efficiency/import/json');
      expect(call).toBeTruthy();
    });
    const call = mockRequest.mock.calls.find(([url]) => url === '/transport-efficiency/import/json');
    expect(JSON.parse((call![1] as { body: string }).body)).toMatchObject({ project_code: 'P-0001' });

    await waitFor(() => expect(screen.getByText(/导入成功（项目：P-0001/)).toBeTruthy());
  });
});
