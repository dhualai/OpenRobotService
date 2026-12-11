// 马卡龙数据组件：Donut 环形图 / Legend 图例 / Stat 指标卡
// 对照 macaron-minimal-ui 的 Bits.tsx 移植，色阶映射到 global.css 的 --mac-blue-* 令牌。
import type { ReactNode } from 'react';

const TONE_VARS: Record<string, string> = {
  'blue-1': 'var(--mac-blue-1)',
  'blue-2': 'var(--mac-blue-2)',
  'blue-3': 'var(--mac-blue-3)',
  'blue-4': 'var(--mac-blue-4)',
  'blue-5': 'var(--mac-blue-5)',
  'blue-soft': 'var(--mac-blue-soft)',
  // 工单状态色调：等距拉开亮度的专用蓝阶（见 global.css --mac-status-*）
  'status-1': 'var(--mac-status-1)',
  'status-2': 'var(--mac-status-2)',
  'status-3': 'var(--mac-status-3)',
  'status-4': 'var(--mac-status-4)',
  'status-5': 'var(--mac-status-5)',
  'status-6': 'var(--mac-status-6)',
  gray: 'var(--mac-muted-fg)',
};

/** 色调名 → CSS 变量；未知色调回退 blue-3 */
export function macTone(tone: string): string {
  return TONE_VARS[tone] ?? TONE_VARS['blue-3']!;
}

export interface MacDonutSegment { value: number; tone: string; }

/** 环形图（原型 Donut）：圆环半径 54，段间 gap，中心数值+标签；
 *  percentLabels 开启后 viewBox 放大到 180，所有百分比标签排在圆环外侧的标签带上
 *  （由短引线从扇区外缘引出），不压扇区色块；相邻标签角距不足时沿圆周彼此推开；
 *  未开启时保持 140 viewBox 原样 */
export function MacDonut({
  segments,
  size = 140,
  thickness = 20,
  gap = 3,
  centerValue,
  centerLabel,
  percentLabels = false,
}: {
  segments: MacDonutSegment[];
  size?: number;
  thickness?: number;
  gap?: number;
  centerValue?: string | number;
  centerLabel?: string;
  /** 在圆环外侧渲染每个扇区的百分比标签（如 "34%"） */
  percentLabels?: boolean;
}) {
  const total = segments.reduce((s, x) => s + x.value, 0) || 1;
  const r = 54;
  const c = 2 * Math.PI * r;
  // percentLabels 模式放大 viewBox，在圆环外预留一整圈标签带；圆环几何不变
  const box = percentLabels ? 180 : 140;
  const cxy = box / 2;
  let offset = 0;

  // 各扇区弧（含起点偏移，供标签定位）；SVG 圆从 3 点钟方向顺时针绘制，
  // 负 strokeDashoffset 沿顺时针推进，故角度 0° 在 3 点钟、顺时针为正
  const arcs = segments.map((s, i) => {
    const len = (s.value / total) * c;
    const start = offset;
    offset += len;
    return {
      arc: (
        <circle
          key={i}
          cx={cxy}
          cy={cxy}
          r={r}
          fill="none"
          stroke={macTone(s.tone)}
          strokeWidth={thickness}
          strokeDasharray={`${Math.max(len - gap, 0)} ${c}`}
          strokeDashoffset={-start}
        />
      ),
      start,
      len,
      tone: s.tone,
    };
  });

  // 百分比标签：全部排在圆环外侧的标签带上（半径 80），不压扇区色块；
  // 每个标签配一条短引线：环外缘(64) → 折角(76) → 标签点；
  // 相邻标签角距不足（多个小扇区挨着）时沿圆周彼此推开，引线自然折出小拐角指向各自扇区
  const labels = percentLabels
    ? (() => {
        const RING_OUT = r + thickness / 2; // 环外缘 64：引线起点
        const ELBOW = 76; // 折角半径（标签文本内缘约 74，折角隐藏在文本下方）
        const rLabel = 80; // 标签点半径：80 + 文本半宽 15 < viewBox 半宽 90，文本完整落在图内
        // 文本宽约 15 单位，在半径 80 处所需角距约 0.19rad，取 0.34 留余量
        const MIN_GAP = 0.34;
        const built = arcs
          .map(({ start, len }, i) => {
            const pct = Math.round((segments[i].value / total) * 100);
            if (pct <= 0) return null;
            const mid = ((start + len / 2) / c) * Math.PI * 2;
            return { mid, angle: mid, pct, tone: segments[i].tone };
          })
          .flatMap((l) => (l ? [l] : []));
        let lastAngle = -Infinity;
        for (const l of built) {
          if (l.angle - lastAngle < MIN_GAP) l.angle = lastAngle + MIN_GAP;
          lastAngle = l.angle;
        }
        return built.map(({ mid, angle, pct, tone }) => {
          const at = (rad: number, a: number) => ({
            x: cxy + rad * Math.cos(a),
            y: cxy + rad * Math.sin(a),
          });
          const from = at(RING_OUT, mid);
          const elbow = at(ELBOW, mid);
          const to = at(rLabel, angle);
          return {
            x: to.x,
            y: to.y,
            pct,
            linePoints: `${from.x},${from.y} ${elbow.x},${elbow.y} ${to.x},${to.y}`,
            lineStroke: macTone(tone),
          };
        });
      })()
    : [];

  return (
    <div className="mac-donut" style={{ width: size, height: size }}>
      <svg width={size} height={size} viewBox={`0 0 ${box} ${box}`} className="mac-donut__svg">
        {/* 底环：muted 浅灰轨道 */}
        <circle cx={cxy} cy={cxy} r={r} fill="none" stroke="var(--mac-secondary)" strokeWidth={thickness} />
        {arcs.map((a) => a.arc)}
        {labels.map((l, i) => (
          <polyline
            key={`line-${i}`}
            points={l.linePoints}
            fill="none"
            stroke={l.lineStroke}
            strokeWidth={1.2}
            opacity={0.9}
          />
        ))}
        {labels.map((l, i) => (
          <text
            key={i}
            x={l.x}
            y={l.y}
            textAnchor="middle"
            dominantBaseline="central"
            fontSize={12}
            fontWeight={600}
            fill="var(--mac-blue-1)"
            // 整图被 .mac-donut__svg 旋转 -90°（起点转到正上方），
            // 标签绕自身位置反旋 +90°，保证百分比数字保持正立
            transform={`rotate(90 ${l.x} ${l.y})`}
          >
            {l.pct}%
          </text>
        ))}
      </svg>
      {centerValue !== undefined && (
        <div className="mac-donut__center">
          <div>
            <div className="mac-donut__value">{centerValue}</div>
            {centerLabel ? <div className="mac-donut__label">{centerLabel}</div> : null}
          </div>
        </div>
      )}
    </div>
  );
}

export interface MacLegendItem {
  key: string;
  label: string;
  value: number;
  tone: string;
  percent: number;
  /** 后端尚未接入：图例行加「·待接入」角标 */
  pending?: boolean;
  /** 自定义图例行内容（如附加角标） */
  extra?: ReactNode;
}

/** 图例（原型 Legend）：色点 + 标签 + 右对齐百分比/数值；onItemClick 提供时整行可点 */
export function MacLegend({
  items,
  onItemClick,
}: {
  items: MacLegendItem[];
  onItemClick?: (key: string) => void;
}) {
  return (
    <ul className="mac-legend">
      {items.map((it) => (
        <li
          key={it.key}
          className={`mac-legend__item ${onItemClick ? 'is-clickable' : ''}`}
          onClick={onItemClick ? () => onItemClick(it.key) : undefined}
        >
          <span className="mac-legend__dot" style={{ background: macTone(it.tone) }} />
          <span className="mac-legend__label">
            {it.label}
            {it.pending && <sup className="mac-legend__pending">·待接入</sup>}
            {it.extra}
          </span>
          <span className="mac-legend__pct">{it.percent}%</span>
          <span className="mac-legend__val">{it.value}</span>
        </li>
      ))}
    </ul>
  );
}

/** 指标卡（原型 Stat）：色调数字 + 灰色小标签，可选点击 */
export function MacStat({
  value,
  label,
  tone = 'blue-3',
  onClick,
}: {
  value: string | number;
  label: string;
  tone?: string;
  onClick?: () => void;
}) {
  return (
    <div className="mac-stat" style={onClick ? { cursor: 'pointer' } : undefined} onClick={onClick}>
      <div className="mac-stat__value" style={{ color: macTone(tone) }}>{value}</div>
      <div className="mac-stat__label">{label}</div>
    </div>
  );
}

/** 小号开关（对照 macaron ui/switch：36×20，选中蒂芙尼蓝 + 白色滑块） */
export function MacSwitch({ checked, onChange }: { checked: boolean; onChange?: (v: boolean) => void }) {
  return (
    <button
      type="button"
      role="switch"
      aria-checked={checked}
      className={`mac-switch ${checked ? 'is-checked' : ''}`}
      onClick={() => onChange?.(!checked)}
    >
      <span className="mac-switch__thumb" />
    </button>
  );
}
