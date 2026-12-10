import { render, screen } from '@testing-library/react';
import { describe, expect, it } from 'vitest';
import UspVersionProgress from '../admin/components/UspVersionProgress';

describe('USP 版本工单进度', () => {
  it('按已解决数量占总量计算百分比，而非日期进度', () => {
    render(<UspVersionProgress summary={{ total: 3, resolved: 1 }} />);
    expect(screen.getByRole('progressbar', { name: '版本工单解决进度' })).toHaveAttribute('aria-valuenow', '33');
    expect(screen.getByText('33%')).toBeInTheDocument();
    expect(screen.getByText('已解决 1 / 3')).toBeInTheDocument();
  });

  it('全部解决显示百分之百', () => {
    render(<UspVersionProgress summary={{ total: 5, resolved: 5 }} />);
    expect(screen.getByRole('progressbar')).toHaveAttribute('aria-valuenow', '100');
  });

  it('真实工单均未解决时显示零，而不是空态', () => {
    render(<UspVersionProgress summary={{ total: 5, resolved: 0 }} />);
    expect(screen.getByRole('progressbar')).toHaveAttribute('aria-valuenow', '0');
    expect(screen.getByText('已解决 0 / 5')).toBeInTheDocument();
  });

  it.each([null, { total: 0, resolved: 0 }])('无关联工单时不伪造百分比：%s', (summary) => {
    render(<UspVersionProgress summary={summary} />);
    expect(screen.getByText(/暂无关联工单/)).toBeInTheDocument();
    expect(screen.queryByRole('progressbar')).not.toBeInTheDocument();
    expect(screen.queryByText('0%')).not.toBeInTheDocument();
  });
});
