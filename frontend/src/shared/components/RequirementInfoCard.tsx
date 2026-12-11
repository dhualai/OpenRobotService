// 需求单专属：需求信息卡
// 从 metadata_info 读取 business_value / target_user / expected_date，
// 按有值才渲染一行，不会出现空占位。
import { Target, Users, CalendarDays, Lightbulb } from 'lucide-react';

interface Props {
  metadata_info?: Record<string, unknown> | null;
  /** 从 tasks.expected_delivery_date 正式列传入（强类型 datetime 字符串），
   *  优先于 metadata_info.expected_date（旧字符串） */
  expectedDeliveryDate?: string | null;
}

export default function RequirementInfoCard({ metadata_info, expectedDeliveryDate }: Props) {
  const meta = metadata_info || {};
  const businessValue = typeof meta.business_value === 'string' ? meta.business_value.trim() : '';
  const targetUser = typeof meta.target_user === 'string' ? meta.target_user.trim() : '';
  const expectedDateRaw = expectedDeliveryDate
    ?? (typeof meta.expected_date === 'string' ? meta.expected_date.trim() : '');

  let expectedDateDisplay = '';
  if (expectedDateRaw) {
    // 合理日期格式：yyyy-MM-dd、yyyy-MM-dd HH:mm、ISO 8601、yyyy/MM/dd 等。
    // 只有匹配这些格式时才用 new Date() 解析，避免 JS 宽松解析把 "2" → 2001-02-01。
    const looksLikeDate = /^\d{4}[-/.]\d{1,2}[-/.]\d{1,2}(?:[T ]\d{1,2}:\d{2}(?::\d{2})?)?(?:Z|[+-]\d{2}:?\d{2})?$/.test(expectedDateRaw);
    if (looksLikeDate) {
      try {
        const d = new Date(expectedDateRaw);
        if (!isNaN(d.getTime())) {
          expectedDateDisplay = d.toLocaleString('zh-CN', { hour12: false });
        } else {
          expectedDateDisplay = expectedDateRaw;
        }
      } catch {
        expectedDateDisplay = expectedDateRaw;
      }
    } else {
      expectedDateDisplay = expectedDateRaw;
    }
  }

  const hasAny = businessValue || targetUser || expectedDateDisplay;
  if (!hasAny) return null;

  return (
    <div className="detail-card" style={{ borderLeft: '3px solid var(--purple-3)' }}>
      <h4 className="detail-card__h" style={{ color: 'var(--purple-2)', display: 'flex', alignItems: 'center', gap: 6 }}>
        <Lightbulb size={14} strokeWidth={2} />
        需求信息
      </h4>
      <div style={{ fontSize: 13, color: 'var(--foreground)', lineHeight: 1.8 }}>
        {businessValue && (
          <div style={{ marginBottom: 6 }}>
            <span style={{ display: 'inline-flex', alignItems: 'center', gap: 4, color: 'var(--purple-2)' }}>
              <Target size={13} strokeWidth={2} />
              <strong>业务价值：</strong>
            </span>
            <span style={{ marginLeft: 2 }}>{businessValue}</span>
          </div>
        )}
        {targetUser && (
          <div style={{ marginBottom: 6 }}>
            <span style={{ display: 'inline-flex', alignItems: 'center', gap: 4, color: 'var(--purple-2)' }}>
              <Users size={13} strokeWidth={2} />
              <strong>目标用户：</strong>
            </span>
            <span style={{ marginLeft: 2 }}>{targetUser}</span>
          </div>
        )}
        {expectedDateDisplay && (
          <div>
            <span style={{ display: 'inline-flex', alignItems: 'center', gap: 4, color: 'var(--purple-2)' }}>
              <CalendarDays size={13} strokeWidth={2} />
              <strong>期望交付：</strong>
            </span>
            <span style={{ marginLeft: 2 }}>{expectedDateDisplay}</span>
          </div>
        )}
      </div>
    </div>
  );
}
