// 搬运效率分析 —— 按时间段查看某项目的搬运效率汇总指标 + AGV型号对比表
// 筛选框支持单天与时间段：起止相同为单日数据，起止不同时后端把该段时间的数据聚合计算
// 参考 DAS 项目指标页（ProjectMetricsList）：顶部信息卡片 + 10 个指标卡片 + 各组数据对比表格
import { useState, useEffect, useCallback, useRef } from 'react';
import { useParams, useNavigate } from 'react-router-dom';
import { Navbar, Loading, Toast, Popup, DateTimePicker } from 'tdesign-mobile-react';
import { createRequest } from '@/api/client';
import API_CONFIG from '@/config/api';
import { isPC } from '@/shared/utils/device';
import { formatBackendTime } from '@/shared/utils/time';

interface EfficiencySummary {
  total_tasks: number | null;
  carry_task_count: number | null;
  effective_work_hours: number | null;
  fault_hours: number | null;
  idle_hours: number | null;
  avg_error_count: number | null;
  avg_fault_duration_minutes: number | null;
  avg_carry_duration_minutes: number | null;
  avg_manual_switch_count: number | null;
  manual_intervention_rate: number | null;
  created_at?: string | null;
  updated_at?: string | null;
}

interface RobotEfficiency {
  robot_model: string;
  carry_task_total: number | null;
  effective_work_hours: number | null;
  effective_efficiency: number | null;
  fault_hours: number | null;
  idle_hours: number | null;
  avg_fault_duration_minutes: number | null;
  avg_carry_duration_minutes: number | null;
  created_at?: string | null;
}

interface EfficiencyResponse {
  summary: EfficiencySummary | null;
  robots: RobotEfficiency[];
}

// 仅数值型指标字段（排除时间字段），用于指标卡片与型号对比表的 key
type SummaryMetricKey = Exclude<keyof EfficiencySummary, 'created_at' | 'updated_at'>;
type RobotMetricKey = Exclude<keyof RobotEfficiency, 'robot_model' | 'created_at'>;

// 10 个指标卡片：中文标签 + 单位 + 主题色 + 图标
const SUMMARY_METRICS: Array<{ key: SummaryMetricKey; label: string; unit: string; color: string; icon: string; percent?: boolean }> = [
  { key: 'total_tasks', label: '总任务数', unit: '个', color: '#0052d9', icon: '📋' },
  { key: 'carry_task_count', label: '搬运任务数量', unit: '个', color: '#0891b2', icon: '🚚' },
  { key: 'effective_work_hours', label: '有效工作时长', unit: '小时', color: '#059669', icon: '⏱️' },
  { key: 'fault_hours', label: '机器人故障时长', unit: '小时', color: '#dc2626', icon: '⚠️' },
  { key: 'idle_hours', label: '空闲无任务时间', unit: '小时', color: '#d97706', icon: '🕐' },
  { key: 'avg_error_count', label: '平均错误次数', unit: '次', color: '#e11d48', icon: '❌' },
  { key: 'avg_fault_duration_minutes', label: '平均单次故障时间', unit: '分钟', color: '#dc2626', icon: '🔧' },
  { key: 'avg_carry_duration_minutes', label: '平均单次搬运任务时间', unit: '分钟', color: '#7c3aed', icon: '🎯' },
  { key: 'avg_manual_switch_count', label: '平均切手动次数', unit: '次', color: '#ea580c', icon: '✋' },
  { key: 'manual_intervention_rate', label: '人工干预率', unit: '百分比', color: '#db2777', icon: '📊', percent: true },
];

// 各组数据对比表：指标行（列 = AGV 型号/机器人组）
const ROBOT_ROWS: Array<{ key: RobotMetricKey; label: string }> = [
  { key: 'carry_task_total', label: '搬运任务总数(个)' },
  { key: 'effective_work_hours', label: '有效工作时长(h)' },
  { key: 'effective_efficiency', label: '有效搬运效率(小时/个)' },
  { key: 'fault_hours', label: '机器人故障时间(小时)' },
  { key: 'idle_hours', label: '无工作时间(小时)' },
  { key: 'avg_fault_duration_minutes', label: '平均单次故障(分钟)' },
  { key: 'avg_carry_duration_minutes', label: '平均单次搬运时间(分钟)' },
];

const todayStr = (): string => {
  const d = new Date();
  const y = d.getFullYear();
  const m = String(d.getMonth() + 1).padStart(2, '0');
  const day = String(d.getDate()).padStart(2, '0');
  return `${y}-${m}-${day}`;
};

// PC 端检测：移动端 DateTimePicker 为滑动选择，PC 端无法拖动，需改用原生日期选择组件（见 shared/utils/device.ts）
// 数值格式化：保留两位小数；percent 转换为百分比
const formatValue = (value: number | null | undefined, percent?: boolean): string => {
  if (value == null) return '-';
  const num = Number(value);
  if (percent) return `${Math.round(num * 100)}%`;
  const rounded = Number.isInteger(num) ? num : Math.round(num * 100) / 100;
  return String(rounded);
};

export default function TransportEfficiency() {
  const { id = '' } = useParams<{ id: string }>();
  const navigate = useNavigate();
  const request = createRequest(API_CONFIG.ADMIN.BASE_URL, 'Admin');

  const [startDate, setStartDate] = useState(todayStr());
  const [endDate, setEndDate] = useState(todayStr());
  // 移动端日期弹层的编辑目标：开始/结束日期
  const [pickerTarget, setPickerTarget] = useState<'start' | 'end' | null>(null);
  const [loading, setLoading] = useState(true);
  const [data, setData] = useState<EfficiencyResponse | null>(null);
  const [projectName, setProjectName] = useState('');
  const startInputRef = useRef<HTMLInputElement>(null);
  const endInputRef = useRef<HTMLInputElement>(null);
  const isPickingRef = useRef(false);

  // 时间段自动纠偏：开始晚于结束时把结束同步为开始；结束早于开始时把开始同步为结束，
  // 保证筛选区间始终合法（YYYY-MM-DD 字符串可直接比较）。
  const applyStartDate = (v: string) => {
    setStartDate(v);
    if (v > endDate) setEndDate(v);
  };
  const applyEndDate = (v: string) => {
    setEndDate(v);
    if (v < startDate) setStartDate(v);
  };

  // PC 端复用原生日期选择器（showPicker 不可用时回退 click）
  const openNativePicker = (inputRef: { current: HTMLInputElement | null }) => {
    if (isPickingRef.current) return;
    isPickingRef.current = true;
    const el = inputRef.current;
    if (el && typeof (el as any).showPicker === 'function') {
      try { (el as any).showPicker(); } catch { el?.click(); }
    } else {
      el?.click();
    }
    setTimeout(() => { isPickingRef.current = false; }, 10);
  };

  const fetchProjectName = useCallback(async () => {
    if (!id) return;
    try {
      const project = await request<{ name: string }>(`/projects/${encodeURIComponent(id)}`);
      setProjectName(project.name || '');
    } catch {
      setProjectName('');
    }
  }, [id]);

  const fetchData = useCallback(async () => {
    if (!id || !startDate || !endDate) return;
    setLoading(true);
    try {
      const result = await request<EfficiencyResponse>(
        `/transport-efficiency/${encodeURIComponent(id)}?start_date=${encodeURIComponent(startDate)}&end_date=${encodeURIComponent(endDate)}`,
      );
      setData(result);
    } catch (err) {
      Toast({ message: `加载搬运效率数据失败: ${err instanceof Error ? err.message : ''}`, theme: 'error' });
      setData(null);
    } finally {
      setLoading(false);
    }
  }, [id, startDate, endDate]);

  useEffect(() => { fetchData(); }, [fetchData]);
  useEffect(() => { fetchProjectName(); }, [fetchProjectName]);

  const hasData = !!(data?.summary || (data?.robots && data.robots.length > 0));

  // 数据采集时间：取汇总记录最后更新时间（无汇总记录时退回到型号明细的创建时间）
  const collectionTime = data?.summary?.updated_at || data?.summary?.created_at || data?.robots?.[0]?.created_at || null;

  // 时间段跨越天数（含首尾），用于信息卡片展示聚合范围
  const dayCount = Math.round((new Date(endDate).getTime() - new Date(startDate).getTime()) / 86400000) + 1;

  return (
    <div>
      <Navbar title="搬运效率分析" leftArrow onLeftClick={() => navigate(-1)} fixed />
      <div style={{ padding: 16, paddingTop: 64 }}>
        {/* 信息卡片：项目名称 / 指标标签 / 数据采集时间 / 数据时间范围 */}
        <div style={{ background: '#fff', borderRadius: 8, padding: '10px 16px', marginBottom: 16, boxShadow: '0 1px 3px rgba(0,0,0,0.06)' }}>
          <InfoRow label="项目名称" value={projectName || '-'} />
          <InfoRow label="指标标签" value="搬运效率" />
          <InfoRow label="数据采集时间" value={formatBackendTime(collectionTime) || '-'} />
          <InfoRow label="数据时间范围" value={`${startDate} 00:00:00 ~ ${endDate} 23:59:59${dayCount > 1 ? `（共 ${dayCount} 天聚合）` : ''}`} />
          <div style={{ fontSize: 11, color: '#aaa', paddingTop: 6, borderTop: '1px dashed #eee', marginTop: 4 }}>
            数据按北京时间（UTC+8）统计
          </div>
        </div>

        {/* 时间范围筛选：起止相同为单日数据，起止不同时后端把该段时间的数据聚合计算 */}
        <div style={{ background: '#fff', borderRadius: 8, padding: '12px 14px', marginBottom: 16, boxShadow: '0 1px 3px rgba(0,0,0,0.06)' }}>
          <div style={{ fontSize: 12, color: '#999', marginBottom: 2 }}>时间范围</div>
          {isPC() ? (
            // PC 端：点击筛选行唤起对应字段的原生日期选择器
            <>
              <DateFilterRow label="开始日期" value={startDate} onPick={() => openNativePicker(startInputRef)} />
              <DateFilterRow label="结束日期" value={endDate} onPick={() => openNativePicker(endInputRef)} />
              <input
                ref={startInputRef}
                type="date"
                value={startDate}
                aria-label="开始日期"
                onChange={(e) => applyStartDate(e.target.value)}
                onClick={(e) => e.stopPropagation()}
                style={{
                  position: 'absolute', opacity: 0, pointerEvents: 'none', width: 0, height: 0,
                }}
                tabIndex={-1}
              />
              <input
                ref={endInputRef}
                type="date"
                value={endDate}
                aria-label="结束日期"
                onChange={(e) => applyEndDate(e.target.value)}
                onClick={(e) => e.stopPropagation()}
                style={{
                  position: 'absolute', opacity: 0, pointerEvents: 'none', width: 0, height: 0,
                }}
                tabIndex={-1}
              />
            </>
          ) : (
            // 移动端：保留原有滑动选择 DateTimePicker
            <>
              <DateFilterRow label="开始日期" value={startDate} onPick={() => setPickerTarget('start')} />
              <DateFilterRow label="结束日期" value={endDate} onPick={() => setPickerTarget('end')} />

              <Popup visible={pickerTarget !== null} onClose={() => setPickerTarget(null)} placement="bottom">
                <DateTimePicker
                  mode="date"
                  title={pickerTarget === 'start' ? '选择开始日期' : '选择结束日期'}
                  format="YYYY-MM-DD"
                  value={pickerTarget === 'start' ? startDate : endDate}
                  onConfirm={(v) => {
                    const val = String(v);
                    if (pickerTarget === 'start') applyStartDate(val); else applyEndDate(val);
                    setPickerTarget(null);
                  }}
                  onCancel={() => setPickerTarget(null)}
                />
              </Popup>
            </>
          )}
        </div>

        {loading ? (
          <Loading text="加载中..." />
        ) : !hasData ? (
          <div style={{ textAlign: 'center', padding: 40, color: '#999' }}>该时间段暂无搬运效率数据</div>
        ) : (
          <>
            {data?.summary && (
              <div style={{ display: 'grid', gridTemplateColumns: 'repeat(2, 1fr)', gap: 10, marginBottom: 16 }}>
                {SUMMARY_METRICS.map((m) => (
                  <div key={m.key} style={{ background: '#fff', borderRadius: 8, padding: '12px 10px', boxShadow: '0 1px 3px rgba(0,0,0,0.08)' }}>
                    <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'flex-start' }}>
                      <div style={{ fontSize: 12, color: '#999' }}>{m.label}</div>
                      <div style={{
                        width: 26, height: 26, borderRadius: '50%', flexShrink: 0,
                        background: `${m.color}1a`, display: 'flex', alignItems: 'center', justifyContent: 'center', fontSize: 13,
                      }}>
                        {m.icon}
                      </div>
                    </div>
                    <div style={{ fontSize: 18, fontWeight: 700, color: m.color, marginTop: 6 }}>
                      {formatValue(data.summary![m.key], m.percent)}
                    </div>
                    <div style={{ fontSize: 11, color: '#999', marginTop: 2 }}>{m.unit}</div>
                  </div>
                ))}
              </div>
            )}

            {data?.robots && data.robots.length > 0 && (
              <div style={{ background: '#fff', borderRadius: 8, padding: 14, boxShadow: '0 1px 3px rgba(0,0,0,0.06)' }}>
                <div style={{ fontSize: 14, fontWeight: 600, marginBottom: 12 }}>各组数据对比</div>
                <div style={{ overflowX: 'auto' }}>
                  <table style={{ borderCollapse: 'collapse', width: '100%', fontSize: 12 }}>
                    <thead>
                      <tr>
                        <th style={{ textAlign: 'left', padding: '6px 10px', borderBottom: '1px solid #eee', color: '#999', whiteSpace: 'nowrap' }}>指标</th>
                        {data.robots.map((r) => (
                          <th key={r.robot_model} style={{ textAlign: 'right', padding: '6px 10px', borderBottom: '1px solid #eee', whiteSpace: 'nowrap' }}>
                            {r.robot_model}
                          </th>
                        ))}
                      </tr>
                    </thead>
                    <tbody>
                      {ROBOT_ROWS.map((row) => (
                        <tr key={row.key}>
                          <td style={{ padding: '6px 10px', borderBottom: '1px solid #f5f5f5', color: '#666', whiteSpace: 'nowrap' }}>{row.label}</td>
                          {data.robots.map((r) => (
                            <td key={r.robot_model} style={{ textAlign: 'right', padding: '6px 10px', borderBottom: '1px solid #f5f5f5', whiteSpace: 'nowrap' }}>
                              {formatValue(r[row.key])}
                            </td>
                          ))}
                        </tr>
                      ))}
                    </tbody>
                  </table>
                </div>
              </div>
            )}
          </>
        )}
      </div>
    </div>
  );
}

// 时间范围筛选行：灰色标签 + 右侧日期值与箭头（PC 唤起原生选择器 / 移动端唤起弹层）
function DateFilterRow({ label, value, onPick }: { label: string; value: string; onPick: () => void }) {
  return (
    <div
      onClick={onPick}
      style={{
        display: 'flex', alignItems: 'center', justifyContent: 'space-between', padding: '10px 0', cursor: 'pointer',
      }}
    >
      <span style={{ color: '#666', fontSize: 13 }}>{label}</span>
      <div style={{ display: 'flex', alignItems: 'center', gap: 6 }}>
        <span style={{ fontWeight: 500 }}>{value}</span>
        <span style={{ color: '#999' }}>›</span>
      </div>
    </div>
  );
}

// 信息卡片中的一行：灰色标签 + 右侧数值
function InfoRow({ label, value }: { label: string; value: string }) {
  return (
    <div style={{ display: 'flex', alignItems: 'center', justifyContent: 'space-between', padding: '7px 0', fontSize: 13 }}>
      <span style={{ color: '#999', flexShrink: 0 }}>{label}</span>
      <span style={{ color: '#1a1a1a', fontWeight: 500, textAlign: 'right' }}>{value}</span>
    </div>
  );
}
