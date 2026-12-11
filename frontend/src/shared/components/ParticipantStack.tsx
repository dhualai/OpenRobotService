// 评论区参与人「头像堆叠」——列表卡片（系统任务 / 历史工单）共用。
//
// 展示口径（用户 2026-09-18 定）：
//   发起人 | 参与人头像堆叠（>N 折叠为 +N，顺序由后端按「评论数降序 → 评论时间降序」排好）| 箭头 | 处理人
//   发起人与堆叠之间**无**箭头；堆叠与处理人之间**有**箭头（箭头由调用方渲染，不在本组件内）。
//   红点：某参与人发布了「当前登录用户未读」的评论 → 该头像右上角亮红点。
//
// 点击：点头像开「参与讨论」名单浮层（含未读标记与评论数），点名单行跳详情页讨论区，
//   沿用详情页 DiscussionPanel 的定位逻辑（锚点 comment-<id> / is-flash 高亮，由目标页读取 URL 参数后执行）。
//
// 动态可见数（2026-12-11 增）：
//   堆叠头像 24px + margin-left:-6px 重叠 → 每多一个只增 18px。
//   用 ResizeObserver 监听父容器可用宽度，按公式 n = floor((W - 6) / 18) 动态算出能放几个，
//   clamp 到 [3, 10] 之间，保证最窄也有 3 个、最宽不超过 10 个。
import { useState, useRef, useLayoutEffect } from 'react';
import AvatarImg from '@/shared/components/AvatarImg';
import TitleEllipsis from '@/shared/components/TitleEllipsis';
import { avatarUrl } from '@/api/profile';

/** 列表卡片参与人条目（后端 TicketParticipantItem / ai list_all_tickets participants 同构） */
export interface ParticipantItem {
  username: string;
  name?: string | null;
  avatar_resource_id?: number | null;
  comment_count?: number;
  last_comment_at?: string | null;
  has_unread?: boolean;
}

/** 堆叠头像尺寸常量（与 global.css 保持一致） */
const AVATAR_WIDTH = 24;   /* 头像宽度 */
const AVATAR_OVERLAP = 6;  /* margin-left:-6px 重叠量 */
const AVATAR_EXTRA = AVATAR_WIDTH - AVATAR_OVERLAP; /* 第 2 个起每个实际占用 18px */
const MIN_VISIBLE = 3;     /* 最少显示 3 个 */
const MAX_VISIBLE = 10;    /* 最多显示 10 个 */

/** 给定父容器可用宽度，算出能容纳几个堆叠头像。
 *  n 个头像总宽 = 24 + (n-1)*18 = 18n + 6 → 反推 n = (W - 6) / 18 */
function calcVisibleCount(availableWidth: number): number {
  if (availableWidth <= 0) return MIN_VISIBLE;
  const n = Math.floor((availableWidth - AVATAR_OVERLAP) / AVATAR_EXTRA);
  return Math.min(MAX_VISIBLE, Math.max(MIN_VISIBLE, n));
}

type Props = {
  participants: ParticipantItem[];
  /** username → avatar_resource_id 查找表；缺省时回退首字母头像 */
  avatarMap?: Map<string, number>;
  /** 点头像跳详情页讨论区（由调用方拼接路由） */
  onLocate?: (p: ParticipantItem) => void;
};

/** 单个堆叠头像：有资源 id 走图片，否则首字母兜底；has_unread 时右上角红点 */
function StackAvatar({ item, avatarMap, extraClass }: { item: ParticipantItem; avatarMap?: Map<string, number>; extraClass?: string }) {
  const label = item.name || item.username;
  const avatarId = item.avatar_resource_id ?? avatarMap?.get(item.username);
  return (
    <span className={`participant-stack__item${item.has_unread ? ' has-unread' : ''}${extraClass ? ` ${extraClass}` : ''}`}>
      <AvatarImg
        className="task-card2__avatar task-card2__avatar--img participant-stack__img"
        src={avatarId ? avatarUrl(avatarId) : null}
        alt={label}
        fallback={<span className="task-card2__avatar participant-stack__fallback">{label.slice(0, 1).toUpperCase()}</span>}
      />
      {item.has_unread && <i className="participant-stack__dot" aria-hidden="true" />}
    </span>
  );
}

export default function ParticipantStack({ participants, avatarMap, onLocate }: Props) {
  // 动态可见数：由 ResizeObserver 根据父容器宽度实时计算
  const [visibleCount, setVisibleCount] = useState(MIN_VISIBLE);
  const wrapRef = useRef<HTMLSpanElement>(null);

  useLayoutEffect(() => {
    // 往上找「真正承载可用空间」的 flex 容器：
    //   revamped 布局：ParticipantStack → .task-card2__people-right（flex:1）
    //   普通布局：ParticipantStack → .task-card2__flow-inner（max-content，跳过）→ .task-card2__flow--stacked（flex:1）
    // 判断依据：flex-grow > 0 的元素就是占满剩余空间的容器。
    let target = wrapRef.current?.parentElement ?? null;
    while (target) {
      const cs = getComputedStyle(target);
      if (cs.flexGrow !== '0' && cs.flexGrow !== '0px') break;
      target = target.parentElement;
    }
    if (!target) return;

    // 先立即算一次（布局可能已经到位，不需要等首次 resize 事件）
    setVisibleCount(calcVisibleCount(target.clientWidth));

    const ro = new ResizeObserver((entries) => {
      for (const entry of entries) {
        setVisibleCount(calcVisibleCount(entry.contentRect.width));
      }
    });
    ro.observe(target);
    return () => ro.disconnect();
  }, []);

  // 展开浮层：展示完整参与人名单（头像 + 姓名 + 评论数 + 未读），
  // 避免 +N 折叠后信息不可达。
  const [expanded, setExpanded] = useState(false);

  const list = (participants || []).filter((p) => p && p.username);
  if (list.length === 0) return null;

  const actualVisible = Math.min(visibleCount, list.length);
  const visible = list.slice(0, actualVisible);
  const overflow = list.length - visible.length;
  const unreadCount = list.filter((p) => p.has_unread).length;
  const title = `参与人：${list.map((p) => p.name || p.username).join('、')}`
    + (unreadCount > 0 ? `（${unreadCount} 人有未读评论）` : '');

  return (
    <span className="participant-stack-wrap" ref={wrapRef}>
      <button
        type="button"
        className="task-card2__participants participant-stack"
        title={title}
        aria-label={title}
        onClick={(e) => {
          // 阻止冒泡：卡片整体 onClick 会进详情页，这里只开／关名单浮层
          e.stopPropagation();
          setExpanded((v) => !v);
        }}
      >
        {visible.map((p) => <StackAvatar key={p.username} item={p} avatarMap={avatarMap} />)}
        {overflow > 0 && (
          <span className="task-card2__participant task-card2__participant--overflow">+{overflow}</span>
        )}
      </button>

      {expanded && (
        <div className="participant-stack__pop" onClick={(e) => e.stopPropagation()}>
          <div className="participant-stack__pop-head">参与讨论（{list.length}）</div>
          <ul className="participant-stack__pop-list">
            {list.map((p) => (
              <li
                key={p.username}
                className="participant-stack__pop-row"
                onClick={() => { setExpanded(false); onLocate?.(p); }}
              >
                <StackAvatar item={p} avatarMap={avatarMap} extraClass="participant-stack__pop-avatar" />
                <TitleEllipsis text={p.name || p.username} lines={1} titleClassName="participant-stack__pop-name" as="span" fontSize={13} />
                <span className="participant-stack__pop-count">{p.comment_count || 0} 条</span>
              </li>
            ))}
          </ul>
        </div>
      )}
    </span>
  );
}
