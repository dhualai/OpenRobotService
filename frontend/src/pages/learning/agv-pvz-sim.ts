// AGV 阳光保卫战 — 游戏模拟核心（纯逻辑，与 React 解耦，便于单元测试）

// ============ 数值配置 ============
export const ROWS = 2;
export const COLS = 6;
export const SUNFLOWER_COST = 50;       // 向日葵阳光价
export const PEASHOOTER_COST = 100;     // 豌豆射手阳光价
export const SUN_INTERVAL = 8000;       // 每株向日葵产阳光间隔 ms
export const SUN_LIFETIME = 12000;      // 阳光可拾取时长 ms
export const PLANT_HP = { sunflower: 60, peashooter: 80 } as const;
export const PEAS_DAMAGE = 30;
export const FIRE_INTERVAL = 2500;      // 射手开火间隔 ms
export const BITE_INTERVAL = 2000;      // 僵尸啃咬间隔 ms
export const BITE_DAMAGE = 10;
export const BITE_RANGE = 0.09;         // 僵尸与植物中心的接触距离（碰到即停下啃咬）
export const TICK_MS = 200;
export const ZOMBIE_SPEED = 0.03;       // 每秒前进（1 = 全程，约 33s 走完）
export const ZOMBIE_BASE_HP = 100;
export const ZOMBIE_HP_PER_WAVE = 20;
export const FIRST_WAVE_AFTER = 10000;  // 第一波开始前缓冲 ms
export const WAVE_INTERVAL = 20000;
export const TOTAL_WAVES = 8;           // 总波数：撑过全部波次并清场即通关
export const PEA_SPEED = 0.8;           // 豌豆每秒飞行（1 = 全程）
export const PEA_HIT_RANGE = 0.03;      // 豌豆命中判定半径

export type PlantType = 'sunflower' | 'peashooter';

export interface Plant {
  id: number;
  type: PlantType;
  row: number;
  col: number;
  hp: number;
  nextSunAt: number;   // 向日葵下次产阳光
  nextFireAt: number;  // 射手下次开火
  lastFireAt: number;  // 射手最近开火（开火闪光）
}

export interface Zombie {
  id: number;
  row: number;
  hp: number;
  maxHp: number;
  x: number;           // 0 = 最左（基地），1 = 最右（出生）
  lastBiteAt: number;
  lastHitAt: number;   // 最近被豌豆命中（受击闪白特效）
  eating: boolean;
}

export interface SunDrop {
  id: number;
  row: number;
  col: number;
  bornAt: number;
  state: 'idle' | 'pending' | 'collected' | 'lost';
}

export interface Pea {
  id: number;
  row: number;
  x: number;           // 与僵尸同坐标系，向右飞行
}

export interface SimState {
  sunCount: number;
  kills: number;
  wave: number;
  nextWaveAt: number;
  nextId: number;
  plants: Plant[];
  zombies: Zombie[];
  suns: SunDrop[];
  peas: Pea[];
  over: boolean;
  won: boolean;        // 通关：最后一波僵尸全部被消灭
}

export function initialSim(initialSun: number): SimState {
  const now = Date.now();
  return {
    sunCount: initialSun,
    kills: 0,
    wave: 0,
    nextWaveAt: now + FIRST_WAVE_AFTER,
    nextId: 3,
    plants: [
      { id: 1, type: 'sunflower', row: 0, col: 0, hp: PLANT_HP.sunflower, nextSunAt: now + SUN_INTERVAL, nextFireAt: 0, lastFireAt: 0 },
      { id: 2, type: 'sunflower', row: 1, col: 0, hp: PLANT_HP.sunflower, nextSunAt: now + SUN_INTERVAL, nextFireAt: 0, lastFireAt: 0 },
    ],
    zombies: [],
    suns: [],
    peas: [],
    over: false,
    won: false,
  };
}

/** 推进一步模拟（纯函数，供 200ms 定时器调用） */
export function stepSim(prev: SimState, now: number): SimState {
  if (prev.over) return prev;
  let nextId = prev.nextId;

  // 阳光生命周期：超过可拾取时长自动消失
  const suns = prev.suns.filter(sun => sun.state === 'idle' && now - sun.bornAt < SUN_LIFETIME);

  // 波次：定时生成僵尸，后期每波 2 只、最终波 3 只；共 TOTAL_WAVES 波
  let { wave, nextWaveAt } = prev;
  let zombies = prev.zombies.map(zombie => ({ ...zombie }));
  if (wave < TOTAL_WAVES && now >= nextWaveAt) {
    wave += 1;
    const count = wave === TOTAL_WAVES ? 3 : wave >= 5 ? 2 : 1;
    for (let i = 0; i < count; i += 1) {
      const hp = ZOMBIE_BASE_HP + (wave - 1) * ZOMBIE_HP_PER_WAVE;
      zombies.push({ id: nextId++, row: Math.random() < 0.5 ? 0 : 1, hp, maxHp: hp, x: 1.03, lastBiteAt: 0, lastHitAt: 0, eating: false });
    }
    nextWaveAt = now + Math.max(12000, WAVE_INTERVAL - wave * 1200);
  }

  // 植物行动：向日葵产阳光 / 豌豆射手发射豌豆（伤害由豌豆飞行命中结算）
  const peas = prev.peas.map(pea => ({ ...pea }));
  const newPlants: Plant[] = [];
  for (const plant of prev.plants) {
    if (plant.type === 'sunflower' && now >= plant.nextSunAt) {
      suns.push({ id: nextId++, row: plant.row, col: plant.col, bornAt: now, state: 'idle' });
      newPlants.push({ ...plant, nextSunAt: now + SUN_INTERVAL });
      continue;
    }
    if (plant.type === 'peashooter' && now >= plant.nextFireAt) {
      const hasTarget = zombies.some(z => z.row === plant.row && z.hp > 0);
      if (hasTarget) {
        peas.push({ id: nextId++, row: plant.row, x: (plant.col + 0.75) / COLS });
        newPlants.push({ ...plant, nextFireAt: now + FIRE_INTERVAL, lastFireAt: now });
        continue;
      }
    }
    newPlants.push(plant);
  }

  // 僵尸行动：按距离判定接触植物右侧即停下啃咬，否则前进；到最左即入侵
  const bittenPlants: Record<number, number> = {};
  let invaded = false;
  zombies = zombies.map(zombie => {
    const blocker = newPlants
      .filter(p => p.row === zombie.row)
      .map(p => ({ plant: p, center: (p.col + 0.5) / COLS }))
      .filter(({ center }) => center <= zombie.x && zombie.x - center <= BITE_RANGE)
      .sort((a, b) => b.center - a.center)[0];
    if (blocker) {
      if (now - zombie.lastBiteAt >= BITE_INTERVAL) {
        bittenPlants[blocker.plant.id] = (bittenPlants[blocker.plant.id] || 0) + BITE_DAMAGE;
        return { ...zombie, lastBiteAt: now, eating: true };
      }
      return { ...zombie, eating: true };
    }
    const x = zombie.x - ZOMBIE_SPEED * (TICK_MS / 1000);
    if (x <= 0) {
      invaded = true;
      return { ...zombie, x: 0, eating: false };
    }
    return { ...zombie, x, eating: false };
  });

  // 豌豆飞行 + 命中判定：命中本行路径上最近的僵尸后消失（不穿透）
  const damage: Record<number, number> = {};
  const peaStep = PEA_SPEED * (TICK_MS / 1000);
  const flyingPeas = peas.filter(pea => {
    const nx = pea.x + peaStep;
    const target = zombies
      .filter(z => z.row === pea.row && z.hp > 0 && z.x >= pea.x - PEA_HIT_RANGE && z.x <= nx + PEA_HIT_RANGE)
      .sort((a, b) => a.x - b.x)[0];
    if (target) {
      damage[target.id] = (damage[target.id] || 0) + PEAS_DAMAGE;
      return false;
    }
    pea.x = nx;
    return nx < 1.05;
  });

  // 结算豌豆伤害：阵亡移除，存活记录受击时刻（闪白特效）
  let kills = prev.kills;
  zombies = zombies
    .map(zombie => {
      const dmg = damage[zombie.id] || 0;
      if (!dmg) return zombie;
      const hp = zombie.hp - dmg;
      if (hp <= 0) {
        kills += 1;
        return null;
      }
      return { ...zombie, hp, lastHitAt: now };
    })
    .filter((z): z is Zombie => z !== null);

  // 植物被啃掉血，阵亡移除
  const plants = newPlants
    .map(plant => (bittenPlants[plant.id] ? { ...plant, hp: plant.hp - bittenPlants[plant.id] } : plant))
    .filter(plant => plant.hp > 0);

  // 胜负判定：入侵/植物全灭即失败；最后一波清场即通关
  const lost = invaded || plants.length === 0;
  const won = !lost && wave >= TOTAL_WAVES && zombies.length === 0;
  const over = lost || won;
  return {
    ...prev,
    sunCount: prev.sunCount,
    kills,
    wave,
    nextWaveAt,
    nextId,
    plants,
    zombies,
    suns,
    peas: flyingPeas,
    over,
    won,
  };
}