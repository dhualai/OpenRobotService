import { fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import type { UspMemberBinding } from '@/api/usp';
import UspMembers from '../admin/components/UspMembers';
import { ProductApiProvider } from '../admin/components/ProductApiContext';

const apis = vi.hoisted(() => ({
  usp: { fetchUspMembers: vi.fn(), fetchUspMemberOptions: vi.fn(), saveUspMembers: vi.fn() },
  ors: { fetchUspMembers: vi.fn(), fetchUspMemberOptions: vi.fn(), saveUspMembers: vi.fn() },
}));

vi.mock('@/api/usp', async (importOriginal) => ({
  ...await importOriginal<typeof import('@/api/usp')>(),
  ...apis.usp,
}));
vi.mock('@/api/ors', () => ({ orsProductApi: apis.ors }));

const people = [
  { id: 'u1', name: '张工', username: 'alice' },
  { id: 'u2', name: '李工', username: 'bob' },
];

describe.each(['usp', 'ors'] as const)('%s 研发二级人员配置', (product) => {
  const api = apis[product];
  const renderMembers = () => render(
    <ProductApiProvider product={product}><UspMembers versionId="2.11.0" /></ProductApiProvider>,
  );

  beforeEach(() => {
    vi.resetAllMocks();
    api.fetchUspMembers.mockResolvedValue({ items: [], can_edit: true });
    api.fetchUspMemberOptions.mockResolvedValue({ items: people });
    api.saveUspMembers.mockImplementation(async (_versionId: string, bindings: UspMemberBinding[]) => ({
      items: bindings.map((member) => ({ ...member, ...people.find((person) => person.id === member.user_id) })),
      can_edit: true,
    }));
  });

  it('在研发分组下分别展示前端、后端、算法和数据人员', async () => {
    api.fetchUspMembers.mockResolvedValue({ items: [
      { role: '前端', user_id: 'u1', name: '前端人员' },
      { role: '后端', user_id: 'u2', name: '后端人员' },
      { role: '算法', user_id: 'u1', name: '算法人员' },
      { role: '数据', user_id: 'u2', name: '数据人员' },
    ], can_edit: true });
    renderMembers();
    const development = await screen.findByRole('group', { name: '研发' });
    for (const specialty of ['前端', '后端', '算法', '数据']) {
      expect(within(development).getByRole('group', { name: specialty })).toHaveTextContent(`${specialty}人员`);
    }
    expect(within(development).queryByText('未细分（历史）')).not.toBeInTheDocument();
  });

  it('选择研发后仅向二级分类分配人员并保存默认工单标记', async () => {
    renderMembers();
    fireEvent.click(await screen.findByRole('button', { name: '编辑参与人员' }));
    const dialog = screen.getByRole('dialog', { name: '配置版本参与人员' });
    expect(within(dialog).queryByRole('combobox', { name: '研发分类' })).not.toBeInTheDocument();
    fireEvent.change(within(dialog).getByRole('combobox', { name: '配置角色' }), { target: { value: '研发' } });
    const specialtySelect = within(dialog).getByRole('combobox', { name: '研发分类' });
    expect(within(specialtySelect).getAllByRole('option').map((option) => option.textContent)).toEqual(['前端', '后端', '算法', '数据']);
    for (const specialty of ['前端', '后端', '算法', '数据']) {
      fireEvent.change(specialtySelect, { target: { value: specialty } });
      const candidate = await within(dialog).findByRole('checkbox', { name: /张工/ });
      expect(candidate).not.toBeChecked();
      fireEvent.click(candidate);
      const selected = within(dialog).getByRole('group', { name: specialty });
      fireEvent.click(within(selected).getByRole('checkbox', { name: '需求单' }));
    }
    fireEvent.click(within(dialog).getByRole('button', { name: '保存配置' }));
    await waitFor(() => expect(api.saveUspMembers).toHaveBeenCalledWith('2.11.0', [
      { role: '前端', user_id: 'u1', default_for: ['requirement'] },
      { role: '后端', user_id: 'u1', default_for: ['requirement'] },
      { role: '算法', user_id: 'u1', default_for: ['requirement'] },
      { role: '数据', user_id: 'u1', default_for: ['requirement'] },
    ]));
    await waitFor(() => expect(screen.queryByRole('dialog')).not.toBeInTheDocument());
    const development = screen.getByRole('group', { name: '研发' });
    for (const specialty of ['前端', '后端', '算法', '数据']) {
      expect(within(development).getByRole('group', { name: specialty })).toHaveTextContent('张工');
    }
  });

  it('不展示历史研发卡片，重新分类保存时丢弃旧绑定并保留其他角色', async () => {
    api.fetchUspMembers.mockResolvedValue({ items: [
      { role: '研发', user_id: 'u2', name: '李工', username: 'bob', default_for: ['fix'] },
      { role: '负责人', user_id: 'u1', name: '张工', username: 'alice', default_for: ['requirement'] },
    ], can_edit: true });
    renderMembers();
    const development = await screen.findByRole('group', { name: '研发' });
    expect(within(development).queryByRole('group', { name: '未细分（历史）' })).not.toBeInTheDocument();
    expect(within(development).queryByText('李工')).not.toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: '编辑参与人员' }));
    const dialog = screen.getByRole('dialog', { name: '配置版本参与人员' });
    expect(within(dialog).queryByRole('group', { name: '未细分（历史）' })).not.toBeInTheDocument();
    expect(within(dialog).queryByRole('button', { name: '移除研发李工' })).not.toBeInTheDocument();
    fireEvent.change(within(dialog).getByRole('combobox', { name: '配置角色' }), { target: { value: '研发' } });
    fireEvent.change(within(dialog).getByRole('combobox', { name: '研发分类' }), { target: { value: '数据' } });
    const candidate = await within(dialog).findByRole('checkbox', { name: /李工/ });
    expect(candidate).not.toBeChecked();
    fireEvent.click(candidate);
    fireEvent.click(within(dialog).getByRole('button', { name: '保存配置' }));
    await waitFor(() => expect(api.saveUspMembers).toHaveBeenCalledWith('2.11.0', [
      { role: '负责人', user_id: 'u1', default_for: ['requirement'] },
      { role: '数据', user_id: 'u2', default_for: [] },
    ]));
    await waitFor(() => expect(screen.queryByRole('dialog')).not.toBeInTheDocument());
    expect(within(screen.getByRole('group', { name: '数据' })).getByText('李工')).toBeInTheDocument();
  });

  it('仅有历史研发人员时直接保存为空配置', async () => {
    api.fetchUspMembers.mockResolvedValue({ items: [
      { role: '研发', user_id: 'u2', name: '李工', username: 'bob', default_for: ['fix'] },
    ], can_edit: true });
    renderMembers();
    fireEvent.click(await screen.findByRole('button', { name: '编辑参与人员' }));
    const dialog = screen.getByRole('dialog', { name: '配置版本参与人员' });
    await within(dialog).findByRole('checkbox', { name: /李工/ });
    fireEvent.click(within(dialog).getByRole('button', { name: '保存配置' }));
    await waitFor(() => expect(api.saveUspMembers).toHaveBeenCalledWith('2.11.0', []));
    await waitFor(() => expect(screen.queryByRole('dialog')).not.toBeInTheDocument());
    expect(screen.queryByText('李工')).not.toBeInTheDocument();
  });

  it('移除一个二级分类的人员不影响同一人的其他分类', async () => {
    api.fetchUspMembers.mockResolvedValue({ items: [
      { role: '前端', user_id: 'u1', name: '张工', default_for: ['requirement'] },
      { role: '后端', user_id: 'u1', name: '张工', default_for: ['fix'] },
    ], can_edit: true });
    renderMembers();
    fireEvent.click(await screen.findByRole('button', { name: '编辑参与人员' }));
    const dialog = screen.getByRole('dialog', { name: '配置版本参与人员' });
    fireEvent.click(await within(dialog).findByRole('button', { name: '移除前端张工' }));
    expect(within(dialog).getByRole('group', { name: '前端' })).toHaveTextContent('未配置');
    expect(within(dialog).getByRole('group', { name: '后端' })).toHaveTextContent('张工');
    fireEvent.click(within(dialog).getByRole('button', { name: '保存配置' }));
    await waitFor(() => expect(api.saveUspMembers).toHaveBeenCalledWith('2.11.0', [
      { role: '后端', user_id: 'u1', default_for: ['fix'] },
    ]));
  });
});
