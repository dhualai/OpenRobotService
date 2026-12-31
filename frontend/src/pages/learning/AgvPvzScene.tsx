// AGV 阳光保卫战 — 草坪场景渲染器（方案 C）
// 优先 PixiJS（WebGL）渲染：实体/粒子/震屏全部走 GPU 合成；
// 无 WebGL 的环境（jsdom 测试、老旧浏览器）自动回退 DOM + canvas 粒子层。
// 两条路径共用同一份 sim 数据与交互回调；坐标约定与 sim 一致：x=0 最左、x=1 最右。
import { useCallback, useEffect, useRef, useState, type ReactElement, type RefObject } from 'react';
import { renderToStaticMarkup } from 'react-dom/server';
import type { Application, Container, Graphics, Sprite, Text as PixiText, Ticker } from 'pixi.js';
import {
  COLS,
  PLANT_HP,
  ROWS,
  SUN_LIFETIME,
  type Plant,
  type PlantType,
  type SimState,
  type SunDrop,
  type Zombie,
} from './agv-pvz-sim';
import { FxEngine, diffSim, type FxEvent } from './agv-pvz-fx';
import { HouseArt, PeashooterArt, SunArt, SunflowerArt, ZombieArt } from './agv-pvz-art';

/** DOM 回退路径：事件 → FxEngine 粒子 */
function emitToEngines(engines: FxEngine[], events: FxEvent[]): void {
  const center = (col: number) => (col + 0.5) / COLS;
  for (const e of events) {
    const fx = engines[e.row];
    if (e.type === 'hit') {
      fx.burst(e.x, 0.45, { count: 8, speed: 0.3, ttl: 400, size: 2.5 });
      fx.ring(e.x, 0.45, '#eaf6e6', 12);
      fx.text(e.x, 0.25, `-${e.dmg}`, '#ffffff');
    } else if (e.type === 'kill') {
      fx.burst(e.x, 0.5, { count: 16, colors: ['#9fbf8a', '#6b7f4f', '#c9c9c9'], speed: 0.45, ttl: 650, size: 3.5 });
      fx.text(e.x, 0.3, '+100', '#f6c445');
    } else if (e.type === 'plantDie') {
      fx.burst(center(e.col), 0.5, { count: 12, colors: ['#4a9e3f', '#8fd46a', '#7a6a55'], speed: 0.4, ttl: 550 });
    } else if (e.type === 'plant') {
      fx.burst(center(e.col), 0.75, { count: 10, colors: ['#8a5a2b', '#a9743c', '#655644'], speed: 0.3, ttl: 450, up: 0.8 });
    } else if (e.type === 'fire') {
      fx.ring((e.col + 0.8) / COLS, 0.42, '#8fd46a', 8);
    } else if (e.kind === 'collected') {
      fx.burst(center(e.col), 0.5, { count: 14, colors: ['#f6c445', '#ffd766', '#fff3c9'], speed: 0.4, ttl: 600, gravity: 0.1, up: 0.7 });
    } else {
      fx.burst(center(e.col), 0.5, { count: 8, colors: ['#9aa0a6', '#c9c9c9'], speed: 0.25, ttl: 450 });
    }
  }
}

// ============ DOM 回退渲染（与原实现一致） ============

function FxCanvas({ engine }: { engine: FxEngine }) {
  const ref = useRef<HTMLCanvasElement>(null);
  useEffect(() => {
    const canvas = ref.current;
    if (!canvas) return;
    const ctx = canvas.getContext('2d');
    if (!ctx) return;
    let raf = 0;
    let last = performance.now();
    const loop = (t: number) => {
      const dt = Math.min(50, t - last);
      last = t;
      const w = canvas.clientWidth;
      const h = canvas.clientHeight;
      if (canvas.width !== w || canvas.height !== h) {
        canvas.width = w;
        canvas.height = h;
      }
      engine.step(dt);
      engine.draw(ctx, w, h);
      raf = requestAnimationFrame(loop);
    };
    raf = requestAnimationFrame(loop);
    return () => cancelAnimationFrame(raf);
  }, [engine]);
  return <canvas ref={ref} className="pvz-fx" aria-hidden="true" />;
}

function PlantView({ plant, firing }: { plant: Plant; firing: boolean }) {
  if (plant.type === 'sunflower') {
    return (
      <div className="pvz-plant pvz-plant--sunflower" aria-label="向日葵">
        <SunflowerArt />
        <div className="pvz-plant__hp"><i style={{ width: `${(plant.hp / PLANT_HP.sunflower) * 100}%` }} /></div>
      </div>
    );
  }
  return (
    <div className={`pvz-plant pvz-plant--peashooter ${firing ? 'is-firing' : ''}`} aria-label="豌豆射手">
      <PeashooterArt />
      <div className="pvz-plant__hp"><i style={{ width: `${(plant.hp / PLANT_HP.peashooter) * 100}%` }} /></div>
    </div>
  );
}

function SunView({ sun, onClick }: { sun: SunDrop; onClick: () => void }) {
  return (
    <button type="button" className={`pvz-sun pvz-sun--${sun.state}`} onClick={onClick} aria-label="采集阳光">
      <SunArt />
    </button>
  );
}

function ZombieView({ zombie, hit }: { zombie: Zombie; hit: boolean }) {
  return (
    <div
      className={`pvz-zombie ${zombie.eating ? 'is-eating' : ''} ${hit ? 'is-hit' : ''}`}
      style={{ left: `${zombie.x * 100}%` }}
      aria-label="僵尸"
    >
      <ZombieArt />
      <div className="pvz-zombie__hp"><i style={{ width: `${(zombie.hp / zombie.maxHp) * 100}%` }} /></div>
    </div>
  );
}

// ============ Pixi 渲染器 ============

type PixiModule = typeof import('pixi.js');

interface PixiHandle {
  sync(sim: SimState, selected: PlantType | null): void;
  emit(events: FxEvent[]): void;
  clearFx(): void;
  destroy(): void;
}

// 与 DOM 版一致的布局常量
const SKY_H = 64;
const PAD_X = 12;
const PAD_TOP = 10;
const PAD_BOTTOM = 16;
const GAP = 8;
const ROW_H = 74;
const CELL_GAP = 6;

function geometry(w: number, h: number) {
  const lawnH = PAD_TOP + ROWS * ROW_H + (ROWS - 1) * GAP + PAD_BOTTOM;
  const lawnTop = SKY_H + Math.max(0, (h - SKY_H - lawnH) / 2);
  const rw = w - PAD_X * 2;
  const cellW = (rw - (COLS - 1) * CELL_GAP) / COLS;
  return {
    rw, cellW, lawnTop,
    rowTop: (r: number) => lawnTop + PAD_TOP + r * (ROW_H + GAP),
    rowCY: (r: number) => lawnTop + PAD_TOP + r * (ROW_H + GAP) + ROW_H / 2,
    centerX: (c: number) => PAD_X + c * (cellW + CELL_GAP) + cellW / 2,
    zx: (x: number) => PAD_X + x * rw,
  };
}

/** SVG 美术 → Pixi 纹理：自行光栅化到 canvas 再交给 Pixi。
 *  不走 Pixi 内置 SVG 加载器（data URL 缺 xmlns 时解码失败 → 空纹理 →
 *  Sprite 不可见且命中区为零）；注入宽高避免 Image 默认尺寸，2x 保清晰。 */
async function svgTexture(PIXI: PixiModule, node: ReactElement, w: number, h: number) {
  // 独立图像解码走 XML 解析：必须带 xmlns（HTML 内嵌时解析器会自动补，data URL 不会）
  const markup = renderToStaticMarkup(node).replace(
    '<svg ',
    `<svg xmlns="http://www.w3.org/2000/svg" width="${w * 2}" height="${h * 2}" `,
  );
  const img = new Image();
  img.src = `data:image/svg+xml;charset=utf-8,${encodeURIComponent(markup)}`;
  await img.decode();
  const canvas = document.createElement('canvas');
  canvas.width = w * 2;
  canvas.height = h * 2;
  const ctx = canvas.getContext('2d');
  if (!ctx) throw new Error('2d context unavailable');
  ctx.drawImage(img, 0, 0, canvas.width, canvas.height);
  return PIXI.Texture.from(canvas);
}

// 纹理为 2x 分辨率，显示尺寸用显式 scale 控制（ticker 动画在此基础上乘算，不覆盖）
const PLANT_SCALE = 36 / 80;    // 36×43 显示
const SUN_SCALE = 40 / 96;      // 40×40 显示
const HOUSE_SCALE = 46 / 96;    // 46×42 显示

interface PixiParticle {
  obj: Graphics | PixiText;
  kind: 'dot' | 'ring' | 'text';
  x: number; y: number; vx: number; vy: number; g: number;
  life: number; ttl: number; size: number; color: number;
}

async function createPixiScene(
  PIXI: PixiModule,
  mount: HTMLDivElement,
  simRef: RefObject<SimState>,
  selectedRef: RefObject<PlantType | null>,
  cbRef: RefObject<{ onPlantAt: (r: number, c: number) => void; onCollectSun: (id: number) => void }>,
): Promise<PixiHandle> {
  const w = mount.clientWidth || 320;
  const h = mount.clientHeight || 300;
  const app = new PIXI.Application();
  try {
    return await buildPixiScene(PIXI, app, mount, simRef, selectedRef, cbRef, w, h);
  } catch (err) {
    // 中途失败（如纹理光栅化）：销毁已创建的 renderer 并摘除 canvas，避免残留；
    // init 未完成时 renderer 不存在，destroy 自身会抛错，需保护性吞掉
    try {
      app.destroy(true, { children: true });
    } catch { /* renderer 未就绪，无资源可清理 */ }
    throw err;
  }
}

async function buildPixiScene(
  PIXI: PixiModule,
  app: Application,
  mount: HTMLDivElement,
  simRef: RefObject<SimState>,
  selectedRef: RefObject<PlantType | null>,
  cbRef: RefObject<{ onPlantAt: (r: number, c: number) => void; onCollectSun: (id: number) => void }>,
  w: number,
  h: number,
): Promise<PixiHandle> {
  await app.init({
    width: w, height: h,
    backgroundAlpha: 0,
    antialias: true,
    resolution: Math.min(2, window.devicePixelRatio || 1),
    autoDensity: true,
    preference: 'webgl',
  });
  app.canvas.style.position = 'absolute';
  app.canvas.style.inset = '0';
  app.canvas.style.width = '100%';
  app.canvas.style.height = '100%';
  mount.appendChild(app.canvas);

  const world = new PIXI.Container();
  app.stage.addChild(world);
  let geo = geometry(w, h);

  // 纹理先光栅化就绪，再建 Sprite（避免空纹理窗口期）
  const [texSunflower, texPeashooter, texSun, texHouse] = await Promise.all([
    svgTexture(PIXI, <SunflowerArt />, 40, 48),
    svgTexture(PIXI, <PeashooterArt />, 40, 48),
    svgTexture(PIXI, <SunArt />, 48, 48),
    svgTexture(PIXI, <HouseArt />, 48, 44),
  ]);

  // ---- 静态层：太阳光晕 / 流云 / 小屋 / 草坪行 / 格子 ----
  const sky = new PIXI.Graphics();
  world.addChild(sky);
  const clouds: Container[] = [];
  for (let i = 0; i < 2; i += 1) {
    const cloud = new PIXI.Container();
    const g = new PIXI.Graphics();
    g.ellipse(0, 0, 42, 11).fill({ color: 0xffffff, alpha: 0.8 });
    g.ellipse(22, -8, 24, 9).fill({ color: 0xffffff, alpha: 0.8 });
    g.ellipse(-24, -5, 20, 8).fill({ color: 0xffffff, alpha: 0.7 });
    cloud.addChild(g);
    cloud.scale.set(i === 0 ? 1 : 0.7);
    cloud.y = i === 0 ? 16 : 40;
    world.addChild(cloud);
    clouds.push(cloud);
  }
  const house = new PIXI.Sprite(texHouse);
  house.scale.set(HOUSE_SCALE, 42 / 88);
  world.addChild(house);
  const rowBgs: Graphics[] = [];
  const cells: Graphics[][] = [];
  for (let r = 0; r < ROWS; r += 1) {
    const bg = new PIXI.Graphics();
    world.addChild(bg);
    rowBgs.push(bg);
    cells.push([]);
    for (let c = 0; c < COLS; c += 1) {
      const cell = new PIXI.Graphics();
      cell.eventMode = 'static';
      cell.cursor = 'pointer';
      cell.on('pointertap', () => cbRef.current?.onPlantAt(r, c));
      world.addChild(cell);
      cells[r].push(cell);
    }
  }

  // ---- 实体容器 ----
  interface PlantNode { root: Container; sprite: Sprite; hp: Graphics; type: PlantType }
  interface ZombieNode { root: Container; legL: Graphics; legR: Graphics; jaw: Graphics; hp: Graphics; baseY: number; punch: number; eating: boolean }
  interface SunNode { sprite: Sprite; state: SunDrop['state']; bornAt: number; anim: '' | 'fly' | 'lost'; t: number }
  const plants = new Map<number, PlantNode>();
  const zombies = new Map<number, ZombieNode>();
  const peas = new Map<number, Graphics>();
  const suns = new Map<number, SunNode>();
  const particles: PixiParticle[] = [];
  let shake = 0;
  let clock = 0;

  function drawHp(g: Graphics, ratio: number, color: number) {
    g.clear();
    g.roundRect(-15, 0, 30, 4, 2).fill(0xd8d8d8);
    g.roundRect(-15, 0, Math.max(0, 30 * ratio), 4, 2).fill(color);
  }

  function makeZombie(z: Zombie): ZombieNode {
    const root = new PIXI.Container();
    const legL = new PIXI.Graphics();
    legL.rect(-2.2, 0, 4.5, 13).fill(0x5b6470);
    legL.ellipse(-1, 13, 4, 2).fill(0x3c434d);
    legL.position.set(-2.75, 8);
    const legR = new PIXI.Graphics();
    legR.rect(-2.2, 0, 4.5, 13).fill(0x4a525e);
    legR.ellipse(1, 13, 4, 2).fill(0x333a44);
    legR.position.set(4.25, 8);
    const body = new PIXI.Graphics();
    body.poly([-6, -4, 7, -4, 8, 10, -7, 10]).fill(0x7a6a55);
    body.rect(-6, 2, 14, 4).fill({ color: 0x655644, alpha: 0.7 });
    const arm = new PIXI.Graphics();
    arm.rect(-18, -3, 14, 4).fill(0x9fbf8a);
    arm.rect(-17, 2, 12, 4).fill(0x8cae77);
    arm.circle(-17, -1, 2.4).fill(0x9fbf8a);
    arm.circle(-16, 4, 2.4).fill(0x8cae77);
    const head = new PIXI.Graphics();
    head.circle(-1, -12, 9).fill(0x9fbf8a);
    head.poly([-8, -16, -1, -21, 6, -16, 6, -18, -1, -23, -8, -18]).fill(0x5b6470);
    head.circle(-5, -13, 2.2).fill(0xe8f1e2);
    head.circle(-5.6, -12.6, 1).fill(0x2b2b2b);
    head.circle(2, -13.5, 1.6).fill(0xe8f1e2);
    head.circle(1.6, -13.2, 0.8).fill(0x2b2b2b);
    const jaw = new PIXI.Graphics();
    jaw.poly([-8, -2, -2, 3, 5, -2, 5, 0, -2, 5, -8, 0]).fill(0x7d9c6a);
    jaw.rect(-6, -1.6, 2, 2.4).fill(0xe8f1e2);
    jaw.rect(-1, -1, 2, 2.4).fill(0xe8f1e2);
    jaw.position.set(0, -6);
    const hp = new PIXI.Graphics();
    hp.position.set(0, 26);
    root.addChild(legL, legR, body, arm, head, jaw, hp);
    world.addChild(root);
    return { root, legL, legR, jaw, hp, baseY: 0, punch: 0, eating: z.eating };
  }

  function layout() {
    geo = geometry(w, h);
    sky.clear();
    sky.circle(w * 0.88, -12, 58).fill({ color: 0xfff3c9, alpha: 0.55 });
    house.position.set(10, SKY_H - 46);
    for (let r = 0; r < ROWS; r += 1) {
      const top = geo.rowTop(r);
      rowBgs[r].clear();
      rowBgs[r].roundRect(PAD_X - 2, top - 2, geo.rw + 4, ROW_H + 4, 12)
        .fill({ color: r % 2 ? 0xd2e4c4 : 0xdcebd2, alpha: 0.6 });
      for (let c = 0; c < COLS; c += 1) {
        cells[r][c].position.set(geo.centerX(c) - geo.cellW / 2, top);
      }
    }
  }

  function sync(sim: SimState, selected: PlantType | null) {
    // 植物
    for (const [id, node] of plants) {
      if (!sim.plants.some(p => p.id === id)) { node.root.destroy({ children: true }); plants.delete(id); }
    }
    for (const p of sim.plants) {
      let node = plants.get(p.id);
      if (!node) {
        const root = new PIXI.Container();
        const sprite = new PIXI.Sprite(p.type === 'sunflower' ? texSunflower : texPeashooter);
        sprite.anchor.set(0.5, 0.92);
        sprite.scale.set(PLANT_SCALE);
        const hp = new PIXI.Graphics();
        hp.position.set(0, 5);
        root.addChild(sprite, hp);
        world.addChild(root);
        node = { root, sprite, hp, type: p.type };
        plants.set(p.id, node);
      }
      node.root.position.set(geo.centerX(p.col), geo.rowTop(p.row) + ROW_H - 6);
      drawHp(node.hp, p.hp / PLANT_HP[p.type], 0x4caf50);
    }
    // 僵尸
    for (const [id, node] of zombies) {
      if (!sim.zombies.some(z => z.id === id)) { node.root.destroy({ children: true }); zombies.delete(id); }
    }
    for (const z of sim.zombies) {
      let node = zombies.get(z.id);
      if (!node) { node = makeZombie(z); zombies.set(z.id, node); }
      node.baseY = geo.rowCY(z.row) - 6;
      node.root.position.set(geo.zx(z.x), node.baseY);
      node.eating = z.eating;
      drawHp(node.hp, z.hp / z.maxHp, 0xe34d59);
    }
    // 豌豆
    for (const [id, g] of peas) {
      if (!sim.peas.some(p => p.id === id)) { g.destroy(); peas.delete(id); }
    }
    for (const p of sim.peas) {
      let g = peas.get(p.id);
      if (!g) {
        g = new PIXI.Graphics();
        g.circle(0, 0, 5).fill(0x4a9e3f);
        g.circle(-1.5, -1.5, 2).fill(0x8fd46a);
        world.addChild(g);
        peas.set(p.id, g);
      }
      g.position.set(geo.zx(p.x), geo.rowCY(p.row) - 4);
    }
    // 阳光
    for (const [id, node] of suns) {
      if (!sim.suns.some(s => s.id === id)) { node.sprite.destroy(); suns.delete(id); }
    }
    for (const s of sim.suns) {
      let node = suns.get(s.id);
      if (!node) {
        const sprite = new PIXI.Sprite(texSun);
        sprite.anchor.set(0.5);
        sprite.scale.set(SUN_SCALE);
        sprite.eventMode = 'static';
        sprite.cursor = 'pointer';
        sprite.on('pointertap', () => cbRef.current?.onCollectSun(s.id));
        world.addChild(sprite);
        node = { sprite, state: 'idle', bornAt: s.bornAt, anim: '', t: 0 };
        suns.set(s.id, node);
      }
      if (node.state === 'idle' && s.state === 'collected') node.anim = 'fly';
      if (node.state === 'idle' && s.state === 'lost') node.anim = 'lost';
      node.state = s.state;
      if (!node.anim) node.sprite.position.set(geo.centerX(s.col), geo.rowCY(s.row));
    }
    // 格子高亮（选中种子且空格 → 可种）
    for (let r = 0; r < ROWS; r += 1) {
      for (let c = 0; c < COLS; c += 1) {
        const occupied = sim.plants.some(p => p.row === r && p.col === c);
        const plantable = !!selected && !occupied;
        const g = cells[r][c];
        g.clear();
        g.roundRect(0, 0, geo.cellW, ROW_H, 10)
          .fill({ color: plantable ? 0xf6e7a8 : 0xeef4e4, alpha: plantable ? 0.6 : 0.45 });
        if (plantable) g.roundRect(0, 0, geo.cellW, ROW_H, 10).stroke({ width: 1.5, color: 0xe6c65a });
      }
    }
  }

  // ---- 粒子 ----
  function spawnDot(x: number, y: number, color: number, size: number, speed: number, ttl: number, up: number) {
    const g = new PIXI.Graphics();
    g.circle(0, 0, size).fill(color);
    g.position.set(x, y);
    world.addChild(g);
    const angle = Math.random() * Math.PI * 2;
    const v = speed * (0.4 + Math.random() * 0.6);
    particles.push({
      obj: g, kind: 'dot', x, y,
      vx: Math.cos(angle) * v, vy: Math.sin(angle) * v - speed * up,
      g: 220, life: 0, ttl: ttl * (0.7 + Math.random() * 0.6), size, color,
    });
  }
  function spawnRing(x: number, y: number, color: number, maxR: number) {
    const g = new PIXI.Graphics();
    g.position.set(x, y);
    world.addChild(g);
    particles.push({ obj: g, kind: 'ring', x, y, vx: 0, vy: 0, g: 0, life: 0, ttl: 300, size: maxR, color });
  }
  function spawnText(x: number, y: number, text: string, color: number) {
    const t = new PIXI.Text({
      text,
      style: { fontFamily: 'system-ui', fontSize: 13, fontWeight: '800', fill: color, stroke: { color: 0x1e1e1e, width: 3 } },
    });
    t.anchor.set(0.5);
    t.position.set(x, y);
    world.addChild(t);
    particles.push({ obj: t, kind: 'text', x, y, vx: 0, vy: -55, g: 0, life: 0, ttl: 800, size: 13, color });
  }
  function burst(x: number, y: number, count: number, colors: number[], speed: number, ttl: number, size: number, up = 0.5) {
    for (let i = 0; i < count; i += 1) spawnDot(x, y, colors[i % colors.length], size * (0.6 + Math.random() * 0.8), speed, ttl, up);
  }

  function emit(events: FxEvent[]) {
    for (const e of events) {
      const cy = geo.rowCY(e.row);
      if (e.type === 'hit') {
        const x = geo.zx(e.x);
        burst(x, cy - 4, 8, [0x8fd46a, 0x4a9e3f, 0xc9e8b0], 110, 400, 2.5);
        spawnRing(x, cy - 4, 0xeaf6e6, 12);
        spawnText(x, cy - 18, `-${e.dmg}`, 0xffffff);
      } else if (e.type === 'kill') {
        const x = geo.zx(e.x);
        burst(x, cy, 16, [0x9fbf8a, 0x6b7f4f, 0xc9c9c9], 160, 650, 3.5);
        spawnText(x, cy - 24, '+100', 0xf6c445);
        shake = 320;
      } else if (e.type === 'plantDie') {
        burst(geo.centerX(e.col), cy, 12, [0x4a9e3f, 0x8fd46a, 0x7a6a55], 140, 550, 3);
        shake = 320;
      } else if (e.type === 'plant') {
        burst(geo.centerX(e.col), geo.rowTop(e.row) + ROW_H - 12, 10, [0x8a5a2b, 0xa9743c, 0x655644], 110, 450, 2.5, 0.8);
      } else if (e.type === 'fire') {
        spawnRing(geo.zx((e.col + 0.8) / COLS), cy - 8, 0x8fd46a, 8);
      } else if (e.kind === 'collected') {
        burst(geo.centerX(e.col), cy, 14, [0xf6c445, 0xffd766, 0xfff3c9], 140, 600, 3, 0.7);
      } else {
        burst(geo.centerX(e.col), cy, 8, [0x9aa0a6, 0xc9c9c9], 90, 450, 2.5);
      }
    }
  }

  function clearFx() {
    for (const p of particles) p.obj.destroy();
    particles.length = 0;
  }

  // ---- 主循环：idle 动画 / 粒子 / 震屏 ----
  const tick = (ticker: Ticker) => {
    const dt = Math.min(50, ticker.deltaMS);
    clock += dt;
    const sim = simRef.current;
    clouds[0].x = ((clock * 0.012) % (w + 220)) - 110;
    clouds[1].x = ((clock * 0.008 + 300) % (w + 220)) - 110;
    for (const [id, node] of plants) {
      if (node.type === 'sunflower') node.sprite.rotation = Math.sin(clock / 380 + id) * 0.07;
      const p = sim?.plants.find(pp => pp.id === id);
      const firing = p && Date.now() - p.lastFireAt < 250;
      node.sprite.scale.set(PLANT_SCALE * (firing ? 1.06 : 1));
    }
    for (const [id, node] of zombies) {
      const phase = clock / 87 + id;
      node.legL.rotation = Math.sin(phase) * 0.24;
      node.legR.rotation = -Math.sin(phase) * 0.24;
      node.root.rotation = Math.sin(phase) * 0.05;
      node.root.y = node.baseY + (node.eating ? 0 : Math.abs(Math.sin(phase)) * -2);
      node.jaw.y = -6 + (node.eating && Math.sin(clock / 64) > 0 ? 2.4 : 0);
      node.punch = Math.max(0, node.punch - dt / 180);
      node.root.scale.set(1 + node.punch * 0.12);
    }
    for (const node of suns.values()) {
      if (node.anim === 'fly') {
        node.t += dt;
        node.sprite.y -= dt * 0.14;
        node.sprite.alpha = Math.max(0, 1 - node.t / 650);
        node.sprite.scale.set(SUN_SCALE * (1 + node.t / 650));
      } else if (node.anim === 'lost') {
        node.t += dt;
        node.sprite.scale.set(SUN_SCALE * Math.max(0.1, 1 - node.t / 600));
        node.sprite.rotation += dt * 0.01;
        node.sprite.alpha = Math.max(0, 1 - node.t / 600);
      } else {
        const left = SUN_LIFETIME - (Date.now() - node.bornAt);
        const pulse = left < 3000 ? Math.sin(clock / 90) * 0.12 : Math.sin(clock / 300) * 0.06;
        node.sprite.scale.set(SUN_SCALE * (1 + pulse));
        node.sprite.alpha = left < 3000 ? 0.6 + Math.abs(Math.sin(clock / 90)) * 0.4 : 1;
      }
    }
    for (let i = particles.length - 1; i >= 0; i -= 1) {
      const p = particles[i];
      p.life += dt;
      if (p.life >= p.ttl) { p.obj.destroy(); particles.splice(i, 1); continue; }
      const sec = dt / 1000;
      p.vy += p.g * sec;
      p.x += p.vx * sec;
      p.y += p.vy * sec;
      p.obj.position.set(p.x, p.y);
      const t = p.life / p.ttl;
      p.obj.alpha = 1 - t;
      if (p.kind === 'dot') p.obj.scale.set(1 - t * 0.5);
      if (p.kind === 'ring') {
        const g = p.obj as Graphics;
        g.clear();
        g.circle(0, 0, p.size * t + 2).stroke({ width: 2 * (1 - t) + 0.5, color: p.color });
      }
    }
    if (shake > 0) {
      shake -= dt;
      const amp = 5 * (shake / 320);
      world.position.set((Math.random() - 0.5) * 2 * amp, (Math.random() - 0.5) * 2 * amp);
    } else {
      world.position.set(0, 0);
    }
  };
  app.ticker.add(tick);

  // 受击闪白：hit 事件时给僵尸一个缩放 punch
  const emitWithPunch = (events: FxEvent[]) => {
    for (const e of events) {
      if (e.type === 'hit') {
        const sim = simRef.current;
        const z = sim?.zombies.find(zz => zz.row === e.row && Math.abs(zz.x - e.x) < 0.001);
        const node = z ? zombies.get(z.id) : undefined;
        if (node) node.punch = 1;
      }
    }
    emit(events);
  };

  const ro = new ResizeObserver(() => {
    const nw = mount.clientWidth;
    const nh = mount.clientHeight;
    if (!nw || !nh || (nw === w && nh === h)) return;
    w = nw; h = nh;
    app.renderer.resize(w, h);
    layout();
    if (simRef.current) sync(simRef.current, selectedRef.current);
  });
  ro.observe(mount);

  layout();

  return {
    sync,
    emit: emitWithPunch,
    clearFx,
    destroy() {
      ro.disconnect();
      clearFx();
      app.destroy(true, { children: true });
    },
  };
}

// ============ 场景组件 ============

interface SceneProps {
  sim: SimState;
  selected: PlantType | null;
  onPlantAt: (row: number, col: number) => void;
  onCollectSun: (sunId: number) => void;
}

export default function AgvPvzScene({ sim, selected, onPlantAt, onCollectSun }: SceneProps) {
  const mountRef = useRef<HTMLDivElement>(null);
  const [pixiReady, setPixiReady] = useState(false);
  const pixiRef = useRef<PixiHandle | null>(null);
  const enginesRef = useRef<FxEngine[] | null>(null);
  if (!enginesRef.current) enginesRef.current = [new FxEngine(), new FxEngine()];
  const prevSimRef = useRef<SimState | null>(null);
  const [shaking, setShaking] = useState(false);
  const shakeTimerRef = useRef<number | null>(null);
  const simRef = useRef(sim);
  simRef.current = sim;
  const selectedRef = useRef(selected);
  selectedRef.current = selected;
  const cbRef = useRef({ onPlantAt, onCollectSun });
  cbRef.current = { onPlantAt, onCollectSun };

  const triggerShake = useCallback(() => {
    if (shakeTimerRef.current) window.clearTimeout(shakeTimerRef.current);
    setShaking(true);
    shakeTimerRef.current = window.setTimeout(() => setShaking(false), 320);
  }, []);

  useEffect(() => () => {
    if (shakeTimerRef.current) window.clearTimeout(shakeTimerRef.current);
  }, []);

  // Pixi 初始化：动态 import 代码分割；无 WebGL 时保持 DOM 回退
  useEffect(() => {
    let cancelled = false;
    let handle: PixiHandle | null = null;
    void (async () => {
      try {
        const PIXI = await import('pixi.js');
        if (cancelled || !mountRef.current) return;
        handle = await createPixiScene(PIXI, mountRef.current, simRef, selectedRef, cbRef);
        if (cancelled) { handle.destroy(); return; }
        pixiRef.current = handle;
        handle.sync(simRef.current, selectedRef.current);
        setPixiReady(true);
      } catch (err) {
        // WebGL 不可用 / 初始化失败 → DOM 回退路径继续服务（留警告便于排查；测试环境静默）
        if (import.meta.env.MODE !== 'test') {
          console.warn('[pvz] Pixi 初始化失败，回退 DOM 渲染:', err instanceof Error ? `${err.name}: ${err.message}\n${err.stack ?? ''}` : err);
        }
      }
    })();
    return () => {
      cancelled = true;
      handle?.destroy();
      pixiRef.current = null;
    };
  }, []);

  // 帧差分 → 特效事件，按当前渲染路径分发
  useEffect(() => {
    const prev = prevSimRef.current;
    prevSimRef.current = sim;
    if (!prev) return;
    const engines = enginesRef.current!;
    if (sim.nextId < prev.nextId || (prev.over && !sim.over)) {
      engines.forEach(engine => engine.clear());
      pixiRef.current?.clearFx();
      return;
    }
    const events = diffSim(prev, sim);
    if (pixiRef.current) pixiRef.current.emit(events);
    else {
      emitToEngines(engines, events);
      if (events.some(e => e.type === 'kill' || e.type === 'plantDie')) triggerShake();
    }
  }, [sim, triggerShake]);

  useEffect(() => {
    pixiRef.current?.sync(sim, selected);
  }, [sim, selected, pixiReady]);

  return (
    <section className="pvz-scene">
      <div ref={mountRef} className="pvz-scene__pixi" style={{ visibility: pixiReady ? 'visible' : 'hidden' }} />
      {!pixiReady && (
        <>
          <div className="pvz-sky"><span className="pvz-house"><HouseArt /></span></div>
          <div className={`pvz-lawn ${shaking ? 'is-shaking' : ''}`}>
            {Array.from({ length: ROWS }, (_, row) => (
              <div className="pvz-row" key={row}>
                {Array.from({ length: COLS }, (_, col) => {
                  const plant = sim.plants.find(p => p.row === row && p.col === col);
                  return (
                    <div
                      key={col}
                      role="button"
                      aria-label={`草地 第${row + 1}行 第${col + 1}格`}
                      className={`pvz-cell ${selected && !plant ? 'is-plantable' : ''}`}
                      onClick={() => onPlantAt(row, col)}
                    >
                      {plant && <PlantView plant={plant} firing={Date.now() - plant.lastFireAt < 400} />}
                      {sim.suns.filter(sun => sun.row === row && sun.col === col).map(sun => (
                        <SunView key={sun.id} sun={sun} onClick={() => onCollectSun(sun.id)} />
                      ))}
                    </div>
                  );
                })}
                {sim.zombies.filter(z => z.row === row).map(zombie => (
                  <ZombieView key={zombie.id} zombie={zombie} hit={Date.now() - zombie.lastHitAt < 300} />
                ))}
                {sim.peas.filter(pea => pea.row === row).map(pea => (
                  <span key={pea.id} className="pvz-pea" style={{ left: `${pea.x * 100}%` }} aria-hidden="true" />
                ))}
                <FxCanvas engine={enginesRef.current![row]} />
              </div>
            ))}
          </div>
        </>
      )}
    </section>
  );
}