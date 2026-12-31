// AGV 阳光保卫战 — 手绘 SVG 角色美术（替代 emoji，分组带 CSS 帧动画）
// 动画类名约定：向日葵头部 pvz-art__head；僵尸腿 pvz-zombie__leg-l/r、下巴 pvz-zombie__jaw
import type { CSSProperties } from 'react';

/** 向日葵：茎叶 + 花瓣环 + 笑脸花盘（头部整体摇摆） */
export function SunflowerArt({ style }: { style?: CSSProperties }) {
  return (
    <svg viewBox="0 0 40 48" className="pvz-art pvz-art--sunflower" style={style} aria-hidden="true">
      <path d="M20 46 C 19 38 21 32 20 24" stroke="#4a9e3f" strokeWidth="3.5" fill="none" strokeLinecap="round" />
      <ellipse cx="13" cy="38" rx="6" ry="3" fill="#3f8a35" transform="rotate(-24 13 38)" />
      <ellipse cx="27" cy="40" rx="6" ry="3" fill="#4a9e3f" transform="rotate(20 27 40)" />
      <g className="pvz-art__head">
        {Array.from({ length: 12 }, (_, i) => (
          <ellipse key={i} cx="20" cy="7.5" rx="3.4" ry="6" fill={i % 2 ? '#f6c445' : '#ffd766'} transform={`rotate(${i * 30} 20 16)`} />
        ))}
        <circle cx="20" cy="16" r="8" fill="#8a5a2b" />
        <circle cx="20" cy="16" r="6.4" fill="#a9743c" />
        <circle cx="17.4" cy="14.6" r="1.2" fill="#3c2f14" />
        <circle cx="22.6" cy="14.6" r="1.2" fill="#3c2f14" />
        <path d="M17 18.4 Q 20 20.8 23 18.4" stroke="#3c2f14" strokeWidth="1.2" fill="none" strokeLinecap="round" />
      </g>
    </svg>
  );
}

/** 豌豆射手：球头 + 炮管 + 茎叶（开火后坐由外层 is-firing 驱动） */
export function PeashooterArt({ style }: { style?: CSSProperties }) {
  return (
    <svg viewBox="0 0 40 48" className="pvz-art pvz-art--peashooter" style={style} aria-hidden="true">
      <rect x="18" y="26" width="4" height="18" rx="2" fill="#4a9e3f" />
      <ellipse cx="14" cy="28" rx="7" ry="4" fill="#3f8a35" />
      <ellipse cx="26" cy="30" rx="6" ry="3.4" fill="#4a9e3f" />
      <g className="pvz-art__head">
        <circle cx="20" cy="15" r="12" fill="#6dbf5f" />
        <circle cx="16" cy="11" r="4" fill="#8fd46a" opacity="0.7" />
        <rect x="28" y="12" width="11" height="7" rx="3.5" fill="#4a9e3f" />
        <circle cx="38" cy="15.5" r="3" fill="#3f8a35" />
        <circle cx="20" cy="15" r="5.5" fill="#eaf6e6" />
        <circle cx="21.5" cy="14" r="2" fill="#2f6b28" />
      </g>
    </svg>
  );
}

/** 僵尸：面朝左（进攻方向），双腿交替走路、下巴啃咬、双臂前伸 */
export function ZombieArt() {
  return (
    <svg viewBox="0 0 40 48" className="pvz-art pvz-art--zombie" aria-hidden="true">
      <g className="pvz-zombie__leg-l">
        <rect x="15" y="32" width="4.5" height="13" rx="2" fill="#5b6470" />
        <ellipse cx="16" cy="45" rx="4" ry="2" fill="#3c434d" />
      </g>
      <g className="pvz-zombie__leg-r">
        <rect x="22" y="32" width="4.5" height="13" rx="2" fill="#4a525e" />
        <ellipse cx="24" cy="45" rx="4" ry="2" fill="#333a44" />
      </g>
      <path d="M14 20 L 27 20 L 28 34 L 13 34 Z" fill="#7a6a55" />
      <path d="M14 26 L 28 26 L 28 30 L 14 30 Z" fill="#655644" opacity="0.7" />
      <g className="pvz-zombie__arm">
        <rect x="2" y="21" width="14" height="4" rx="2" fill="#9fbf8a" />
        <rect x="3" y="26" width="12" height="4" rx="2" fill="#8cae77" />
        <circle cx="3" cy="23" r="2.4" fill="#9fbf8a" />
        <circle cx="4" cy="28" r="2.4" fill="#8cae77" />
      </g>
      <g className="pvz-zombie__head">
        <circle cx="19" cy="12" r="9" fill="#9fbf8a" />
        <path d="M12 8 Q 19 3 26 8 L 26 6 Q 19 1 12 6 Z" fill="#5b6470" />
        <circle cx="15" cy="11" r="2.2" fill="#e8f1e2" />
        <circle cx="14.4" cy="11.4" r="1" fill="#2b2b2b" />
        <circle cx="22" cy="10.5" r="1.6" fill="#e8f1e2" />
        <circle cx="21.6" cy="10.8" r="0.8" fill="#2b2b2b" />
        <g className="pvz-zombie__jaw">
          <path d="M12 16 Q 18 21 25 16 L 25 18 Q 18 23 12 18 Z" fill="#7d9c6a" />
          <rect x="14" y="16.4" width="2" height="2.4" fill="#e8f1e2" />
          <rect x="19" y="17" width="2" height="2.4" fill="#e8f1e2" />
        </g>
      </g>
    </svg>
  );
}

/** 阳光球：旋转光芒 + 高光圆芯（DOM 与 Pixi 纹理共用） */
export function SunArt() {
  return (
    <svg viewBox="0 0 48 48" className="pvz-art pvz-art--sun" aria-hidden="true">
      <g className="pvz-sun__rays">
        {Array.from({ length: 8 }, (_, i) => (
          <line key={i} x1="24" y1="3" x2="24" y2="10" stroke="#f6c445" strokeWidth="3.5" strokeLinecap="round" transform={`rotate(${i * 45} 24 24)`} />
        ))}
      </g>
      <circle cx="24" cy="24" r="13" fill="#f6c445" stroke="#e6a817" strokeWidth="2" />
      <circle cx="19" cy="21" r="3.5" fill="#fff3c9" />
    </svg>
  );
}

/** 基地小屋：红顶奶油墙（僵尸入侵目标） */
export function HouseArt() {
  return (
    <svg viewBox="0 0 48 44" className="pvz-art pvz-art--house" aria-hidden="true">
      <path d="M4 20 L 24 4 L 44 20 Z" fill="#c0504a" />
      <path d="M8 20 L 24 7 L 40 20 Z" fill="#d9665e" />
      <rect x="9" y="20" width="30" height="20" rx="2" fill="#f3e3c3" />
      <rect x="20" y="26" width="9" height="14" rx="1.5" fill="#8a5a2b" />
      <circle cx="27" cy="33" r="1" fill="#f6c445" />
      <rect x="12" y="24" width="6" height="6" rx="1" fill="#bfe3f7" stroke="#8a5a2b" strokeWidth="1" />
      <rect x="31" y="24" width="6" height="6" rx="1" fill="#bfe3f7" stroke="#8a5a2b" strokeWidth="1" />
      <rect x="30" y="6" width="5" height="9" fill="#9c6b52" />
    </svg>
  );
}