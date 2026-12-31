// AGV 阳光保卫战 — canvas 粒子特效引擎（纯逻辑，与 React/DOM 解耦，便于单元测试）
// 坐标约定与 sim 一致：x/y 均为 0..1 归一化（x=0 最左），绘制时按画布宽高换算像素，
// 任何消费方都不再做轴翻转。
import type { SimState } from './agv-pvz-sim';

export type FxKind = 'dot' | 'ring' | 'text';

export interface FxParticle {
  kind: FxKind;
  x: number;          // 归一化位置
  y: number;
  vx: number;         // 归一化速度 / 秒
  vy: number;
  gravity: number;    // 归一化加速度 / 秒²
  life: number;       // 已存活 ms
  ttl: number;        // 寿命 ms
  size: number;       // 像素尺寸（dot 半径 / text 字号 / ring 最大半径）
  color: string;
  text?: string;
}

export interface BurstOptions {
  count?: number;
  colors?: string[];
  speed?: number;     // 归一化初速 / 秒
  gravity?: number;
  ttl?: number;
  size?: number;
  up?: number;        // 向上偏置（0..1，越大越朝上喷）
}

const DEFAULT_COLORS = ['#8fd46a', '#4a9e3f', '#c9e8b0'];

export class FxEngine {
  particles: FxParticle[] = [];

  /** 溅射粒子团：命中/死亡/种植/阳光收集通用 */
  burst(x: number, y: number, opts: BurstOptions = {}): void {
    const {
      count = 10,
      colors = DEFAULT_COLORS,
      speed = 0.35,
      gravity = 0.6,
      ttl = 500,
      size = 3,
      up = 0.5,
    } = opts;
    for (let i = 0; i < count; i += 1) {
      const angle = Math.random() * Math.PI * 2;
      const v = speed * (0.4 + Math.random() * 0.6);
      this.particles.push({
        kind: 'dot',
        x, y,
        vx: Math.cos(angle) * v,
        vy: Math.sin(angle) * v - speed * up,
        gravity,
        life: 0,
        ttl: ttl * (0.7 + Math.random() * 0.6),
        size: size * (0.6 + Math.random() * 0.8),
        color: colors[i % colors.length],
      });
    }
  }

  /** 扩散光环：豌豆命中/开火枪口闪 */
  ring(x: number, y: number, color: string, maxR = 14): void {
    this.particles.push({ kind: 'ring', x, y, vx: 0, vy: 0, gravity: 0, life: 0, ttl: 300, size: maxR, color });
  }

  /** 飘字：伤害数字 / +100 击杀分 */
  text(x: number, y: number, text: string, color: string): void {
    this.particles.push({ kind: 'text', x, y, vx: 0, vy: -0.12, gravity: 0, life: 0, ttl: 800, size: 13, color, text });
  }

  clear(): void {
    this.particles = [];
  }

  /** 推进 dt 毫秒：位移 + 重力 + 寿命淘汰 */
  step(dt: number): void {
    const sec = dt / 1000;
    this.particles = this.particles.filter(p => {
      p.life += dt;
      if (p.life >= p.ttl) return false;
      p.vy += p.gravity * sec;
      p.x += p.vx * sec;
      p.y += p.vy * sec;
      return true;
    });
  }

  /** 绘制到 2d 上下文（w/h 为画布像素尺寸） */
  draw(ctx: CanvasRenderingContext2D, w: number, h: number): void {
    ctx.clearRect(0, 0, w, h);
    for (const p of this.particles) {
      const t = p.life / p.ttl;
      const alpha = 1 - t;
      const px = p.x * w;
      const py = p.y * h;
      ctx.globalAlpha = alpha;
      if (p.kind === 'dot') {
        ctx.fillStyle = p.color;
        ctx.beginPath();
        ctx.arc(px, py, p.size * (1 - t * 0.5), 0, Math.PI * 2);
        ctx.fill();
      } else if (p.kind === 'ring') {
        ctx.strokeStyle = p.color;
        ctx.lineWidth = 2 * alpha + 0.5;
        ctx.beginPath();
        ctx.arc(px, py, p.size * t + 2, 0, Math.PI * 2);
        ctx.stroke();
      } else {
        ctx.font = `800 ${p.size}px system-ui, sans-serif`;
        ctx.textAlign = 'center';
        ctx.lineWidth = 3;
        ctx.strokeStyle = 'rgba(30, 30, 30, 0.55)';
        ctx.strokeText(p.text ?? '', px, py);
        ctx.fillStyle = p.color;
        ctx.fillText(p.text ?? '', px, py);
      }
    }
    ctx.globalAlpha = 1;
  }
}

// ============ 帧差分事件（DOM / Pixi 两条渲染路径共用） ============

export type FxEvent =
  | { type: 'hit'; row: number; x: number; dmg: number }
  | { type: 'kill'; row: number; x: number }
  | { type: 'plantDie'; row: number; col: number }
  | { type: 'plant'; row: number; col: number }
  | { type: 'fire'; row: number; col: number }
  | { type: 'sun'; row: number; col: number; kind: 'collected' | 'lost' };

/** 对比前后两帧 sim，产出特效事件；重开新局返回空（调用方负责清场） */
export function diffSim(prev: SimState, sim: SimState): FxEvent[] {
  if (sim.nextId < prev.nextId || (prev.over && !sim.over)) return [];
  const events: FxEvent[] = [];
  for (const z of prev.zombies) {
    const cur = sim.zombies.find(c => c.id === z.id);
    if (!cur) events.push({ type: 'kill', row: z.row, x: z.x });
    else if (cur.hp < z.hp) events.push({ type: 'hit', row: z.row, x: cur.x, dmg: z.hp - cur.hp });
  }
  for (const p of prev.plants) {
    const cur = sim.plants.find(c => c.id === p.id);
    if (!cur) events.push({ type: 'plantDie', row: p.row, col: p.col });
    else if (p.type === 'peashooter' && cur.lastFireAt !== p.lastFireAt) events.push({ type: 'fire', row: p.row, col: p.col });
  }
  for (const p of sim.plants) {
    if (!prev.plants.some(c => c.id === p.id)) events.push({ type: 'plant', row: p.row, col: p.col });
  }
  for (const s of prev.suns) {
    const cur = sim.suns.find(c => c.id === s.id);
    if (!cur || s.state !== 'idle') continue;
    if (cur.state === 'collected' || cur.state === 'lost') events.push({ type: 'sun', row: s.row, col: s.col, kind: cur.state });
  }
  return events;
}