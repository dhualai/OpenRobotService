// AGV 阳光保卫战（PvZ 玩法）前端测试 — 纯模拟逻辑 + 组件交互
import type { ReactNode } from 'react';
import { act, fireEvent, render, screen } from '@testing-library/react';
import { MemoryRouter } from 'react-router-dom';
import { Toast } from 'tdesign-mobile-react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import {
  finishPvzGame,
  getPvzQuestion,
  startPvzGame,
  submitPvzAnswer,
} from '@/api/pvzQuiz';
import AgvPvzGame from '../AgvPvzGame';
import { TOTAL_WAVES, stepSim, type SimState } from '../agv-pvz-sim';

vi.mock('@/api/pvzQuiz', () => ({
  startPvzGame: vi.fn(),
  getPvzQuestion: vi.fn(),
  submitPvzAnswer: vi.fn(),
  finishPvzGame: vi.fn(),
  getPvzLeaderboard: vi.fn(),
}));

vi.mock('tdesign-mobile-react', () => ({
  Navbar: ({ title }: { title?: string }) => <header>{title}</header>,
  Button: ({ children, onClick, disabled }: { children?: ReactNode; onClick?: () => void; disabled?: boolean }) => (
    <button onClick={onClick} disabled={disabled}>{children}</button>
  ),
  Loading: () => <p>加载中</p>,
  Popup: ({ visible, children }: { visible?: boolean; children?: ReactNode }) =>
    visible ? <div>{children}</div> : null,
  Toast: vi.fn(),
}));

afterEach(() => {
  vi.useRealTimers();
  vi.clearAllMocks();   // 清调用记录，避免跨用例累计影响 toHaveBeenCalledTimes
});

// jsdom 未实现 canvas 2d 上下文：stub 返回 null（组件内有 null 守卫），避免 Not implemented 噪声
vi.spyOn(HTMLCanvasElement.prototype, 'getContext').mockReturnValue(null);

/** 构造一个最小 sim（两株初始向日葵） */
function makeSim(overrides: Partial<SimState> = {}): SimState {
  const now = Date.now();
  return {
    sunCount: 100,
    kills: 0,
    wave: 0,
    nextWaveAt: now + 10000,
    nextId: 3,
    plants: [
      { id: 1, type: 'sunflower', row: 0, col: 0, hp: 60, nextSunAt: now + 8000, nextFireAt: 0, lastFireAt: 0 },
      { id: 2, type: 'sunflower', row: 1, col: 0, hp: 60, nextSunAt: now + 8000, nextFireAt: 0, lastFireAt: 0 },
    ],
    zombies: [],
    suns: [],
    peas: [],
    over: false,
    won: false,
    ...overrides,
  };
}

const question = {
  id: 'q1',
  question_type: 'single_choice',
  stem: 'AGV 全称是？',
  options: [
    { key: 'A', text: '自动导引车' },
    { key: 'B', text: '自动运输车' },
  ],
};

// ============ 纯模拟逻辑 ============

describe('stepSim 模拟逻辑', () => {
  it('向日葵到点产出阳光', () => {
    const sim = makeSim();
    const next = stepSim(sim, Date.now() + 8100);
    expect(next.suns.length).toBe(2);            // 两株各产一颗
    expect(next.suns[0].state).toBe('idle');
  });

  it('阳光超时可拾取时长自动消失', () => {
    const now = Date.now();
    const sim = makeSim({ suns: [{ id: 9, row: 0, col: 0, bornAt: now - 13000, state: 'idle' }] });
    const next = stepSim(sim, now + 100);
    expect(next.suns.length).toBe(0);
  });

  it('波次到点生成僵尸，击杀数独立于阳光', () => {
    const now = Date.now();
    const sim = makeSim({ nextWaveAt: now });
    const next = stepSim(sim, now);
    expect(next.wave).toBe(1);
    expect(next.zombies.length).toBe(1);
    expect(next.zombies[0].hp).toBe(100);
  });

  it('豌豆射手开火发射豌豆，飞行命中后扣血且豌豆消失（不穿透）', () => {
    const now = Date.now();
    const sim = makeSim({
      plants: [{ id: 5, type: 'peashooter', row: 0, col: 1, hp: 80, nextSunAt: 0, nextFireAt: now, lastFireAt: 0 }],
      zombies: [{ id: 7, row: 0, hp: 100, maxHp: 100, x: 0.5, lastBiteAt: 0, lastHitAt: 0, eating: false }],
    });
    // 第一步：只发射豌豆，伤害未结算（不再是开火即命中）
    const step1 = stepSim(sim, now);
    expect(step1.peas.length).toBe(1);
    expect(step1.zombies[0].hp).toBe(100);
    // 第二步：豌豆飞到僵尸位置 → 扣血、豌豆消失、记录受击时刻
    const step2 = stepSim(step1, now + 200);
    expect(step2.zombies[0].hp).toBe(70);
    expect(step2.zombies[0].lastHitAt).toBe(now + 200);
    expect(step2.peas.length).toBe(0);
    expect(step2.kills).toBe(0);
  });
  
  it('僵尸接触植物右侧即停下啃咬，植物阵亡后继续前进', () => {
    const now = Date.now();
    // 向日葵 col 0 中心 x≈0.083，僵尸 x=0.15 在其右侧接触范围内
    const sim = makeSim({
      zombies: [{ id: 7, row: 0, hp: 100, maxHp: 100, x: 0.15, lastBiteAt: 0, lastHitAt: 0, eating: false }],
    });
    const next = stepSim(sim, now + 2100);
    expect(next.zombies[0].eating).toBe(true);
    expect(next.plants[0].hp).toBe(60 - 10);    // 咬掉 10 血
    expect(next.zombies[0].x).toBe(0.15);       // 停下不走
  });
  
  it('远处的僵尸不会隔空啃咬植物（格子换算回归）', () => {
    const now = Date.now();
    // 僵尸在最右侧 x=0.95，向日葵在最左 col 0 → 不应被咬
    const sim = makeSim({
      zombies: [{ id: 7, row: 0, hp: 100, maxHp: 100, x: 0.95, lastBiteAt: 0, lastHitAt: 0, eating: false }],
    });
    const next = stepSim(sim, now + 2100);
    expect(next.zombies[0].eating).toBe(false);
    expect(next.zombies[0].x).toBeLessThan(0.95);   // 正常向左前进
    expect(next.plants[0].hp).toBe(60);             // 植物完好
  });

  it('植物全灭 → 游戏结束（失败）', () => {
    const now = Date.now();
    const sim = makeSim({ plants: [] });
    const next = stepSim(sim, now);
    expect(next.over).toBe(true);
    expect(next.won).toBe(false);
  });

  it('最后一波清场 → 通关', () => {
    const now = Date.now();
    const sim = makeSim({ wave: TOTAL_WAVES, nextWaveAt: now + 999999, zombies: [] });
    const next = stepSim(sim, now + 200);
    expect(next.over).toBe(true);
    expect(next.won).toBe(true);
  });

  it('最后一波仍有僵尸存活 → 未通关，且不再刷新波次', () => {
    const now = Date.now();
    const sim = makeSim({
      wave: TOTAL_WAVES,
      nextWaveAt: now,
      zombies: [{ id: 7, row: 0, hp: 100, maxHp: 100, x: 0.9, lastBiteAt: 0, lastHitAt: 0, eating: false }],
    });
    const next = stepSim(sim, now + 200);
    expect(next.wave).toBe(TOTAL_WAVES);        // 波次封顶
    expect(next.zombies.length).toBe(1);        // 没有新僵尸
    expect(next.over).toBe(false);
    expect(next.won).toBe(false);
  });

  it('僵尸走到最左 → 入侵结束', () => {
    const now = Date.now();
    const sim = makeSim({
      zombies: [{ id: 7, row: 0, hp: 100, maxHp: 100, x: 0.005, lastBiteAt: 0, lastHitAt: 0, eating: false }],
    });
    const next = stepSim(sim, now + 200);
    expect(next.over).toBe(true);
    expect(next.zombies[0].x).toBe(0);
  });
});

// ============ 组件交互 ============

describe('AGV 阳光保卫战页面', () => {
  it('开局展示 HUD、初始向日葵与种子卡', async () => {
    vi.mocked(startPvzGame).mockResolvedValue({ play_id: 'p1', initial_sun: 100 });
    render(<MemoryRouter><AgvPvzGame /></MemoryRouter>);

    expect(await screen.findByText('AGV 阳光保卫战')).toBeInTheDocument();
    expect(screen.getAllByLabelText('向日葵').length).toBe(2);
    expect(screen.getByText(`第 0/${TOTAL_WAVES} 波`)).toBeInTheDocument();
    expect(screen.getByLabelText('选择向日葵')).toBeInTheDocument();
    expect(screen.getByLabelText('选择豌豆射手')).toBeInTheDocument();
    expect(screen.getByLabelText('阳光 100')).toBeInTheDocument();   // 初始阳光（种子栏阳光银行）
    expect(screen.queryByText(/还差/)).not.toBeInTheDocument();      // 100 阳光两种都买得起
    expect(document.querySelectorAll('canvas.pvz-fx').length).toBe(2);   // 每行草坪一层粒子特效
  });

  it('选中豌豆射手后点击空格完成种植并扣阳光', async () => {
    vi.mocked(startPvzGame).mockResolvedValue({ play_id: 'p1', initial_sun: 100 });
    render(<MemoryRouter><AgvPvzGame /></MemoryRouter>);
    await screen.findByText('AGV 阳光保卫战');

    fireEvent.click(screen.getByLabelText('选择豌豆射手'));
    fireEvent.click(screen.getByLabelText('草地 第1行 第2格'));

    expect(screen.getByLabelText('豌豆射手')).toBeInTheDocument();
    expect(screen.getByLabelText('阳光 0')).toBeInTheDocument();     // 100 - 100
    expect(screen.getByText('还差 50')).toBeInTheDocument();          // 向日葵买不起提示
    expect(screen.getByText('还差 100')).toBeInTheDocument();         // 豌豆射手买不起提示
  });

  it('HUD 重新开始按钮可随时开新局并重置阳光', async () => {
    vi.mocked(startPvzGame).mockResolvedValue({ play_id: 'p1', initial_sun: 100 });
    render(<MemoryRouter><AgvPvzGame /></MemoryRouter>);
    await screen.findByText('AGV 阳光保卫战');

    // 花光阳光种一株豌豆射手
    fireEvent.click(screen.getByLabelText('选择豌豆射手'));
    fireEvent.click(screen.getByLabelText('草地 第1行 第2格'));
    expect(screen.getByLabelText('阳光 0')).toBeInTheDocument();

    // 点重新开始 → 新对局、阳光重置、场面回到初始两株向日葵
    await act(async () => {
      fireEvent.click(screen.getByLabelText('重新开始'));
    });
    expect(vi.mocked(startPvzGame)).toHaveBeenCalledTimes(2);
    expect(screen.getByLabelText('阳光 100')).toBeInTheDocument();
    expect(screen.getAllByLabelText('向日葵').length).toBe(2);
    expect(screen.queryByLabelText('豌豆射手')).not.toBeInTheDocument();
  });

  it('阳光不足时提示且不种植', async () => {
    vi.mocked(startPvzGame).mockResolvedValue({ play_id: 'p1', initial_sun: 0 });
    render(<MemoryRouter><AgvPvzGame /></MemoryRouter>);
    await screen.findByText('AGV 阳光保卫战');

    fireEvent.click(screen.getByLabelText('选择豌豆射手'));
    fireEvent.click(screen.getByLabelText('草地 第1行 第2格'));

    const { Toast } = await import('tdesign-mobile-react');
    expect(Toast).toHaveBeenCalledWith(expect.objectContaining({ message: '阳光不足，需要 100 阳光' }));
    expect(screen.queryByLabelText('豌豆射手')).not.toBeInTheDocument();
  });

  it('点击阳光弹出题目，答对加阳光、答错阳光消失', async () => {
    vi.useFakeTimers();
    vi.mocked(startPvzGame).mockResolvedValue({ play_id: 'p1', initial_sun: 100 });
    render(<MemoryRouter><AgvPvzGame /></MemoryRouter>);
    await act(async () => {});   // flush startPvzGame

    // 推进 8 秒让向日葵产出阳光
    act(() => { vi.advanceTimersByTime(8100); });
    expect(screen.getAllByLabelText('采集阳光').length).toBe(2);

    // 点击第一颗阳光 → 弹题
    vi.mocked(getPvzQuestion).mockResolvedValue(question);
    await act(async () => {
      fireEvent.click(screen.getAllByLabelText('采集阳光')[0]);
    });
    expect(screen.getByText('AGV 全称是？')).toBeInTheDocument();

    // 答对：+27 阳光
    vi.mocked(submitPvzAnswer).mockResolvedValue({
      is_correct: true, correct_keys: ['A'], explanation: 'Automated Guided Vehicle',
      combo: 1, gained: 27, sun_total: 127, correct_count: 1, total_count: 1,
    });
    await act(async () => {
      fireEvent.click(screen.getByText('A'));
    });
    await act(async () => {
      fireEvent.click(screen.getByText('提交答案'));
    });
    // 提交后立刻出对错（Toast）且题目弹窗立即消失
    expect(vi.mocked(Toast)).toHaveBeenCalledWith(expect.objectContaining({ message: '☀️ +27 阳光' }));
    expect(screen.queryByText('AGV 全称是？')).not.toBeInTheDocument();
    expect(screen.getByLabelText('阳光 127')).toBeInTheDocument();
    expect(screen.getByLabelText('积分 127')).toBeInTheDocument();     // HUD 同步刷新
  });

  it('答错后立刻提示阳光消失并关闭弹窗，阳光不变', async () => {
    vi.useFakeTimers();
    vi.mocked(startPvzGame).mockResolvedValue({ play_id: 'p1', initial_sun: 100 });
    vi.mocked(getPvzQuestion).mockResolvedValue(question);
    vi.mocked(submitPvzAnswer).mockResolvedValue({
      is_correct: false, correct_keys: ['A'], explanation: '',
      combo: 0, gained: 0, sun_total: 0, correct_count: 0, total_count: 1,
    });
    render(<MemoryRouter><AgvPvzGame /></MemoryRouter>);
    await act(async () => {});
    act(() => { vi.advanceTimersByTime(8100); });
    await act(async () => {
      fireEvent.click(screen.getAllByLabelText('采集阳光')[0]);
    });
    await act(async () => {
      fireEvent.click(screen.getByText('B'));
    });
    await act(async () => {
      fireEvent.click(screen.getByText('提交答案'));
    });
    expect(vi.mocked(Toast)).toHaveBeenCalledWith(expect.objectContaining({ message: '☀️ 阳光消失了…' }));
    expect(screen.queryByText('AGV 全称是？')).not.toBeInTheDocument();
    expect(screen.getByLabelText('阳光 100')).toBeInTheDocument();     // 答错不加阳光
  });

  it('植物全灭触发结算并展示战绩', async () => {
    vi.useFakeTimers();
    vi.mocked(startPvzGame).mockResolvedValue({ play_id: 'p1', initial_sun: 100 });
    vi.mocked(finishPvzGame).mockResolvedValue({
      play_id: 'p1', score: 420, sun_total: 120, zombies_killed: 3,
      correct_count: 4, total_count: 5, combo_max: 4,
    });
    render(<MemoryRouter><AgvPvzGame /></MemoryRouter>);
    await act(async () => {});   // flush startPvzGame

    // 第一波 10s 后僵尸进场；降速后走完全程约 33s + 啃咬约 10s，共推进 62s 足够触发结算
    act(() => { vi.advanceTimersByTime(12000); });
    expect(screen.getByLabelText('僵尸')).toBeInTheDocument();   // 第一波已出场
    act(() => { vi.advanceTimersByTime(50000); });
    await act(async () => {});   // flush finishPvzGame

    expect(vi.mocked(finishPvzGame)).toHaveBeenCalled();
    expect(screen.getByText('🧟 草坪被攻陷了！')).toBeInTheDocument();
    expect(screen.getByText('420')).toBeInTheDocument();
    expect(screen.getByText('再来一局')).toBeInTheDocument();
  });

  it('结算弹窗可关闭，并可从 HUD 重新打开', async () => {
    vi.useFakeTimers();
    vi.mocked(startPvzGame).mockResolvedValue({ play_id: 'p1', initial_sun: 100 });
    vi.mocked(finishPvzGame).mockResolvedValue({
      play_id: 'p1', score: 420, sun_total: 120, zombies_killed: 3,
      correct_count: 4, total_count: 5, combo_max: 4,
    });
    render(<MemoryRouter><AgvPvzGame /></MemoryRouter>);
    await act(async () => {});
    act(() => { vi.advanceTimersByTime(62000); });
    await act(async () => {});   // flush finishPvzGame
    expect(screen.getByText('🧟 草坪被攻陷了！')).toBeInTheDocument();

    // 关闭开关 → 弹窗消失，HUD 出现重新打开按钮
    fireEvent.click(screen.getByLabelText('关闭结算'));
    expect(screen.queryByText('🧟 草坪被攻陷了！')).not.toBeInTheDocument();
    expect(screen.getByLabelText('查看结算')).toBeInTheDocument();

    // 重新打开 → 弹窗恢复
    fireEvent.click(screen.getByLabelText('查看结算'));
    expect(screen.getByText('🧟 草坪被攻陷了！')).toBeInTheDocument();
    expect(screen.queryByLabelText('查看结算')).not.toBeInTheDocument();
  });
});
