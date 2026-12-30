// 我要摇人 —— 全屏 AI 对话 + 左侧会话抽屉 + 右上角历史工单入口 + 车体扫码进入的车辆信息确认
import { useState, useEffect, useRef, useCallback, useMemo } from 'react';
import { useNavigate, useSearchParams } from 'react-router-dom';
import { Toast, Navbar } from 'tdesign-mobile-react';
import { Menu, CalendarDays, BookOpen } from 'lucide-react';

import ChatPanel from '@/shared/components/ChatPanel';
import ConversationDrawer from '@/shared/components/ConversationDrawer';
import AnnouncementBar from '@/shared/components/AnnouncementBar';
import ActivityCenterDrawer from '@/shared/components/ActivityCenterDrawer';
import UserAvatarMenu from '@/shared/components/UserAvatarMenu';
import SubscriptionReminder from '@/shared/components/SubscriptionReminder';
import VehicleConfirmDialog from '@/shared/components/VehicleConfirmDialog';
import NewcomerBonusDialog from '@/shared/components/NewcomerBonusDialog';
import { qaListTickets } from '@/api/ai';
import { fetchQrcodeByScene } from '@/api/qrcode';
import { fetchNewcomerBonusStatus, type NewcomerBonusStatus } from '@/api/wxpay';
import { useWorkbenchStore, type VehicleContext } from '@/stores/workbench';
import { useAuthStore } from '@/stores/auth';
import { setShareMeta, shareImageUrl } from '@/shared/utils/shareMeta';
import { setupWechatShare } from '@/shared/utils/wechatJsSdk';
import { getClientMode } from '@/shared/utils/clientMode';

/** 新人红包弹窗「已提示」标记：同一浏览器只弹一次（后端也会按「已领取」拦第二次） */
const BONUS_PROMPT_KEY = 'ors1086_newcomer_bonus_prompted';

/** 码记录状态「已发布」即车辆已出厂，才进入信息确认流程（其余状态给出提示，见下方 effect） */
const STATUS_PUBLISHED = 'published';

/** 场景值粗筛白名单：2026-09-30 起 scene = str(id)（纯数字）；这里放宽为 [A-Za-z0-9_-]（1~64），
 *  非数字 scene 由后端 by-scene 400 拦下（前端同样按「码不可用」提示，见下方 effect） */
const SCENE_PATTERN = /^[A-Za-z0-9_-]{1,64}$/;

/**
 * 从 URL 查询串解析车体码（场景值）。
 *
 * 只认后端拼进跳转链接的 scene（`/app/call?scene=xxx`）；未携带或不合规返回 null，
 * 调用方据此完全保持现有普通对话行为（不发请求、不额外渲染）。
 */
export function resolveSceneCode(search: URLSearchParams): string | null {
  const raw = (search.get('scene') ?? '').trim();
  return SCENE_PATTERN.test(raw) ? raw : null;
}

export default function CallView() {
  const navigate = useNavigate();
  const [searchParams, setSearchParams] = useSearchParams();
  const [unread, setUnread] = useState(0);
  const {
    tasksRefreshKey,
    drawerOpen,
    setDrawerOpen,
    conversationTitle,
    requestNewConversation,
    setVehicleContext,
    setChatContext,
    setChatMode,
  } = useWorkbenchStore();
  const username = useAuthStore((s) => s.username);
  const isAdmin = useAuthStore((s) => s.isAdmin);

  // 车体扫码进入：本次访问携带的场景值（未携带/不合规为 null）
  const sceneCode = useMemo(() => resolveSceneCode(searchParams), [searchParams]);
  // 待确认的车辆信息 + 弹窗开合 + 确认中（挡住同一帧内的重复点击）
  const [vehicleInfo, setVehicleInfo] = useState<VehicleContext | null>(null);
  const [vehicleQrcodeId, setVehicleQrcodeId] = useState<number | null>(null);
  const [canEditVehicleInfo, setCanEditVehicleInfo] = useState(false);
  const [vehicleDialogVisible, setVehicleDialogVisible] = useState(false);
  const [vehicleConfirming, setVehicleConfirming] = useState(false);
  // 活动中心抽屉（公告条点开）
  const [activityOpen, setActivityOpen] = useState(false);
  // 新人红包弹窗（ORS-1086）：进「我要摇人」时按后端口径判断能不能领
  const [bonusStatus, setBonusStatus] = useState<NewcomerBonusStatus | null>(null);
  const [bonusVisible, setBonusVisible] = useState(false);
  // 同一个场景值只查一次、只弹一次（用户关掉后本次访问不再重弹）
  const handledSceneRef = useRef<string | null>(null);
  // 智库 Agent 模式：?mode=knowledge&task_id=xxx 时开新对话并注入引导消息（只触发一次）
  const handledKnowledgeRef = useRef(false);

  useEffect(() => {
    (async () => {
      try {
        // 复用列表接口（limit=1 最小开销）取「除已关闭外」总数，无需额外统计接口
        const filters = !isAdmin && username ? { username } : undefined;
        const res = await qaListTickets(0, 1, filters);
        setUnread(res?.data?.active_total ?? 0);
      } catch { /* ignore */ }
    })();
  }, [tasksRefreshKey, username, isAdmin]);

  // 新人红包（ORS-1086）：进「我要摇人」弹一次。
  // 能不能领由后端口径决定（新关注公众号 + 未领过）；同一浏览器只提示一次，
  // 领取成功后直接跳「我的奖励」，由用户自己点提现到微信零钱。
  useEffect(() => {
    (async () => {
      try {
        if (window.localStorage.getItem(BONUS_PROMPT_KEY)) return;
        // 网页版（浏览器）不弹新人红包：提现走微信商家转账，仅微信内可用（ORS-1250/E13）
        if (getClientMode() !== 'wechat') return;
        const status = await fetchNewcomerBonusStatus();
        if (!status?.eligible || status.claimed) return;
        setBonusStatus(status);
        setBonusVisible(true);
        window.localStorage.setItem(BONUS_PROMPT_KEY, '1');
      } catch { /* 静默失败：不影响正常对话 */ }
    })();
  }, []);

  // 车体扫码进入监听：解析 scene → 查一次码记录 → 仅「已发布（出厂）」才弹车辆信息确认。
  // 未携带 scene（Tab / 登录 / 根路径跳转等日常入口）保持静默；而查无此码 / 查询异常 /
  // 非已发布 说明这张码不可用，明确提示用户联系管理员，不降级为普通对话（避免在坏码上误答）。
  useEffect(() => {
    if (!sceneCode || handledSceneRef.current === sceneCode) return;
    handledSceneRef.current = sceneCode;

    // 一次性消费这个深链参数：处理过就把 scene 从地址栏摘掉（replace，不留历史记录）。
    // 否则切 Tab 再回摇人页会重新挂载本组件，而地址里仍挂着 scene → 重复查询 + 重复弹窗；
    // 更糟的是那时用户可能已在这个新会话里聊了几句，再点一次确认会把该会话清空。
    const nextParams = new URLSearchParams(searchParams);
    nextParams.delete('scene');
    setSearchParams(nextParams, { replace: true });

    (async () => {
      const record = await fetchQrcodeByScene(sceneCode);
      if (!record || record.status !== STATUS_PUBLISHED) {
        Toast({ message: '该二维码未录入信息或不可用，请联系管理员', theme: 'warning' });
        return;
      }
      setVehicleQrcodeId(record.id);
      setCanEditVehicleInfo(record.can_edit_project_info === true);
      setVehicleInfo({
        scene: sceneCode,
        projectName: record.project_name ?? '',
        customerName: record.customer_name ?? '',
        vehicleModel: record.vehicle_model ?? '',
      });
      setVehicleDialogVisible(true);
    })();
  }, [sceneCode, searchParams, setSearchParams]);

  // 智库 Agent 模式：?mode=knowledge&task_id=xxx 进入时开新对话并注入引导消息。
  // 复用现有 ChatPanel 会话历史能力，不新建独立聊天页。
  useEffect(() => {
    if (handledKnowledgeRef.current) return;
    const mode = (searchParams.get('mode') || '').trim();
    const taskId = (searchParams.get('task_id') || '').trim();
    if (mode !== 'knowledge' || !taskId) return;
    handledKnowledgeRef.current = true;

    // 一次性消费 query 参数
    const nextParams = new URLSearchParams(searchParams);
    nextParams.delete('mode');
    nextParams.delete('task_id');
    setSearchParams(nextParams, { replace: true });

    // 开新对话 + 注入智库 Agent 引导消息
    requestNewConversation();
    setChatMode('knowledge');
    setChatContext({
      ticketId: taskId,
      title: '智库 Agent',
      description: `你好，我是智库 Agent。请描述你想创建的需求文档要点（标题、主要内容、涉及场景），我会帮你整理成正式文档并创建到智库，创建后自动关联回当前工单 #${taskId}。`,
    });
  }, [searchParams, requestNewConversation, setChatContext, setChatMode, setSearchParams]);

  // 转发卡片（ORS-1086）：进「我要摇人」即预置本页的分享卡片。
  // 企微无 JS-SDK，只能读 head（setShareMeta 写 og 标签）；微信内再由 JS-SDK 精确指定
  // 标题/描述/logo，转发出去不再是一张空白卡片。
  useEffect(() => {
    const title = '摇人吧 · 机器人行业问题求助';
    const desc = '有问题就摇人：提单、跟踪、闭环，全程有回报。';
    setShareMeta({ title, description: desc });
    void setupWechatShare({ title, desc, link: window.location.href, imgUrl: shareImageUrl() });
  }, []);

  /** 点「暂不」/遮罩：只关弹窗，保持当前对话不动 */
  const handleVehicleCancel = useCallback(() => {
    setVehicleDialogVisible(false);
    setVehicleConfirming(false);
  }, []);

  const handleVehicleEdit = useCallback(() => {
    if (!canEditVehicleInfo || vehicleQrcodeId === null || vehicleConfirming) return;
    setVehicleDialogVisible(false);
    navigate(`/admin/info-entry/${vehicleQrcodeId}`);
  }, [canEditVehicleInfo, vehicleQrcodeId, vehicleConfirming, navigate]);

  /** 点「确认」：另起一个空白会话（这次扫码专用），再把车辆上下文投给 ChatPanel 注入引导消息 */
  const handleVehicleConfirm = useCallback(() => {
    const info = vehicleInfo;
    if (!info) return;
    setVehicleConfirming(true);
    // 两次 store 更新会被 React 批到同一次 render：ChatPanel 中「清空对话」的 effect 声明在
    // 「注入引导消息」的 effect 之前，因此顺序是先清空、再追加，引导消息不会被清空动作冲掉。
    requestNewConversation();
    setVehicleContext(info);
    setVehicleDialogVisible(false);
  }, [vehicleInfo, requestNewConversation, setVehicleContext]);

  return (
    <div className="app-shell">
      <SubscriptionReminder username={username} />
      {/* 内容区（抽屉打开时右挤）。
          ChatPanel 始终 mounted（showHistory 时 display:none 隐藏而非卸载，
          避免切历史后回来消息丢失 */}
      <div className={`app-shell__content ${drawerOpen ? 'is-shifted' : ''}`}>
        <div className="chat-view">
          <Navbar
            title={<span className="call-navbar-title">{conversationTitle}</span>}
            fixed
            left={
              <div style={{ display: 'flex', alignItems: 'center', gap: 4 }}>
                <button className="navbar-menu-btn" onClick={() => setDrawerOpen(!drawerOpen)} aria-label="会话列表">
                  <Menu size={20} strokeWidth={2} />
                </button>
                <button
                  className="navbar-history-btn"
                  onClick={() => navigate('/knowledge/contribute')}
                  aria-label="补充知识"
                  title="补充知识，审核通过有奖励"
                >
                  <BookOpen size={20} strokeWidth={2} />
                </button>
              </div>
            }
            right={
              <div style={{ display: 'flex', alignItems: 'center', gap: 8 }}>
                <button className="navbar-history-btn" onClick={() => navigate('/call/history')} aria-label="历史工单">
                  <CalendarDays size={20} strokeWidth={2} />
                  {unread > 0 && <span className="navbar-history-badge">{unread > 99 ? '99+' : unread}</span>}
                </button>
                <UserAvatarMenu />
              </div>
            }
          />
          <AnnouncementBar onOpen={() => setActivityOpen(true)} />
          <div className="call-full-chat">
            <ChatPanel scene="call" />
          </div>
        </div>
      </div>
      {/* 会话抽屉 + 遮罩 */}
      <ConversationDrawer visible={drawerOpen} onClose={() => setDrawerOpen(false)} />
      <ActivityCenterDrawer visible={activityOpen} onClose={() => setActivityOpen(false)} />
      {/* 车体扫码进入：车辆信息确认（仅该码「已发布/已出厂」时出现，用户关掉后本次访问不再弹） */}
      <VehicleConfirmDialog
        visible={vehicleDialogVisible}
        info={vehicleInfo}
        confirming={vehicleConfirming}
        canEdit={canEditVehicleInfo}
        onConfirm={handleVehicleConfirm}
        onEdit={handleVehicleEdit}
        onCancel={handleVehicleCancel}
      />
      {/* 新人红包（ORS-1086）：仅新关注公众号且未领过的用户可见；领取后跳「我的奖励」自行提现 */}
      <NewcomerBonusDialog
        visible={bonusVisible}
        status={bonusStatus}
        onClose={() => setBonusVisible(false)}
        onClaimed={() => {
          setBonusVisible(false);
          navigate('/rewards');
        }}
      />
    </div>
  );
}
