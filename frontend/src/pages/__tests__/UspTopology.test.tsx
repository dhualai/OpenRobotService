import { render, screen } from '@testing-library/react';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import { KB_PORTAL_URL } from '@/shared/constants/kbPortal';
import { ProductApiProvider } from '../admin/components/ProductApiContext';
import UspTopology from '../admin/components/UspTopology';

const request = vi.hoisted(() => vi.fn());
vi.mock('@/api/client', () => ({
  createRequest: (base: string) => (path: string, options: unknown) => request(base, path, options),
}));

function graphFixture() {
  return {
    board: 'board.json', node_w: 180, node_h: 60,
    nodes: [
      { id: 'route', title: '路线计算', x: 500, y: 300, w: 200, h: 72 },
      { id: 'avoid', title: '避障计算', x: 550, y: 450 },
      { id: 'assign', title: '任务分配', x: 900, y: 600 },
    ],
    groups: [
      { id: 'planning', title: '路径规划', x: 0, y: 0, w: 0, h: 0, members: ['route', 'avoid', 'hidden'] },
      { id: 'dispatch', title: '业务分配', x: 0, y: 0, w: 0, h: 0, members: ['assign'] },
    ],
    edges: [{ from: 'planning', to: 'dispatch', from_side: 'right', to_side: 'left' }],
  };
}

describe('产品功能拓扑布局', () => {
  beforeEach(() => {
    request.mockReset();
    request.mockResolvedValue(graphFixture());
  });

  it.each(['usp', 'ors'] as const)('%s 从对应产品接口加载，零尺寸分组包围可见成员', async (product) => {
    render(<ProductApiProvider product={product}><UspTopology /></ProductApiProvider>);
    const title = await screen.findByText('路径规划');
    const group = title.closest('g')!.querySelector('rect')!;

    expect(request).toHaveBeenCalledWith(
      `${KB_PORTAL_URL.replace(/\/+$/, '')}/api/v1/products/${product}`,
      '/graph', { skipCache: true },
    );
    expect(group).toHaveAttribute('x', '482');
    expect(group).toHaveAttribute('y', '260');
    expect(group).toHaveAttribute('width', '266');
    expect(group).toHaveAttribute('height', '268');
    expect(title).toHaveAttribute('x', '492');
    expect(title).toHaveAttribute('y', '278');
  });

  it('分组连线锚定计算后的边框', async () => {
    render(<UspTopology />);
    await screen.findByText('路径规划');
    const edge = screen.getByRole('img').querySelector('path[marker-end]')!;
    expect(edge.getAttribute('d')).toMatch(/^M 748 394 C .* 882 619$/);
  });

  it('画布贴合远离原点的拓扑，去除默认坐标造成的空白', async () => {
    render(<UspTopology />);
    await screen.findByText('路径规划');
    expect(screen.getByRole('img')).toHaveAttribute('viewBox', '454 232 672 474');
  });

  it('画布保留向节点边界外弯曲的连线', async () => {
    const graph = graphFixture();
    graph.nodes = [
      { id: 'route', title: '路线计算', x: 500, y: 300 },
      { id: 'avoid', title: '避障计算', x: 500, y: 900 },
    ];
    graph.groups = [];
    graph.edges = [{ from: 'route', to: 'avoid', from_side: 'left', to_side: 'left' }];
    request.mockResolvedValue(graph);
    render(<UspTopology />);
    await screen.findByText('路线计算');
    const [left] = screen.getByRole('img').getAttribute('viewBox')!.split(' ').map(Number);
    expect(left).toBeLessThan(342.5);
  });

  it('保留已保存的分组尺寸和负坐标', async () => {
    const graph = graphFixture();
    graph.groups[0] = { ...graph.groups[0], id: 'route', x: -100, y: -60, w: 400, h: 200 };
    request.mockResolvedValue(graph);
    render(<UspTopology />);
    const title = await screen.findByText('路径规划');
    const group = title.closest('g')!.querySelector('rect')!;
    expect(group).toHaveAttribute('x', '-100');
    expect(group).toHaveAttribute('y', '-60');
    expect(group).toHaveAttribute('width', '400');
    expect(group).toHaveAttribute('height', '200');
  });
});
