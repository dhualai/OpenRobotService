// AGV 阳光保卫战 — canvas 粒子引擎单测（纯逻辑，不依赖 DOM canvas）
import { describe, expect, it, vi } from 'vitest';
import { FxEngine } from '../agv-pvz-fx';

/** 最小 2d 上下文替身：记录调用即可 */
function fakeCtx() {
  return {
    clearRect: vi.fn(),
    beginPath: vi.fn(),
    arc: vi.fn(),
    fill: vi.fn(),
    stroke: vi.fn(),
    fillText: vi.fn(),
    strokeText: vi.fn(),
    globalAlpha: 1,
    fillStyle: '',
    strokeStyle: '',
    lineWidth: 1,
    font: '',
    textAlign: '',
  };
}

describe('FxEngine 粒子引擎', () => {
  it('burst 按数量生成溅射粒子', () => {
    const fx = new FxEngine();
    fx.burst(0.5, 0.5, { count: 12 });
    expect(fx.particles.length).toBe(12);
    expect(fx.particles.every(p => p.kind === 'dot')).toBe(true);
  });

  it('step 推进位移并在寿命到期后淘汰粒子', () => {
    const fx = new FxEngine();
    fx.burst(0.5, 0.5, { count: 5, ttl: 400, gravity: 0 });
    fx.step(100);
    expect(fx.particles.length).toBe(5);
    expect(fx.particles.some(p => p.x !== 0.5 || p.y !== 0.5)).toBe(true);
    fx.step(2000);
    expect(fx.particles.length).toBe(0);
  });

  it('飘字向上漂移且带文本', () => {
    const fx = new FxEngine();
    fx.text(0.6, 0.4, '-30', '#fff');
    const before = fx.particles[0].y;
    fx.step(200);
    expect(fx.particles[0].y).toBeLessThan(before);
    expect(fx.particles[0].text).toBe('-30');
  });

  it('draw 按归一化坐标换算像素绘制（x=0 最左约定）', () => {
    const fx = new FxEngine();
    fx.burst(0, 0.5, { count: 1 });
    fx.text(1, 0.5, '+100', '#f6c445');
    const ctx = fakeCtx();
    fx.draw(ctx as unknown as CanvasRenderingContext2D, 200, 80);
    expect(ctx.clearRect).toHaveBeenCalledWith(0, 0, 200, 80);
    // x=0 的粒子画在最左 0px，x=1 的飘字画在最右 200px
    expect(ctx.arc).toHaveBeenCalledWith(0, 40, expect.any(Number), 0, Math.PI * 2);
    expect(ctx.fillText).toHaveBeenCalledWith('+100', 200, 40);
  });

  it('clear 清空全部粒子（重开新局用）', () => {
    const fx = new FxEngine();
    fx.burst(0.5, 0.5);
    fx.ring(0.5, 0.5, '#fff');
    fx.text(0.5, 0.5, '+100', '#fff');
    fx.clear();
    expect(fx.particles.length).toBe(0);
  });
});