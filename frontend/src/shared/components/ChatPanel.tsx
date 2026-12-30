// 可复用 AI 对话面板 — 提单 Agent（/api/ai/qa/ask/stream）
// 用于「我要摇人」页面：诊断+提单。系统任务页面不再使用 ChatPanel。
import { memo, useState, useEffect, useRef, useCallback, useMemo, Fragment, type ReactNode, type CSSProperties } from 'react';
import { createPortal } from 'react-dom';
import { useNavigate } from 'react-router-dom';

import { Textarea, Toast, Popup, Tag, Loading, Popover } from 'tdesign-mobile-react';
import { ArrowUp, Plus, MessageSquarePlus, TicketPlus, Paperclip, ThumbsUp, ThumbsDown, Copy, Pencil, Check, X, FolderClosed, User, CheckCircle2, Globe, FileText, Download, Wrench, BookOpen, Newspaper, ChevronRight } from 'lucide-react';
import { DatePicker } from 'antd';
import dayjs from 'dayjs';
import { useAuthStore } from '@/stores/auth';
import { useWorkbenchStore, type VehicleContext } from '@/stores/workbench';
import API_CONFIG, { ENV_PREFIX } from '@/config/api';
import { toAppUrl } from '@/shared/utils/markdown';
import { qaUploadStream, generateSessionId, trackSession, fetchWithAuth, qaPrepareTicket, qaPrepareQuickTicket, qaConfirmTicket, qaClearDraft, qaGetTicketSteps, qaModeConfirm, qaProjectMatch, listAiSkills, listAiReferenceTickets, type TicketDraft, type TicketStep, type ProjectMatchItem, type AiSkill, type AiReferenceTicket } from '@/api/ai';
import { detectLanguage } from '@/shared/utils/clientMode';
import { isQuickUspDraft } from '@/shared/utils/quickTicket';
import { normalizeTicketSteps, pickDefaultTicketStep } from '@/shared/utils/ticketSteps';
import ProjectSelect from '@/shared/components/ProjectSelect';
import KnowledgeDocPanel, { type KnowledgeDocPanelHandle } from '@/shared/components/KnowledgeDocPanel';
import UserSelect from '@/shared/components/UserSelect';
import OnBehalfSelect from '@/shared/components/OnBehalfSelect';
import QuickVersionSheet, { type QuickVersionPick } from '@/shared/components/QuickVersionSheet';
import QuickTicketConfirmModal from '@/shared/components/QuickTicketConfirmModal';
import type { OnBehalfCandidate } from '@/api/ticket';
import RedispatchCandidateList from '@/shared/components/RedispatchCandidateList';
import type { SpecDocDraft } from '@/shared/components/SpecDocField';
import TicketShareDocSetting from '@/shared/components/TicketShareDocSetting';
import { createTicket, reDispatchTicket, uploadCommentAttachment, fetchRedispatch, type RedispatchCandidate } from '@/api/ticket';
import { downloadCallArtifact, parseChatArtifacts, type ChatArtifact } from '@/api/callArtifacts';

/** 远程方式选项（摇人→转工单确认弹窗 与 系统任务新建弹窗 共用）：
 *  默认空（无需远程，存 metadata_info.remote_type=null），可选 ToDesk / 向日葵 / 其他。
 *  截图作为工单附件随建单一并落库（走 uploadCommentAttachment 拿 object_path → attachments 数组）。 */
const REMOTE_TYPE_OPTIONS: { value: string; label: string }[] = [
  { value: '', label: '无需远程（默认）' },
  { value: 'todesk', label: 'ToDesk' },
  { value: 'sunflower', label: '向日葵' },
  { value: 'other', label: '其他' },
];
import { parseBackendDayjs, formatBackendTime } from '@/shared/utils/time';
import { formatChatDividerTime, shouldShowTimeDivider } from '@/shared/utils/chatTimeDivider';
import type { UserItem } from '@/api/users';
import { createConversation, getConversation, appendMessage, readAiSessionId, updateMessageContent, updateConversationMeta, readVehicleTag } from '@/api/conversation';
import { createRequest } from '@/api/client';
import { kickToLogin, isKickingToLogin } from '@/shared/utils/session';
import { compressImage, getImageSize, isLowResolutionSize } from '@/shared/utils/imageCompress';
import shareThumbUrl from '@/shared/assets/share-thumb.png?inline';
import { dedupeFileNames } from '@/shared/utils/uniqueFileNames';
import { useInertiaScroll } from '@/shared/hooks/useInertiaScroll';
import MarkdownRenderer from '@/shared/components/MarkdownRenderer';
import AnswerFeedbackSheet, { type FeedbackPayload } from '@/shared/components/AnswerFeedbackSheet';
import {
  fetchFeedbackConfig,
  fetchMyReactions,
  submitAnswerFeedback,
  submitReaction,
  type ReactionSentiment,
} from '@/api/feedback';
import {
  getFeedbackPromptState,
  markFeedbackDone,
  markFeedbackPrompt,
} from '@/shared/utils/feedbackPromptStore';
import { shouldOfferAnswerFeedback } from '@/shared/utils/feedbackGate';
import ImageLightbox from '@/shared/components/ImageLightbox';
import SuggestedQuestions from '@/shared/components/SuggestedQuestions';
import { pickRandomQuestions, matchQuestions } from '@/shared/data/suggestedQuestions';
import { STATUS_DISPLAY_MAP, TICKET_TYPE_DISPLAY_MAP } from '@/shared/constants/ticket';

interface SpeechRecognitionResultEvent {
  resultIndex: number;
  results: ArrayLike<ArrayLike<{ transcript: string }>>;
}

interface SpeechRecognitionLike {
  lang: string;
  continuous: boolean;
  interimResults: boolean;
  onresult: ((e: SpeechRecognitionResultEvent) => void) | null;
  onerror: (() => void) | null;
  onend: (() => void) | null;
  start: () => void;
  stop: () => void;
}

type SpeechRecognitionCtor = new () => SpeechRecognitionLike;

const SR: SpeechRecognitionCtor | undefined =
  (window as unknown as { SpeechRecognition?: SpeechRecognitionCtor }).SpeechRecognition ??
  (window as unknown as { webkitSpeechRecognition?: SpeechRecognitionCtor }).webkitSpeechRecognition;

export type ChatScene = 'call' | 'tasks';

interface Message {
  id: string;
  role: 'user' | 'assistant';
  content: string;
  timestamp: string;
  imageUrl?: string;
  // 非图片附件（zip/日志/文档等）：url 为后端返回的预签名 URL（上传成功后回填/恢复时带），上传中无 url
  attachment?: { name: string; size: number; url?: string } | null;
  // 乐观上传进度：附件气泡内嵌进度遮罩；failed=上传失败红色遮罩
  uploading?: boolean;
  percent?: number;
  failed?: boolean;
  reaction?: 'like' | 'dislike' | null;
  // 回答反馈（1203）：本气泡是否展示「回答不满意？点此反馈」入口；
  // 提交反馈后置 feedbackDone 隐藏入口（同一条回答只反馈一次）
  feedbackPrompt?: boolean;
  feedbackDone?: boolean;
  // 过程提示（1204）：联网搜索/工具执行等阶段文案，来自 SSE status 事件；
  // 有内容后不再展示（占位块只在 content 为空时渲染）
  statusText?: string;
  // 流式输出进行中标记：true 时气泡仍实时 Markdown 渲染文字/格式，媒体以占位代替防抖，
  // 完成后置 false 走完整 Markdown 渲染（含真实图片/视频）；用于区分流式中间态
  streaming?: boolean;
  // 附件上传后的 AI 占位阶段（对应 sendWithFile 动态占位）：analyzing_image=识别图片中，analyzing_file=分析文件，thinking=思考中。
  // generating_ticket=提单生成工单草稿中（LLM 的「好的」被抑制，弹窗前显示动画）。
  // 设置后气泡渲染 chat-bubble__typing 动态动画（同纯文字「思考中」），不写入 content（content 留空）
  phase?: 'analyzing_image' | 'analyzing_file' | 'thinking' | 'generating_ticket';
  // 任务 Agent 专属：工单概览 / 信息不足提示（长文本可展开）
  subtype?: 'ticket_overview' | 'missing_hint';
  // 项目编号题候选（prepare not_ready+project_ask）：气泡下方渲染可点按钮，
  // 点击=以用户身份发送序号，走编号还原→预填→自动弹窗既有链路；答后整组禁用
  project_choices?: Array<{ index: number; name: string; code?: string }> | null;
  // 车型追问/开场引导选项（0930）：气泡下方渲染可点按钮（不带序号），点击=发送
  // 选项全文（源自知识库，下轮检索 query 质量更好）；答后整组禁用，所选加深
  vehicle_choices?: Array<string> | null;
  // 折叠的剩余类目（1012 v2）：仅开场题带，点「展开全部」后并入按钮组渲染
  vehicle_collapsed?: Array<string> | null;
  // 本轮检索命中的操作手册（ORS-1082）：气泡下方渲染手册入口，点击在线看全文
  vehicle_manuals?: Array<{ title: string; url: string }> | null;
  // Skill 生成文件（如科钛二维码地图）：气泡下方渲染下载卡片
  artifacts?: ChatArtifact[] | null;
  // 开场大方向引导题标记：题面大字渲染（区别于追问条的普通题面）
  vehicleOpening?: boolean;
  // 车型资料引导条标记（1012）：题面走普通渲染、不显示「其他情况」提示语
  // （该提示语只属于「您遇到了什么问题」这类大方向题，引导条下面挂会误导）
  vehicleGuide?: boolean;
  // 车辆确认气泡标记（1014）：扫码确认后立即插入（confirm 响应前），
  // confirm 成功时把车型介绍按钮回填到这条气泡上（合并展示，不再另开一条）
  vehicleConfirm?: boolean;
  // 后端落库的 assistant 消息 DB id（event:message_created 回传）。不替换气泡 id
  // （流式闭包持续以本地 id 引用），仅作 mergeDbMessages 对账锚点——打字机排空
  // 未完时 content 与 DB 全文不等，role+content 匹配会失手产生幽灵重复气泡
  dbId?: string;
  // 工单确认后的概览气泡：confirm 成功时构造，DB 持久化（metadata_.kind='ticket_overview'）
  ticket_overview?: {
    db_id: number;
    ticket_id: string;
    title: string;
    type?: string;
    priority?: string;
    project?: string;
    contact?: string;
    description?: string;
    created_at?: string;
    assigned_to_name?: string; // 派单完成后轮询填充 + 回写 DB
    // 二次派单感知增强（M3）：派单结果提醒一句话摘要（轮询到 redispatch.result 时生成并回写 DB）
    redispatch_tip?: string;
  };
}

function tipFromRedispatchResult(result?: { tip_detail?: string | null } | null): string | undefined {
  const t = (result?.tip_detail || '').trim();
  return t || undefined;
}

const uid = () => Date.now().toString() + Math.random().toString(36).slice(2, 6);

/** 居中时间节点显示阈值（ORS-1551）：相邻消息间隔 ≥ 1 分钟才插入 */
const CHAT_TIME_DIVIDER_GAP_MS = 60 * 1000;

/** 附件代理下载 URL：前端通过后端代理读取 MinIO 对象（/api/call/files/{object_path}），
 *  不用预签名 URL（其 host=MINIO_ENDPOINT=localhost:9000，生产浏览器访问不了 → 碎图）。 */
const attachmentUrl = (objectPath: string) => `${API_CONFIG.CALL.BASE_URL}/files/${objectPath}`;

// 工单请求封装（模块级单例）：支持 skipCache、token 自动注入、401 刷新重试。
// 与 fetchWithAuth（仅 fetch + 自动认证）不同，createRequest 还带 GET 缓存语义，
// 因此 skipCache 是其合法选项；fetchWithAuth 不支持该参数。
const tasksRequest = createRequest(API_CONFIG.TASKS.BASE_URL, '工单服务');

/** 待发送附件类型：file 与预览 url 绑定为单一对象（与 ChatPanel 内 pendingItems 一致） */
type PendingItem = { file: File; url?: string };

/**
 * 对同一批待发送附件去重命名：截图工具等场景多张图常带相同默认名（如 image.png），
 * 若原样上传，后端对象名由 `{session_id}/{filename}` 决定，同名会被 MinIO 覆盖写 →
 * 回显时所有气泡都指向最后一张图。这里复用讨论区的 dedupeFileNames 保证文件名唯一，
 * 预览 objectURL 复用原值（重命名不改变字节内容）。
 */
const dedupePendingItems = (items: PendingItem[]): PendingItem[] => {
  if (items.length < 2) return items;
  const files = dedupeFileNames(items.map((it) => it.file));
  return files.map((f, i) => {
    const orig = items[i];
    return f === orig.file ? orig : { file: f, url: orig.url };
  });
};

/**
 * AI 回复文本清洗（流式定稿 / 持久化 / 历史恢复统一入口）。
 * LLM 输出协议为「JSON 状态块 + 正文」，后端按边界切流；边界判定失败 / max_tokens 截断时
 * JSON 残片（{"action":...}、``` 围栏、游离 }）会泄漏进正文。此处统一剥除：
 * 剥不出正文 → 返回 ''（交由空内容兜底），杜绝残破 JSON / 带 } 的回复上屏。
 */
const sanitizeAiText = (raw: string): string => {
  let t = (raw ?? '').trim();
  if (!t) return '';
  // 1) 剥 fenced JSON 头：```json {...} ``` / ``` {...} ```
  t = t.replace(/^```(?:json)?\s*\{[\s\S]*?\}\s*```/, '').trim();
  // 2) 剥裸 JSON 头：{"action":...}（括号深度跟踪，容错嵌套与字符串内括号）
  if (t.startsWith('{') && t.slice(0, 400).includes('"action"')) {
    let depth = 0, inStr = false, esc = false, end = -1;
    for (let i = 0; i < t.length; i++) {
      const ch = t[i];
      if (esc) { esc = false; continue; }
      if (ch === '\\' && inStr) { esc = true; continue; }
      if (ch === '"') { inStr = !inStr; continue; }
      if (inStr) continue;
      if (ch === '{') depth++;
      else if (ch === '}') { depth--; if (depth === 0) { end = i; break; } }
    }
    if (end >= 0) {
      t = t.slice(end + 1).trim();
    } else {
      // JSON 未闭合（LLM 截断泄漏）：整体视为异常，不显示残破 JSON
      return '';
    }
  }
  // 3) 剥游离残留前缀：} （LLM 多输出的闭合括号）
  const strippedBraces = t.replace(/^(?:\s*\}\s*)+/, '');
  // 剥孤立 fence 残留行：``` 单独出现（后无语言标记，非代码块）
  const result = strippedBraces.replace(/^```\s*\n?(?![a-zA-Z])/, '').trim();
  return result;
};

/** 流式中间态判定：疑似 LLM 协议 JSON 头泄漏，流式期间以占位代替上屏。
 *  判定与 sanitizeAiText 对齐，避免误伤正常回复：
 *  - 裸 JSON 头：{ 开头且前 400 字符含 "action" 字段（正文里 { 举例不含 action，不误判）
 *  - fenced JSON 头：```json / 无语言标记 ``` 紧跟 {（```python 等带语言标记的代码块属正常回复，不占位） */
const looksLikeJsonHead = (text: string): boolean => {
  const t = text.trimStart();
  if (t.startsWith('{') && t.slice(0, 400).includes('"action"')) return true;
  return /^```(?:json)?\s*\{/.test(t);
};

/** DB 会话消息 → 前端 Message：附件恢复 + AI 文本清洗 + 空白 AI 气泡过滤（历史异常数据不上屏） */
/** 存量扫码会话自愈：会话里有车型引导消息（vehicle_confirm）但 metadata 缺
 *  vehicle 角标（角标功能上线前的老会话）→ 从确认气泡 key-value 行提取车型名
 *  回填 metadata。fire-and-forget：补写成功后下次拉列表即有角标，无需 SQL。 */
function selfHealVehicleBadge(
  full: { id: number; metadata_: string | null; messages?: Array<{ content: string; metadata_?: string | null }> },
): void {
  if (readVehicleTag(full)) return;
  const confirmMsg = (full.messages || []).find((m) => (m.metadata_ || '').includes('vehicle_confirm'));
  if (!confirmMsg) return;
  const vehicle = /车型\*\*：(.+)/.exec(confirmMsg.content)?.[1]?.trim();
  if (!vehicle) return;
  let meta: Record<string, unknown> = {};
  try {
    let obj: unknown = full.metadata_ ? JSON.parse(full.metadata_) : {};
    if (typeof obj === 'string') obj = JSON.parse(obj);
    if (obj && typeof obj === 'object') meta = obj as Record<string, unknown>;
  } catch { /* 空 metadata 兜底 */ }
  meta.vehicle = vehicle;
  void updateConversationMeta(full.id, meta);
}

const mapDbMessages = (
  full: { messages?: Array<{ id: number; role: string; content: string; created_at: string; file_urls?: string | null; message_type?: string; metadata_?: string | null }> },
): Message[] => {  // metadata_ 经后端 safe_json_dumps 二次编码：可能是 对象 或 嵌套字符串，统一解析两次得到对象
  const parseMeta = (s?: string | null): Record<string, unknown> | null => {
    if (!s) return null;
    try {
      let v: unknown = JSON.parse(s);
      if (typeof v === 'string') v = JSON.parse(v);
      return (v && typeof v === 'object') ? (v as Record<string, unknown>) : null;
    } catch { return null; }
  };
  // 历史数据自愈：旧版后端幂等查询漏匹配时同一轮 user 消息可能落了两行
  // （同 client_message_id，一行前端写入、一行后端代建）。读取时按幂等键去重，
  // 保留先落库的那行，避免问答记录重复出现同一句用户提问 / 气泡顺序错乱。
  const seenUserClientIds = new Set<string>();
  const mapped = (full.messages || [])
    .flatMap((m) => {
      // 工单概览气泡：metadata_.kind==='ticket_overview'（content 存工单 JSON）
      const meta = parseMeta(m.metadata_);
      if (m.role === 'user') {
        const cid = typeof meta?.client_message_id === 'string' ? meta.client_message_id.trim() : '';
        if (cid) {
          if (seenUserClientIds.has(cid)) return [];
          seenUserClientIds.add(cid);
        }
      }
      if (meta?.kind === 'ticket_overview') {
        try {
          const ov = JSON.parse(m.content) as NonNullable<Message['ticket_overview']>;
          return [{
            id: String(m.id),
            role: 'assistant' as const,
            content: '',
            timestamp: m.created_at,
            subtype: 'ticket_overview' as const,
            ticket_overview: ov,
          }];
        } catch { /* 解析失败降级为普通文本 */ }
      }
      const msg: Message = {
        id: String(m.id),
        role: m.role as 'user' | 'assistant',
        content: m.role === 'assistant' ? sanitizeAiText(m.content) : m.content,
        timestamp: m.created_at,
      };
      // 项目题候选持久化恢复（metadata_.project_choices，后端 SSE/prepare 落库）：
      // 切会话/刷新重拉历史后按钮仍可渲染（本地 state 丢失不再导致按钮消失）
      const pc = meta?.project_choices;
      if (Array.isArray(pc) && pc.length > 0) {
        msg.project_choices = pc as NonNullable<Message['project_choices']>;
      }
      // 车型引导持久化恢复：追问选项（metadata_.vehicle_choices，后端 SSE 落库）+
      // 开场题/确认气泡（1014 前端落库，见 registerVehicleModeNow）——按钮组、
      // 折叠区、题面样式全部按 metadata 重建，切会话/刷新后引导不丢
      const vc = meta?.vehicle_choices;
      if (Array.isArray(vc) && vc.length > 0) {
        msg.vehicle_choices = vc as NonNullable<Message['vehicle_choices']>;
      }
      const vcol = meta?.vehicle_collapsed;
      if (Array.isArray(vcol) && vcol.length > 0) {
        msg.vehicle_collapsed = vcol as NonNullable<Message['vehicle_collapsed']>;
      }
      // 相关操作手册恢复（ORS-1082）：后端落库 key 是 vehicle_sop_docs，
      // 前端兜底落库用 vehicle_manuals——两个都读，切会话/刷新后入口不丢。
      const vman = meta?.vehicle_manuals ?? meta?.vehicle_sop_docs;
      if (Array.isArray(vman) && vman.length > 0) {
        msg.vehicle_manuals = vman as NonNullable<Message['vehicle_manuals']>;
      }
      const artifacts = parseChatArtifacts(meta?.artifacts);
      if (artifacts) msg.artifacts = artifacts;
      if (meta?.vehicle_opening) msg.vehicleOpening = true;
      if (meta?.vehicle_guide) msg.vehicleGuide = true;
      if (meta?.vehicle_confirm) msg.vehicleConfirm = true;
      // 回答反馈入口恢复（1204）：入口是前端概率决定、后端不落库；
      // 切系统任务/刷新重建消息后按 DB id 从 localStorage 恢复，避免入口消失。
      if (m.role === 'assistant') {
        const fs = getFeedbackPromptState(msg.id);
        if (fs === 'prompt') msg.feedbackPrompt = true;
        else if (fs === 'done') msg.feedbackDone = true;
      }
      const extraMsgs: Message[] = [];
      if (m.file_urls) {
        try {
          const files = JSON.parse(m.file_urls) as Array<{ filename: string; object_path?: string; size?: number; isImage?: boolean }>;
          files.forEach((f, i) => {
            if (!f.object_path) return;
            const url = attachmentUrl(f.object_path);
            if (i === 0) {
              // 第一个文件填入主消息气泡
              if (f.isImage) msg.imageUrl = url;
              else msg.attachment = { name: f.filename, size: f.size ?? 0, url };
            } else {
              // 其余文件各创建独立气泡（与实时上传一致，每个文件单独显示）
              extraMsgs.push({
                id: `${String(m.id)}-${i}`,
                role: m.role as 'user' | 'assistant',
                content: '',
                timestamp: m.created_at,
                imageUrl: f.isImage ? url : undefined,
                attachment: f.isImage ? null : { name: f.filename, size: f.size ?? 0, url },
              });
            }
          });
        } catch { /* ignore */ }
      }
      return [msg, ...extraMsgs];
    });
  // producer 后台生成中：最后一条 assistant content 空（首 token 前），标记 streaming 保留显示。
  // 配合会话加载后的轮询，producer 完成后 content 非空，轮询自动更新为完整回复。
  for (let i = mapped.length - 1; i >= 0; i--) {
    if (mapped[i].role === 'assistant') {
      if (!mapped[i].content.trim() && !mapped[i].subtype) {
        mapped[i] = { ...mapped[i], streaming: true };
      }
      break;
    }
  }
  // 空白 AI 气泡（历史异常落库的空内容/纯空白）不恢复显示；但 streaming 占位（producer 生成中）保留
  return mapped.filter((m) => m.role !== 'assistant' || m.subtype === 'ticket_overview' || m.content.trim().length > 0 || m.streaming);
};

/** 回填本会话的 👍/👎 状态（消息 id 优先用 dbId，DB 快照消息 id 即 DB id）。 */
const applyReactions = (
  msgs: Message[],
  reactions: Record<string, ReactionSentiment>,
): Message[] => msgs.map((m) => {
  if (m.role !== 'assistant') return m;
  const s = reactions[String(m.dbId || m.id)];
  return s === 'like' || s === 'dislike' ? { ...m, reaction: s } : m;
});

/** 增量合并：以本地 prev 的顺序/身份为基准并入 DB 快照 fresh，永不整体覆盖（根治
 *  「刷新/轮询拿 DB 顺序整体替换 → 回答跳到问题上方/乐观气泡丢失」一类问题）。
 *  - id 命中 → 用 DB 版本更新内容/状态（React key 不变，不闪动）；
 *  - 乐观用户气泡兜底：发送中气泡仍是本地 uid，DB 落库后 id 不同 → 按 role+content
 *    匹配同一条（仅非空内容，附件空气泡不参与），避免重复气泡；
 *  - 工单概览气泡：DB 快照缺本地乐观字段，仅同步派单状态（不可整体替换）；
 *  - prev 独有（尚未落库的乐观消息）永不丢弃；DB 新增按 DB 顺序追加尾部。 */
const mergeDbMessages = (prev: Message[], fresh: Message[]): Message[] => {
  const used = new Set<number>();
  const merged = prev.map((m) => {
    let idx = fresh.findIndex((f, i) => !used.has(i) && String(f.id) === String(m.id));
    // dbId 锚点（message_created 回传）：打字机排空未完时 content 与 DB 全文不等，
    // role+content 匹配失手 → 重复气泡。先按 dbId 精准对账，content 匹配退居兜底。
    if (idx < 0 && m.dbId) {
      idx = fresh.findIndex((f, i) => !used.has(i) && String(f.id) === String(m.dbId));
    }
    // 乐观消息（本地临时 id）兜底：user/assistant 统一按「角色 + 内容」匹配 DB 记录。
    // 此前 assistant 无内容兜底，而本地 AI 气泡的临时 id 历史上未回写 DB id → 切回会话
    // 触发合并时 DB 侧回复全部匹配不上，被当作新消息整段追加到尾部（幽灵重复回复）。
    if (idx < 0 && !m.subtype && m.content) {
      idx = fresh.findIndex((f, i) => !used.has(i) && f.role === m.role && !f.subtype && f.content === m.content);
    }
    // 工单概览气泡兜底：本地乐观气泡 id 与 DB 不一致时，按关联工单 db_id 匹配
    if (idx < 0 && m.subtype === 'ticket_overview' && m.ticket_overview?.db_id) {
      idx = fresh.findIndex((f, i) => !used.has(i) && f.ticket_overview?.db_id === m.ticket_overview!.db_id);
    }
    if (idx < 0) return m;
    used.add(idx);
    const f = fresh[idx];
    if (m.subtype === 'ticket_overview' && m.ticket_overview && f.ticket_overview) {
      return { ...m, ticket_overview: { ...m.ticket_overview, assigned_to_name: f.ticket_overview.assigned_to_name } };
    }
    // 本地独有状态（项目题候选按钮）DB 快照没有：以 DB 版为主体但保留，
    // 否则任何 merge 触发（切回校正/producer 轮询/首轮同步）都会把按钮替换掉
    const base = m.project_choices ? { ...f, project_choices: m.project_choices } : f;
    // 回答反馈入口/👍👎 态度：本地刚决策出、DB 快照还没有恢复时保留，别被 merge 打掉
    let out = base;
    if (m.vehicle_choices?.length && !out.vehicle_choices?.length) {
      out = { ...out, vehicle_choices: m.vehicle_choices };
    }
    if (m.vehicle_manuals?.length && !out.vehicle_manuals?.length) {
      out = { ...out, vehicle_manuals: m.vehicle_manuals };
    }
    if (m.artifacts?.length && !out.artifacts?.length) out = { ...out, artifacts: m.artifacts };
    if (m.statusText && !out.statusText) out = { ...out, statusText: m.statusText };
    if (m.feedbackPrompt && !out.feedbackPrompt) out = { ...out, feedbackPrompt: true };
    if (m.reaction && !out.reaction) out = { ...out, reaction: m.reaction };
    return out;
  });
  fresh.forEach((f, i) => { if (!used.has(i)) merged.push(f); });
  return merged;
};

// 单条消息气泡（React.memo）：流式期间仅最后一条 content/streaming 变化，历史消息跳过整列表重渲染，消除抖动
// iPhone=程序化选区必弹系统拷贝菜单（与我们的菜单叠加成双菜单，H5 无法关闭）
// → 长按只弹我们的菜单（复制/多选/选择文字），部分复制走「选择文字」全屏页
const IS_IOS = /iPad|iPhone|iPod/.test(navigator.userAgent)
  || (navigator.platform === 'MacIntel' && navigator.maxTouchPoints > 1);

// 鼠标主环境（hover + 精细指针，与 global.css 放开正文拖选的媒体查询同口径）：
// 右键弹操作菜单、且长按链不生效的环境。触屏（含触屏笔）仍走长按交互。
const IS_MOUSE_PRIMARY = typeof window !== 'undefined'
  && !!window.matchMedia?.('(hover: hover) and (pointer: fine)').matches;

const MessageBubble = memo(function MessageBubble({
  msg, editingId, compact, expandedDesc, onToggleDesc, onToggleReaction, onCopy, onEditStart, onEditChange, onEditSave,   onEditCancel, onImageClick, onOpenTicket, onRedispatch, onProjectChoice, onProjectNone, answered, selectedChoice, onVehicleChoice, vehicleAnswered, vehiclePicked, vehicleExpanded, onToggleVehicleExpand, onOpenSopDoc, onDownloadArtifact,
  selectMode, checked, onCheck, onLongPress, selActive, onOpenFeedback,
}: {
  msg: Message;
  editingId: string | null;
  compact: boolean;
  expandedDesc: boolean;
  onToggleDesc: (id: string) => void;
  onToggleReaction: (id: string, type: 'like' | 'dislike') => void;
  // 回答反馈（1203）：点「点此反馈」或点踩时打开反馈弹层
  onOpenFeedback?: (msg: Message) => void;
  onCopy: (content: string) => void;
  onEditStart: (id: string) => void;
  onEditChange: (id: string, value: string) => void;
  onEditSave: (msg: Message) => void;
  onEditCancel: () => void;
  onImageClick: (url: string) => void;
  onOpenTicket: (dbId: number) => void;
  onRedispatch?: (msgId: string, ov: NonNullable<Message['ticket_overview']>) => void;
  onProjectChoice?: (msgId: string, index: number) => void;
  /** 项目题显式「没有我的项目」：等价于用户直接发这句话（1329） */
  onProjectNone?: (msgId: string) => void;
  // 项目题派生态（由消息序列计算，不持久化）：answered=题后已有用户消息（按钮整组
  // 禁用防重复发序号）；selectedChoice=答复序号对应按钮（加深显示）
  answered?: boolean;
  selectedChoice?: number;
  // 车型选项按钮（0930）：点击=发送选项全文；答后整组禁用，等值全文加深
  onVehicleChoice?: (msgId: string, choice: string) => void;
  vehicleAnswered?: boolean;
  vehiclePicked?: string;
  // 开场题折叠态（1012 v2）：展开后常驻与折叠类目并排渲染，开关文案切「收起」
  vehicleExpanded?: boolean;
  onToggleVehicleExpand?: (msgId: string) => void;
  // 相关操作手册（ORS-1082）：点击手册入口 → 在线查看全文（复用 SOP 抽屉）
  onOpenSopDoc?: (doc: { title: string; url: string }) => void;
  // Skill 生成文件：点击下载卡片 → 鉴权下载
  onDownloadArtifact?: (messageId: string, artifact: ChatArtifact) => void;
  // 转发多选（0911）：多选模式下点击整条切换勾选；长按唤起操作菜单（复制/多选，微信式）
  selectMode?: boolean;
  checked?: boolean;
  onCheck?: (id: string) => void;
  onLongPress?: (id: string, rect: DOMRect, opts?: { selectAll?: boolean }) => void;
  // 长按就地全选（0922 微信式）：本气泡进入选择态（全选高亮+父层手柄）
  selActive?: boolean;
}) {
  // 长按 500ms 唤起操作菜单（复制/多选）。编辑中/流式中不触发；语音长按在输入区不冲突。
  const wrapRef = useRef<HTMLDivElement | null>(null);
  const pressTimerRef = useRef<number | null>(null);
  const clearPress = () => {
    if (pressTimerRef.current !== null) {
      clearTimeout(pressTimerRef.current);
      pressTimerRef.current = null;
    }
  };
  // 长按触发后置真，抑制紧随的 click（防菜单刚弹就误触气泡内部交互）
  const suppressClickRef = useRef(false);
  const canLongPress = !!onLongPress && editingId !== msg.id && !msg.streaming && !msg.uploading && !msg.phase;
  // 长按就地全选（0922 微信式）：selActive 时程序化全选本气泡可见内容——
  // 手柄定位/拖拽由父层按 selectionchange 驱动；容器禁选在此气泡临时放开（CSS）
  useEffect(() => {
    if (!selActive || IS_IOS) return;
    // 规避安卓内核绘制伪影（长按全选瞬间出现「一闪而过、错开的文字副本」）：
    // ① 双 rAF 推迟建选区——先让 chat-sel-active 的放开样式完整走一帧渲染，
    //   避开「样式切换与 addRange 同帧」时内核选择高亮的错位绘制；
    // ② 选区收窄到正文节点（用户消息 __text / AI 消息 markdown-body，回退整气泡），
    //   不含气泡 padding 与操作钮——跨块矩形更少，XWeb 等内核行盒级选区错位概率更低。
    //   复制内容不受影响（正文文本都在这两个节点内，复制跟随选区逻辑不变）。
    let raf1 = 0;
    let raf2 = 0;
    const run = () => {
      const content = wrapRef.current?.querySelector(
        ':scope > .chat-bubble .chat-bubble__text, :scope > .chat-bubble .markdown-body',
      ) ?? wrapRef.current?.querySelector(':scope > .chat-bubble');
      const sel = window.getSelection();
      if (!content || !sel) return;
      const range = document.createRange();
      range.selectNodeContents(content);
      sel.removeAllRanges();
      sel.addRange(range);
    };
    raf1 = requestAnimationFrame(() => {
      raf2 = requestAnimationFrame(run);
    });
    return () => {
      cancelAnimationFrame(raf1);
      cancelAnimationFrame(raf2);
    };
  }, [selActive]);
  return (
    <div
      ref={wrapRef}
      className={`chat-bubble-wrap ${msg.role === 'user' ? 'is-right' : 'is-left'}${selectMode ? ' is-selecting' : ''}${selectMode && checked ? ' is-checked' : ''}${selActive ? ' chat-sel-active' : ''}${msg.streaming ? ' notranslate' : ''}`}
      data-msg-id={msg.id}
      onPointerDown={canLongPress && !selectMode ? (e) => {
        // 鼠标不走长按链：PC 上按住 500ms 会误触发「就地全选+菜单」（截图选中全文的
        // 根因），且原生拖选已由 CSS 在 hover+精指针环境放开，右键弹同款菜单（下方）
        if (e.pointerType === 'mouse') return;
        // 仅主键/触摸；移动指针滑出取消
        if (e.button !== 0) return;
        clearPress();
        pressTimerRef.current = window.setTimeout(() => {
          suppressClickRef.current = true;
          const rect = (wrapRef.current?.querySelector(':scope > .chat-bubble')
            ?? wrapRef.current)?.getBoundingClientRect();
          if (rect) onLongPress?.(msg.id, rect);
          if (navigator.vibrate) navigator.vibrate(15);
        }, 500);
      } : undefined}
      onContextMenu={canLongPress && !selectMode ? (e) => {
        // PC 右键 = 同款操作菜单（复制/多选，微信 PC 版习惯）：不触发就地全选，
        // 局部复制由原生拖选完成（右键前已选中的区段=「复制跟随选区」）。
        // 触屏长按也会派发 contextmenu——非鼠标环境直接放行，冒泡到消息区
        // 容器统一 preventDefault，避免与长按菜单重复弹出。
        if (!IS_MOUSE_PRIMARY) return;
        e.preventDefault();
        const rect = (wrapRef.current?.querySelector(':scope > .chat-bubble')
          ?? wrapRef.current)?.getBoundingClientRect();
        if (rect) onLongPress?.(msg.id, rect, { selectAll: false });
      } : undefined}
      onPointerUp={clearPress}
      onPointerLeave={clearPress}
      onPointerCancel={clearPress}
      // 长按弹菜单后松手的那次 click 在捕获阶段吞掉——此时 selectMode 未开，气泡内
      // 图片/工单卡自己的 onClick 先于 wrap 的 bubble onClick 触发，bubble 阶段拦不住
      onClickCapture={(e) => {
        if (suppressClickRef.current) {
          suppressClickRef.current = false;
          e.preventDefault();
          e.stopPropagation();
        }
      }}
      onClick={selectMode ? () => onCheck?.(msg.id) : undefined}
    >
      {selectMode && (
        <div className={`chat-select-check${checked ? ' is-on' : ''}`} aria-hidden>
          {checked && <Check size={14} strokeWidth={3} />}
        </div>
      )}
      <div className={`chat-bubble ${msg.role === 'user' ? 'is-user' : 'is-ai'}`}>
        {msg.imageUrl && (
          <div className="chat-bubble__media">
            <img
              src={msg.imageUrl}
              alt="附件"
              className="chat-bubble__img"
              onClick={() => { if (!msg.uploading && !msg.failed && msg.imageUrl) onImageClick(msg.imageUrl); }}
            />
            {msg.uploading && (
              <div className="chat-bubble__media-overlay">
                <span className="chat-bubble__media-spinner" />
                <span className="chat-bubble__media-percent">{msg.percent ?? 0}%</span>
              </div>
            )}
            {msg.failed && (
              <div className="chat-bubble__media-overlay is-failed">
                <span className="chat-bubble__media-failtext">上传失败</span>
              </div>
            )}
          </div>
        )}
        {msg.attachment && (
          <div
            className={`chat-bubble__file${msg.failed ? ' is-failed' : ''}`}
            onClick={() => { if (!msg.uploading && !msg.failed && msg.attachment?.url) window.open(msg.attachment.url, '_blank', 'noopener,noreferrer'); }}
            role={msg.attachment?.url && !msg.uploading && !msg.failed ? 'button' : undefined}
            style={{ cursor: msg.attachment?.url && !msg.uploading && !msg.failed ? 'pointer' : 'default' }}
          >
            <Paperclip size={16} strokeWidth={1.8} className="chat-bubble__file-icon" />
            <span className="chat-bubble__file-name">{msg.attachment.name}</span>
            {msg.failed ? (
              <span className="chat-bubble__file-fail">上传失败</span>
            ) : msg.uploading ? (
              <span className="chat-bubble__file-percent">{msg.percent ?? 0}%</span>
            ) : (
              <span className="chat-bubble__file-size">
                {msg.attachment.size >= 1024 * 1024
                  ? `${(msg.attachment.size / 1024 / 1024).toFixed(1)} MB`
                  : `${Math.max(1, Math.round(msg.attachment.size / 1024))} KB`}
              </span>
            )}
            {msg.uploading && (
              <div className="chat-bubble__file-track">
                <div className="chat-bubble__file-fill" style={{ width: `${msg.percent ?? 0}%` }} />
              </div>
            )}
          </div>
        )}
        {editingId === msg.id ? (
          <Textarea
            value={msg.content}
            autosize={{ minRows: 1, maxRows: 6 }}
            onChange={(v) => onEditChange(msg.id, String(v))}
          />
        ) : msg.role === 'assistant' ? (
          msg.phase ? (
            // 附件上传后的动态占位（同纯文字「思考中」打字动画）：phase 决定文案
            (() => {
              const text = msg.statusText || (msg.phase === 'thinking' ? '思考中…'
                : msg.phase === 'generating_ticket' ? '正在生成工单，请稍等'
                : (msg.phase === 'analyzing_image' ? '识别图片中' : '正在分析文件'));
              return (
                <div className="chat-bubble__typing" role="status" aria-live="polite" aria-label={`AI ${text}`}>
                  <Loading size="small" />
                  <span className="chat-bubble__typing-text">
                    {Array.from(text).map((ch, i) => (
                      <span key={i} className="chat-bubble__typing-char" style={{ ['--i' as string]: String(i) }}>{ch}</span>
                    ))}
                  </span>
                </div>
              );
            })()
          ) : msg.subtype === 'missing_hint' ? (
            // 信息不足提示气泡（not_ready）：长文本折叠，提供「展开/收起」
            <div className="chat-missing-hint">
              <ClampText
                className="chat-missing-hint__text"
                expanded={expandedDesc}
                onToggle={() => onToggleDesc(msg.id)}
                style={{ whiteSpace: 'pre-wrap' }}
              >
                {msg.content}
              </ClampText>
            </div>
          ) : msg.subtype === 'ticket_overview' && msg.ticket_overview ? (
            // 工单概览气泡：confirm 成功后插入，展示工单详情 + 派单状态，点击进入工单详情页
            <div
              data-testid={`chat-ticket-overview-${msg.ticket_overview.db_id}`}
              className="chat-ticket-overview"
              role="button"
              tabIndex={0}
              title="点击查看工单详情"
              aria-label="点击查看工单详情"
              onClick={() => onOpenTicket(msg.ticket_overview!.db_id)}
              onKeyDown={(e) => {
                if (e.key === 'Enter' || e.key === ' ') {
                  e.preventDefault();
                  onOpenTicket(msg.ticket_overview!.db_id);
                }
              }}
            >
              <div className="chat-ticket-overview__header">
                <FolderClosed size={14} strokeWidth={2} className="chat-ticket-overview__icon" />
                <span className="chat-ticket-overview__id">工单 #{msg.ticket_overview.db_id}</span>
                {msg.ticket_overview.type && <Tag theme="primary">{TICKET_TYPE_LABEL[msg.ticket_overview.type] || msg.ticket_overview.type}</Tag>}
                {msg.ticket_overview.priority && <Tag theme="warning">{msg.ticket_overview.priority}</Tag>}
                <span className="chat-ticket-overview__arrow" aria-hidden>›</span>
              </div>
              <div className="chat-ticket-overview__title">{msg.ticket_overview.title}</div>
              {msg.ticket_overview.project && <div className="chat-ticket-overview__row"><FolderClosed size={12} strokeWidth={2} /> {msg.ticket_overview.project}</div>}
              {msg.ticket_overview.contact && <div className="chat-ticket-overview__row"><User size={12} strokeWidth={2} /> {msg.ticket_overview.contact}</div>}
              {msg.ticket_overview.description && (
                <ClampText
                  className="chat-ticket-overview__desc"
                  expanded={expandedDesc}
                  onToggle={() => onToggleDesc(msg.id)}
                >
                  {msg.ticket_overview.description}
                </ClampText>
              )}
              <div className="chat-ticket-overview__footer">
                {msg.ticket_overview.assigned_to_name ? (
                  <>
                    <span className="chat-ticket-overview__assigned"><CheckCircle2 size={14} strokeWidth={2} /> 已派单 · {msg.ticket_overview.assigned_to_name}</span>
                    {onRedispatch && (
                      <button
                        type="button"
                        className="chat-ticket-overview__redispatch"
                        onClick={(e) => { e.stopPropagation(); onRedispatch(msg.id, msg.ticket_overview!); }}
                      >重新派单</button>
                    )}
                  </>
                ) : (
                  <span className="chat-ticket-overview__dispatching">
                    <i className="dispatch-pulse dispatch-pulse--inline" />派单中…
                  </span>
                )}
              </div>
              {/* 派单提醒单行：标签蓝、正文灰，整卡点击进详情 */}
              {msg.ticket_overview.redispatch_tip && (
                <div className="chat-ticket-overview__tip">
                  <span className="chat-ticket-overview__tip-label">派单提醒：</span>
                  <span className="chat-ticket-overview__tip-text">{msg.ticket_overview.redispatch_tip}</span>
                </div>
              )}
            </div>
          ) : msg.content ? (
            msg.project_choices && msg.project_choices.length > 0 ? (
              // 项目选择题：题面=「head\n\ntail」两段（服务端 0907 版无编号列表），
              // 按钮网格插在两段之间=原列表输出位置。按第一个空行切分，服务端
              // 模板保证恒有空行；无空行异常时按钮退到尾部（head 全量渲染）。
              (() => {
                const splitAt = msg.content.indexOf('\n\n');
                const head = splitAt >= 0 ? msg.content.slice(0, splitAt) : msg.content;
                const tail = splitAt >= 0 ? msg.content.slice(splitAt + 2) : '';
                return (
                  <>
                    <MarkdownRenderer content={head} compact={compact} streaming={msg.streaming} />
                    <div className="chat-proj-choices">
                      {msg.project_choices.map((c) => (
                        <button
                          key={c.index}
                          type="button"
                          className={`chat-proj-choices__btn${answered ? (c.index === selectedChoice ? ' chat-proj-choices__btn--selected' : ' chat-proj-choices__btn--done') : ''}`}
                          disabled={answered}
                          onClick={() => onProjectChoice?.(msg.id, c.index)}
                        >
                          <span className="chat-proj-choices__index">{c.index}</span>
                          <span className="chat-proj-choices__name">{c.name}</span>
                        </button>
                      ))}
                      {/* 1329：显式「没有我的项目」——等价于用户发这句话，
                          继续走弹窗全量搜索（是否勾选兜底由弹窗决定） */}
                      <button
                        type="button"
                        data-testid="chat-proj-none"
                        className="chat-proj-choices__btn chat-proj-choices__btn--none"
                        disabled={answered}
                        onClick={() => onProjectNone?.(msg.id)}
                      >
                        <span className="chat-proj-choices__name">搜索全部项目</span>
                      </button>
                    </div>
                    {tail && <MarkdownRenderer content={tail} compact={compact} streaming={msg.streaming} />}
                  </>
                );
              })()
            ) : msg.vehicle_choices && msg.vehicle_choices.length > 0 ? (
              // 车型追问/开场引导（0930）：题面照常渲染（开场题大字），胶囊
              // 按钮组（自适应宽度，样式对齐交互模拟页）+ 固定提示语。点按钮=
              // 发送选项全文；答后整组禁用、所选实心加深，打字走「其他」不打断。
              (() => {
                const answeredV = vehicleAnswered ?? false;
                const base = msg.vehicle_choices || [];
                const collapsed = msg.vehicle_collapsed || [];
                // 展开态、或「所选就在折叠里」时并排渲染折叠类目——答完后仍能看见
                // 自己点的是哪一条（否则折叠组一收，选中的那条直接消失）
                const showAll = (vehicleExpanded ?? false) || collapsed.includes(vehiclePicked ?? '');
                const shown = showAll ? [...base, ...collapsed] : base;
                return (
                  <>
                    {msg.vehicleOpening ? (
                      <div className="chat-veh-q">{msg.content}</div>
                    ) : (
                      <MarkdownRenderer content={msg.content} compact={compact} streaming={msg.streaming} />
                    )}
                    <div className={`chat-veh-choices${msg.vehicleGuide ? ' chat-veh-choices--intro' : ''}`}>
                      {shown.map((c) => (
                        <button
                          key={c}
                          type="button"
                          className={`chat-veh-chip${msg.vehicleGuide ? ' chat-veh-chip--intro' : ''}${answeredV ? (c === vehiclePicked ? ' chat-veh-chip--selected' : ' chat-veh-chip--done') : ''}`}
                          disabled={answeredV}
                          onClick={() => onVehicleChoice?.(msg.id, c)}
                        >
                          {c}
                        </button>
                      ))}
                    </div>
                    {collapsed.length > 0 && !answeredV && (
                      <button
                        type="button"
                        className="chat-veh-expand"
                        onClick={() => onToggleVehicleExpand?.(msg.id)}
                      >
                        {showAll ? '收起' : `展开全部（还有 ${collapsed.length} 类）`}
                      </button>
                    )}
                    {!msg.vehicleGuide && <div className="chat-veh-hint">若是其他情况，请在下方输入框描述</div>}
                  </>
                );
              })()
            ) : msg.streaming ? (
              // 流式期间实时 Markdown 渲染文字/格式；媒体（图片/视频）由 MarkdownRenderer 用
              // 稳定占位代替（streaming=true），避免流式中间态渲染真实 <img> 反复 remount/重载闪烁；
              // 定稿（streaming=false）后才加载真实媒体。
              <MarkdownRenderer content={msg.content} compact={compact} streaming />
            ) : (
              <MarkdownRenderer content={msg.content} compact={compact} />
            )
          ) : (
            (() => {
              // statusText === '' 表示「首帧等待中」：只转圈不写文案（规划器阶段不先闪「思考中」）
              const text = msg.statusText ?? '思考中…';
              return (
                <div className="chat-bubble__typing" role="status" aria-live="polite" aria-label={text ? `AI ${text}` : 'AI 正在处理'}>
                  <Loading size="small" />
                  <span className="chat-bubble__typing-text">
                    {Array.from(text).map((ch, i) => (
                      <span key={i} className="chat-bubble__typing-char" style={{ ['--i' as string]: String(i) }}>{ch}</span>
                    ))}
                  </span>
                </div>
              );
            })()
          )
        ) : (
          <div className="chat-bubble__text">{msg.content}</div>
        )}

        {/* 相关操作手册（ORS-1082）：本轮检索实际命中的手册文件，点击在线看全文。
            手册清单由服务端随 result 下发（vehicle_sop_docs）——不猜、不写死，
            命中哪篇给哪篇；分叉树直出轮不带（直出来自分叉树本身）。 */}
        {msg.vehicle_manuals && msg.vehicle_manuals.length > 0 && (
          <div className="chat-veh-manuals">
            <div className="chat-veh-manuals__title">相关操作手册</div>
            <div className="chat-veh-manuals__list">
              {msg.vehicle_manuals.map((d) => (
                <button
                  key={d.url}
                  type="button"
                  className="chat-veh-manuals__chip"
                  onClick={() => onOpenSopDoc?.(d)}
                >
                  {d.title}
                </button>
              ))}
            </div>
          </div>
        )}
        {msg.artifacts && msg.artifacts.length > 0 && (
          <div className="chat-artifacts" aria-label="Skill 生成文件">
            <div className="chat-artifacts__title">生成文件</div>
            <div className="chat-artifacts__list">
              {msg.artifacts.map((artifact) => {
                // 优先用后端回传的 DB id（message_created），本地气泡 id 未替换前也能下载
                const downloadId = /^\d+$/.test(String(msg.dbId || ''))
                  ? String(msg.dbId) : msg.id;
                const canDownload = /^\d+$/.test(downloadId);
                return (
                  <button
                    key={artifact.id}
                    type="button"
                    className="chat-artifacts__item"
                    disabled={!canDownload}
                    aria-label={`下载 ${artifact.name}`}
                    onClick={() => onDownloadArtifact?.(downloadId, artifact)}
                  >
                    <FileText size={16} aria-hidden />
                    <span className="chat-artifacts__name">{artifact.name}</span>
                    <span className="chat-artifacts__size">
                      {artifact.size >= 1024 * 1024
                        ? `${(artifact.size / 1024 / 1024).toFixed(1)} MB`
                        : `${Math.max(1, Math.round(artifact.size / 1024))} KB`}
                    </span>
                    <Download size={14} aria-hidden />
                  </button>
                );
              })}
            </div>
          </div>
        )}
      </div>

      {/* 回答反馈入口（1203，概率展示）：点开反馈弹层；提交后 feedbackDone 隐藏 */}
      {msg.role === 'assistant' && msg.feedbackPrompt && !msg.feedbackDone && (
        <button type="button" className="chat-feedback-hint" onClick={() => onOpenFeedback?.(msg)}>
          回答不满意？<span>点此反馈</span>
        </button>
      )}

      {/* 气泡操作行（设计稿：22px 圆形小钮 + 14px 图标，muted/70 默认色，hover 出 secondary 圆底，选中 blue-2） */}
      <div className="chat-actions">
        {msg.role === 'assistant' && (
          <>
            <button className={`chat-action ${msg.reaction === 'like' ? 'is-active' : ''}`} onClick={() => onToggleReaction(msg.id, 'like')} aria-label="点赞">
              <ThumbsUp size={14} strokeWidth={2} />
            </button>
            <button className={`chat-action ${msg.reaction === 'dislike' ? 'is-active' : ''}`} onClick={() => { const willDislike = msg.reaction !== 'dislike'; onToggleReaction(msg.id, 'dislike'); if (willDislike) onOpenFeedback?.(msg); }} aria-label="点踩">
              <ThumbsDown size={14} strokeWidth={2} />
            </button>
            <button className="chat-action" onClick={() => onCopy(msg.content)} aria-label="复制">
              <Copy size={14} strokeWidth={2} />
            </button>
          </>
        )}
        {msg.role === 'user' && (
          <>
            <button className="chat-action" onClick={() => onCopy(msg.content)} aria-label="复制">
              <Copy size={14} strokeWidth={2} />
            </button>
            {editingId === msg.id ? (
              <>
                <button className="chat-action is-active" onClick={() => onEditSave(msg)} aria-label="保存">
                  <Check size={14} strokeWidth={2.2} />
                </button>
                <button className="chat-action" onClick={onEditCancel} aria-label="取消">
                  <X size={14} strokeWidth={2.2} />
                </button>
              </>
            ) : (
              <button className="chat-action" onClick={() => onEditStart(msg.id)} aria-label="编辑">
                <Pencil size={14} strokeWidth={2} />
              </button>
            )}
          </>
        )}
      </div>
    </div>
  );
});

/**
 * 长文本折叠组件：默认 3 行截断，仅当内容实际溢出（scrollHeight > clientHeight）时才显示「展开/收起」按钮。
 * 修复历史缺陷：此前按钮无条件渲染，短文本（未溢出）也显示「展开」，点击无效果，让用户误以为按钮失效。
 * 展开态由外部 expanded 控制（记录在 expandedMsgIds），收起后重新按 3 行截断。
 */
function ClampText({
  children,
  className = '',
  expanded,
  onToggle,
  style,
}: {
  children: ReactNode;
  className?: string;
  expanded: boolean;
  onToggle: () => void;
  style?: CSSProperties;
}) {
  const textRef = useRef<HTMLDivElement>(null);
  const [overflowing, setOverflowing] = useState(false);

  useEffect(() => {
    const el = textRef.current;
    if (!el) return;
    // 展开态下 overflow 已取消，需用「未截断时的完整高度」判断：临时按 3 行截断测量比较
    // 直接测量：展开态时 scrollHeight 不受 clamp 限制，无法判断是否溢出，故只在收起态测量。
    const measure = () => {
      if (!expanded) {
        setOverflowing(el.scrollHeight > el.clientHeight + 1);
      }
    };
    measure();
    // 内容变化 / 容器宽度变化（字体加载、窗口缩放）时重测
    window.addEventListener('resize', measure);
    return () => window.removeEventListener('resize', measure);
  }, [expanded, children]);

  return (
    <>
      <div
        ref={textRef}
        className={`${className} chat-clamp${expanded ? ' is-expanded' : ''}`}
        style={style}
      >
        {children}
      </div>
      {overflowing && (
        <button
          type="button"
          className="chat-ticket-overview__toggle"
          onClick={(e) => { e.stopPropagation(); onToggle(); }}
        >
          {expanded ? '收起 ▴' : '展开 ▾'}
        </button>
      )}
    </>
  );
}

const SCENE_CONFIG: Record<ChatScene, {
  sceneType: string;
  emptyEmoji: string;
  emptyTitle: string;
}> = {
  call: { sceneType: 'chat', emptyEmoji: '🆘', emptyTitle: '一支穿云箭，千军万马来相见！' },
  tasks: { sceneType: 'task_assist', emptyEmoji: '🤖', emptyTitle: 'AI 任务助手' },
};

const TICKET_TYPE_LABEL: Record<string, string> = {
  problem: '报障', bug: '缺陷', feature: '需求', support: '支持', other: '其他',
};

/** 工具面板本地入口：引用历史工单（不走后端 skill_id，发送时带 reference_ticket_ids/reference_ticket_id）。 */
const REFERENCE_TICKET_SKILL_ID = 'reference_ticket';
/** 一次最多引用的历史工单数（v1 上限 3 张：兼顾对比/追溯与上下文预算）。 */
const MAX_REFERENCE_TICKETS = 3;
const REFERENCE_TICKET_SKILL: AiSkill = {
  id: REFERENCE_TICKET_SKILL_ID,
  title: '引用历史工单',
  description: '最多选 3 张我提过或负责的工单，基于它们提问或提扩展单',
  scene: 'call',
  icon: 'ticket',
  enabled: true,
  requires_attachment: false,
  accepted_extensions: [],
  max_file_size: 0,
  prompt_example: '',
  version: '1',
};

/** 快速提单的 USP产品 草稿判定见 @/shared/utils/quickTicket（可单测）。 */

// AI 诊断输入框轮播提示（复刻 DiscussionPanel 讨论区小技巧轮播）。两个目的：
// ①行为纠正——先描述问题再转工单（有用户上来就说转工单，没描述没法提准）；
// ②功能引导——查工单/查项目/描述现象/指定处理人。仅 call 场景轮播，其他场景静态文案。
// 文案须 ≤12 个全角字宽（iPhone 输入框单行实容量）：Textarea autosize 跟 placeholder
// 行数走，超一行会把输入框撑到两三行并在轮换间跳动（0911 手机实测）。
export const AI_INPUT_PLACEHOLDER_TIPS = [
  '先描述问题，再说「提单」',
  '指定处理人：提单给张三',
  '有问题？直接描述现象',
  '试试：我有哪些工单？',
  '我的xxx工单处理得如何？',
  '试试：我名下有哪些项目？',
];

// 按会话 id 的内存消息缓存（模块级）：切走前把当前会话最新 messages（含未落库的乐观消息）存入，
// 切回时优先从此同步恢复。提升到模块级以跨 ChatPanel 卸载/重挂载（切 Tab）存活——
// 否则切 Tab 卸载后 ref 丢失，切回只能落库重拉（且 appendMessage 落库竞态会丢新消息）。
const convMessagesCache: Record<number, Message[]> = {};

// ── 工具/阶段进度文案（后端下发稳定 label_key，前端映射中英文 + 版本差异细节）──
const STATUS_LABEL_ZH: Record<string, string> = {
  status_searching_kb: '检索知识库中…',
  status_searching_history_tickets: '查询历史工单中…',
  status_querying_ticket: '查询工单信息中…',
  status_querying_projects: '查询项目信息中…',
  status_confirming_project: '确认项目中…',
  status_checking_facts: '核对字段与配置中…',
  status_searching_code: '查找代码中…',
  status_reading_code: '查看实现细节中…',
  status_comparing_versions: '对比版本差异中…',
  status_web_searching: '联网搜索中…',
  status_converting_map: '地图转换中…',
  status_thinking: '思考中…',
  status_organizing: '正在整理结论…',
  status_generating_ticket: '正在生成工单…',
  status_preparing_ticket: '正在准备工单…',
  status_retrieving: '检索知识库中…',
};
const STATUS_LABEL_EN: Record<string, string> = {
  status_searching_kb: 'Searching knowledge base…',
  status_searching_history_tickets: 'Searching historical tickets…',
  status_querying_ticket: 'Looking up ticket…',
  status_querying_projects: 'Looking up projects…',
  status_confirming_project: 'Confirming project…',
  status_checking_facts: 'Checking fields and config…',
  status_searching_code: 'Searching code…',
  status_reading_code: 'Reading implementation details…',
  status_comparing_versions: 'Comparing version changes…',
  status_web_searching: 'Searching the web…',
  status_converting_map: 'Converting map…',
  status_thinking: 'Thinking…',
  status_organizing: 'Organizing conclusion…',
  status_generating_ticket: 'Generating ticket…',
  status_preparing_ticket: 'Preparing ticket…',
  status_retrieving: 'Searching knowledge base…',
};
const STATUS_MIN_SHOW_MS = 600;

/** 将 SSE status 事件转为用户可见文案（不展示路径/函数名/commit）。 */
function statusTextFromEvent(data: Record<string, unknown>): string {
  const stage = String(data.stage || '');
  const rawLabel = typeof data.label === 'string' ? data.label.trim() : '';
  if (stage === 'tool') {
    const key = typeof data.label_key === 'string' ? data.label_key : '';
    const en = detectLanguage().toLowerCase().startsWith('en');
    // 版本号仅用于后端 detail 排查；可见阶段文案保持短句单行，窄屏不换行
    return (key && (en ? STATUS_LABEL_EN : STATUS_LABEL_ZH)[key]) || rawLabel || '思考中…';
  }
  if (stage === 'web_searching' || stage === 'tool_running' || stage === 'quick_ticket'
      || stage === 'generating_ticket') {
    return rawLabel;
  }
  if (stage === 'organizing') {
    return STATUS_LABEL_ZH.status_organizing;
  }
  if (stage === 'retrieving') {
    return STATUS_LABEL_ZH.status_searching_kb;
  }
  if (stage === 'analyzing' || stage === 'diagnosing') {
    return STATUS_LABEL_ZH.status_thinking;
  }
  return rawLabel;
}

/** 状态展示控制器：真实阶段 + 短任务防闪烁（最小展示约 600ms）+ 正文开始后立即清除。 */
function createStatusController(
  apply: (text: string | undefined) => void,
) {
  let current = '';
  let shownAt = 0;
  let timer: ReturnType<typeof setTimeout> | null = null;
  let pending = '';
  const applyNow = (text: string) => {
    current = text;
    shownAt = Date.now();
    apply(text);
  };
  return {
    get current() { return current; },
    set(text: string) {
      const next = String(text || '').trim();
      if (!next || next === current) return;
      const now = Date.now();
      const elapsed = now - shownAt;
      if (!current || elapsed >= STATUS_MIN_SHOW_MS) {
        if (timer) { clearTimeout(timer); timer = null; }
        pending = '';
        applyNow(next);
        return;
      }
      pending = next;
      if (!timer) {
        timer = setTimeout(() => {
          timer = null;
          const toApply = pending;
          pending = '';
          if (toApply && toApply !== current) applyNow(toApply);
        }, STATUS_MIN_SHOW_MS - elapsed);
      }
    },
    /** 正文 token 到达/流结束/切会话：取消未生效状态并立即清除占位文案 */
    clear() {
      if (timer) { clearTimeout(timer); timer = null; }
      pending = '';
      if (current) {
        current = '';
        shownAt = 0;
        apply(undefined);
      } else {
        shownAt = 0;
      }
    },
  };
}

export default function ChatPanel({ scene, compact = false }: { scene: ChatScene; compact?: boolean }) {

  const { token, name, username } = useAuthStore();
  const { chatContext, consumeChatContext, vehicleContext, consumeVehicleContext, refreshTasks, tasksRefreshKey, conversationId, conversationTitle, setConversationId, setConversationTitle, renameConversation, refreshConversations, requestNewConversation, chatMode, setChatMode } = useWorkbenchStore();
  const isCall = scene === 'call';
  const cfg = SCENE_CONFIG[scene];
  const navigate = useNavigate();

  const [messages, setMessages] = useState<Message[]>([]);
  // 车型 SOP 外显（0930）：confirm 响应的 manual_docs（已排除分叉树/故障码表
  // 引导设施）→ 会话顶部一排胶囊按钮，点击拉 md 在线查看
  const [vehicleSopDocs, setVehicleSopDocs] = useState<Array<{ title: string; url: string }>>([]);
  const [sopViewing, setSopViewing] = useState<{ title: string; content: string } | null>(null);
  // 图片预览：点击用户气泡图片 → 全屏遮罩放大查看
  const [previewUrl, setPreviewUrl] = useState<string | null>(null);
  const [input, setInput] = useState('');
  // 联网搜索开关（1204）：默认关，按浏览器记住；key 带环境前缀，测试/生产不串
  const [webSearch, setWebSearch] = useState<boolean>(() => {
    try { return localStorage.getItem(`${ENV_PREFIX}ors_web_search_on`) === '1'; } catch { return false; }
  });
  const webSearchRef = useRef(webSearch);
  webSearchRef.current = webSearch;
  useEffect(() => {
    try { localStorage.setItem(`${ENV_PREFIX}ors_web_search_on`, webSearch ? '1' : '0'); } catch { /* 隐私模式忽略 */ }
  }, [webSearch]);
  // Skill 选择器（ORS-1323）：能力列表来自 AI 服务；选中后下一轮显式携带 skill_id。
  const [skills, setSkills] = useState<AiSkill[]>([]);
  const [skillsOpen, setSkillsOpen] = useState(false);
  const [skillsQuery, setSkillsQuery] = useState('');
  const [skillsLoading, setSkillsLoading] = useState(false);
  const [selectedSkill, setSelectedSkill] = useState<AiSkill | null>(null);
  const selectedSkillRef = useRef(selectedSkill);
  selectedSkillRef.current = selectedSkill;
  // 引用历史工单（工具面板本地工具，v1 最多 3 张）：选择器弹层 + 已选工单列表；
  // 发送时带 reference_ticket_ids（兼容旧字段 reference_ticket_id 取首张）。
  // 移除全部引用后 referenceClearedRef=true → 下一次请求显式带 0/[] 让服务端清掉引用上下文。
  const [referenceTickets, setReferenceTickets] = useState<AiReferenceTicket[]>([]);
  const referenceTicketsRef = useRef(referenceTickets);
  referenceTicketsRef.current = referenceTickets;
  const referenceClearedRef = useRef(false);
  const [refPickerOpen, setRefPickerOpen] = useState(false);
  const [refTickets, setRefTickets] = useState<AiReferenceTicket[]>([]);
  const [refTicketsLoading, setRefTicketsLoading] = useState(false);
  const [refQuery, setRefQuery] = useState('');
  const refTicketsReqSeq = useRef(0);
  const toolsRef = useRef<HTMLDivElement | null>(null);
  // 打开选择器 / 搜索词变化 → 拉取可引用历史工单（搜索防抖 250ms，序号丢弃过期响应）
  useEffect(() => {
    if (!refPickerOpen) return;
    const seq = ++refTicketsReqSeq.current;
    setRefTicketsLoading(true);
    const timer = setTimeout(() => {
      listAiReferenceTickets(refQuery)
        .then((items) => { if (seq === refTicketsReqSeq.current) setRefTickets(items); })
        .catch((error) => {
          if (seq === refTicketsReqSeq.current) {
            setRefTickets([]);
            Toast({
              message: `历史工单加载失败：${error instanceof Error ? error.message : '请稍后重试'}`,
              theme: 'error',
            });
          }
        })
        .finally(() => { if (seq === refTicketsReqSeq.current) setRefTicketsLoading(false); });
    }, refQuery.trim() ? 250 : 0);
    return () => clearTimeout(timer);
  }, [refPickerOpen, refQuery]);
  const openRefTicketPicker = () => {
    setSelectedSkill(null);
    setWebSearch(false);
    setSkillsOpen(false);
    setRefPickerOpen(true);
  };
  const clearReferenceTickets = () => {
    if (referenceTicketsRef.current.length > 0) referenceClearedRef.current = true;
    setReferenceTickets([]);
  };
  const removeReferenceTicket = (ticket: AiReferenceTicket) => {
    const prev = referenceTicketsRef.current;
    const next = prev.filter((t) => t.id !== ticket.id);
    if (prev.length > 0 && next.length === 0) referenceClearedRef.current = true;
    setReferenceTickets(next);
  };
  const toggleReferenceTicket = (ticket: AiReferenceTicket) => {
    const current = referenceTicketsRef.current;
    if (current.some((t) => t.id === ticket.id)) {
      removeReferenceTicket(ticket);
      return;
    }
    if (current.length >= MAX_REFERENCE_TICKETS) {
      Toast({ message: `最多引用 ${MAX_REFERENCE_TICKETS} 张工单`, theme: 'warning' });
      return;
    }
    referenceClearedRef.current = false;
    setSelectedSkill(null);
    setReferenceTickets([...current, ticket]);
  };
  const referenceTicketIdsPayload = (): number[] | undefined => {
    const current = referenceTicketsRef.current;
    if (current.length > 0) return current.map((t) => t.id);
    return referenceClearedRef.current ? [] : undefined;
  };
  /** 请求体/表单字段：新字段 reference_ticket_ids + 旧字段 reference_ticket_id 双写兼容旧后端。 */
  const referenceTicketRequestFields = (
    ids: number[] | undefined,
  ): { reference_ticket_id?: number; reference_ticket_ids?: number[] } => {
    if (ids === undefined) return {};
    if (ids.length === 0) return { reference_ticket_id: 0, reference_ticket_ids: [] };
    return { reference_ticket_id: ids[0], reference_ticket_ids: ids };
  };
  useEffect(() => {
    if (!isCall || !token) return;
    let cancelled = false;
    setSkillsLoading(true);
    listAiSkills()
      .then((items) => { if (!cancelled) setSkills(items); })
      .catch((error) => { console.warn('[ChatPanel] Skill 列表加载失败:', error); })
      .finally(() => { if (!cancelled) setSkillsLoading(false); });
    return () => { cancelled = true; };
  }, [isCall, token]);
  // 工具面板：点面板外部 / Esc 关闭，避免只能再点一次入口才能收起
  useEffect(() => {
    if (!skillsOpen) return;
    const onPointerDown = (event: PointerEvent) => {
      const target = event.target as Node | null;
      if (toolsRef.current && target && !toolsRef.current.contains(target)) {
        setSkillsOpen(false);
      }
    };
    const onKeyDown = (event: KeyboardEvent) => {
      if (event.key === 'Escape') setSkillsOpen(false);
    };
    document.addEventListener('pointerdown', onPointerDown);
    document.addEventListener('keydown', onKeyDown);
    return () => {
      document.removeEventListener('pointerdown', onPointerDown);
      document.removeEventListener('keydown', onKeyDown);
    };
  }, [skillsOpen]);
  // 面板关闭时清空搜索词，下次打开回到完整列表
  useEffect(() => {
    if (!skillsOpen) setSkillsQuery('');
  }, [skillsOpen]);
  // 手机端半屏工具面板：键盘弹出时用 visualViewport 把面板抬到键盘上方
  useEffect(() => {
    if (!skillsOpen || typeof window === 'undefined') return;
    const isMobile = window.matchMedia?.('(max-width: 767px)').matches;
    if (!isMobile) {
      document.documentElement.style.removeProperty('--tool-sheet-bottom');
      return;
    }
    const vv = window.visualViewport;
    const root = document.documentElement;
    const update = () => {
      const layoutH = window.innerHeight || 0;
      const visibleH = vv ? vv.offsetTop + vv.height : layoutH;
      const bottom = Math.max(0, layoutH - visibleH);
      root.style.setProperty('--tool-sheet-bottom', `${bottom + 8}px`);
    };
    update();
    vv?.addEventListener('resize', update);
    vv?.addEventListener('scroll', update);
    window.addEventListener('resize', update);
    return () => {
      vv?.removeEventListener('resize', update);
      vv?.removeEventListener('scroll', update);
      window.removeEventListener('resize', update);
      root.style.removeProperty('--tool-sheet-bottom');
    };
  }, [skillsOpen]);
  const allTools = useMemo<AiSkill[]>(
    () => [REFERENCE_TICKET_SKILL, ...skills],
    [skills],
  );
  const skillFilter = skillsQuery.trim().toLowerCase();
  const filteredSkills = skillFilter
    ? allTools.filter((skill) => (
      `${skill.title} ${skill.description}`.toLowerCase().includes(skillFilter)
    ))
    : allTools;
  const selectSkill = (skill: AiSkill) => {
    if (skill.id === REFERENCE_TICKET_SKILL_ID) {
      openRefTicketPicker();
      return;
    }
    if (skill.requires_attachment && !hasJsonSource) {
      Toast({ message: '请先上传 USP 地图 JSON，再使用该工具', theme: 'warning' });
      return;
    }
    // 普通工具与「引用历史工单」互斥：选普通工具时清掉已引用的工单
    clearReferenceTickets();
    // 工具与联网搜索互斥：选工具时关闭联网搜索
    setWebSearch(false);
    setSelectedSkill(skill);
    setSkillsOpen(false);
    // 仅产物型工具（如地图转换）自动填示例；查询型工具让用户自己问
    if (skill.requires_attachment && !input.trim() && skill.prompt_example) {
      setInput(skill.prompt_example);
    }
  };
  // 选择器关闭后清空搜索词，下次打开回到最近工单
  useEffect(() => {
    if (!refPickerOpen) setRefQuery('');
  }, [refPickerOpen]);
  // 输入框 placeholder 轮播（仅 AI 诊断场景）：3s 一换，输入有内容时 placeholder
  // 本身不显示，无需暂停逻辑
  const [inputTipIndex, setInputTipIndex] = useState(0);
  useEffect(() => {
    if (!isCall) return;
    const timer = setInterval(
      () => setInputTipIndex((i) => (i + 1) % AI_INPUT_PLACEHOLDER_TIPS.length), 3000);
    return () => clearInterval(timer);
  }, [isCall]);
  const rotatingPlaceholder = isCall ? AI_INPUT_PLACEHOLDER_TIPS[inputTipIndex] : '发消息…';

  // ── 聊天记录转发（0911）：长按唤起操作菜单（0918 改：复制/多选两项，多选才进
  // 转发勾选）→ 生成品牌化长图（宣传引流场景：把「我问 AI 答」的记录转给同事/客户，
  // 证明摇人吧能解决问题）。仅 call 场景。
  const [selectMode, setSelectMode] = useState(false);
  const [selectedIds, setSelectedIds] = useState<Set<string>>(new Set());
  const [forwardImage, setForwardImage] = useState<string | null>(null);
  const [forwardBusy, setForwardBusy] = useState(false);

  const enterSelect = useCallback((id: string) => {
    setSelectMode(true);
    setSelectedIds(new Set([id]));
  }, []);
  const exitSelect = useCallback(() => {
    setSelectMode(false);
    setSelectedIds(new Set());
  }, []);

  // iOS 判定（0922 分流）：安卓=长按全选+内核原生拖拽光标+我们的菜单；

// ── 长按操作菜单（微信式，0918/0922）：长按气泡 = 菜单（复制/多选）+ 消息
  // 就地全选（高亮 + 内核自动配原生拖拽光标）。「复制」跟随当前选区：未拖动 = 整条，
  // 拖动手柄改选后 = 所选部分（selectionchange 驱动手柄跟随，原生选区变化也同步）。
  // ⚠️ 仅安卓走此交互：iOS 对选中内容必弹系统拷贝菜单（H5 无法关闭），与我们的
  // 菜单叠加成双菜单 → iPhone 回退「菜单 + 选择文字全屏页」流程（isIOS 分流）
  const [pressMenu, setPressMenu] = useState<{ id: string; rect: DOMRect } | null>(null);
  // 就地选中的消息 id（安卓；fixed 手柄坐标已随自绘手柄一并移除）
  const [selMsgId, setSelMsgId] = useState<string | null>(null);
  const messagesContainerRef = useRef<HTMLDivElement>(null);
  const openPressMenu = useCallback((id: string, rect: DOMRect, opts?: { selectAll?: boolean }) => {
    setPressMenu({ id, rect });
    // 长按同时就地全选该消息（MessageBubble 内 effect 执行）；PC 右键不全选，
    // 选区交给原生拖选（复制跟随当前选区，无选区=整条）
    if (opts?.selectAll !== false) setSelMsgId(id);
  }, []);
  const closePressMenu = useCallback(() => setPressMenu(null), []);
  // pressMenu 关闭（外点/复制/多选）→ 统一清选区与手柄
  useEffect(() => {
    if (pressMenu) return;
    setSelMsgId(null);
    window.getSelection()?.removeAllRanges();
  }, [pressMenu]);
  const handlePressSelect = useCallback(() => {
    if (!pressMenu) return;
    const id = pressMenu.id;
    setPressMenu(null);
    enterSelect(id);
  }, [pressMenu, enterSelect]);
  // 「选择文字」全文视图（0922 恢复，仅 iOS 出入口）：iPhone 程序化选区必弹
  // 系统拷贝菜单，与我们的菜单叠加双菜单 → 部分复制走受控全文视图
  const [textViewMsgId, setTextViewMsgId] = useState<string | null>(null);
  const handlePressSelectText = useCallback(() => {
    if (!pressMenu) return;
    const id = pressMenu.id;
    setPressMenu(null);
    setTextViewMsgId(id);
  }, [pressMenu]);
  // 菜单打开期间滚动即自动关闭（仿微信，防 fixed 锚点与气泡实际位置脱节）；
  // scroll 不冒泡用捕获监听，wheel 兜底 PC 端 overflow 容器外滚轮
  useEffect(() => {
    if (!pressMenu) return;
    window.addEventListener('scroll', closePressMenu, true);
    window.addEventListener('wheel', closePressMenu, true);
    return () => {
      window.removeEventListener('scroll', closePressMenu, true);
      window.removeEventListener('wheel', closePressMenu, true);
    };
  }, [pressMenu, closePressMenu]);
  // 手柄拖拽：caretRangeFromPoint 把触点映射回文本位置，与固定锚点组成新选区
  // （拖过锚点自动换向）。拖拽期间 selectionchange 同步手柄位置。
  const toggleCheck = useCallback((id: string) => {
    setSelectedIds((prev) => {
      const next = new Set(prev);
      if (next.has(id)) next.delete(id);
      else next.add(id);
      return next;
    });
  }, []);
  const selectAllVisible = useCallback(() => {
    setSelectedIds(new Set(messages
      .filter((m) => m.role === 'user' || (!m.streaming && !m.phase))
      .map((m) => m.id)));
  }, [messages]);

  const pickedMsgs = useMemo(
    () => messages.filter((m) => selectedIds.has(m.id)), [messages, selectedIds]);

  const copyForwardText = useCallback(async () => {
    if (!pickedMsgs.length) return;
    const text = [
      '【摇人吧 · 与 AI 助手的对话记录】',
      ...pickedMsgs.map((m) => `${m.role === 'user' ? '问' : '答'}：${(m.content || '').trim()}`),
      '—— 来自「摇人吧」服务号 · AGV/AMR 现场问题，问 AI 就行',
    ].join('\n\n');
    try {
      await navigator.clipboard.writeText(text);
      Toast({ message: '已复制为文本', theme: 'success' });
    } catch {
      Toast({ message: '复制失败，请重试', theme: 'error' });
    }
  }, [pickedMsgs]);

  const fmtTs = (ts: string) => formatBackendTime(ts);
  const makeForwardImage = useCallback(async () => {
    if (!pickedMsgs.length || forwardBusy) return;
    setForwardBusy(true);
    try {
      const root = document.createElement('div');
      root.className = 'forward-snapshot';
      const who = name || username || '用户';
      const head = document.createElement('div');
      head.className = 'forward-snapshot__head';
      // 头像 base64 内联：html2canvas useCORS 会让外链图带跨域标记加载，
      // 静态服务无 CORS 头则图挂掉落回「摇」字兜底（0911 微信实锤）——dataURL 无请求绝不失败
      head.innerHTML =
        `<img class="forward-snapshot__logo" src="${shareThumbUrl}" alt="摇人吧">` +
        `<div class="forward-snapshot__titles">` +
        `<div class="forward-snapshot__name">摇人吧 · AI 助手 U老师</div>` +
        `<div class="forward-snapshot__sub">${who} 的提问记录 · ${fmtTs(pickedMsgs[0].timestamp)} 起</div>` +
        `</div>`;
      root.appendChild(head);
      const bodyEl = document.createElement('div');
      bodyEl.className = 'forward-snapshot__body';
      for (const m of pickedMsgs) {
        const node = messagesContainerRef.current?.querySelector(
          `[data-msg-id="${CSS.escape(m.id)}"]`);
        if (!node) continue;
        const clone = node.cloneNode(true) as HTMLElement;
        clone.classList.remove('is-selecting', 'is-checked');
        const chk = clone.querySelector('.chat-select-check');
        if (chk) chk.remove();
        bodyEl.appendChild(clone);
      }
      root.appendChild(bodyEl);
      const foot = document.createElement('div');
      foot.className = 'forward-snapshot__foot';
      foot.innerHTML =
        `<div class="forward-snapshot__foot-line"></div>` +
        `<div class="forward-snapshot__foot-text">来自「摇人吧」服务号 · AGV/AMR 现场问题，问 AI 就行</div>`;
      root.appendChild(foot);
      // html2canvas 在微信 WebView 里克隆渲染不吃样式表（0911 实锤：产物无任何
      // CSS 颜色，头部蓝/气泡蓝全丢）——整树把 computedStyle 逐元素内联进 style
      // 属性，截图引擎只依赖 inline 样式，与样式表应用兼容性解耦
      const INLINE_PROPS = [
        'display', 'position', 'flex-direction', 'flex', 'flex-shrink', 'align-items',
        'justify-content', 'background', 'background-color', 'color', 'border',
        'border-radius', 'padding', 'margin', 'font-family', 'font-size', 'font-weight',
        'line-height', 'text-align', 'max-width', 'min-height', 'min-width',
        'box-shadow', 'opacity', 'overflow', 'overflow-x', 'overflow-y', 'box-sizing',
        'letter-spacing', 'white-space', 'word-break', 'text-decoration', 'list-style',
        // 0916：不内联 width/height——克隆节点从原消息容器挪进 375px 快照容器，
        // 内联原容器宽会把布局写死（长代码被截断/文本溢出重叠），让新容器自适应
      ];
      const inlineComputed = (el: Element) => {
        if (!(el instanceof HTMLElement)) return;
        const cs = getComputedStyle(el);
        const parts: string[] = [];
        for (const p of INLINE_PROPS) {
          const v = cs.getPropertyValue(p);
          if (v && v !== 'none' && v !== 'normal') parts.push(`${p}:${v};`);
        }
        el.style.cssText += parts.join('');
        for (const child of el.children) inlineComputed(child);
      };
      // html2canvas 按字符 fallback 切字体 run，一行内多基线（英文/数字画沉 6~7px）；
      // 单物理字体无切分必齐：iOS 用 PingFang SC（自带拉丁字形），其余用微软雅黑
      const isIOS = /iPhone|iPad|iPod/i.test(navigator.userAgent);
      root.style.fontFamily = isIOS ? '"PingFang SC", sans-serif' : '"Microsoft YaHei", sans-serif';
      // 必须先挂载再内联：detached 元素的 getComputedStyle 返回空
      document.body.appendChild(root);
      inlineComputed(root);
      try {
        // 文本预栅格化：html2canvas 按 CJK/拉丁分 baseline 画文本（英文数字画沉 6~7px，
        // 三平台实锤、字体/行高均治不了）——把文本节点替换成 canvas 亲手画的 img
        // （fillText 中英混排天然同基线），html2canvas 只画图片+色块，平台无关
                // ── 块级文本栅格化（0918 重构，替代 0911 的逐文本节点替换）──
        // 逐「叶子块」（无块级子孙的元素：p/li/h/纯文本 div）整体处理：
        //  ① 纯文本块与混排行内元素的块（文字**加粗**文字）统一在 canvas 里按
        //     run（逐文本节点的字体/粗细/颜色）手排版绘制——canvas 同基线，
        //     中英数字不再沉 6px；加粗保持在句中原位，不再被整宽 img 挤成
        //     独立段落把句子切三截（实测「1. 电池/供电检查」数字符号沉底）。
        //  ② 含非行内子孙（img/嵌套块等）的块放弃栅格化，交回 html2canvas 原生画。
        // 行高/首行基线沿用旧算法：y = i*lh + (lh + fontSize*0.72)/2。
        const INLINE_TAGS = new Set(['STRONG', 'EM', 'B', 'I', 'U', 'A', 'CODE', 'SPAN', 'MARK', 'SMALL', 'SUB', 'SUP', 'DEL', 'S', 'KBD', 'BR', 'TIME', 'ABBR', 'CITE', 'Q', 'VAR', 'WBR']);
        const rasterizeTexts = (rootEl: HTMLElement) => {
          const meas = document.createElement('canvas').getContext('2d');
          if (!meas) return;
          const candidates: HTMLElement[] = [];
          for (const el of Array.from(rootEl.querySelectorAll<HTMLElement>('*'))) {
            if (!el.textContent || !el.textContent.trim()) continue;
            const d = getComputedStyle(el).display;
            if (d === 'none' || d === 'inline' || d === 'inline-block') continue;
            // 子孙必须全为行内元素，才可作为「叶子块」整块排版
            let inlineOnly = true;
            for (const desc of Array.from(el.querySelectorAll('*'))) {
              if (!INLINE_TAGS.has(desc.tagName)) { inlineOnly = false; break; }
            }
            if (!inlineOnly) continue;
            candidates.push(el);
          }
          for (const block of candidates) {
            const csB = getComputedStyle(block);
            if (csB.visibility === 'hidden') continue;
            const fsB = parseFloat(csB.fontSize) || 13;
            const lhRaw = parseFloat(csB.lineHeight);
            const lh = Number.isFinite(lhRaw) && lhRaw > 0 ? lhRaw : fsB * 1.5;
            const availW = Math.max(
              block.getBoundingClientRect().width - (parseFloat(csB.paddingLeft) || 0) - (parseFloat(csB.paddingRight) || 0),
              40);
            // 收集 run：顺序遍历文本节点（样式取各自父元素）；<br> 记为强制换行
            type Run = { text: string; font: string; color: string; bg: string | null; underline: boolean; br?: boolean };
            const runs: Run[] = [];
            const walker = document.createTreeWalker(block, NodeFilter.SHOW_ELEMENT | NodeFilter.SHOW_TEXT);
            let cur = walker.nextNode();
            while (cur) {
              if (cur.nodeType === Node.ELEMENT_NODE) {
                if ((cur as Element).tagName === 'BR') runs.push({ text: '', font: '', color: '', bg: null, underline: false, br: true });
              } else {
                const raw = cur.textContent ?? '';
                if (raw.trim()) {
                  const p = (cur as Text).parentElement;
                  if (p) {
                    const c = getComputedStyle(p);
                    runs.push({
                      text: raw,
                      font: `${c.fontStyle} ${c.fontWeight} ${c.fontSize} ${c.fontFamily}`,
                      color: c.color,
                      bg: c.backgroundColor !== 'rgba(0, 0, 0, 0)' && c.backgroundColor !== 'transparent' ? c.backgroundColor : null,
                      underline: c.textDecorationLine.includes('underline'),
                    });
                  }
                }
              }
              cur = walker.nextNode();
            }
            if (!runs.length) continue;
            // 逐 run 贪心换行（逐字符，与旧路径一致）；跨 run 共享同一行宽预算
            type Seg = { text: string; font: string; color: string; bg: string | null; underline: boolean; w: number };
            const lines: Seg[][] = [];
            let line: Seg[] = [];
            let lineW = 0;
            const newLine = () => { if (line.length) lines.push(line); line = []; lineW = 0; };
            for (const run of runs) {
              if (run.br) { newLine(); continue; }
              meas.font = run.font;
              let buf = '';
              const flush = () => {
                if (!buf) return;
                const w = meas.measureText(buf).width;
                line.push({ text: buf, font: run.font, color: run.color, bg: run.bg, underline: run.underline, w });
                lineW += w;
                buf = '';
              };
              for (const ch of run.text) {
                if (ch === '\n') { flush(); newLine(); continue; }
                if (lineW + meas.measureText(buf + ch).width > availW && buf) {
                  flush();
                  newLine();
                }
                buf += ch;
              }
              flush();
            }
            newLine();
            if (!lines.length) continue;
            const wTotal = Math.ceil(Math.max(...lines.map((segs) => segs.reduce((s, seg) => s + seg.w, 0)), 1)) + 2;
            // 宽度安全阀（沿用 0916）：自绘超可用宽 → 不替换，防溢出叠字
            if (wTotal > availW + 2) continue;
            const hTotal = Math.ceil(lines.length * lh) + 2;
            const dpr = 2;
            const c = document.createElement('canvas');
            c.width = wTotal * dpr;
            c.height = hTotal * dpr;
            const g = c.getContext('2d');
            if (!g) continue;
            g.scale(dpr, dpr);
            g.textBaseline = 'alphabetic';
            lines.forEach((segs, i) => {
              const y = i * lh + (lh + fsB * 0.72) / 2;
              let sx = 1;
              for (const seg of segs) {
                g.font = seg.font;
                if (seg.bg) { g.fillStyle = seg.bg; g.fillRect(sx, i * lh + 1, seg.w, lh - 1); }
                g.fillStyle = seg.color;
                g.fillText(seg.text, sx, y);
                if (seg.underline) { g.fillStyle = seg.color; g.fillRect(sx, y + 2, seg.w, 1); }
                sx += seg.w;
              }
            });
            const img = document.createElement('img');
            img.src = c.toDataURL('image/png');
            img.style.cssText = `display:block;vertical-align:top;width:${wTotal}px;height:${hTotal}px;margin:0;`;
            block.replaceChildren(img);
          }
        };
        rasterizeTexts(root);
        const { default: html2canvas } = await import('html2canvas-pro');
        const canvas = await html2canvas(root, {
          scale: 2, useCORS: true, backgroundColor: '#eef1f6', logging: false,
        });
        let dataUrl = canvas.toDataURL('image/png');
        // 上传换同域真实 URL：微信对 data:/blob: 图无法长按保存/转发（下载按钮
        // 也只会在查看器里再展示一遍）。失败落回内存图，不比现状差
        try {
          const blob = await (await fetch(dataUrl)).blob();
          const fd = new FormData();
          fd.append('file', new File([blob], 'forward.png', { type: 'image/png' }));
          await useAuthStore.getState().ensureFreshToken();
          const tok = useAuthStore.getState().token;
          const resp = await fetch(`${API_CONFIG.AI.BASE_URL}/qa/forward_image`, {
            method: 'POST', body: fd,
            headers: tok ? { Authorization: `Bearer ${tok}` } : undefined,
          });
          if (resp.ok) {
            const j = (await resp.json()) as { url?: string };
            // 后端返回 /api/ai/media/...（media_url_prefix），但测试环境 nginx 前缀是
            // /t/api/ai——按前端 BASE 重写前缀，否则 img 404 出问号图
            if (j.url) dataUrl = j.url.replace(/^\/api\/ai/, API_CONFIG.AI.BASE_URL);
          } else {
            console.warn('[forward] 上传转发图失败', resp.status);
          }
        } catch (e) {
          console.warn('[forward] 上传转发图失败，用内存图兜底', e);
        }
        setForwardImage(dataUrl);
        exitSelect();
      } finally {
        document.body.removeChild(root);
      }
    } catch (e) {
      console.error('[forward] 生成转发图失败', e);
      const why = e instanceof Error ? e.message : String(e);
      Toast({ message: `生成失败：${why.slice(0, 60)}`, theme: 'error' });
    } finally {
      setForwardBusy(false);
    }
  }, [pickedMsgs, forwardBusy, exitSelect, name, username]);
  const [loading, setLoading] = useState(false);
  const [sessionId, setSessionId] = useState<string>('');
  const [editingId, setEditingId] = useState<string | null>(null);
  const [submittingTicket, setSubmittingTicket] = useState(false);
  // 同步锁：state 更新要等下一次渲染，连点/双按钮（转工单 + 重新检测）会在
  // setSubmittingTicket 生效前重复发起 prepare（1211 生产：2 秒 5 次 → 5 条相同题）。
  const submittingTicketRef = useRef(false);
  // 转工单悬浮球拖拽（设计稿：pointer 捕获拖拽，位移 >8px 视为移动并抑制点击；位置 clamp 在窗口内）
  const fabRef = useRef<HTMLButtonElement>(null);
  const [fabPos, setFabPos] = useState<{ x: number; y: number } | null>(null);
  const fabDragRef = useRef({ active: false, moved: false, justDragged: false, startX: 0, startY: 0, baseX: 0, baseY: 0 });
  const FAB_SIZE = 52;
  const clampFabPos = (x: number, y: number) => ({
    x: Math.min(Math.max(8, x), window.innerWidth - FAB_SIZE - 8),
    y: Math.min(Math.max(8, y), window.innerHeight - FAB_SIZE - 88),
  });
  const onFabPointerDown = (e: React.PointerEvent<HTMLButtonElement>) => {
    const el = fabRef.current;
    if (!el) return;
    el.setPointerCapture(e.pointerId);
    const r = el.getBoundingClientRect();
    fabDragRef.current = { active: true, moved: false, justDragged: false, startX: e.clientX, startY: e.clientY, baseX: r.left, baseY: r.top };
  };
  const onFabPointerMove = (e: React.PointerEvent<HTMLButtonElement>) => {
    const d = fabDragRef.current;
    if (!d.active) return;
    const dx = e.clientX - d.startX;
    const dy = e.clientY - d.startY;
    if (!d.moved && Math.hypot(dx, dy) < 8) return;
    d.moved = true;
    setFabPos(clampFabPos(d.baseX + dx, d.baseY + dy));
  };
  const onFabPointerUp = () => {
    const d = fabDragRef.current;
    if (d.moved) d.justDragged = true;
    d.active = false;
    d.moved = false;
  };
  // 转工单二次确认弹窗：prepare 生成草稿 → 用户核对/编辑/补字段 → confirm 入库
  const [ticketConfirm, setTicketConfirm] = useState<{
    visible: boolean;
    draft: TicketDraft | null;
    overrides: Partial<TicketDraft>;
    submitting: boolean;
    force_submit?: boolean;  // 收集超限强制提单时为 true，弹窗顶部黄色 banner 提示用户重点核对
    dualTicket: boolean;      // 兜底双工单：项目不在项目集时勾选，生成申请单派给项目负责人
    projectOwner: UserItem | null;  // 双工单场景下选中的项目负责人
  }>({ visible: false, draft: null, overrides: {}, submitting: false, force_submit: false, dualTicket: false, projectOwner: null });
  // 快速提单（ORS-1332）：USP产品 项目选定后，AI 发 version_ask → 本面板选版本
  // → /qa/ticket/quick 生成带版本的草稿 → 复用 ticketConfirm 弹窗。
  const [quickVersionAsk, setQuickVersionAsk] = useState<{
    visible: boolean;
    sessionId: string;
    project: string;
    projectId: string;
    isBug: boolean;
  } | null>(null);
  const quickVersionAskRef = useRef(quickVersionAsk);
  useEffect(() => { quickVersionAskRef.current = quickVersionAsk; }, [quickVersionAsk]);
  // 快速提单 USP产品 的简化确认弹窗（与 ticketConfirm 大弹窗并行，互斥打开）
  const [quickConfirm, setQuickConfirm] = useState<{
    visible: boolean;
    sessionId: string;
    draft: TicketDraft | null;
  } | null>(null);
  // 代他人提单（代理提单）：本弹窗内的被代理人。
  // 弹窗打开时按 AI 草稿的 on_behalf_of_name 预填（AI 只给姓名，精确到 users.id 由人确认），
  // 提交时以 id 透传 overrides.on_behalf_of。见 ai/core/task_adapter.py 的降级策略。
  const [onBehalfUser, setOnBehalfUser] = useState<OnBehalfCandidate | null>(null);
  // ORS-1023 新项目（列表外自定义项目名）：用户在项目下拉搜索无精确匹配时选「作为新项目」，
  // 自动勾选兜底双工单并连带展示选填的项目基本信息表单（编号/客户/区域）；
  // 取消勾选或改选正常项目即清空，回到普通选项目路径。
  const [newProjectName, setNewProjectName] = useState('');
  const [newProjectInfo, setNewProjectInfo] = useState<{ code: string; customer: string; region: string }>({
    code: '',
    customer: '',
    region: '',
  });
  // 处理阶段：弹窗打开时按工单类型拉取的步骤列表（task_steps 模板，后续可配置）
  const [ticketSteps, setTicketSteps] = useState<TicketStep[]>([]);
  const [stepsLoading, setStepsLoading] = useState(false);
  // ORS-713 智能项目匹配：弹窗打开时后台拉取（AI 按会话信号推荐），传给项目
  // 选择器排在最前并标注「与当前问题最相关」。失败/空 = 退化原排序，不阻塞弹窗。
  const [projectMatch, setProjectMatch] = useState<ProjectMatchItem[]>([]);
  // 远程方式截图（object_path 数组）：弹窗内选择远程方式后才出现，上传即本地暂存、关闭弹窗清空。
  // 走 uploadCommentAttachment 拿到 object_path → 提交时塞 overrides.attachments 透传至后端。
  const [remoteShots, setRemoteShots] = useState<{ objectPath: string; fileName: string }[]>([]);
  // 问题文档草稿（选填）：随 overrides.spec_doc 透传后端落 task_spec_doc
  const [specDoc, setSpecDoc] = useState<SpecDocDraft | null>(null);
  // 「AI 生成问题文档」的素材 = 本次会话消息（只取有正文的，最多 60 条，避免超长 payload）
  const shareDocSourceItems = useMemo(
    () =>
      messages
        .filter((m) => !m.uploading && (m.content || '').trim())
        .slice(-60)
        .map((m) => ({ role: m.role, content: (m.content || '').trim(), created_at: m.timestamp })),
    [messages],
  );
  const [uploadingShot, setUploadingShot] = useState(false);
  const remoteShotInputRef = useRef<HTMLInputElement | null>(null);
  // 转工单信息不足引导（方案A）：prepare 返回 not_ready 时，
  // 在输入框上方常驻「待补充清单」卡片 + 转工单按钮角标，引导用户回对话补全
  const [ticketMissing, setTicketMissing] = useState<{ info: string[]; message: string } | null>(null);
  // 对话内工单概览气泡「重新派单」：选倾向处理人 + 备注 → 重派 → 清空 assigned_to_name 重新轮询
  const [redispatchOv, setRedispatchOv] = useState<NonNullable<Message['ticket_overview']> | null>(null);
  const [redispatchMsgId, setRedispatchMsgId] = useState<string | null>(null);
  // 二次派单感知增强（M2）：候选列表数据源 = 详情 redispatch.candidates（分层排序由 RedispatchCandidateList 负责）
  const [redispatchCands, setRedispatchCands] = useState<RedispatchCandidate[] | null>(null);
  const [redispatchRefDept, setRedispatchRefDept] = useState<string | null>(null);
  const [redispatchCand, setRedispatchCand] = useState<RedispatchCandidate | null>(null);
  const [redispatchLoading, setRedispatchLoading] = useState(false);
  const [redispatchRemark, setRedispatchRemark] = useState('');
  const [showRedispatchPopup, setShowRedispatchPopup] = useState(false);
  const [redispatching, setRedispatching] = useState(false);
  // 气泡长文本「展开/收起」：记录已展开的消息 id（工单概览描述、缺失提示气泡共用）
  const [expandedMsgIds, setExpandedMsgIds] = useState<Set<string>>(new Set());
  const toggleMsgExpanded = useCallback((id: string) => {
    setExpandedMsgIds((prev) => {
      const next = new Set(prev);
      if (next.has(id)) next.delete(id);
      else next.add(id);
      return next;
    });
  }, []);
  // 开场题「展开全部」折叠态（1012 v2）：与气泡长文本展开分开记，语义不混
  const [expandedVehicleIds, setExpandedVehicleIds] = useState<Set<string>>(new Set());
  const toggleVehicleExpanded = useCallback((id: string) => {
    setExpandedVehicleIds((prev) => {
      const next = new Set(prev);
      if (next.has(id)) next.delete(id);
      else next.add(id);
      return next;
    });
  }, []);
  const [isRecording, setIsRecording] = useState(false);
  const [voiceMode, setVoiceMode] = useState(false);
  const [voiceWillCancel, setVoiceWillCancel] = useState(false);
  const [textareaFullscreen, setTextareaFullscreen] = useState(false);
  const [textareaMaxed, setTextareaMaxed] = useState(false);
  // 「猜你想问」空输入随机推荐池（首次新建会话时展示 3 条，可「换一批」重新随机）
  const [randomPool, setRandomPool] = useState<string[]>(() => pickRandomQuestions(3));
  // 「猜你想问」防抖关键词：输入停顿 200ms 后才检索，避免每击键刷新列表造成抖动
  const [debouncedKeyword, setDebouncedKeyword] = useState('');
  const textareaContainerRef = useRef<HTMLDivElement>(null);
  const voiceStartYRef = useRef<number>(0);
  const voiceCancelRef = useRef(false);
  const voiceWillCancelRef = useRef(false);
  const voiceSessionRef = useRef(0);       // 递增，防止延迟的 onend 误修改状态
  const voiceHoldingRef = useRef(false);  // 用户是否正在按住语音按钮
  const voiceBtnRef = useRef<HTMLButtonElement>(null);

  const messagesEndRef = useRef<HTMLDivElement>(null);
  const fileInputRef = useRef<HTMLInputElement>(null);
  const cameraInputRef = useRef<HTMLInputElement>(null);
  const albumInputRef = useRef<HTMLInputElement>(null);
  // 文件上传大小上限：100MB（MinIO 单对象理论上限 5TB，此处为前端体验上限，可按需调整）
  const MAX_FILE_SIZE = 100 * 1024 * 1024;
  const [showUploadMenu, setShowUploadMenu] = useState(false);
  // 待发送附件：选中文件先挂起（不立即发送），用户可继续打字，发送时随 message 一起上传
  // 待发送附件：file 与预览 url 绑定为同一对象，彻底消除「双 state + index 对齐」导致的
  // 预览图与实际 File 错位问题（#384：粘贴图片预览正确但发送成另一张）。
  const [pendingItems, setPendingItems] = useState<Array<{ file: File; url?: string }>>([]);
  // 工具前置条件：地图转换需要一个可用的 JSON 源（本轮待传或历史附件）
  const hasJsonSource = pendingItems.some((item) => item.file.name.toLowerCase().endsWith('.json'))
    || messages.some((message) => (
      message.role === 'user' && (message.attachment?.name || '').toLowerCase().endsWith('.json')
    ));
  const recognitionRef = useRef<SpeechRecognitionLike | null>(null);
  // 语音 tap/hold 双模式 + 真实音量可视化
  const voiceInteractionModeRef = useRef<'tap' | 'hold' | null>(null);
  const longPressTimerRef = useRef<number | null>(null);
  const audioContextRef = useRef<AudioContext | null>(null);
  const analyserRef = useRef<AnalyserNode | null>(null);
  const micStreamRef = useRef<MediaStream | null>(null);
  const voiceRafRef = useRef<number | null>(null);
  const [voiceLevels, setVoiceLevels] = useState<number[]>([0, 0, 0, 0, 0]);
  const convRef = useRef<number | null>(null); // 当前 DB 会话 id，跨 send 复用
  // convMessagesCache 已提升为模块级（见组件定义上方），跨 ChatPanel 卸载/重挂载（切 Tab）存活
  const prevConvIdRef = useRef<number | null>(null); // 记录上一轮会话 id，确保切走时写到「旧会话」而非已切换的「新会话」
  const sendingRef = useRef(false); // 防双发（Enter + click 竞态）
  // 流式中断控制：切换会话/卸载时 abort 正在进行的流式请求，避免后台 setMessages 串台到新会话导致回复丢失
  const abortRef = useRef<AbortController | null>(null);

  // ── 回答反馈（1203）────────────────────────────────────────────
  // 入口展示概率/开关由后端 /api/call/feedback/config 下发（AI_FEEDBACK_RATE，默认 0.3）；
  // 仅服务号场景（scene='call'）展示，同会话 10 分钟冷却，只对 action=answer 的定稿回答展示。
  const [feedbackCfg, setFeedbackCfg] = useState<{ enabled: boolean; rate: number }>({ enabled: false, rate: 0 });
  const feedbackCfgRef = useRef(feedbackCfg);
  feedbackCfgRef.current = feedbackCfg;
  const feedbackCooldownRef = useRef(0);
  const [feedbackTarget, setFeedbackTarget] = useState<{
    msgId: string;
    question: string;
    answer: string;
    messageDbId?: number;
    sources?: Array<{ title?: string; url?: string }>;
    dialogContext?: Array<{ role: string; content: string }>;
  } | null>(null);
  const [feedbackSubmitting, setFeedbackSubmitting] = useState(false);

  useEffect(() => {
    if (!isCall) return;
    let alive = true;
    fetchFeedbackConfig()
      .then((cfg) => { if (alive) setFeedbackCfg(cfg); })
      .catch(() => { /* 配置拉取失败则不展示入口，不影响正常对话 */ });
    return () => { alive = false; };
  }, [isCall]);

  /** 是否给本轮回答展示反馈入口（概率 + 会话冷却；调用方保证每轮只调一次） */
  const pickFeedbackOffer = useCallback((action: string): boolean => {
    if (!isCall) return false;
    const now = Date.now();
    const ok = shouldOfferAnswerFeedback({
      enabled: feedbackCfgRef.current.enabled,
      rate: feedbackCfgRef.current.rate,
      action,
      lastPromptAt: feedbackCooldownRef.current,
      now,
    });
    if (ok) feedbackCooldownRef.current = now;
    return ok;
  }, [isCall]);

  // 打开反馈弹层：回溯最近一条用户消息作为「问题」，并附带前面几轮对话上下文
  const openFeedbackRef = useRef<(msg: Message) => void>(() => {});
  openFeedbackRef.current = (msg: Message) => {
    const idx = messages.findIndex((m) => m.id === msg.id);
    let question = '';
    for (let i = idx - 1; i >= 0; i -= 1) {
      if (messages[i].role === 'user') {
        question = messages[i].content;
        break;
      }
    }
    // 前几轮对话：当前回答之前最近 6 条 user/assistant（各截 300 字），
    // 供工作台判断这轮为什么没答好；工单概览等特殊气泡跳过
    const dialogContext: Array<{ role: string; content: string }> = [];
    for (let i = Math.max(0, idx - 1); i >= 0 && dialogContext.length < 6; i -= 1) {
      const m = messages[i];
      const text = (m.content || '').trim();
      if (!text || (m.role !== 'user' && m.role !== 'assistant') || m.subtype === 'ticket_overview') continue;
      dialogContext.unshift({ role: m.role, content: text.slice(0, 300) });
    }
    const dbId = Number(msg.dbId || msg.id);
    setFeedbackTarget({
      msgId: msg.id,
      question: question || '（图片/附件消息）',
      answer: msg.content,
      messageDbId: Number.isFinite(dbId) && dbId > 0 ? dbId : undefined,
      sources: (msg.vehicle_manuals || []).map((d) => ({ title: d.title, url: d.url })),
      dialogContext,
    });
  };
  const handleOpenFeedback = useCallback((m: Message) => openFeedbackRef.current(m), []);

  // 回答反馈弹层里的「我来补充答案」：把当前问题预填为知识点标题，进入自助补充页
  const handleSupplementFromFeedback = useCallback(() => {
    if (!feedbackTarget) return;
    const question = (feedbackTarget.question || '').trim().slice(0, 100);
    setFeedbackTarget(null);
    navigate(`/knowledge/contribute${question ? `?title=${encodeURIComponent(question)}` : ''}`);
  }, [feedbackTarget, navigate]);

  const handleFeedbackSubmit = useCallback(async (payload: FeedbackPayload) => {
    if (!feedbackTarget) return;
    setFeedbackSubmitting(true);
    try {
      await submitAnswerFeedback({
        conversation_id: convRef.current ?? undefined,
        message_id: feedbackTarget.messageDbId,
        session_id: sessionId || undefined,
        question: feedbackTarget.question,
        answer_excerpt: feedbackTarget.answer.slice(0, 4000),
        sources: feedbackTarget.sources,
        dialog_context: feedbackTarget.dialogContext,
        reason: payload.reason,
        content: payload.content,
        images: payload.images,
      });
      const targetId = feedbackTarget.msgId;
      // 已提交也要跨挂载持久化：否则切系统任务/刷新重建消息后入口会再次出现
      markFeedbackDone(feedbackTarget.messageDbId != null ? String(feedbackTarget.messageDbId) : targetId);
      // 提交详细反馈 = 明确不满意：同步点亮 👎
      setMessages((prev) => prev.map((m) => (m.id === targetId ? { ...m, reaction: 'dislike', feedbackPrompt: false, feedbackDone: true } : m)));
      setFeedbackTarget(null);
      Toast({ message: '反馈已提交，感谢！', theme: 'success' });
    } catch (e) {
      Toast({ message: `提交失败：${e instanceof Error ? e.message : ''}`, theme: 'error' });
    } finally {
      setFeedbackSubmitting(false);
    }
  }, [feedbackTarget, sessionId]);

  // 滚动跟随：仅在用户贴底时自动跟随；流式中瞬时置底（behavior:'auto'）避免 smooth 动画排队抖动
  const atBottomRef = useRef(true);
  const prevCountRef = useRef(0); // 上一次消息条数：区分「新消息追加」与「内容增长」
  // 用户滚动意图标记：wheel/touchstart 手势一开始即置 true，800ms 防抖复位。
  // 程序置底据此避让——用户手指刚搭上/滚轮刚动（scrollTop 尚未变化、atBottom 未翻转）时，
  // 新消息/流式更新也不把视图拽走，杜绝「抢滚动」。
  const userScrollingRef = useRef(false);
  const userScrollResetTimerRef = useRef<number | null>(null);
  /** 恢复贴底跟随：用户主动行为（发送消息/确认提交/切换会话）后调用，重置上滑阅读状态 */
  const resumeFollowBottom = useCallback(() => {
    atBottomRef.current = true;
    userScrollingRef.current = false;
    if (userScrollResetTimerRef.current) {
      clearTimeout(userScrollResetTimerRef.current);
      userScrollResetTimerRef.current = null;
    }
  }, []);
  const markUserScrolling = useCallback(() => {
    userScrollingRef.current = true;
    if (userScrollResetTimerRef.current) clearTimeout(userScrollResetTimerRef.current);
    userScrollResetTimerRef.current = window.setTimeout(() => {
      userScrollingRef.current = false;
      userScrollResetTimerRef.current = null;
    }, 800);
  }, []);
  // 惯性滚动（类 GSAP）：桌面端接管 wheel 做 lerp 缓动 + 松手惯性 + 边界橡皮筋，触摸保留原生。
  // 通用 hook 可复用到任意滚动容器；程序 scrollTop 赋值（置底）会被 hook 识别为外部滚动并同步，互不冲突。
  useInertiaScroll(messagesContainerRef);
  // 只滚内层消息容器（scrollTop），绝不用 scrollIntoView——它会连带滚动所有可滚动祖先
  // （外层 .tabbar-shell__content 也在其列），曾导致「上滑看历史被强制拉回底部、无法滚到顶」
  const scrollContainerToBottom = useCallback(() => {
    const el = messagesContainerRef.current;
    if (el) el.scrollTop = el.scrollHeight;
  }, []);
  const scrollToBottom = useCallback(() => {
    if (!atBottomRef.current) return;
    scrollContainerToBottom();
  }, [scrollContainerToBottom]);
  // 强制滚动到底部（重置滚动状态后贴底）：加载/切换历史会话后调用，确保「进入即见最新消息」。
  const scrollToBottomNow = useCallback(() => {
    resumeFollowBottom();
    requestAnimationFrame(scrollContainerToBottom);
  }, [scrollContainerToBottom, resumeFollowBottom]);
  useEffect(() => {
    // 新消息追加（条数增加）：用户已上滑阅读（atBottom=false）或正处于滚动手势 → 不打断；
    // 用户主动发送（send/sendWithFile 先 resumeFollowBottom 恢复贴底再追加）天然命中置底。
    // 仅内容增长（流式 token / 编辑）→ 仅贴底时跟随。
    const appended = messages.length > prevCountRef.current;
    prevCountRef.current = messages.length;
    if (appended) {
      if (userScrollingRef.current) return;
      if (atBottomRef.current) scrollContainerToBottom();
    } else {
      scrollToBottom();
    }
  }, [messages, scrollToBottom, scrollContainerToBottom]);
  // 监听用户滚动，判断是否贴底（上滑看历史时不强制拉回）；wheel/touchstart 标记滚动意图
  useEffect(() => {
    const el = messagesContainerRef.current;
    if (!el) return;
    const onScroll = () => {
      atBottomRef.current = el.scrollHeight - el.scrollTop - el.clientHeight < 80;
    };
    el.addEventListener('scroll', onScroll, { passive: true });
    el.addEventListener('wheel', markUserScrolling, { passive: true });
    el.addEventListener('touchstart', markUserScrolling, { passive: true });
    return () => {
      el.removeEventListener('scroll', onScroll);
      el.removeEventListener('wheel', markUserScrolling);
      el.removeEventListener('touchstart', markUserScrolling);
      if (userScrollResetTimerRef.current) {
        clearTimeout(userScrollResetTimerRef.current);
        userScrollResetTimerRef.current = null;
      }
    };
  }, [markUserScrolling]);

  // 检测 textarea 是否达到最大高度，显示全屏按钮
  useEffect(() => {
    const ta = textareaContainerRef.current?.querySelector('textarea');
    if (ta) setTextareaMaxed(ta.scrollHeight > ta.clientHeight + 2);
  }, [input]);

  // 「猜你想问」检索防抖：输入停顿 200ms 后更新关键词；清空输入立即恢复（不走防抖）
  useEffect(() => {
    const trimmed = input.trim();
    if (!trimmed) {
      setDebouncedKeyword('');
      return;
    }
    const timer = setTimeout(() => setDebouncedKeyword(trimmed), 200);
    return () => clearTimeout(timer);
  }, [input]);

  // 进入页默认恢复「最近会话」：不再强制新建（新建会话仅由抽屉「新建会话」按钮触发）。
  // 挂载/重新进入 我要摇人（登录、点服务号、切回 Tab 等）时：
  //   - 若用户显式点了「新建会话」(pendingNewConversation)，保持空白新会话，不做自动选择；
  //   - 否则若当前未选定会话(conversationId===null)，自动选最近一条历史会话并滚动到底部。
  useEffect(() => {
    if (!token || !username) return;
    (async () => {
      await refreshConversations();
      const {
        conversationId: current,
        conversations: list,
        pendingNewConversation,
      } = useWorkbenchStore.getState();
      if (pendingNewConversation) return; // 保持空白新会话，不自动选
      if (current === null && list.length > 0) {
        // list 已由后端按更新时间倒序返回，list[0] 即最近会话
        setConversationTitle(list[0].title && list[0].title !== '新会话' ? list[0].title : '新建会话');
        setConversationId(list[0].id);
      }
    })();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [token, username, scene]);

  // conversationId 变化 → 加载会话（切换）或清空（新建）。
  // 注意：首次挂载时若 conversationId 已有值（切 Tab 重挂载、store 保留选中），必须从这里恢复，
  // 否则消息为空。仅在「首次挂载且尚未选中会话(null)」时跳过，交给上方 [token,username,scene] effect 选最近会话。
  // （旧实现无条件首次跳过，开发态靠 React StrictMode 二次执行 effect 掩盖了该 bug；
  //  生产无 StrictMode 二次执行 → 切 Tab 回来消息丢失。）
  const convLoadedRef = useRef(false);
  useEffect(() => {
    // 切换会话：中断上一个会话正在进行的流式回复。否则流式后台继续 setMessages，
    // 但 messages 已被新会话替换，旧会话回复会串台丢失（表现为"回复闪一下就没了"）。
    if (abortRef.current) {
      abortRef.current.abort();
      abortRef.current = null;
    }
    const firstMountNoSelection = !convLoadedRef.current && conversationId === null;
    convLoadedRef.current = true;
    if (firstMountNoSelection) return;
    // 快速提单弹层绑定原会话：真正切走会话/新建会话时收起，防止旧会话的版本面板/
    // 确认弹窗浮在新会话上、提交后把工单概览写进错误会话。
    // 首轮回答结束把 conversationId 从 null 同步成当前会话时 convRef 已指向它，不误关。
    if (convRef.current && convRef.current !== conversationId) {
      setQuickVersionAsk(null);
      setQuickConfirm(null);
    }
    if (conversationId === null) {
      // 新建会话：清空消息 + sessionId，标题显示「新建会话」
      convRef.current = null;
      setMessages([]);
      setSessionId('');
      setConversationTitle('新建会话');
      return;
    }
    // 优先从内存缓存恢复：切回已有会话时可零延迟还原（含未落库的乐观消息），
    // 根除 getConversation 早于 appendMessage 落库 / 切回竞态导致的新消息丢失。
    const cached = convMessagesCache[conversationId];
    if (cached) {
      convRef.current = conversationId;
      setMessages(cached);
      scrollToBottomNow();
      // 后台静默校正：缓存可能是乐观消息/流式中间态快照，DB 为最终一致源。
      // 仅当 DB 条数更多（有新落库的消息）才覆盖：appendMessage 是 fire-and-forget，
      // 切回瞬间 DB 可能还少于缓存（乐观用户消息 / AI 回复尚未落库），双向不等会把这些
      // 未落库消息覆盖丢失。会话消息只增不改，条数相同即一致，无需回滚。
      getConversation(conversationId).then(async (full) => {
        if (convRef.current !== conversationId) return; // 校正期间又切走了，丢弃
        selfHealVehicleBadge(full);
        // knowledge 模式恢复：同缓存分支也需读 metadata 恢复右屏
        try {
          let metaObj: Record<string, unknown> = {};
          const rawMeta = full.metadata_;
          if (rawMeta) {
            // metadata_ 可能是三种形态：已解析的对象 / 单次 JSON 字符串 / 双重 JSON 编码字符串
            if (typeof rawMeta === 'object') {
              metaObj = rawMeta as Record<string, unknown>;
            } else {
              let parsed: unknown = JSON.parse(String(rawMeta));
              if (typeof parsed === 'string') parsed = JSON.parse(parsed);
              if (parsed && typeof parsed === 'object') metaObj = parsed as Record<string, unknown>;
            }
          }
          if (metaObj.chat_mode === 'knowledge') {
            setChatMode('knowledge');
            const tid = typeof metaObj.task_id === 'string' ? metaObj.task_id : '';
            knowledgeTaskIdRef.current = tid;
            if (tid) {
              // 详情接口直接返回工单对象（不是 { code, data } 包装），metadata_info 已是解析后的对象
              tasksRequest<{ metadata_info?: { requirement_docs?: Array<{ id?: string; title?: string; conversation_id?: string | null }> } }>(
                `/${encodeURIComponent(tid)}?load_comments=false`, { skipCache: true },
              ).then((data) => {
                if (convRef.current !== conversationId) return;
                const docs = data?.metadata_info?.requirement_docs ?? [];
                // 优先找与当前会话关联的文档；否则退到第一个有 id 的文档
                const convId = String(conversationId);
                const linked = docs.find((d) => d?.conversation_id === convId) ?? docs.find((d) => d?.id);
                if (linked?.id) {
                  setKnowledgeDocId(String(linked.id));
                  if (linked.title) setKnowledgeDocTitle(String(linked.title));
                }
              }).catch(() => {});
            }
          }
        } catch { /* metadata 解析失败不阻塞 */ }
        // 👍/👎 状态随消息回填（切会话/刷新后高亮不丢）
        const reactions = await fetchMyReactions(conversationId).catch(() => ({}));
        if (convRef.current !== conversationId) return;
        const fresh = applyReactions(mapDbMessages(full), reactions);
        // 增量合并（不再整体覆盖）：以本地顺序/身份为基准并入 DB 快照——既同步派单状态
        // （切走期间已派单/重新派单换人 → DB assigned_to_name 为准），又绝不丢未落库的
        // 乐观消息、绝不因 DB 行序异常打乱本地已验证的显示顺序。
        setMessages((prev) => mergeDbMessages(prev, fresh));
        // 恢复 sessionId / 标题：缓存恢复分支跳过了 getConversation，这里补上，
        // 否则切回后 sessionId 仍为上一会话的/空，发送时 ensureSessionId 会重新生成 → sessionId 漂移
        const sid = readAiSessionId(full);
        if (sid) setSessionId(sid);
        setConversationTitle(full.title && full.title !== '新会话' ? full.title : '新建会话');
      }).catch(() => {});
      return;
    }
    // 缓存为空（首次进入 / 刷新后）→ 从后端加载
    let cancelled = false;
    let pollId: ReturnType<typeof setInterval> | null = null;
    (async () => {
      try {
        const full = await getConversation(conversationId);
        if (cancelled) return;
        // 同一会话的增量加载（首答归位：conversationId 从 null 变成本轮新会话）才允许
        // merge 保留本地乐观消息；真正切到另一个会话时 convRef 还指向上一个会话，
        // prev 是上一个会话的消息——必须整体替换，否则会把 A 的消息并进 B。
        const sameConversation = convRef.current === conversationId;
        // 👍/👎 状态随消息回填（切会话/刷新后高亮不丢）
        const reactions = await fetchMyReactions(conversationId).catch(() => ({}));
        if (cancelled) return;
        convRef.current = full.id;
        selfHealVehicleBadge(full);
        // knowledge 模式恢复：从会话 metadata 读 chat_mode，刷新/切 Tab 后自动恢复右屏分栏
        try {
          let metaObj: Record<string, unknown> = {};
          const rawMeta = full.metadata_;
          if (rawMeta) {
            // metadata_ 可能是三种形态：已解析的对象 / 单次 JSON 字符串 / 双重 JSON 编码字符串
            if (typeof rawMeta === 'object') {
              metaObj = rawMeta as Record<string, unknown>;
            } else {
              let parsed: unknown = JSON.parse(String(rawMeta));
              if (typeof parsed === 'string') parsed = JSON.parse(parsed);
              if (parsed && typeof parsed === 'object') metaObj = parsed as Record<string, unknown>;
            }
          }
          if (metaObj.chat_mode === 'knowledge') {
            setChatMode('knowledge');
            const tid = typeof metaObj.task_id === 'string' ? metaObj.task_id : '';
            knowledgeTaskIdRef.current = tid;
            // 拉工单 requirement_docs 恢复右屏文档
            if (tid) {
              // 详情接口直接返回工单对象（不是 { code, data } 包装），metadata_info 已是解析后的对象
              tasksRequest<{ metadata_info?: { requirement_docs?: Array<{ id?: string; title?: string; conversation_id?: string | null }> } }>(
                `/${encodeURIComponent(tid)}?load_comments=false`, { skipCache: true },
              ).then((data) => {
                if (cancelled || convRef.current !== conversationId) return;
                const docs = data?.metadata_info?.requirement_docs ?? [];
                // 优先找与当前会话关联的文档；否则退到第一个有 id 的文档
                const convId = String(conversationId);
                const linked = docs.find((d) => d?.conversation_id === convId) ?? docs.find((d) => d?.id);
                if (linked?.id) {
                  setKnowledgeDocId(String(linked.id));
                  if (linked.title) setKnowledgeDocTitle(String(linked.title));
                }
              }).catch(() => { /* 拉取失败不阻塞对话 */ });
            }
          }
        } catch { /* metadata 解析失败不阻塞对话 */ }
        // mapDbMessages 统一做：附件恢复 + AI 文本清洗（带 }/JSON 残留）+ 空白 AI 气泡过滤
        const restored: Message[] = applyReactions(mapDbMessages(full), reactions);
        // 同一会话（首轮问答完成触发会话定位）→ 增量合并，保留乐观消息与项目题按钮；
        // 跨会话切换 → 整体替换，绝不让上一会话的消息留在新会话里。
        setMessages((prev) => (sameConversation && prev.length ? mergeDbMessages(prev, restored) : restored));
        setConversationTitle(full.title && full.title !== '新会话' ? full.title : '新建会话');
        const sid = readAiSessionId(full);
        if (sid) setSessionId(sid);
        else setSessionId('');
        scrollToBottomNow();
        // producer 后台生成中（最后一条 assistant 标记 streaming）：轮询 DB 等 producer 落库完整回复。
        // 刷新打断 SSE 后后端 producer 仍在独立生成，此处轮询拿到 content 后自动替换占位气泡。
        const last = restored[restored.length - 1];
        if (last && last.role === 'assistant' && last.streaming) {
          pollId = setInterval(async () => {
            if (cancelled || convRef.current !== conversationId) {
              if (pollId) clearInterval(pollId);
              return;
            }
            try {
              const fresh = await getConversation(conversationId);
              if (cancelled || convRef.current !== conversationId) {
                if (pollId) clearInterval(pollId);
                return;
              }
              const freshMsgs = mapDbMessages(fresh);
              const newLast = freshMsgs[freshMsgs.length - 1];
              if (newLast && newLast.role === 'assistant' && newLast.content.trim()) {
                // 增量合并替代整体覆盖：producer 完整回复并入本地，顺序/身份以本地为准
                setMessages((prev) => mergeDbMessages(prev, freshMsgs));
                scrollToBottomNow();
                if (pollId) clearInterval(pollId);
              }
            } catch { /* 轮询失败忽略，下次重试 */ }
          }, 2000);
        }
      } catch (e) {
        console.warn('[ChatPanel] 历史消息加载失败:', e);
        Toast({ message: '历史消息加载失败，请刷新重试', theme: 'error' });
      }
    })();
    return () => { cancelled = true; if (pollId) clearInterval(pollId); };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [conversationId]);

  // 切换会话时清掉「待补充清单」卡片：缺口属于具体会话，换会话即失效
  useEffect(() => { setTicketMissing(null); }, [conversationId]);

  // 切走前把当前会话的最新 messages 写入内存缓存（按会话 id），供切回时立即恢复。
  // 用 prevConvIdRef 记录上一轮会话 id，确保写入的是「旧会话」而非已切换的「新会话」，
  // 避免 conversationId 已变但 messages 尚未被新会话覆盖时把旧消息错存到新会话 key。
  useEffect(() => {
    const prev = prevConvIdRef.current;
    if (prev != null && messages.length > 0) {
      // 剔除流式中间态气泡：半截内容不缓存（流式完成后的最终内容由 DB/后台校正兜底），
      // 避免切回时恢复出"过时"的流式快照。
      const stable = messages.filter((m) => !m.streaming);
      if (stable.length > 0) convMessagesCache[prev] = stable;
    }
    prevConvIdRef.current = conversationId;
  }, [conversationId, messages]);

  // call 场景：进入时若带工单讨论上下文，注入引导消息（一次性消费）
  // 同时把 ticketId 存到 ref，供 knowledge 模式发送时取用（chatContext 被 consume 后会清空）
  const knowledgeTaskIdRef = useRef<string>('');
  const knowledgeConvIdRef = useRef<string>('');
  // 右屏文档：knowledge 模式下已创建/已关联的需求文档 id（create/update 后由后端返回填充）
  const [knowledgeDocId, setKnowledgeDocId] = useState<string>('');
  const [knowledgeDocTitle, setKnowledgeDocTitle] = useState<string>('');
  const [knowledgeDocCollapsed, setKnowledgeDocCollapsed] = useState(false);
  const [knowledgeDocWidth, setKnowledgeDocWidth] = useState(50);
  // refreshKey：AI update 后 docId 引用不变时，靠自增此值强制 KnowledgeDocPanel 重新 GET
  const [knowledgeDocRefreshKey, setKnowledgeDocRefreshKey] = useState<number>(0);
  const knowledgeDocPanelRef = useRef<KnowledgeDocPanelHandle | null>(null);
  useEffect(() => {
    if (!isCall) return;
    const ctx = consumeChatContext();
    if (ctx) {
      // 智库 Agent 模式：保存 task_id 和生成 conversation_id
      if (chatMode === 'knowledge') {
        knowledgeTaskIdRef.current = ctx.ticketId || '';
        knowledgeConvIdRef.current = `kb_${Date.now()}_${Math.random().toString(36).slice(2, 8)}`;
        // Task 6：若工单已关联需求文档，刷新页面后右屏自动恢复展示最新版（OQ-1）
        const tid = ctx.ticketId;
        if (tid) {
          tasksRequest<{ metadata_info?: { requirement_docs?: Array<{ id?: string; title?: string }> } }>(
            `/${encodeURIComponent(tid)}?load_comments=false`, { skipCache: true },
          )
            .then((data) => {
              const meta = data?.metadata_info;
              const docs = Array.isArray(meta?.requirement_docs) ? meta.requirement_docs : [];
              const first = docs[0];
              if (first?.id) {
                setKnowledgeDocId(String(first.id));
                if (first.title) setKnowledgeDocTitle(String(first.title));
              }
            })
            .catch(() => { /* 拉取失败不阻塞对话，右屏保持空 */ });
        }
      }
      setMessages((prev) => [
        ...prev,
        {
          id: uid(),
          role: 'assistant',
          content: `关于工单 #${ctx.ticketId}「${ctx.title}」：\n${ctx.description || ''}\n\n我已了解该工单上下文，请告诉我你需要协助分析或处理的方向。`,
          timestamp: new Date().toISOString(),
        },
      ]);
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [chatContext]);

  // 车体扫码进入：待注册「车型定制模式」的车辆身份（确认后记账，首次发送前注册掉即清空）
  const pendingVehicleModeRef = useRef<VehicleContext | null>(null);

  // 确认气泡文案模板（渲染与落库共用）：key-value 分行 + 加粗标签——
  // 标签挤在长句里没有标识性（1014 用户反馈「很随意」）
  // MarkdownRenderer 只挂 remark-gfm（无 remark-breaks）：单 \n 是软换行会被合并
  // 成一段（实测「项目一行、客户车型挤一行」）。key-value 行尾补两个空格 =
  // markdown 标准硬换行，三行各占一行——这两个尾随空格是语义，别清理。
  const vehicleConfirmText = (ctx: VehicleContext) =>
    `**车辆信息已确认**\n\n**项目**：${ctx.projectName || '—'}  \n**客户**：${ctx.customerName || '—'}  \n**车型**：${ctx.vehicleModel || '—'}`;

  // ensureConversation 的稳定引用（registerVehicleModeNow 是 useCallback([])，
  // 直接闭包会锁死旧 sessionId；ref 转发与 pickVehicleChoiceRef 同款）
  const ensureConvRef = useRef<(sid: string, firstContent: string, vehicle?: string) => Promise<number | null>>(
    async () => null,
  );

  // call 场景：扫码确认车辆信息后注入一条引导说明消息，并把车辆身份记下来待发送前注册。
  // 本 effect 必须声明在 [conversationId] 那个清空对话的 effect 之后：
  // 确认时 requestNewConversation() 与 setVehicleContext() 会被批到同一次 render，
  // effect 按声明顺序执行——先清空对话、再追加本条引导消息，消息才不会被清空动作冲掉。
  useEffect(() => {
    if (!isCall) return;
    const ctx = consumeVehicleContext();
    if (ctx) {
      pendingVehicleModeRef.current = ctx;
      setMessages((prev) => [
        ...prev,
        {
          id: uid(),
          role: 'assistant',
          content: vehicleConfirmText(ctx),
          timestamp: new Date().toISOString(),
          vehicleConfirm: true,
        },
      ]);
      // 确认即注册（0930 调整）：本地生成 sessionId 立即绑模式——原「发送前注册」
      // 会让开场题晚到（用户首问之后才出）。confirm 按 session_id 幂等覆盖，
      // 发送前兜底重调无害；开场题在用户首问之前渲染。
      // sid 必须显式生成并回写、不能用 ensureSessionId()：同一 commit 内
      // [conversationId] effect（新建空白会话）已排队 setSessionId('')（下一轮
      // 渲染才生效），本 effect 闭包读到的仍是页面进入时自动恢复出的旧会话 sid。
      // 拿旧 sid 注册 → 首问时 sessionId 已被清空、ensureSessionId 改生成新 sid，
      // 注册与提问落在两个 session 上，车型模式对首问不可见（落默认三域检索、
      // 老内容串味，0930 线上实锤）。同批两次 setSessionId 以最后一次为准，
      // 发送路径复用它；全新 sid 同时保证不污染历史会话。
      const sid = newSessionId();
      setSessionId(sid);
      void registerVehicleModeNow(ctx, sid);
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [vehicleContext]);

  /**
   * 车型模式注册（0930 改造）：确认弹窗「确认」时立即调用（本地生成 sessionId），
   * 成功后渲染开场大方向引导题——必须在用户首问之前出题。
   *
   * 历史：原实现挂发送前（sessionId 到那时才确定），开场题会晚到一轮。现在
   * 确认时本地生成 sid（ensureSessionId）即可立即注册；confirm 按 session_id
   * 幂等覆盖，此函数保留为发送前的兜底（pendingVehicleModeRef 已在确认时清空
   * 则直接 return，不重复调）。
   * 注册失败（二维码不可用 / 网络异常）只提示，不阻断用户提问。
   */
  const registerVehicleModeNow = useCallback(async (ctx: VehicleContext, sid: string): Promise<void> => {
    pendingVehicleModeRef.current = null;
    try {
      const res = await qaModeConfirm({
        session_id: sid,
        // scene = 行 id：后端据此精确取「扫的那一行」录入信息（车型/项目/客户）
        scene: ctx.scene,
        model: ctx.vehicleModel,
        project_name: ctx.projectName,
        customer_name: ctx.customerName,
      });
      if (res?.code !== 0) {
        Toast({ message: res?.message || '二维码不可用，请联系管理员', theme: 'warning' });
        return;
      }
      // SOP 外显按钮（0930）：除引导设施外一个文件一个气泡，点击在线查看
      if (res.data?.manual_docs?.length) {
        setVehicleSopDocs(res.data.manual_docs.map((d) => ({ title: d.title, url: d.url })));
      }
      // 开场引导（1014 转正：confirm 响应直出 + 落库持久化，切会话/刷新后仍在）。
      // ① 车型介绍按钮回填到确认气泡上（合并成一条——用户反馈三条气泡太多）；
      // ② 大方向题独立气泡照旧；③ 两条消息带 metadata 落库，历史恢复靠同一
      // metadata 重建（后端 SSE 落库的追问选项走同一条恢复链路）。
      const guide = res.data?.vehicle_guide;
      const op = res.data?.opening;
      const confirmContent = vehicleConfirmText(ctx);
      if (guide?.choices?.length) {
        setMessages((prev) => prev.map((m) => (
          m.vehicleConfirm
            ? { ...m, vehicle_choices: guide.choices, vehicleGuide: true }
            : m
        )));
      }
      const openingMsgs: Message[] = [];
      if (op?.choices?.length) {
        openingMsgs.push({
          id: uid(),
          role: 'assistant',
          content: op.question,
          timestamp: new Date().toISOString(),
          vehicle_choices: op.choices,
          vehicle_collapsed: op.collapsed_choices || [],
          vehicleOpening: true,
        });
      }
      if (openingMsgs.length) {
        setMessages((prev) => [...prev, ...openingMsgs]);
        // 扫码确认后的引导气泡是新会话的第一批消息：沿用「追加即贴底」会把
        // 「车辆信息已确认」顶出视口上方（开场题+折叠区内容长，实测首屏只剩
        // 尾部）。引导该从上往下读——强制回顶部。双层 rAF 等批量 setMessages
        // commit 完成后执行；atBottom 同步置 false，防后续追加 effect 再拉底。
        requestAnimationFrame(() => requestAnimationFrame(() => {
          const el = messagesContainerRef.current;
          if (el) {
            el.scrollTop = 0;
            atBottomRef.current = false;
          }
        }));
      }
      // 落库（增强路径，失败静默——本地渲染不受影响，只是刷新后引导气泡不再显示）
      void (async () => {
        try {
          const convId = await ensureConvRef.current(sid, '车型引导', ctx.vehicleModel);
          if (!convId) return;
          await appendMessage(convId, 'assistant', confirmContent, {
            metadata: JSON.stringify({
              ...(guide?.choices?.length ? { vehicle_choices: guide.choices, vehicle_guide: true } : {}),
              vehicle_confirm: true,
            }),
          });
          if (op?.choices?.length) {
            await appendMessage(convId, 'assistant', op.question, {
              metadata: JSON.stringify({
                vehicle_choices: op.choices,
                vehicle_collapsed: op.collapsed_choices || [],
                vehicle_opening: true,
              }),
            });
          }
        } catch { /* 落库失败不阻塞引导渲染 */ }
      })();
    } catch {
      Toast({ message: '车型引导模式注册失败，已按常规问答继续', theme: 'warning' });
    }
  }, []);

  /** 生成并登记一个全新 session id（不读现有状态，供强制新建会话的场景使用） */
  const newSessionId = useCallback((): string => {
    const id = generateSessionId();
    trackSession(id);
    return id;
  }, []);

  /** 确保 sessionId——新 AI 模块无需预先创建会话 */
  const ensureSessionId = useCallback((): string => {
    if (!sessionId) {
      const id = newSessionId();
      setSessionId(id);
      return id;
    }
    return sessionId;
  }, [sessionId, newSessionId]);

  /** 新建 DB 会话；只有用户没切走（convRef 仍为空）时才把新会话写回 convRef。
   *  发送过程中用户切到别的会话时，绝不能把 convRef 拽回本次新建会话。 */
  const createConversationForSend = async (sid: string, firstContent: string, vehicle?: string): Promise<number | null> => {
    try {
      const conv = await createConversation({
        title: '新会话',
        scene,
        aiSessionId: sid,
        vehicle,
      });
      if (convRef.current === null) convRef.current = conv.id;
      return conv.id;
    } catch {
      return null;
    }
  };

  /** 确保 DB 会话存在：首条消息时创建（title 用占位「新会话」，第2轮由 AI 生成后同步），后续复用 convRef */
  const ensureConversation = async (sid: string, firstContent: string, vehicle?: string): Promise<number | null> =>
    convRef.current ?? createConversationForSend(sid, firstContent, vehicle);
  ensureConvRef.current = ensureConversation;

  /** 带附件发送：文件(可附文字)一起上传 /qa/upload（SSE 流式），逐步推送 VLM 分析 + 诊断。
   * 方案一（乐观渲染）：点发送即插入用户气泡（附件+文字，内嵌上传进度遮罩）+ AI 分析占位气泡，
   * 上传进度实时更新到用户气泡，完成后遮罩消失、AI 回复填入占位气泡。文件名不拼进文字上下文。 */
  const sendWithFile = async (
    items: Array<{ file: File; url?: string }>,
    content: string,
    skill: AiSkill | null = null,
  ) => {
    const files = items.map((it) => it.file);
    const referenceTicketIds = referenceTicketIdsPayload();
    // 会话快照 + 可中断：上传/VLM 可能几十秒，期间切会话/卸载必须能中止 fetch，
    // 且附件消息/回复只能落到发起时的会话，不能跟着 convRef 漂移。
    const convAtStart = convRef.current;
    const controller = new AbortController();
    abortRef.current = controller;
    // 每个文件独立气泡（像原来单文件一样各自显示图片缩略图/文件卡片）
    const firstImage = files.find((f) => f.type.startsWith('image/'));
    const assistantId = uid();
    const statusCtl = createStatusController((text) => {
      setMessages((prev) => prev.map((m) => (
        m.id === assistantId ? { ...m, statusText: text } : m
      )));
    });
    const hasMessage = content.trim().length > 0;
    const initialPhase: Message['phase'] = firstImage ? 'analyzing_image' : 'analyzing_file';
    const userIds = files.map(() => uid());
    const now = new Date().toISOString();
    const newMsgs: Message[] = [];
    // 有附带文字时先插一个纯文字气泡
    if (hasMessage) {
      newMsgs.push({ id: uid(), role: 'user', content, timestamp: now });
    }
    // 每个文件一个气泡：图片用 blob 缩略图，文件用文件名+大小卡片
    files.forEach((f, i) => {
      const isImage = f.type.startsWith('image/');
      newMsgs.push({
        id: userIds[i],
        role: 'user',
        content: '',
        timestamp: now,
        // 复用已创建的预览 objectURL（避免重复创建；后续上传完成回填真实URL）
        // 独立 objectURL：pendingItems 的预览 URL 会在 clearPendingFiles() 时
        // 被 revoke，直接复用会导致气泡里的 <img> 还没加载就被作废（碎图）。
        imageUrl: isImage ? URL.createObjectURL(f) : undefined,
        attachment: isImage ? null : { name: f.name, size: f.size },
        uploading: true,
        percent: 0,
      });
    });
    // AI 占位气泡
    newMsgs.push({ id: assistantId, role: 'assistant', content: '', phase: initialPhase, streaming: true, timestamp: now });
    setMessages((prev) => [...prev, ...newMsgs]);
    setInput('');
    clearPendingFiles();
    setLoading(true);

    // 流式累计 + 节流渲染（对齐 send 的流式体验）
    let acc = '';
    let visionDone = false;
    let convId: number | null = null;
    let hasResult = false;
    // 回答反馈（1203）：本轮 action（仅 answer 展示入口）+ 每轮只决策一次
    let turnAction = '';
    let feedbackDecided = false;
    // 本轮是否真的展示了入口（拿到 DB id 后持久化到 localStorage）
    let feedbackShown = false;
    let streamError = '';
    let lastFlush = 0;
    // 本轮项目题候选：前端兜底落库时随 metadata 持久化（同 send 主链路）
    let turnChoices: Array<{ index: number; name: string; code?: string }> | null = null;
    let turnVChoices: Array<string> | null = null;
    // 本轮命中的操作手册（ORS-1082）：随 metadata 持久化（切会话/刷新后入口仍在）
    let turnVManuals: Array<{ title: string; url: string }> | null = null;
    let turnArtifacts: ChatArtifact[] | null = null;
    const FLUSH_MS = 90;
    const paint = () => setMessages((prev) => prev.map((m) => {
      if (m.id !== assistantId) return m;
      if (acc) {
        return { ...m, content: looksLikeJsonHead(acc) ? '正在思考…' : acc, phase: undefined };
      }
      const phase: Message['phase'] = (visionDone && (hasMessage || firstImage))
        ? 'thinking'
        : (firstImage ? 'analyzing_image' : 'analyzing_file');
      return { ...m, phase };
    }));
    const schedulePaint = () => {
      const now = Date.now();
      if (now - lastFlush >= FLUSH_MS) { lastFlush = now; paint(); }
    };

    // 已保存的附件元数据（逐个 file_saved 事件累积）
    const savedItems: Array<{ filename: string; object_path?: string; size: number; isImage: boolean }> = [];

    try {
      const sid = ensureSessionId();
      // 扫码进入的车型定制模式：确认时已注册（ref 已清）则跳过；异常未注册才在此兜底
      if (pendingVehicleModeRef.current) await registerVehicleModeNow(pendingVehicleModeRef.current, sid);

      await qaUploadStream(
        sid,
        files,
        content,
        {
        onFileSaved: async (d) => {
          try {
            // 逐文件回执：d.saved 为本次完成的单个文件（档1改造后逐文件 yield）
            const uploaded = d.saved?.[0];
            if (!uploaded) return;
            const fileIdx = files.findIndex((f) => f.name === uploaded.filename);
            const matchedFile = fileIdx >= 0 ? files[fileIdx] : null;
            const isImg = matchedFile?.type.startsWith('image/') ?? false;
            const fileUrl = uploaded.object_path ? attachmentUrl(uploaded.object_path) : undefined;
            savedItems.push({ filename: uploaded.filename, object_path: uploaded.object_path, size: uploaded.size, isImage: isImg });
            // 回填对应文件气泡的真实 URL（blob:→代理URL），上传完成遮罩消失
            if (fileIdx >= 0 && userIds[fileIdx]) {
              setMessages((prev) => prev.map((m) => {
                if (m.id !== userIds[fileIdx]) return m;
                const updated: Message = { ...m, uploading: false, percent: 100 };
                if (isImg && fileUrl) {
                  if (m.imageUrl?.startsWith('blob:')) URL.revokeObjectURL(m.imageUrl);
                  updated.imageUrl = fileUrl;
                } else if (!isImg && fileUrl && m.attachment) {
                  updated.attachment = { ...m.attachment, url: fileUrl };
                }
                return updated;
              }));
            }
            // 全部保存后持久化用户消息
            if (savedItems.length === files.length) {
              convId = convAtStart ?? await createConversationForSend(sid, content || `[发送了${files.length}个附件]`);
              if (convId) {
                const cid: number = convId;
                const fileUrls = JSON.stringify(savedItems.map((it) => ({ filename: it.filename, object_path: it.object_path, size: it.size, isImage: it.isImage })));
                const persist = async (attempt: number): Promise<void> => {
                  try {
                    await appendMessage(cid, 'user', content || `[发送了${files.length}个附件]`, { fileUrls, messageType: firstImage ? 'image' : 'file' });
                  } catch (e) {
                    if (attempt < 3) {
                      await new Promise((r) => setTimeout(r, 300 * attempt));
                      return persist(attempt + 1);
                    }
                    console.warn('[ChatPanel] 附件消息落库失败（已重试3次）:', e);
                  }
                };
                void persist(1);
              }
            }
          } catch (e) {
            console.warn('[ChatPanel] 上传文件已保存，但持久化会话失败:', e);
          }
        },
        onToken: (tok) => {
          // VLM 画面转述只作为主诊断的输入，不再直接展示给用户；统一等 vision_done 后展示主回答
          if (!visionDone) return;
          // 正文开始输出：立即清除/取消进度文案（防闪烁控制器 pending timer 一并取消）
          statusCtl.clear();
          acc += tok;
          schedulePaint();
        },
        onVisionDone: () => {
          visionDone = true;
          paint();
        },
        onResult: (data) => {
          hasResult = true;
          if (typeof data.action === 'string') turnAction = data.action;
          if (data.ticket) refreshTasks();
          // 项目题（附件+文字触发提单闸门）：与纯文字路径统一挂可点按钮
          if (data.project_ask && Array.isArray(data.project_choices) && data.project_choices.length) {
            const choices = data.project_choices as Array<{ index: number; name: string; code?: string }>;
            turnChoices = choices;
            setMessages((prev) => prev.map((m) => (m.id === assistantId ? { ...m, project_choices: choices } : m)));
          }
          // 快速提单（ORS-1332）：USP产品 选完项目 → 弹版本面板
          if (data.version_ask && data.quick_ticket) {
            const qt = data.quick_ticket as { project?: string; project_id?: string; ticket_type?: string };
            setQuickVersionAsk({
              visible: true,
              sessionId: sid,
              project: String(qt.project || 'USP产品'),
              projectId: String(qt.project_id || ''),
              isBug: qt.ticket_type === 'bug',
            });
          }
          // 车型追问气泡（0930）：附件+文字路径与纯文字路径统一挂可点按钮
          if (Array.isArray(data.vehicle_choices) && data.vehicle_choices.length) {
            const vchoices = data.vehicle_choices as Array<string>;
            turnVChoices = vchoices;
            setMessages((prev) => prev.map((m) => (m.id === assistantId ? { ...m, vehicle_choices: vchoices } : m)));
          }
          // 相关操作手册（ORS-1082）：附件+文字路径与纯文字路径统一挂手册入口
          if (Array.isArray(data.vehicle_sop_docs) && data.vehicle_sop_docs.length) {
            const vmanuals = data.vehicle_sop_docs as Array<{ title: string; url: string }>;
            turnVManuals = vmanuals;
            setMessages((prev) => prev.map((m) => (m.id === assistantId ? { ...m, vehicle_manuals: vmanuals } : m)));
          }
          const artifacts = parseChatArtifacts(data.artifacts);
          if (artifacts) {
            turnArtifacts = artifacts;
            setMessages((prev) => prev.map((m) => (m.id === assistantId ? { ...m, artifacts } : m)));
          }
          if (!acc && typeof data.message === 'string' && data.message) {
            statusCtl.clear();
            acc = data.message;
            paint();
          }
        },
        onStatus: (st) => {
          const stage = String(st.stage || '');
          // 附件+文字提单：后端字段齐全 → status:review → 与纯文字路径同一弹窗
          if (stage === 'review' && st.draft) {
            // 上传期间已切走：旧会话的确认弹窗不能弹到新会话上
            if (convId && convRef.current !== convId) return;
            statusCtl.clear();
            const draft = st.draft as TicketDraft;
            setMessages((prev) => prev.map((m) => (
              m.id === assistantId ? { ...m, phase: undefined, statusText: undefined } : m
            )));
            setQuickVersionAsk(null);  // 版本面板尚未关闭时（用户直接打字答版本）兜底收起
            if (isQuickUspDraft(draft)) {
              setQuickConfirm({ visible: true, sessionId: sid, draft });
              return;
            }
            setTicketConfirm({
              visible: true,
              draft,
              overrides: {},
              submitting: false,
              force_submit: !!st.force_submit,
              dualTicket: false,
              projectOwner: null,
            });
            void loadTicketSteps(String(draft.type ?? ''));
            void loadProjectMatch(sid);
            return;
          }
          if (stage === 'tool') {
            // 工具真实开始/结束事件：只在 start 更新文案（end 保持当前阶段直到下一阶段/正文）
            if (st.phase === 'start') {
              const text = statusTextFromEvent(st as unknown as Record<string, unknown>);
              if (text) statusCtl.set(text);
            }
            return;
          }
          if (stage === 'retrieving') {
            const cur = statusCtl.current;
            const keepSpecific = !!cur && cur !== '检索资料中…' && cur !== '检索知识库中…' && cur !== '思考中…';
            if (!keepSpecific) statusCtl.set('检索知识库中…');
            return;
          }
          if (stage === 'analyzing' || stage === 'diagnosing') {
            statusCtl.set('思考中…');
            return;
          }
          const text = statusTextFromEvent(st as unknown as Record<string, unknown>);
          if (text) statusCtl.set(text);
        },
        onError: (msg) => {
          streamError = msg;
        },
        onVisionError: (msg) => {
          // 图片识别失败不阻断整轮（后端会降级为不分析图片），给个轻提示即可
          Toast({ message: `图片识别失败：${msg}`, theme: 'warning' });
        },
      },
      webSearchRef.current,
      { skillId: skill?.id, referenceTicketIds, signal: controller.signal },
      );
      if (referenceTicketIds !== undefined && referenceTicketIds.length === 0) {
        referenceClearedRef.current = false;
      }

      if (streamError && !acc) {
        // 文件已全部保存成功 → 是诊断流中断，不是上传失败；
        // 只提示 AI 回复中断，不标红文件气泡（避免「图片上传失败」误报）。
        if (savedItems.length === files.length) {
          setMessages((prev) => prev.filter((m) => m.id !== assistantId));
          Toast({ message: `AI 回复中断，请重试: ${streamError}`, theme: 'error' });
          return;
        }
        throw new Error(streamError);
      }

      const finalContent = sanitizeAiText(acc);
      // 回答反馈入口（1203）：仅正常回答（action=answer）且按后端配置概率展示；
      // 每轮只决策一次（概率与 10 分钟会话冷却在 pickFeedbackOffer 内）
      let showFeedback = false;
      if (finalContent && !feedbackDecided) {
        feedbackDecided = true;
        showFeedback = pickFeedbackOffer(turnAction);
        if (showFeedback) feedbackShown = true;
      }
      if (finalContent) {
        setMessages((prev) => prev.map((m) => (m.id === assistantId ? { ...m, content: finalContent, phase: undefined, statusText: undefined, streaming: false, ...(showFeedback ? { feedbackPrompt: true } : {}) } : m)));
        // 落库成功后回写 DB id（同 finishDrain 对账策略，防合并幽灵重复）；
        // 项目题候选/车型选项/相关手册随 metadata 持久化（切会话/刷新后按钮可恢复）
        // ⚠️ 三者合并成一个 metadata 对象：同一 key 多次展开会互相覆盖
        // （旧写法两行 spread 都写 metadata，后者覆盖前者 → 项目题候选丢失）
        if (convId) {
          const _meta: Record<string, unknown> = {};
          if (turnChoices) _meta.project_choices = turnChoices;
          if (turnVChoices) _meta.vehicle_choices = turnVChoices;
          if (turnVManuals) _meta.vehicle_manuals = turnVManuals;
          if (turnArtifacts) _meta.artifacts = turnArtifacts;
          appendMessage(convId, 'assistant', finalContent,
            Object.keys(_meta).length ? { metadata: JSON.stringify(_meta) } : {},
          ).then((dbMsg) => { if (dbMsg?.id) { if (feedbackShown) markFeedbackPrompt(String(dbMsg.id)); setMessages((prev) => prev.map((m) => (m.id === assistantId ? { ...m, id: String(dbMsg.id) } : m))); } }).catch(() => {});
        }
      } else if (!hasResult) {
        setMessages((prev) => prev.filter((m) => m.id !== assistantId));
      } else {
        // 上传路径拿不到正文（纯技能/空回复）：同样要撤掉 phase/statusText，
        // 否则气泡停在「正在分析图片/思考中」。
        setMessages((prev) => prev.map((m) => (m.id === assistantId ? { ...m, phase: undefined, statusText: undefined, streaming: false } : m)));
      }
      // 附件首轮建出的会话要出现在抽屉里（sendWithFile 不走文本路径的
      // setConversationId/refreshConversations）；标题可能稍后才写库，这里先入列。
      refreshConversations();
    } catch (err) {
      const aborted = err instanceof DOMException && err.name === 'AbortError';
      if (aborted) {
        // 切会话/卸载主动中断：不打扰用户；后端 producer 可能仍落库，切回从 DB 恢复
        setMessages((prev) => prev.filter((m) => m.id !== assistantId));
      } else {
        // 区分「文件从未保存成功」和「文件已保存但诊断流中断」：
        // 前者才标红文件气泡（真上传失败），后者只提示 AI 回复中断。
        const allSaved = savedItems.length === files.length;
        if (allSaved) {
          // 文件全部保存成功：不标红文件，只移除 AI 占位气泡 + 提示回复中断
          setMessages((prev) => prev.filter((m) => m.id !== assistantId));
          if (!isKickingToLogin()) {
            Toast({ message: `AI 回复中断，请重试: ${err instanceof Error ? err.message : ''}`, theme: 'error' });
          }
        } else {
          // 部分/全部未保存：只标红未保存成功的文件（已保存的不标红）
          setMessages((prev) => prev.map((m) => {
            const idx = userIds.indexOf(m.id);
            if (idx < 0) return m;
            const fname = files[idx]?.name ?? '';
            const wasSaved = savedItems.some((it) => it.filename === fname);
            return wasSaved ? m : { ...m, uploading: false, failed: true };
          }));
          setMessages((prev) => prev.filter((m) => m.id !== assistantId));
          if (!isKickingToLogin()) {
            Toast({ message: `发送失败: ${err instanceof Error ? err.message : ''}`, theme: 'error' });
          }
        }
      }
    } finally {
      statusCtl.clear();
      if (abortRef.current === controller) abortRef.current = null;
      setLoading(false);
    }
  };

  const send = async (text: string, opts?: { keepInput?: boolean; ignoreFiles?: boolean }) => {
    const content = text.trim();
    const files = opts?.ignoreFiles ? [] : pendingItems.map((it) => it.file);
    if (!content && files.length === 0) return;
    if (!token) { kickToLogin('请先登录'); return; }
    // 单条消息长度上限：后端 QAAskRequest.query max_length=500，超长会 422。
    // 前端先行拦截，给出明确提示而非让后端报错（#403 发送失败 HTTP 422 根因）。
    if (content.length > 500) {
      Toast({ message: '单条消息上限 500 字，请精简或转为附件上传', theme: 'warning' });
      return;
    }
    // 显式工具（ORS-1323）：发送前校验 JSON 源；当前会话中的历史 JSON 附件也可复用。
    const activeSkill = selectedSkillRef.current;
    if (activeSkill?.requires_attachment && !hasJsonSource) {
      Toast({ message: '请先上传 USP 地图 JSON，再使用该工具', theme: 'warning' });
      return;
    }
    if (sendingRef.current) return; // 防双发
    sendingRef.current = true;
    const referenceTicketIds = referenceTicketIdsPayload();
    // 产物型工具（如地图转换）发送后取消选中；查询型工具保持选中，支持连续追问
    if (activeSkill?.requires_attachment) setSelectedSkill(null);
    // 用户主动发送：恢复贴底跟随（即使刚才在上滑看历史，最新对话也要立即进入视野）
    resumeFollowBottom();
    // 用户开始补充信息：清掉待补充清单卡片（新一轮对话后再 prepare 会重新给出最新缺口）
    setTicketMissing(null);

    // 带附件：走 /qa/upload（SSE 流式），由 sendWithFile 流式渲染 VLM 分析 + 诊断
    if (files.length > 0) {
      try {
        await sendWithFile(pendingItems, content, activeSkill);
      } finally {
        sendingRef.current = false;
      }
      return;
    }

      // 纯文字：走 /qa/ask/stream 流式
    const userMessage: Message = {
      id: uid(),
      role: 'user',
      content,
      timestamp: new Date().toISOString(),
    };
    setMessages((prev) => [...prev, userMessage]);
    // 选项按钮点击发送「序号/选项全文」时保留用户正在输入的内容（keepInput）；
    // ignoreFiles 让待发附件留在输入区，不被选项消息顺带发走。
    if (!opts?.keepInput) setInput('');
    setLoading(true);

    const assistantId = uid();
    const statusCtl = createStatusController((text) => {
      setMessages((prev) => prev.map((m) => (
        m.id === assistantId ? { ...m, statusText: text } : m
      )));
    });
    // 节流渲染相关变量提升到函数作用域：try 块内的 const/let 对 finally 不可见，必须外提
    let acc = '';
    let pending = '';
    // 回答反馈（1203）：本轮 action（仅 answer 展示入口）+ 每轮只决策一次。
    // 必须提升到函数作用域：finishDrain/finally 在 try 块外，需要可见。
    let turnAction = '';
    let feedbackDecided = false;
    // 本轮是否真的展示了入口（拿到 DB id 后持久化到 localStorage，
    // 保证切系统任务/刷新重建消息后入口不消失）
    let feedbackShown = false;
    // 本轮 assistant 消息的 DB id（message_created 或前端兜底落库回传），
    // 入口状态按它持久化；与 assistantDbId 分开是因为兜底落库的 id 也要记。
    let feedbackDbId: string | null = null;
    // 本轮项目题候选（result 事件挂到气泡）：前端兜底落库时随 metadata 持久化
    // （后端 SSE 主路径自己写 metadata，这里仅老后端未接管时的兜底）
    let turnChoices: Array<{ index: number; name: string; code?: string }> | null = null;
    let turnVChoices: Array<string> | null = null;
    // 本轮命中的操作手册（ORS-1082）：随 metadata 持久化
    let turnVManuals: Array<{ title: string; url: string }> | null = null;
    let turnArtifacts: ChatArtifact[] | null = null;
    let typeTimer: ReturnType<typeof setInterval> | null = null;
    // 伪流式（打字机缓冲）：token 先入 pending 队列，定时器按积压规模渐进出字到 acc。
    // 上游（中转站）token 是突发块+真空期交替，直接上屏就是「卡一下出一坨」；
    // 匀速重放把突发摊平、真空期平滑衔接，视觉上始终在打字。
    // 渐进档位：积压越多出字越快，但每档只跳小一档，视觉连续不突变——
    //   积压 ≤ 200 字   → 每 tick 6 字（≈75 字/秒，跟上游平均供给 55-75 持平，缓冲不轻易耗尽）
    //   积压 ≤ 400 字   → 每 tick 10 字（≈125 字/秒，追上游突发，摊平大坨）
    //   积压 >  400 字   → 每 tick 14 字（≈175 字/秒，快速清积压，避免排空拖尾）
    // 相比老的二值切换（≤300 字出 3 / >300 字出 9），避免了瞬时跳到 9 的「卡一下涌出」。
    // 「收尾出完」：流结束后不一次性并入，而是等定时器把剩余 pending 按档位逐字出完
    // （drain=true），尾部同样平滑，杜绝「后面一下出来好几行」。
    const TYPE_TICK_MS = 80;
    // 由小到大积压档位 → 每 tick 出字数：积压依次跨过 0 / 200 / 400 字时档位 6 → 10 → 14
    const TYPE_SPEED_STEPS: Array<{ threshold: number; chars: number }> = [
      { threshold: 0, chars: 6 },
      { threshold: 200, chars: 10 },
      { threshold: 400, chars: 14 },
    ];
    // sentConvId 快照：流式期间用户可能切换会话，convRef 会被 effect 改写指向新会话；
    // 后续 AI 回复落库/首轮会话同步必须用此快照，否则回复会错写进新会话（表现为"过时/错位回复"）
    let sentConvId: number | null = null;
    // 后端增量落库写出的 assistant 消息 DB id：由流式 event:message_created 回传。
    // 命中即说明后端已接管落库，前端不再重复写（避免重复消息）；未命中(老后端/建消息失败)则前端兜底落库。
    let assistantDbId: number | null = null;
    // 本轮 user 消息 DB id：前端乐观落库返回值 或 后端代建后经 message_created 回传。
    // 两者都未命中（前端写失败 + 旧后端）→ 流结束兜底补写，避免丢问题。
    let userDbId: number | null = null;
    // 流式中间渲染：疑似 LLM 协议 JSON 头泄漏（{ / ``` 开头）时以占位代替，避免残破 JSON 闪现上屏
    // 有正文即清掉 phase/statusText：提单意图轮会先发 status:generating_ticket（气泡切
    // 「正在生成工单」占位），若随后没走 review 而是被项目题闸门接管出题，占位不撤会
    // 一直停在「思考中…」把真正的题面挡住（1211 生产张会丽实锤）。
    const renderAcc = () => setMessages((prev) => prev.map((m) => (m.id === assistantId ? {
      ...m,
      content: looksLikeJsonHead(acc) ? '正在思考…' : acc,
      ...(acc ? { phase: undefined, statusText: undefined } : {}),
    } : m)));
    // 收尾排空标志：流已结束（done），剩余 pending 继续逐字出完而非一次性并入
    let draining = false;
    // 排空完成回调已触发：防止重复定稿（finally + 排空完成各触发一次）
    let drainFinished = false;
    const startTyping = () => {
      if (typeTimer) return;
      const timer = setInterval(() => {
        if (!pending) {
          // 缓冲已空：流结束且已排空 → 定稿停表；否则为上游真空期（还没结束），保持空转等新 token
          if (draining) {
            clearInterval(timer);
            if (typeTimer === timer) typeTimer = null;
            finishDrain();
          }
          return;
        }
        const len = pending.length;
        // 按积压规模取当前档位的出字数（从高到低匹配第一个满足的档）
        let _chars = TYPE_SPEED_STEPS[0].chars;
        for (let i = TYPE_SPEED_STEPS.length - 1; i >= 0; i--) {
          if (len > TYPE_SPEED_STEPS[i].threshold) { _chars = TYPE_SPEED_STEPS[i].chars; break; }
        }
        acc += pending.slice(0, _chars);
        pending = pending.slice(_chars);
        renderAcc();
      }, TYPE_TICK_MS);
      typeTimer = timer;
    };
    // 排空定稿：剩余 pending 已全部逐字上屏 → 置 streaming:false 触发 Markdown 重渲染 + 贴底校正。
    // 仅成功路径由排空回调触发；错误/中断路径在 finally 直接定稿（不依赖排空）。
    const finishDrain = () => {
      if (drainFinished) return;
      drainFinished = true;
      const finalDrainContent = sanitizeAiText(acc) || acc;
      // 回答反馈入口（1203）：仅正常回答且按配置概率展示；每轮只决策一次
      let showFeedback = false;
      if (finalDrainContent && !feedbackDecided) {
        feedbackDecided = true;
        showFeedback = pickFeedbackOffer(turnAction);
        if (showFeedback) {
          feedbackShown = true;
          markFeedbackPrompt(feedbackDbId);
        }
      }
      // 定稿即对账：本地乐观 AI 气泡的临时 id → DB id（与 user 消息落库后回写 id 同策略）。
      // 否则切回会话时 mergeDbMessages 按 id 匹配不上，DB 侧回复会被整段追加到尾部（幽灵重复回复）。
      // 仅在有内容时回写：无内容的空气泡仍按临时 id 走移除逻辑。
      setMessages((prev) => prev.map((m) => (m.id === assistantId ? { ...m, content: finalDrainContent, phase: undefined, statusText: undefined, streaming: false, ...(assistantDbId != null && finalDrainContent ? { id: String(assistantDbId) } : {}), ...(showFeedback ? { feedbackPrompt: true } : {}) } : m)));
      requestAnimationFrame(() => requestAnimationFrame(scrollToBottom));
    };
    try {
      const sid = ensureSessionId();
      // 扫码进入的车型定制模式：确认时已注册（ref 已清）则跳过；异常未注册才在此兜底
      if (pendingVehicleModeRef.current) await registerVehicleModeNow(pendingVehicleModeRef.current, sid);
      // 会话快照：发送开始时锁定本轮会话；期间用户切会话/新建会话不得改变
      // 目标（旧代码在两个 await 之后才读 convRef，会把回复落进切换后的会话）。
      const convAtStart = convRef.current;
      const wasNew = !convAtStart; // 新会话：首轮问答完成后才同步到列表
      // 持久化用户消息（首条会顺带建会话）。
      // 必须 await 落库完成后再启动流式（happens-before）：user 行先提交拿到更小的 sequence，
      // 后端随后建的 assistant 占位必然排在其后——顺序由落库顺序结构性保证，与网络时序解耦。
      // metadata 携带幂等键（本地乐观 id，数字+小写字母 LIKE 安全）：后端单写入方逻辑按它
      // 复用本行（不会重复建）；前端写失败时由后端代建（persist_user_message=true）。
      const convId = convAtStart ?? await createConversationForSend(sid, content);
      if (convId) {
        try {
          const dbMsg = await appendMessage(convId, 'user', content, { metadata: JSON.stringify({ client_message_id: userMessage.id }) });
          userDbId = Number(dbMsg.id);
          // 用 DB id 替换乐观消息 id：后续刷新/轮询返回同一条 DB 记录，key 一致避免闪动。
          setMessages((prev) => prev.map((m) => (m.id === userMessage.id ? { ...m, id: String(dbMsg.id) } : m)));
        } catch (e) {
          console.warn('[ChatPanel] 用户消息落库失败:', e);
        }
      }
      // 会话快照（发送时确定的 id）：流式期间用户切会话时，回复仍落本轮会话。
      sentConvId = convId ?? convRef.current;
      // 已切走就不往当前消息列表塞 assistant 占位（否则 B 会话会多出一个气泡）；
      // 回复由后端按 sentConvId 落库，切回 A 时从 DB 恢复。
      if (convRef.current === sentConvId) {
        // 文本问答：首帧只转圈不写文案（规划器阶段不先闪「思考中…」）；
        // 后端下发 retrieving 显示「检索资料中…」，主回答器 analyzing 再切「思考中…」。
        setMessages((prev) => [...prev, {
          id: assistantId, role: 'assistant', content: '', statusText: '', streaming: true,
          timestamp: new Date().toISOString(),
        }]);
      }

      // 提单 Agent
      // 智库 Agent 模式（?mode=knowledge 进入）：路由到独立的 /api/ai/knowledge/chat 接口，
      // 该接口负责整理需求文档并自动关联回工单；不走普通 QA 流式链路。
      const isKnowledgeMode = chatMode === 'knowledge';
      const apiPath = isKnowledgeMode
        ? `${API_CONFIG.AI.BASE_URL}/knowledge/chat`
        : `${API_CONFIG.AI.BASE_URL}/qa/ask/stream`;
      // 把已落库的会话 id 传给后端，由后端在流式中增量落库 assistant 回复（刷新/切 Tab 可从 DB 恢复）。
      // persist_user_message + client_message_id：单写入方——后端确保 user 消息已落库
      // （前端已写则按幂等键复用，写失败则代建）并建 assistant 占位（parent 指向 user）。
      // 旧后端忽略这两个字段，行为回退为 7c36199 的时序修复版，安全兼容。
      const apiBody = JSON.stringify({
        session_id: sid,
        query: content,
        conversation_id: sentConvId,
        persist_user_message: true,
        client_message_id: userMessage.id,
        // AI 按用户语言直出回答（ORS-1250）：与 qaAskStream/qaUploadStream 同一口径，
        // 由前端按浏览器语言注入（BCP-47 主码），后端 zh/空时不注入、行为不变。
        language: detectLanguage(),
        // 联网搜索开关（1204）：后端还需 AI_WEB_SEARCH_ENABLED=1 才真正联网
        web_search: webSearchRef.current,
        // 显式 Skill 调用（ORS-1323）：旧后端忽略，行为回退自然语言触发
        ...(activeSkill ? { skill_id: activeSkill.id } : {}),
        // 引用历史工单（v1 最多 3 张）：reference_ticket_ids + 兼容旧字段 reference_ticket_id；
        // ids=[] + 0 清除已有引用；都不携带则保持会话状态
        ...referenceTicketRequestFields(referenceTicketIds),
      });

      // AbortController：切换会话/卸载时主动中断流式，避免后台 setMessages 串台丢消息
      const controller = new AbortController();
      abortRef.current = controller;

      // 智库 Agent 模式：接口返回普通 JSON（非 SSE 流式），单独处理。
      if (isKnowledgeMode) {
        // 从 ref 取 task_id 和 conversation_id（chatContext 已被 consume 清空，不能再依赖它）
        const taskId = knowledgeTaskIdRef.current || '';
        const convId = knowledgeConvIdRef.current || '';
        const kbBody = JSON.stringify({
          message: content,
          task_id: taskId || undefined,
          conversation_id: convId || undefined,
          // 前端会话表 id：后端关联回工单时写入 requirement_docs，详情页据此跳转会话
          frontend_conversation_id: sentConvId ? String(sentConvId) : undefined,
        });
        const kbResp = await fetchWithAuth(apiPath, { method: 'POST', body: kbBody, signal: controller.signal });
        if (!kbResp.ok) throw new Error(`HTTP ${kbResp.status}`);
        const kbData = await kbResp.json();
        const kbReply = kbData?.data?.reply || kbData?.reply || '（无回复）';
        const kbCreated = kbData?.data?.created === true;
        const kbUpdated = kbData?.data?.updated === true;
        const kbDoc = kbData?.data?.doc;
        // 后端返回的 conversation_id 存回 ref，后续轮次复用
        if (kbData?.conversation_id) {
          knowledgeConvIdRef.current = kbData.conversation_id;
        }
        // 把回复作为 assistant 消息上屏
        setMessages((prev) => prev.map((m) => m.id === assistantId ? {
          ...m, content: kbReply, streaming: false, phase: undefined, statusText: undefined,
        } : m));
        // 关键：knowledge 模式不走普通流式逐字累积，acc 始终为空。
        // 若不同步 acc 并标记 drainFinished，finally 块会用空 acc 覆盖掉刚回填的回复
        // （表现为「后端已 200 返回 reply，前端却显示空气泡」）。
        acc = kbReply;
        drainFinished = true;
        // knowledge 模式的 AI 回复也必须落库到前端会话表，否则再次打开会话时只剩用户消息
        // （后端 knowledge/chat 不负责写前端会话表，需前端手动调 appendMessage）
        if (sentConvId) {
          appendMessage(sentConvId, 'assistant', kbReply).catch((e) => {
            console.warn('[ChatPanel] knowledge 模式 AI 回复落库失败:', e);
          });
          // knowledge 模式不走 SSE 的 title 事件，首条用户消息发送后手动更新会话标题
          // （否则标题永远停留在「新建会话」）
          if (conversationTitle === '新建会话' || conversationTitle === '新会话') {
            const title = content.trim().slice(0, 20) + (content.trim().length > 20 ? '…' : '');
            if (title) {
              setConversationTitle(title);
              renameConversation(sentConvId, title).catch(() => {});
              refreshConversations();
            }
          }
          // 在会话 metadata 里标记 chat_mode=knowledge + task_id，重新打开会话时据此恢复右屏
          // （否则刷新/切 Tab 后 chatMode 丢失，左右分栏无法恢复）
          const taskId = knowledgeTaskIdRef.current || '';
          updateConversationMeta(sentConvId, { chat_mode: 'knowledge', ...(taskId ? { task_id: taskId } : {}) }).catch(() => {});
        }
        // 创建/更新成功后刷新工单关联列表（由后端自动关联，前端无需手动调）
        if (kbCreated || kbUpdated) {
          refreshTasks();
        }
        // 右屏文档视图：create / update 成功后用返回的 doc.id 初始化/刷新右屏（AC-2/AC-4/AC-5）
        if (kbDoc?.id) {
          // AC-6：AI update 回写前若右屏有未保存修改，弹确认避免静默覆盖
          if (kbUpdated && knowledgeDocPanelRef.current?.isDirty()) {
            const ok = window.confirm('右屏有未保存的修改，AI 更新将覆盖。是否继续？（提示：取消不会回滚 AI 已完成的智库更新）');
            if (!ok) {
              // 用户选取消：保留右屏未保存内容，不刷新右屏
              return;
            }
          }
          setKnowledgeDocId(String(kbDoc.id));
          if (kbDoc.title) setKnowledgeDocTitle(String(kbDoc.title));
          // update 成功时 docId 引用不变，靠 refreshKey 自增强制右屏重新 GET 最新版
          if (kbUpdated) {
            setKnowledgeDocRefreshKey((k) => k + 1);
          }
        }
        return; // 不走下方 SSE 流式解析
      }

      const response = await fetchWithAuth(apiPath, { method: 'POST', body: apiBody, signal: controller.signal });
      if (referenceTicketIds !== undefined && referenceTicketIds.length === 0 && response.ok) {
        referenceClearedRef.current = false;
      }

      if (!response.ok) throw new Error(`HTTP ${response.status}`);

      const reader = response.body!.getReader();
      const decoder = new TextDecoder();
      let ticketCreatedThisTurn = false;
      let currentEvent = '';
      let streamError = ''; // 流式 event:error 的错误信息（之前静默吞掉 → 空气泡）
      // SSE 按行解析：chunk 边界可能切开一行（如 data: {"token":"部 + 分"}），
      // 用 buffer 拼接，pop() 保留最后不完整行到下个 chunk，避免 JSON.parse 失败丢 token（空白）。
      const processLine = (line: string) => {
        if (line.startsWith('event: ')) {
          currentEvent = line.slice(7);
          return;
        }
        if (!line.startsWith('data: ')) return;
        try {
          const data = JSON.parse(line.slice(6));
          // 后端建好的 assistant 消息 DB id（后端 SSE 侧落库接管后回传）：
          // 挂到气泡作 merge 对账锚点（不替换 id——流式闭包持续用本地 id 引用）。
          // 不挂的话，打字机排空未完时首轮 setConversationId 触发的 DB 快照合并
          // 按 role+content 匹配失手 → DB 版被当新消息追加 → 幽灵重复气泡
          if (currentEvent === 'message_created' && data.message_id) {
            assistantDbId = data.message_id;
            const dbMsgId = String(data.message_id);
            feedbackDbId = dbMsgId;
            // 入口已展示但决策时还不知道 DB id（极端时序）→ 这里补记
            if (feedbackShown) markFeedbackPrompt(dbMsgId);
            setMessages((prev) => prev.map((m) => (m.id === assistantId && !m.dbId ? { ...m, dbId: dbMsgId } : m)));
          }
          // 后端代建/复用的 user 消息 id（前端写入失败时由后端按幂等键代建）：对账乐观气泡 id。
          // 前端写入成功时气泡 id 已是同一 DB id，此替换为无操作。
          if (currentEvent === 'message_created' && data.user_message_id) {
            userDbId = Number(data.user_message_id);
            const dbUserId = String(data.user_message_id);
            setMessages((prev) => prev.map((m) => (m.id === userMessage.id ? { ...m, id: dbUserId } : m)));
          }
          if (data.token) {
            // 正文开始输出：立即清除/取消进度文案（含防闪烁 pending timer）
            statusCtl.clear();
            pending += data.token;
            startTyping();
          } else if (data.content) {
            statusCtl.clear();
            pending += data.content;
            startTyping();
          }
          // 流式错误（如诊断 pipeline 抛错）：捕获错误信息，循环结束后抛出，避免静默空气泡
          if (currentEvent === 'error' && data.error) {
            streamError = data.error;
          }
          // 本轮 action（answer/ask/submit）：仅 answer 展示回答反馈入口
          if (currentEvent === 'result' && typeof data.action === 'string') {
            turnAction = data.action;
          }
          // 提单 Agent（对话中输入「转工单」等）：result 事件携带 ticket，标记本轮已建单
          if (currentEvent === 'result' && data.ticket) {
            ticketCreatedThisTurn = true;
          }
          // 项目题（对话闸门出题轮）：result 携带 project_choices → 挂到本轮
          // assistant 气泡渲染可点按钮（与按钮转工单路径统一：点击=发送序号
          // 走编号还原→预填→弹窗链路）。题面 token 已流式上屏，按钮随定稿出现
          if (currentEvent === 'result' && data.project_ask && Array.isArray(data.project_choices)) {
            const choices = data.project_choices as Array<{ index: number; name: string; code?: string }>;
            if (choices.length) {
              turnChoices = choices;
              setMessages((prev) => prev.map((m) => (m.id === assistantId ? { ...m, project_choices: choices } : m)));
            }
          }
          // 快速提单（ORS-1332）：USP产品 选完项目 → 弹版本面板（版本列表由面板拉取）
          if (currentEvent === 'result' && data.version_ask && data.quick_ticket) {
            const qt = data.quick_ticket as { project?: string; project_id?: string; ticket_type?: string };
            setQuickVersionAsk({
              visible: true,
              sessionId: sid,
              project: String(qt.project || 'USP产品'),
              projectId: String(qt.project_id || ''),
              isBug: qt.ticket_type === 'bug',
            });
          }
          // 车型追问气泡（0930）：result 携带 vehicle_choices → 挂到本轮 assistant
          // 气泡渲染可点按钮（点击=发送选项全文）。题面 token 已流式上屏，按钮随定稿出现
          if (currentEvent === 'result' && Array.isArray(data.vehicle_choices) && data.vehicle_choices.length) {
            const vchoices = data.vehicle_choices as Array<string>;
            turnVChoices = vchoices;
            setMessages((prev) => prev.map((m) => (m.id === assistantId ? { ...m, vehicle_choices: vchoices } : m)));
          }
          // 相关操作手册（ORS-1082）：result 携带 vehicle_sop_docs → 挂到本轮
          // assistant 气泡（气泡下渲染手册入口，点击在线看全文）。服务端按本轮
          // 检索实际命中的手册文件下发——命中哪篇给哪篇，不写死。
          if (currentEvent === 'result' && Array.isArray(data.vehicle_sop_docs) && data.vehicle_sop_docs.length) {
            const vmanuals = data.vehicle_sop_docs as Array<{ title: string; url: string }>;
            turnVManuals = vmanuals;
            setMessages((prev) => prev.map((m) => (m.id === assistantId ? { ...m, vehicle_manuals: vmanuals } : m)));
          }
          if (currentEvent === 'result') {
            const artifacts = parseChatArtifacts(data.artifacts);
            if (artifacts) {
              turnArtifacts = artifacts;
              setMessages((prev) => prev.map((m) => (m.id === assistantId ? { ...m, artifacts } : m)));
            }
          }
          // 第2轮 AI 生成会话标题：更新当前标题 + 刷新左侧列表（DB 已由后端同步）
          if (currentEvent === 'title' && data.title) {
            setConversationTitle(data.title);
            refreshConversations();
          }
          // submit 相关分支（need_info/need_fields/submit_failed）：后端已 _msg_buf.clear()
          // 改用干净系统话术，但流式期间已 flush 的 LLM 片段收不回 → 前端 acc 会拼接成
          // 「LLM 片段 + 系统话术」混乱。此处清空 acc，丢弃闪现的 LLM 片段，只接收后续系统话术。
          if (currentEvent === 'status' && ['need_info', 'need_fields', 'submit_failed'].includes(data.stage)) {
            acc = '';
            pending = '';
            statusCtl.clear();
          }
          // 提单生成中：LLM 的「好的」被后端抑制，切气泡到「正在生成工单」动画，
          // 弹窗（review）时后端会回填「已生成工单草稿…」话术，届时再显示。
          if (currentEvent === 'status' && data.stage === 'generating_ticket') {
            acc = '';
            pending = '';
            statusCtl.clear();
            setMessages((prev) => prev.map((m) => (
              m.id === assistantId ? { ...m, content: '', phase: 'generating_ticket' as const, streaming: true } : m
            )));
          }
          // 转工单确认弹窗（对话路径）：后端字段齐全 → event:status + stage:review → 弹窗，
          // 复用 ticketConfirm（与按钮路径 handleSubmitTicket 殊途同归）。
          // 幂等：弹窗已打开则不覆盖（保留用户正在编辑的 overrides），防后端重复发 review 重弹。
          if (currentEvent === 'status' && data.stage === 'review' && data.draft) {
            // 生成完成：清掉「正在生成工单」动画，等待后端回填的「已生成工单草稿…」token
            statusCtl.clear();
            setMessages((prev) => prev.map((m) => (
              m.id === assistantId ? { ...m, phase: undefined, statusText: undefined } : m
            )));
            // 版本面板尚未关闭时（用户直接打字答版本号）兜底收起
            setQuickVersionAsk(null);
            const _reviewDraft = data.draft as TicketDraft;
            if (isQuickUspDraft(_reviewDraft)) {
              setQuickConfirm({ visible: true, sessionId: sid, draft: _reviewDraft });
              return;
            }
            setTicketConfirm((s) => {
              // 同一版草稿重复发 review → 保留用户正在编辑的 overrides；
              // 不同草稿（1224：重复提单时后端重建了一版）→ 必须替换，不能
              // 因为弹窗开着就把新草稿丢掉、继续显示上一版内容。
              const _incoming = data.draft as TicketDraft;
              if (s.visible && s.draft?.ticket_id
                      && s.draft.ticket_id === _incoming.ticket_id) {
                return s;
              }
              return {
                visible: true,
                draft: _incoming,
                overrides: {},
                submitting: false,
                force_submit: !!data.force_submit,
                dualTicket: false,
                projectOwner: null,
              };
            });
            // 按 AI 识别的工单类型拉取处理阶段列表
            void loadTicketSteps(String((data.draft as TicketDraft | undefined)?.type ?? ''));
            // ORS-713：对话路径弹窗同样拉智能项目匹配
            void loadProjectMatch(sessionId);
          }
          // 过程提示（1204）：联网搜索 / 工具执行 / 思考中——更新当前气泡的占位文案
          if (currentEvent === 'status') {
            const stage = String(data.stage || '');
            if (stage === 'tool') {
              // 工具真实执行阶段：start 更新文案；end 保持阶段直到下一阶段/正文开始
              if (data.phase === 'start') {
                const text = statusTextFromEvent(data as Record<string, unknown>);
                if (text) statusCtl.set(text);
              }
            } else if (stage === 'retrieving') {
              // 已有具体工具动作文案时保留，不要切回通用文案再切思考
              const cur = statusCtl.current;
              const keepSpecific = !!cur && cur !== '检索资料中…' && cur !== '检索知识库中…' && cur !== '思考中…';
              if (!keepSpecific) statusCtl.set('检索知识库中…');
            } else if (stage === 'analyzing' || stage === 'diagnosing') {
              statusCtl.set('思考中…');
            } else if (data.stage !== 'generating_ticket' && data.stage !== 'review'
                       && !['need_info', 'need_fields', 'submit_failed'].includes(String(data.stage))) {
              const text = statusTextFromEvent(data as Record<string, unknown>);
              if (text) statusCtl.set(text);
            }
          }
        } catch { /* JSON 行解析出错则跳过 */ }
      };
      let buffer = '';
      while (true) {
        const { done, value } = await reader.read();
        if (done) break;
        buffer += decoder.decode(value, { stream: true });
        const lines = buffer.split('\n');
        buffer = lines.pop() ?? '';  // 最后可能不完整的行留 buffer，下个 chunk 拼接
        for (const line of lines) processLine(line);
      }
      // 流结束处理 buffer 末尾剩余行（最后 data 未跟换行的情况）
      if (buffer) processLine(buffer);

      // 假流式收尾：不一次性并入剩余 pending（否则尾部「哗啦一下全出来」），
      // 置 draining 让定时器按当前档位继续逐字出完，缓冲清空后自动定稿（finishDrain）。
      // 完整最终文本 = 已上屏 acc + 剩余 pending（此快照用于校验/落库，显示会继续逐字补全）。
      const fullPending = pending;
      draining = true;
      if (!typeTimer && pending) {
        startTyping();  // 流结束瞬间无定时器（如整段一个 chunk 落完）→ 补开定时器排空
      }
      if (!pending && typeTimer) {
        clearInterval(typeTimer);
        typeTimer = null;
        pending = '';
        finishDrain();
      }

      // 流式定稿：清洗 JSON 泄漏/围栏/游离残留（带 } 回复）；纯空白（含仅空格/换行）→ ''，
      // 再统一走空回复兜底，杜绝空白气泡与残破 JSON 上屏、落库
      const fullText = sanitizeAiText(acc + fullPending);
      // 前端空回复兜底：流式结束无任何内容（后端无 token 或前端解析丢字）→ 显示缺省，而非空气泡
      if (!fullText && !streamError) acc = '[未收到 AI 回复，请重试]';
      // 整轮零 token：没有 pending 也没有定时器，上面的收尾分支都不进 →
      // 气泡永远停在「思考中」。在 fallback 文案写入后直接定稿。
      if (!pending && !typeTimer && !drainFinished) {
        finishDrain();
      }
      // 流式出错且无任何内容 → 抛出，由外层 catch 提示并移除空气泡（不再静默）
      if (streamError && !fullText) throw new Error(streamError);

      // 流式结束：后端已在流式中增量落库完整内容（event:message_created 接管）。
      // 仅当后端未接管（老后端未回传 message_id / 建消息失败）时，前端兜底落库一次，避免丢字。
      // 注意用完整快照 fullText 落库，而非仍在逐字排空的 acc（避免落库截断）。
      // user 消息兜底（排在 assistant 兜底之前，极端路径下 sequence 仍 user<assistant）：
      // 前端乐观写入与后端代建都未发生（前端写失败 + 旧后端）→ 先补写 user 再落 assistant。
      if (userDbId == null && sentConvId) {
        try {
          await appendMessage(sentConvId, 'user', content, { metadata: JSON.stringify({ client_message_id: userMessage.id }) });
        } catch (e) {
          console.warn('[ChatPanel] 用户消息兜底落库失败:', e);
        }
      }
      if (fullText && assistantDbId == null && sentConvId) {
        // 兜底落库成功后回写 DB id（同 finishDrain 对账策略，防合并幽灵重复）；
        // 项目题候选/车型选项/相关手册随 metadata 持久化（切会话/刷新后按钮可恢复）
        // ⚠️ 三者合并成一个 metadata 对象：同一 key 多次展开会互相覆盖
        const _meta: Record<string, unknown> = {};
        if (turnChoices) _meta.project_choices = turnChoices;
        if (turnVChoices) _meta.vehicle_choices = turnVChoices;
        if (turnVManuals) _meta.vehicle_manuals = turnVManuals;
        if (turnArtifacts) _meta.artifacts = turnArtifacts;
        appendMessage(sentConvId, 'assistant', fullText,
          Object.keys(_meta).length ? { metadata: JSON.stringify(_meta) } : {},
        )
          .then((dbMsg) => { if (dbMsg?.id) { feedbackDbId = String(dbMsg.id); if (feedbackShown) markFeedbackPrompt(feedbackDbId); setMessages((prev) => prev.map((m) => (m.id === assistantId ? { ...m, id: String(dbMsg.id) } : m))); } })
          .catch((e) => console.warn('[ChatPanel] AI 回复落库失败:', e));
      }
      // 首轮问答完成 → 同步会话到列表、定位到新会话。
      // 标题保持「新建会话」：标题由 AI 在第2轮回复时生成（event: title），在此之前都叫「新建会话」。
      // 仅当用户未切走（仍在发送时的会话）才执行跳转，避免把用户从别的会话拽回来
      if (wasNew && sentConvId && convRef.current === sentConvId) {
        setConversationId(sentConvId);
        refreshConversations();
      }
      // AI 自动建单（对话中输入「转工单」等）：本轮已建单 → 触发 badge 重新计数（与外层按钮路径一致）
      if (ticketCreatedThisTurn) {
        refreshTasks();
      }
      // 标题是异步生成：即使 title 事件因超时没赶上，也刷新一次列表
      // （新会话入列 + 标题回填），避免一直显示「新建会话」/抽屉里看不到。
      if (sentConvId) refreshConversations();
    } catch (err) {
      // 主动中断 = AbortController 触发（fetch/reader 抛 AbortError）；其余视为真错误
      const aborted = err instanceof DOMException && err.name === 'AbortError';
      const finalAcc = sanitizeAiText(acc);
      // 中断/异常：立即停掉可能仍在排空(收尾)的定时器，并标记排空已结束，
      // 让 finally 直接定稿，避免切换会话/卸载后定时器继续 setMessages 串台。
      if (typeTimer) {
        clearInterval(typeTimer);
        typeTimer = null;
      }
      drainFinished = true;
      if (aborted) {
        // 主动中断（切换会话/卸载）：后端已在流式中增量落库（≤0.8s 残差），切回原会话从 DB 恢复；
        // 仅后端未接管时前端兜底落库。无内容则移除空气泡（避免闪烁残留）。
        if (finalAcc) {
          if (assistantDbId == null && sentConvId) {
            // 兜底落库成功后回写 DB id（同 finishDrain 对账策略，防合并幽灵重复）
            appendMessage(sentConvId, 'assistant', finalAcc)
              .then((dbMsg) => { if (dbMsg?.id) { feedbackDbId = String(dbMsg.id); if (feedbackShown) markFeedbackPrompt(feedbackDbId); setMessages((prev) => prev.map((m) => (m.id === assistantId ? { ...m, id: String(dbMsg.id) } : m))); } })
              .catch((e) => console.warn('[ChatPanel] AI 回复落库失败:', e));
          }
        } else {
          setMessages((prev) => prev.filter((m) => m.id !== assistantId));
        }
      } else if (!isKickingToLogin()) {
        // 真错误：不再删除气泡（避免"闪烁后丢失"）。后端已落库部分内容时直接保留；
        // 仅后端未接管时前端兜底落库。无内容则给占位提示。
        Toast({ message: `发送失败: ${err instanceof Error ? err.message : '未知错误'}`, theme: 'error' });
        if (finalAcc) {
          if (assistantDbId == null && sentConvId) {
            // 兜底落库成功后回写 DB id（同 finishDrain 对账策略，防合并幽灵重复）
            appendMessage(sentConvId, 'assistant', finalAcc)
              .then((dbMsg) => { if (dbMsg?.id) { feedbackDbId = String(dbMsg.id); if (feedbackShown) markFeedbackPrompt(feedbackDbId); setMessages((prev) => prev.map((m) => (m.id === assistantId ? { ...m, id: String(dbMsg.id) } : m))); } })
              .catch((e) => console.warn('[ChatPanel] AI 回复落库失败:', e));
          }
        } else {
          acc = '[回复中断，请重试]';
        }
      }
    } finally {
      // 先释放发送锁与 loading
      statusCtl.clear();
      setLoading(false);
      sendingRef.current = false;
      abortRef.current = null;
      // 回复完成：仅贴底时跟随（用户已上滑阅读则不打扰）；定稿 streaming:false 触发
      // Markdown 重渲染（代码块等高度突变），双 rAF 待布局稳定后再校正一次贴底
      scrollToBottom();
      requestAnimationFrame(() => requestAnimationFrame(scrollToBottom));
      // 若正处于「成功排空」路径（draining=true 且排空未完成），定稿交给 finishDrain()
      // 在剩余 pending 逐字出完后触发（此时 acc 才含完整内容，streaming:false 前贴底校准一次）。
      // 否则（无内容/错误/中断/已结束）此处立即定稿，保留已接收内容（或占位提示）。
      if (!draining || drainFinished) {
        const finalAcc = sanitizeAiText(acc) || acc;
        let showFeedback = false;
        if (finalAcc && !feedbackDecided) {
          feedbackDecided = true;
          showFeedback = pickFeedbackOffer(turnAction);
          if (showFeedback) {
            feedbackShown = true;
            markFeedbackPrompt(feedbackDbId);
          }
        }
        setMessages((prev) => prev.map((m) => (m.id === assistantId ? { ...m, content: finalAcc, phase: undefined, statusText: undefined, streaming: false, ...(showFeedback ? { feedbackPrompt: true } : {}) } : m)));
      }
    }
  };

  const editAndResend = (msg: Message) => {
    setMessages((prev) => prev.filter((m) => m.id !== msg.id));
    setEditingId(null);
    send(msg.content);
  };
  // 用 ref 持有最新 editAndResend，向 memo 气泡提供稳定 onEditSave，避免编辑态频繁重渲染所有消息
  const editAndResendRef = useRef(editAndResend);
  editAndResendRef.current = editAndResend;
  const handleEditSave = useCallback((msg: Message) => editAndResendRef.current(msg), []);
  // 项目题按钮点击：以用户身份发送序号（如「2」），走编号还原→预填→自动弹窗既有链路。
  // ref 转发保持 onProjectChoice 引用稳定（MessageBubble memo）；发送锁占用时直接忽略，
  // 不吞消息（等流式结束后用户再点）。按钮不清除——持久存在，答复后由派生态
  // answered 整组禁用+所选序号加深（见 messages.map 处派生计算）
  const pickProjectChoice = (msgId: string, index: number) => {
    if (sendingRef.current) return;
    send(String(index), { keepInput: true, ignoreFiles: true });
  };
  const pickProjectChoiceRef = useRef(pickProjectChoice);
  pickProjectChoiceRef.current = pickProjectChoice;
  const handleProjectChoice = useCallback((msgId: string, index: number) => pickProjectChoiceRef.current(msgId, index), []);
  // 1329：显式「没有我的项目」= 直接发这句话（与用户手打等价，AI 跳项目追问）
  const pickProjectNone = (_msgId: string) => {
    if (sendingRef.current) return;
    send('没有我的项目', { keepInput: true, ignoreFiles: true });
  };
  const pickProjectNoneRef = useRef(pickProjectNone);
  pickProjectNoneRef.current = pickProjectNone;
  const handleProjectNone = useCallback((msgId: string) => pickProjectNoneRef.current(msgId), []);
  // 车型选项按钮点击（0930）：发送选项全文（自描述且源自知识库，下轮检索
  // query 质量更好）。ref 转发同项目题；发送锁占用时忽略，等流式结束再点。
  const pickVehicleChoice = (msgId: string, choice: string) => {
    if (sendingRef.current) return;
    send(choice, { keepInput: true, ignoreFiles: true });
  };
  const pickVehicleChoiceRef = useRef(pickVehicleChoice);
  pickVehicleChoiceRef.current = pickVehicleChoice;
  const handleVehicleChoice = useCallback((msgId: string, choice: string) => pickVehicleChoiceRef.current(msgId, choice), []);
  const [downloadingArtifact, setDownloadingArtifact] = useState<string | null>(null);
  const handleDownloadArtifact = useCallback(async (messageId: string, artifact: ChatArtifact) => {
    if (!/^\d+$/.test(messageId)) {
      Toast({ message: '文件正在保存，请稍后再下载', theme: 'warning' });
      return;
    }
    if (downloadingArtifact) return;
    setDownloadingArtifact(artifact.id);
    try {
      await downloadCallArtifact(messageId, artifact);
    } catch (error) {
      Toast({ message: `下载失败：${error instanceof Error ? error.message : '请稍后重试'}`, theme: 'error' });
    } finally {
      setDownloadingArtifact(null);
    }
  }, [downloadingArtifact]);
  // SOP 文档在线查看（0930）：拉 md 正文 → 全屏抽屉渲染
  const [sopLoading, setSopLoading] = useState(false);
  // 稳定回调：内联函数会让 MessageBubble 的 memo 失效，流式期间整列表每 80ms 重渲染
  const openSopDoc = useCallback(async (d: { title: string; url: string }) => {
    if (sopLoading) return;
    setSopLoading(true);
    try {
      // 服务端返回的是裸相对路径 /api/ai/media/...（不带部署环境前缀）。
      // 页面挂在 /t/app、/p/app 下，直接 fetch 会打到网关未配置的裸 /api/ 上 404
      // ——这正是「SOP 文档加载失败」的根因。补前缀交给统一出口 toAppUrl。
      const r = await fetch(toAppUrl(d.url));
      const text = r.ok ? await r.text() : '';
      // 相对路径改写（0930）：md 里的图片/链接引用是相对同级 media/ 目录的
      // （如 media/image109.png），补全为 KB 静态路由路径，否则 404 图裂。
      // 这里保持裸 /api/ 形态，环境前缀同样由 MarkdownRenderer 的
      // appUrlTransform 在渲染时补（不重复补）。
      const base = d.url.slice(0, d.url.lastIndexOf('/') + 1);
      const fixed = text.replace(
        /(\]\(|src="|src=')((?!https?:|data:|#|\/)[^)"'\s]+)/g,
        (_m, p1: string, p2: string) => p1 + base + p2.replace(/^\.\//, ''),
      );
      setSopViewing({ title: d.title, content: r.ok && fixed ? fixed : '文档加载失败，请稍后重试。' });
    } catch {
      setSopViewing({ title: d.title, content: '文档加载失败，请稍后重试。' });
    } finally {
      setSopLoading(false);
    }
  }, [sopLoading]);
  // 稳定 onEditChange / onEditCancel：内联箭头会让 MessageBubble 的 React.memo 失效（每次渲染新引用），
  // 导致流式 flush 时整列表重渲染、页面闪烁。包成 useCallback 后历史气泡可跳过重渲染。
  const handleEditChange = useCallback((id: string, v: string) => {
    setMessages((prev) => prev.map((m) => (m.id === id ? { ...m, content: v } : m)));
  }, []);
  const handleEditCancel = useCallback(() => setEditingId(null), []);
  // 稳定的工单跳转回调：传给 MessageBubble 保持 memo 不失效；点击对话内派单卡片跳历史工单详情页
  const handleOpenTicket = useCallback((dbId: number) => {
    navigate(`/call/ticket/db_${dbId}`);
  }, [navigate]);

  // 对话内工单概览气泡「重新派单」：打开弹窗（先拦截指定处理人工单）
  const openRedispatch = useCallback((msgId: string, ov: NonNullable<Message['ticket_overview']>) => {
    const strongText = `${ov.title || ''}\n${ov.description || ''}`;
    const strongMatch = strongText.match(/指定(?:处理人|人|人员)[:：]\s*([^\]\s，,；;:：）)】]{2,6})/);
    setRedispatchMsgId(msgId);
    setRedispatchOv(ov);
    setRedispatchCands(null);
    setRedispatchRefDept(null);
    setRedispatchCand(null);
    setRedispatchRemark('');
    setRedispatchLoading(true);
    fetchRedispatch(ov.db_id)
      .then((rd) => {
        const unresolved = (rd?.result?.profile?.specified_name || '').trim();
        if (strongMatch && !unresolved) {
          Toast({ message: `该工单已指定处理人「${strongMatch[1]}」，无法重新派单`, theme: 'warning' });
          setRedispatchMsgId(null);
          setRedispatchOv(null);
          return;
        }
        setRedispatchCands(rd?.candidates ?? null);
        setRedispatchRefDept(rd?.result?.profile?.dept || null);
        setShowRedispatchPopup(true);
      })
      .catch(() => {
        if (strongMatch) {
          Toast({ message: `该工单已指定处理人「${strongMatch[1]}」，无法重新派单`, theme: 'warning' });
          setRedispatchMsgId(null);
          setRedispatchOv(null);
          return;
        }
        setRedispatchCands(null);
        setRedispatchRefDept(null);
        setShowRedispatchPopup(true);
      })
      .finally(() => setRedispatchLoading(false));
  }, []);

  // voiceWillCancelRef 在 handleMove 中直接同步写入，不再通过 useEffect 异步同步

  // hold 模式：手指上滑 >60px 标记取消（pointermove 统一 touch/mouse，无合成事件）
  useEffect(() => {
    if (!voiceMode) return;
    const handleMove = (e: PointerEvent) => {
      if (voiceInteractionModeRef.current !== 'hold') return; // 仅 hold 检测上滑取消
      const deltaY = voiceStartYRef.current - e.clientY; // 正值 = 上移
      const willCancel = deltaY > 60;
      voiceWillCancelRef.current = willCancel;
      setVoiceWillCancel(willCancel);
    };
    document.addEventListener('pointermove', handleMove);
    return () => document.removeEventListener('pointermove', handleMove);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [voiceMode]);

  // 创建 SpeechRecognition 实例：onend 时若仍在录音则自动重启，支持"一直长按说话"
  const createRecognition = (sessionId: number): SpeechRecognitionLike => {
    const rec = new SR!();
    rec.lang = 'zh-CN';
    rec.continuous = true;       // 持续识别，不因用户停顿而自动停止
    rec.interimResults = false;  // 仅返回最终识别结果
    rec.onresult = (ev: SpeechRecognitionResultEvent) => {
      if (voiceCancelRef.current) return; // 上移取消，丢弃结果
      let latest = '';
      for (let i = ev.resultIndex; i < ev.results.length; i++) {
        latest = ev.results[i][0].transcript;
      }
      if (latest) setInput((prev) => (prev ? `${prev} ${latest}` : latest));
    };
    rec.onerror = () => {
      if (voiceSessionRef.current !== sessionId) return; // 旧 session 忽略
      voiceSessionRef.current++;       // 递增，防止后续 onend 再处理
      voiceHoldingRef.current = false;
      voiceInteractionModeRef.current = null;
      stopRecognition();
      stopAudioMonitor();
      setIsRecording(false);
      setVoiceMode(false);
    };
    rec.onend = () => {
      if (voiceSessionRef.current !== sessionId) return; // 旧 session 忽略
      // 仍在 hold 或 tap 录音 → 自动重启 SR（浏览器无声超时 onend 后续上，保证一直长按）
      if (voiceHoldingRef.current || voiceInteractionModeRef.current === 'tap') {
        try {
          const next = createRecognition(sessionId);
          recognitionRef.current = next;
          next.start();
        } catch { /* 重启失败则按停止处理 */ }
      } else {
        recognitionRef.current = null;
      }
    };
    return rec;
  };

  const startRecognition = () => {
    try {
      const rec = createRecognition(++voiceSessionRef.current);
      rec.start();
      recognitionRef.current = rec;
      setIsRecording(true);
    } catch { /* */ }
  };

  const stopRecognition = () => {
    voiceSessionRef.current++; // 使延迟的 onend/onerror 失效
    try { recognitionRef.current?.stop(); } catch { /* */ }
    recognitionRef.current = null;
  };

  // 真实音量可视化：getUserMedia → AudioContext → AnalyserNode → raf 驱动一排圆点
  const startAudioMonitor = async () => {
    try {
      // 复用 onVoiceBtnDown 在 pointerdown 手势内预创建的 AudioContext（手机端必需）
      const ctx = audioContextRef.current ?? new AudioContext();
      if (ctx.state === 'suspended') await ctx.resume(); // 必须 running，否则 graph 不渲染
      audioContextRef.current = ctx;
      const stream = await navigator.mediaDevices.getUserMedia({ audio: true });
      micStreamRef.current = stream;
      const analyser = ctx.createAnalyser();
      analyser.fftSize = 64;
      const src = ctx.createMediaStreamSource(stream);
      src.connect(analyser);
      // 关键：analyser 必须连到 destination 才能驱动 graph 渲染，否则 getByteFrequencyData 恒为 0；
      // 中间插一个静音 gain，避免把麦克风声音回放出来（啸叫）
      const mute = ctx.createGain();
      mute.gain.value = 0;
      analyser.connect(mute);
      mute.connect(ctx.destination);
      analyserRef.current = analyser;
      const bins = new Uint8Array(analyser.frequencyBinCount);
      const tick = () => {
        const an = analyserRef.current;
        if (!an) return;
        an.getByteFrequencyData(bins);
        // 取 5 个频段（人声低-中频区）归一化到 0~1
        setVoiceLevels([2, 4, 6, 8, 10].map((idx) => (bins[idx] || 0) / 255));
        voiceRafRef.current = requestAnimationFrame(tick);
      };
      tick();
    } catch {
      // 麦克风权限/不支持：不影响 SR 识别，圆点保持静止
      setVoiceLevels([0, 0, 0, 0, 0]);
    }
  };

  const stopAudioMonitor = () => {
    if (voiceRafRef.current) { cancelAnimationFrame(voiceRafRef.current); voiceRafRef.current = null; }
    micStreamRef.current?.getTracks().forEach((t) => t.stop());
    micStreamRef.current = null;
    audioContextRef.current?.close().catch(() => {});
    audioContextRef.current = null;
    analyserRef.current = null;
    setVoiceLevels([0, 0, 0, 0, 0]);
  };

  // tap 模式：再次轻触停止（留在语音模式，可继续轻触或切键盘）
  const stopTapRecording = () => {
    voiceInteractionModeRef.current = null;
    stopRecognition();
    stopAudioMonitor();
    setIsRecording(false);
  };

  // 按钮按下：tap/hold 入口（300ms 计时区分）。用 PointerEvent 统一 touch/mouse，无合成事件干扰，不需 preventDefault
  const onVoiceBtnDown = (e: React.PointerEvent) => {
    if (!SR) { Toast({ message: '当前浏览器不支持语音输入', theme: 'warning' }); return; }
    // tap 录音中 → 再次轻触停止
    if (voiceInteractionModeRef.current === 'tap' && recognitionRef.current) {
      stopTapRecording();
      return;
    }
    if (voiceHoldingRef.current || recognitionRef.current || longPressTimerRef.current) return;
    // 预创建并 resume AudioContext：必须在 pointerdown 用户手势同步段内，iOS/Android 手机端才允许；
    // 后续 setTimeout(hold)/pointerup(tap) 里再创建会被手势策略拒绝，导致 AnalyserNode 拿不到数据
    if (!audioContextRef.current) {
      try {
        const ctx = new AudioContext();
        if (ctx.state === 'suspended') ctx.resume().catch(() => {});
        audioContextRef.current = ctx;
      } catch { /* */ }
    }
    voiceStartYRef.current = e.clientY;
    voiceCancelRef.current = false;
    setVoiceWillCancel(false);
    // 300ms 长按计时：超时 → hold 开始录音
    longPressTimerRef.current = window.setTimeout(() => {
      longPressTimerRef.current = null;
      voiceHoldingRef.current = true;
      voiceInteractionModeRef.current = 'hold';
      startRecognition();
      startAudioMonitor();
    }, 300);
  };

  // hold 模式松手：停止录音（含上滑取消判定）
  const finishRecording = () => {
    if (voiceInteractionModeRef.current !== 'hold' || !voiceHoldingRef.current) return;
    voiceHoldingRef.current = false;
    if (voiceWillCancelRef.current) voiceCancelRef.current = true; // 上移取消，丢弃结果
    voiceSessionRef.current++;       // 递增，使任何延迟的 onend 失效
    stopRecognition();
    stopAudioMonitor();
    voiceInteractionModeRef.current = null;
    setIsRecording(false);
    if (!voiceWillCancelRef.current) setVoiceMode(false); // 非取消时回到文本模式
    setVoiceWillCancel(false);
  };

  // 按钮松手：hold → 停；300ms 内松手 → tap 开始
  const onVoiceBtnUp = () => {
    if (voiceHoldingRef.current) {
      finishRecording(); // hold 模式松手停
      return;
    }
    if (longPressTimerRef.current) {
      clearTimeout(longPressTimerRef.current);
      longPressTimerRef.current = null;
      if (!recognitionRef.current) {
        voiceInteractionModeRef.current = 'tap';
        startRecognition();
        startAudioMonitor();
      }
    }
  };

  // 键盘按钮：退出语音模式 + 停止任何进行中的录音/计时
  const exitVoiceMode = () => {
    if (longPressTimerRef.current) { clearTimeout(longPressTimerRef.current); longPressTimerRef.current = null; }
    voiceHoldingRef.current = false;
    voiceInteractionModeRef.current = null;
    stopRecognition();
    stopAudioMonitor();
    setIsRecording(false);
    setVoiceWillCancel(false);
    setVoiceMode(false);
  };

  /** 清空待发送附件（释放图片预览 objectURL） */
  const clearPendingFiles = () => {
    setPendingItems((prev) => {
      prev.forEach((p) => { if (p.url) URL.revokeObjectURL(p.url); });
      return [];
    });
  };
  /** 移除单个待发送附件 */
  const removePendingFile = (idx: number) => {
    setPendingItems((prev) => {
      const item = prev[idx];
      if (item?.url) URL.revokeObjectURL(item.url);
      return prev.filter((_, i) => i !== idx);
    });
  };

  const handleFileChange = async (e: React.ChangeEvent<HTMLInputElement>) => {
    // 必须先 Array.from 快照：e.target.files 是活的 FileList，e.target.value='' 清空后 FileList 也变空
    // （讨论区 handleSelectFile 同理：先 Array.from 再清 value）
    const fileArr = Array.from(e.target.files || []);
    e.target.value = '';
    if (fileArr.length === 0) return;
    // 逐个校验大小 + 图片压缩，收集通过的新文件（file 与预览 url 绑定为单一对象）
    const accepted: Array<{ file: File; url?: string }> = [];
    for (const file of fileArr) {
      if (file.size > MAX_FILE_SIZE) {
        Toast({ message: '文件大小超过100M，请重新上传', theme: 'error' });
        continue;
      }
      let finalFile = file;
      if (file.type.startsWith('image/')) {
        const r = await compressImage(file);
        finalFile = r.file;
        if (r.compressed) {
          const beforeMb = (r.originalSize / 1024 / 1024).toFixed(1);
          const afterMb = (r.resultSize / 1024 / 1024).toFixed(1);
          Toast({ message: `「${file.name}」已压缩 ${beforeMb}MB→${afterMb}MB`, theme: 'success' });
        }
        // 低分辨率提示（1203）：地图/界面截图太小，VLM 看不清节点与连线细节
        if (isLowResolutionSize(await getImageSize(finalFile))) {
          Toast({
            message: '图片分辨率较低（长边 < 800px），地图/界面截图建议上传原图，否则细节可能看不清',
            theme: 'warning',
          });
        }
      }
      accepted.push({
        file: finalFile,
        url: finalFile.type.startsWith('image/') ? URL.createObjectURL(finalFile) : undefined,
      });
    }
    if (accepted.length === 0) return;
    // 追加到已有待发送列表（支持多次选择累积）；合并后统一去重命名，避免同名截图上传时对象名冲突/回显串图
    setPendingItems((prev) => dedupePendingItems([...prev, ...accepted]));
  };

  /** PC 端粘贴图片：从剪贴板取 image/* 文件，走与「选择文件」一致的待发送附件流程（预览后可随消息上传） */
  const handlePaste = async (e: React.ClipboardEvent) => {
    const items = e.clipboardData?.items;
    if (!items) return;
    for (let i = 0; i < items.length; i++) {
      const item = items[i];
      if (item.kind !== 'file' || !item.type.startsWith('image/')) continue;
      const file = item.getAsFile();
      if (!file) continue;
      e.preventDefault(); // 阻止图片被当作 base64/文本塞进输入框
      if (file.size > MAX_FILE_SIZE) {
        Toast({ message: '文件大小超过100M，请重新上传', theme: 'error' });
        return;
      }
      // 粘贴图同样压缩；file 与预览 url 绑定为单一对象，避免错位
      const r = await compressImage(file);
      const finalFile = r.file;
      if (isLowResolutionSize(await getImageSize(finalFile))) {
        Toast({
          message: '图片分辨率较低（长边 < 800px），地图/界面截图建议上传原图，否则细节可能看不清',
          theme: 'warning',
        });
      }
      setPendingItems((prev) => dedupePendingItems([...prev, { file: finalFile, url: URL.createObjectURL(finalFile) }]));
      Toast({ message: '已粘贴图片，可直接发送', theme: 'success' });
      return; // 只处理第一张图片
    }
  };

  /** 转工单（二次确认）：prepare 生成草稿 → 弹窗核对/补字段 → confirm 入库 */
  const handleSubmitTicket = async () => {
    if (submittingTicketRef.current || ticketConfirm.submitting) return;
    if (sendingRef.current) {
      Toast({ message: 'AI 正在回答，请稍候再转工单', theme: 'warning' });
      return;
    }
    if (messages.length === 0) { Toast({ message: '请先发送一条消息描述问题', theme: 'warning' }); return; }
    if (!sessionId) { Toast({ message: '会话未就绪，请先发送一条消息', theme: 'warning' }); return; }
    submittingTicketRef.current = true;
    setSubmittingTicket(true);
    try {
      const res = await qaPrepareTicket(sessionId);
      // prepare 两层 code 规范：
      //   外层 code=1 → pipeline 抛异常，message 为异常信息；
      //   外层 code=0 → 正常返回，再按内层 data.code / stage 分流：
      //     ① data.code=1 + stage=not_ready → 信息不足，对话区追问；
      //     ② data.code=1 + 无 stage → 重复提单（_can_submit 拦截），友好提示；
      //     ③ stage=draft_ready / need_fields → 草稿就绪/缺字段，弹确认窗。
      if (res?.code !== 0) {
        Toast({ message: res?.message || '生成工单草稿失败', theme: 'error' });
        return;
      }
      if (!res.data) {
        Toast({ message: '生成工单草稿失败', theme: 'error' });
        return;
      }
      const data = res.data;
      // ① 信息不足：stage=not_ready → 对话区列出缺失项引导补充，不弹窗
      //    project_ask=true 是项目编号选择题（等用户回复序号），不是字段拦截
      if (data.stage === 'not_ready') {
        const isProjectAsk = !!data.project_ask;
        const missing = data.missing_info ?? [];
        const msg = data.message || (missing.length
          ? `工单信息不足，还差：${missing.join('、')}。在对话中补充后会自动为您生成工单。`
          : '工单信息不足，在对话中补充后会自动为您生成工单。');
        const projectChoices = isProjectAsk && Array.isArray(data.project_choices)
          ? data.project_choices
          : [];
        setMessages((prev) => [...prev, {
          id: uid(),
          role: 'assistant',
          // 项目题用普通气泡（与对话路径出题视觉一致，候选列表需完整展示）；
          // 字段拦截才用 missing_hint 折叠样式
          ...(isProjectAsk ? {} : { subtype: 'missing_hint' as const }),
          // 项目题挂结构化候选：气泡下方渲染可点按钮
          ...(projectChoices.length ? { project_choices: projectChoices } : {}),
          content: msg,
          timestamp: new Date().toISOString(),
        }]);
        scrollToBottomNow();
        // 项目题候选随 metadata 持久化（该路径 AI 消息由前端落库，切会话/刷新后按钮可恢复）
        if (convRef.current) appendMessage(convRef.current, 'assistant', msg, {
          ...(projectChoices.length ? { metadata: JSON.stringify({ project_choices: projectChoices }) } : {}),
        }).catch(() => {});
        if (isProjectAsk) {
          // 题面气泡即完整引导，回复序号即预填；不挂「信息不足」
          // 常驻卡片、不发「还差N项」Toast（误导为被拦截）
          setTicketMissing(null);
          return;
        }
        setTicketMissing({ info: missing, message: msg });
        Toast({ message: missing.length ? `还差 ${missing.length} 项信息，已在对话中列出` : '信息不足，请补充', theme: 'warning' });
        return;
      }
      // ② 重复提单：data.code=1 + 无 stage（_can_submit 拦截）→ 友好提示，不弹窗
      if (data.code === 1) {
        const msg = data.message || '当前会话无需重复提交工单';
        setMessages((prev) => [...prev, {
          id: uid(),
          role: 'assistant',
          content: msg,
          timestamp: new Date().toISOString(),
        }]);
        scrollToBottomNow();
        if (convRef.current) appendMessage(convRef.current, 'assistant', msg).catch(() => {});
        Toast({ message: msg, theme: 'warning', duration: 4000 });
        return;
      }
      // ③ 草稿就绪 / 缺字段：stage=draft_ready | need_fields → 弹确认窗
      const { draft, missing_fields } = data;
      // 打开确认弹窗，让用户核对/编辑/补字段
      setTicketMissing(null); // 已就绪，清掉待补充清单
      if (isQuickUspDraft(draft)) {
        setQuickConfirm({ visible: true, sessionId, draft });
        return;
      }
      setTicketConfirm({ visible: true, draft, overrides: {}, submitting: false, force_submit: false, dualTicket: false, projectOwner: null });
      // 按 AI 识别的工单类型拉取处理阶段列表，并回填默认阶段完成时间
      void loadTicketSteps(String(draft.type ?? ''));
      // ORS-713：同步拉智能项目匹配（后台进行，弹窗不等待）
      void loadProjectMatch(sessionId);
      if (missing_fields?.length) {
        // 缺失字段明细已在确认弹窗内逐字段展示，Toast 仅作短提示（避免长 prompt 被截断/喧宾夺主）
        Toast({ message: '请补全必填字段后提交', theme: 'warning', duration: 3000 });
      }
    } catch (err) {
      Toast({ message: `生成草稿失败: ${err instanceof Error ? err.message : ''}`, theme: 'error' });
    } finally {
      submittingTicketRef.current = false;
      setSubmittingTicket(false);
    }
  };

  /** 弹窗字段读写 helper：优先取用户编辑值，回退草稿原值 */
  const draftField = (k: keyof TicketDraft): string =>
    String(ticketConfirm.overrides[k] ?? ticketConfirm.draft?.[k] ?? '');
  const setDraftField = (k: keyof TicketDraft, v: string) =>
    setTicketConfirm((s) => ({ ...s, overrides: { ...s.overrides, [k]: v } }));

  // ── 处理阶段（当前步骤）+ 当前阶段截止时间（SLA）──
  // 阶段完成时间快捷选项（天）：1/3/5/7/14，默认当前时间 +7 天，精确到分钟。
  const STEP_QUICK_OPTIONS: { value: number; label: string }[] = [
    { value: 1, label: '1天' },
    { value: 3, label: '3天' },
    { value: 5, label: '5天' },
    { value: 7, label: '7天' },
    { value: 14, label: '14天' },
  ];
  /** 阶段完成时间当前值（dayjs），未设置则返回 null。
   *  用 useMemo 以字符串为依赖缓存实例，稳定受控 value 引用——否则每次渲染都生成新 dayjs
   *  实例，rc-picker 会按引用把「面板已选但未点 OK 的暂存值」重置回受控 value（表现为选完 2-3 秒跳回）。 */
  const stepEndtimeRaw = draftField('curr_step_endtime');
  const stepEndtimeValue = useMemo(
    () => (stepEndtimeRaw ? parseBackendDayjs(stepEndtimeRaw) : null),
    [stepEndtimeRaw],
  );
  /** 当前选中的阶段 id（数字，未选为 undefined） */
  const selectedStepId = (() => {
    const raw = draftField('curr_step_id');
    return raw ? Number(raw) : undefined;
  })();

  /** 弹窗打开/类型确定后：拉取该类型的处理阶段列表（默认选正常起始阶段，并回填阶段完成时间 +7 天） */
  const loadTicketSteps = useCallback(async (ticketType: string) => {
    if (!ticketType) return;
    setStepsLoading(true);
    try {
      const res = await qaGetTicketSteps(ticketType);
      // 去重同名阶段（测试库历史重复行），正常业务阶段排前、等待类特殊阶段排后。
      const steps = normalizeTicketSteps(res?.data?.steps ?? []);
      setTicketSteps(steps);
      // 阶段完成时间默认 +7 天；已有则不动。
      // 处理阶段默认选中正常起始阶段（sequence >= 0，如支持类「初步响应」、需求类「需求澄清」），
      // 不能选排在最前的等待类特殊阶段（等待外部条件/等待前置工单）；否则新单默认挂在等待态。
      // 仍回填 curr_step_id：下拉已删空占位项，不回填 state 会视觉有值但提交被「请选择处理阶段」拦下。
      const defaultStep = pickDefaultTicketStep(steps);
      setTicketConfirm((s) => {
        const overrides = { ...s.overrides };
        if (!overrides.curr_step_endtime) {
          overrides.curr_step_endtime = dayjs().add(7, 'day').toISOString();
        }
        const selected = String(overrides.curr_step_id ?? '').trim();
        if (!selected && defaultStep) {
          overrides.curr_step_id = Number(defaultStep.id);
        }
        return { ...s, overrides };
      });
    } catch {
      setTicketSteps([]);
    } finally {
      setStepsLoading(false);
    }
  }, []);

  /** ORS-713：弹窗打开时后台拉智能项目匹配（AI 读会话信号排序），失败置空退化为原排序 */
  const loadProjectMatch = useCallback(async (sid: string | null | undefined) => {
    if (!sid) return;
    try {
      setProjectMatch(await qaProjectMatch(sid));
    } catch {
      setProjectMatch([]);
    }
  }, []);

  /** 快速提单（ORS-1332）：版本面板选定 → 生成带版本的草稿 → 打开简化确认弹窗 */
  const handleQuickVersionConfirm = useCallback(async (version: QuickVersionPick) => {
    const ask = quickVersionAsk;
    if (!ask) return;
    const convAtRequest = convRef.current;
    try {
      const quickBody = version.kind === 'pending'
        ? { usp_version: null, usp_version_pending: true }
        : { usp_version: { id: version.id, semver: version.semver } };
      const res = await qaPrepareQuickTicket({
        session_id: ask.sessionId,
        project: ask.project,
        project_id: ask.projectId,
        ...quickBody,
      });
      if (convRef.current !== convAtRequest || quickVersionAskRef.current !== ask) return;
      if (res?.code !== 0 || !res?.data?.draft) {
        Toast({ message: res?.message || '生成工单草稿失败，请重试', theme: 'error' });
        return;
      }
      const draft = res.data.draft as TicketDraft;
      setQuickVersionAsk(null);
      if (isQuickUspDraft(draft)) {
        setQuickConfirm({ visible: true, sessionId: ask.sessionId, draft });
        return;
      }
      setTicketConfirm({
        visible: true,
        draft,
        overrides: {},
        submitting: false,
        force_submit: false,
        dualTicket: false,
        projectOwner: null,
      });
      void loadTicketSteps(String(draft.type ?? ''));
      void loadProjectMatch(ask.sessionId);
    } catch (e) {
      Toast({
        message: e instanceof Error ? e.message : '生成工单草稿失败，请重试',
        theme: 'error',
      });
    }
  }, [quickVersionAsk, loadTicketSteps, loadProjectMatch]);

  // ── 工单概览气泡 + 派单轮询 ──────────────────────────────────
  const tasksReq = useMemo(() => createRequest(API_CONFIG.TASKS.BASE_URL, '工单服务'), []);
  const adminReq = useMemo(() => createRequest(API_CONFIG.ADMIN.BASE_URL, '后台管理'), []);
  const pollTimeoutsRef = useRef<Record<string, ReturnType<typeof setTimeout>>>({});
  const pollingRef = useRef<Set<string>>(new Set()); // 正在轮询的 msgId（含 await 期间，防恢复 useEffect 重复启动）
  const cancelledRef = useRef(false); // 组件卸载标记（防卸载后 setMessages 产生 React warning）

  const pollDispatch = useCallback(async (msgId: string, dbId: number, ov: NonNullable<Message['ticket_overview']>, attempt: number) => {
    if (attempt >= 12) { pollingRef.current.delete(msgId); return; } // 60s 超时（5s × 12）
    try {
      // 必须 skipCache：createRequest 的 GET 默认缓存 5 分钟，否则第二次轮询起命中缓存返回旧 assigned_to，
      // 控制台看不到请求、气泡永远显示"派单中"（只有刷新清空模块级 requestCache 后才真正请求）。
      const task = await tasksReq<{ assigned_to?: string; assigned_to_name?: string; redispatch?: { result?: { tip_detail?: string | null } } }>(`/${dbId}`, { skipCache: true });
      if (task.assigned_to) {
        // 只接受后端解析出的真实名字 assigned_to_name，绝不用 assigned_to（裸 id）兜底显示。
        // 若瞬时无法解析（后端 user_map 缓存缺该用户，assigned_to_name 为空/仍等于 id），
        // 不停止轮询，继续等到解析出真实名字（或超过轮询上限），避免气泡显示裸 id。
        const nameResolved = !!task.assigned_to_name && task.assigned_to_name !== task.assigned_to;
        if (nameResolved) {
          const assignedName = task.assigned_to_name as string;
          // 二次派单感知增强（M3）：派单完成时从 redispatch.result 生成提醒文案
          const newOv = { ...ov, assigned_to_name: assignedName, redispatch_tip: tipFromRedispatchResult(task.redispatch?.result) };
          // 注意：不能用 cancelledRef 判断是否更新内存——在 <React.StrictMode> 下，开发模式的
          // effect 双调用会先触发 cleanup（cancelledRef.current=true）再 remount，且 useRef 不重置，
          // 导致该标记永久为 true，setMessages 被跳过 → 气泡永远停在「派单中」（DB 却能回写）。
          // React 18 起卸载组件上 setState 不再告警，真卸载时轮询也会被 cleanup 中断，故直接更新即可。
          setMessages((prev) => prev.map((m) =>
            m.id === msgId && m.ticket_overview
              ? { ...m, ticket_overview: newOv }
              : m
          ));
          // 回写 DB：派单状态持久化。切换/刷新/历史会话切走后从 DB 读到即显示"已派单"，
          // 不再依赖内存轮询跨切换存活（此前状态只在内存，切换后丢失→气泡停在"派单中"）。
          // 回写句柄 = 气泡 id：confirm 用 String(appendMessage 返回的 DB id)，恢复用 String(m.id)，均为 DB message id。
          const dbMsgId = Number(msgId);
          if (Number.isFinite(dbMsgId) && dbMsgId > 0) {
            updateMessageContent(dbMsgId, JSON.stringify(newOv)).catch(() => {});
          }
          pollingRef.current.delete(msgId);
          return; // 已派单且名字已解析，停止
        }
        // 名字未解析（仍是 id）→ 不 update 不回写，落到底部 timeout 继续轮询，等真名
      }
    } catch { /* 单次失败继续 */ }
    pollTimeoutsRef.current[msgId] = setTimeout(() => {
      delete pollTimeoutsRef.current[msgId]; // timeout 触发后清除 id，递归由 pollingRef 防重
      pollDispatch(msgId, dbId, ov, attempt + 1);
    }, 5000);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [tasksReq]);

  const startDispatchPoll = useCallback((msgId: string, dbId: number, ov: NonNullable<Message['ticket_overview']>) => {
    if (pollingRef.current.has(msgId)) return; // 已在轮询（含 await 期间）
    pollingRef.current.add(msgId);
    pollDispatch(msgId, dbId, ov, 0);
  }, [pollDispatch]);

  /** 快速提单简化弹窗提交：confirm → 落库概览气泡 → 派单轮询 */
  const handleQuickSubmit = useCallback(async (overrides: Partial<TicketDraft>): Promise<boolean> => {
    const q = quickConfirm;
    if (!q?.sessionId || !q.draft) return false;
    const convAtRequest = convRef.current;
    try {
      const res = await qaConfirmTicket(q.sessionId, overrides);
      if (res?.code !== 0) {
        Toast({ message: res?.message || '提交工单失败', theme: 'error' });
        return false;
      }
      const ticket = res.data?.ticket as Record<string, unknown> | undefined;
      const ov: NonNullable<Message['ticket_overview']> = {
        db_id: (res.data?.db_id as number) ?? 0,
        ticket_id: (ticket?.ticket_id as string) || q.draft.ticket_id || '',
        title: (ticket?.title as string) || q.draft.title || '工单',
        type: (ticket?.type as string) || q.draft.type,
        priority: (ticket?.priority as string) || q.draft.priority,
        project: (ticket?.project as string) || q.draft.project || 'USP产品',
        description: (ticket?.description as string) || q.draft.description,
        created_at: new Date().toISOString(),
      };
      let dbMsgId: number | null = null;
      if (convAtRequest) {
        try {
          const saved = await appendMessage(convAtRequest, 'assistant', JSON.stringify(ov), {
            messageType: 'text',
            metadata: JSON.stringify({ kind: 'ticket_overview' }),
          });
          dbMsgId = saved.id;
        } catch { /* 概览落库失败不阻塞 */ }
      }
      const ovMsg: Message = {
        id: dbMsgId != null ? String(dbMsgId) : uid(),
        role: 'assistant',
        content: '',
        timestamp: new Date().toISOString(),
        subtype: 'ticket_overview',
        ticket_overview: ov,
      };
      if (convRef.current === convAtRequest) {
        setMessages((prev) => [...prev, ovMsg]);
      }
      if (ov.db_id) startDispatchPoll(ovMsg.id, ov.db_id, ov);
      refreshTasks();
      Toast({ message: '工单已生成', theme: 'success' });
      setQuickConfirm(null);
      return true;
    } catch (err) {
      Toast({ message: `提交工单失败: ${err instanceof Error ? err.message : ''}`, theme: 'error' });
      return false;
    }
  }, [quickConfirm, startDispatchPoll, refreshTasks]);

  /** 快速提单：保存草稿（DRAFT 落库，进「待我处理」；不派单/不生成概览气泡） */
  const handleQuickSaveDraft = useCallback(async (overrides: Partial<TicketDraft>): Promise<boolean> => {
    const q = quickConfirm;
    if (!q?.sessionId || !q.draft) return false;
    try {
      const res = await qaConfirmTicket(q.sessionId, overrides, { saveDraft: true });
      if (res?.code !== 0) {
        Toast({ message: res?.message || '保存草稿失败', theme: 'error' });
        return false;
      }
      Toast({ message: '草稿已保存，可在「待我处理」中继续填写', theme: 'success' });
      refreshTasks();
      setQuickConfirm(null);
      return true;
    } catch (err) {
      Toast({ message: `保存草稿失败: ${err instanceof Error ? err.message : ''}`, theme: 'error' });
      return false;
    }
  }, [quickConfirm, refreshTasks]);

  // 对话内工单概览气泡「重新派单」：确认 → 调 re-dispatch → 清空 assigned_to_name 回到「派单中」→ 重新轮询显示新接单人
  const handleRedispatchConfirm = useCallback(async () => {
    if (!redispatchOv?.db_id || !redispatchMsgId) { Toast({ message: '工单号缺失', theme: 'warning' }); return; }
    if (!redispatchCand?.engineer_id) { Toast({ message: '请选择倾向处理人', theme: 'warning' }); return; }
    setRedispatching(true);
    try {
      await reDispatchTicket(redispatchOv.db_id, redispatchCand.engineer_id, redispatchRemark.trim() || undefined);
      Toast({ message: '已重新派单，正在重新推荐处理人', theme: 'success' });
      setShowRedispatchPopup(false);
      // 清空 assigned_to_name + redispatch_tip → 气泡回到「派单中」态，触发重新轮询拿到新接单人/新提醒
      const newOv = { ...redispatchOv, assigned_to_name: undefined, redispatch_tip: undefined };
      setMessages((prev) => prev.map((m) =>
        m.id === redispatchMsgId && m.ticket_overview
          ? { ...m, ticket_overview: newOv }
          : m
      ));
      startDispatchPoll(redispatchMsgId, redispatchOv.db_id, newOv);
    } catch (err) {
      Toast({ message: `重新派单失败: ${err instanceof Error ? err.message : ''}`, theme: 'error' });
    } finally {
      setRedispatching(false);
    }
  }, [redispatchOv, redispatchMsgId, redispatchCand, redispatchRemark, startDispatchPoll]);

  // 卸载清理所有轮询 + 中断流式（避免组件卸载后后台 setMessages 报错/串台）
  useEffect(() => () => {
    cancelledRef.current = true;
    if (abortRef.current) {
      abortRef.current.abort();
      abortRef.current = null;
    }
    Object.values(pollTimeoutsRef.current).forEach(clearTimeout);
    pollTimeoutsRef.current = {};
    pollingRef.current.clear();
  }, []);

  // 切会话清理轮询
  useEffect(() => {
    Object.values(pollTimeoutsRef.current).forEach(clearTimeout);
    pollTimeoutsRef.current = {};
    pollingRef.current.clear();
  }, [conversationId]);

  // 恢复后：对派单中的 ticket_overview 气泡启动轮询（传完整 ov，供查到后回写 DB）
  useEffect(() => {
    messages.forEach((m) => {
      if (m.subtype === 'ticket_overview' && m.ticket_overview && !m.ticket_overview.assigned_to_name && m.ticket_overview.db_id) {
        startDispatchPoll(m.id, m.ticket_overview.db_id, m.ticket_overview);
      }
    });
  }, [messages, startDispatchPoll]);

  // ── 跨页面同步：历史工单页发起「重新派单」后，对话气泡也能感知工单 assigned_to 变化 ──
  // 方案2（事件驱动）：HistoryTickets 重新派单成功会调用 refreshTasks()（tasksRefreshKey+1）。
  // 这里监听该信号，当有工单变更时，对当前会话所有工单概览气泡（含"已派单"的）逐一查询最新
  // assigned_to_name 并更新气泡 + 回写 DB。相比轮询，只在明确的变更时刻做一次同步，更省请求。
  const syncTicketsFromStore = useCallback(async () => {
    const msgs = messagesRef.current;
    if (!msgs.some((m) => m.subtype === 'ticket_overview' && m.ticket_overview?.db_id)) return;
    for (const m of msgs) {
      if (m.subtype !== 'ticket_overview' || !m.ticket_overview?.db_id) continue;
      const ov = m.ticket_overview;
      try {
        const task = await tasksReq<{ assigned_to?: string; assigned_to_name?: string }>(`/${ov.db_id}`, { skipCache: true });
        if (!task.assigned_to) {
          // 后端已清空处理人（该工单被重新派单/退单，正在重派中）：
          // 若气泡仍显示旧处理人，则把它清回"派单中"并交由 pollDispatch 继续轮询新接单人。
          if (ov.assigned_to_name) {
            const newOv = { ...ov, assigned_to_name: undefined };
            setMessages((prev) => prev.map((x) =>
              x.id === m.id && x.ticket_overview ? { ...x, ticket_overview: newOv } : x
            ));
            const dbMsgId = Number(m.id);
            if (Number.isFinite(dbMsgId) && dbMsgId > 0) {
              updateMessageContent(dbMsgId, JSON.stringify(newOv)).catch(() => {});
            }
            startDispatchPoll(m.id, ov.db_id, newOv);
          }
          continue;
        }
        // 只接受后端解析出的真实名字，绝不用 assigned_to（裸 id）兜底：若名字尚未解析出则跳过更新，
        // 由 pollDispatch 继续轮询等真名，避免气泡显示裸 id（刷新后才变名字）。
        const latestName = task.assigned_to_name;
        if (latestName && latestName !== ov.assigned_to_name) {
          // 二次派单感知增强（M3）：同步时也刷新派单结果提醒文案
          const newOv = { ...ov, assigned_to_name: latestName, redispatch_tip: tipFromRedispatchResult((task as { redispatch?: { result?: { tip_detail?: string | null } } }).redispatch?.result) };
          setMessages((prev) => prev.map((x) =>
            x.id === m.id && x.ticket_overview ? { ...x, ticket_overview: newOv } : x
          ));
          const dbMsgId = Number(m.id);
          if (Number.isFinite(dbMsgId) && dbMsgId > 0) {
            updateMessageContent(dbMsgId, JSON.stringify(newOv)).catch(() => {});
          }
        }
      } catch { /* 单次失败忽略 */ }
    }
  }, [tasksReq, startDispatchPoll]);

  // 用 ref 持有最新 messages，避免 syncTicketsFromStore 因 messages 变化而频繁重建
  const messagesRef = useRef<Message[]>([]);
  useEffect(() => { messagesRef.current = messages; }, [messages]);

  // 监听全局工单刷新信号：只要 tasksRefreshKey 变化（含历史工单重新派单、ChatPanel 内建单等），
  // 就同步一次气泡派单状态，保证跨页面看到的处理人一致。
  useEffect(() => {
    if (tasksRefreshKey === 0) return; // 首次挂载默认 0，跳过
    syncTicketsFromStore();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [tasksRefreshKey]);

  // 挂载/切换会话后，也主动从 tasks 实时同步一次气泡派单状态：
  // 若是在历史工单页（ChatPanel 未挂载）发起的重新派单，信号发出时本组件监听不到；
  // 切回对话页后这里会补一次对齐，覆盖「气泡消息 DB content 还是旧处理人」的场景。
  useEffect(() => {
    if (conversationId === null) return;
    // 短暂延迟等 getConversation 恢复的 messages 落到 messagesRef，再做一次对齐
    const t = setTimeout(() => { syncTicketsFromStore(); }, 800);
    return () => clearTimeout(t);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [conversationId]);

  /** 确认提交：校验项目/项目负责人 → 工单1 confirm_submit + 工单2(双工单) createTicket → 两个概览气泡 */
  // 取消确认（关闭弹窗/放弃提单）：彻底清空本地草稿，并通知后端清除 ticket_draft。
  // 关键：不清后端则 review 幂等分支（pipeline.py existing_draft 已存在）不再发 review 事件，
  // 前端确认弹窗无法再次弹出，提单卡死。清掉后下次对话字段齐全会重新弹窗。
  const handleCancelTicketConfirm = () => {
    const sid = ticketConfirm.draft?.source_conversation_id ?? sessionId;
    setTicketSteps([]); // 关闭弹窗即清空阶段列表
    setProjectMatch([]); // ORS-713：清空智能匹配，下一单按新会话重新拉
    setRemoteShots([]); // 关闭弹窗即清空已上传的远程截图
    setSpecDoc(null); // 关闭弹窗即清空问题文档草稿
    setOnBehalfUser(null); // 关闭弹窗即清空被代理人，避免下一单被误代提
    setNewProjectName(''); // ORS-1023：关闭即清空新项目自定义态，下一单从普通选项目开始
    setNewProjectInfo({ code: '', customer: '', region: '' });
    setTicketConfirm({ visible: false, draft: null, overrides: {}, submitting: false, force_submit: false, dualTicket: false, projectOwner: null });
    if (sid) {
      qaClearDraft(String(sid)).catch(() => { /* 清草稿失败不阻塞，本地已重置 */ });
    }
  };

  const handleConfirmTicket = async () => {
    const draft = ticketConfirm.draft;
    if (!draft || !sessionId) return;
    const projectIdVal = draftField('project_id').trim();
    const projectNameVal = draftField('project').trim();
    const isDual = ticketConfirm.dualTicket;

    // 工单类型必填：下拉已删空占位项，但 AI 草稿 type 缺失/不在枚举内时浏览器会默认
    // 选中第一项（报障）作为显示文本，state 仍为空 → 此处拦下避免提交生成空类型工单。
    if (!draftField('type').trim()) {
      Toast({ message: '请选择工单类型', theme: 'warning' });
      return;
    }

    // 校验：非双工单要求 project_id；双工单要求项目负责人
    if (!isDual && !projectIdVal) {
      Toast({
        message: projectNameVal
          ? `项目「${projectNameVal}」不在你的名下，请在下拉中选择一个你所属的项目；或勾选「项目不在项目集中」走兜底`
          : '请先选择绑定项目',
        theme: 'warning',
        duration: 4000,
      });
      return;
    }
    if (isDual && !ticketConfirm.projectOwner) {
      Toast({ message: '请选择项目负责人', theme: 'warning' });
      return;
    }
    // 处理阶段 + 阶段完成时间：均为必填
    if (!selectedStepId) {
      Toast({ message: '请选择本工单预期的处理阶段', theme: 'warning' });
      return;
    }
    if (!stepEndtimeValue) {
      Toast({ message: '请选择阶段完成时间', theme: 'warning' });
      return;
    }

    setTicketConfirm((s) => ({ ...s, submitting: true }));
    try {
      // 远程方式 + 远程截图（弹窗内选择后才出现，本地暂存 object_path）：
      //   remote_type → metadata_info.remote_type（后端 ticket_dict_to_task_fields 平铺）
      //   attachments → tasks.attachments（object_path 数组，工单主附件）
      // 后端 confirm_submit 仅把"非空"字段合并进 ticket dict（deadline_at 例外允许空），
      // 所以这里把空值过滤掉，避免 draft 里残留旧 remote_type 干扰。
      const currentRemoteType = String(ticketConfirm.overrides.remote_type ?? '');
      const finalRemoteType = remoteShots.length > 0 ? currentRemoteType : currentRemoteType;
      // 附件统一 dict 结构 {path, object_path, filename}，与 tasks.attachments 约定对齐：
      //   path 供详情页下载（TaskDetailPage buildAttachmentDownloadUrl 读 att.path）、
      //   object_path 供 AI 路径 _dedup_attachments 去重（只认 dict + object_path 字段，
      //   纯字符串会被过滤导致附件丢失）。
      const finalAttachments = remoteShots.map((s) => ({ path: s.objectPath, object_path: s.objectPath, filename: s.fileName }));
      // ── 工单1（正常工单）：confirm_submit。双工单模式强制 project=摇人吧服务号提单（兜底） ──
      const overrides: Partial<TicketDraft> = {
        ...ticketConfirm.overrides,
        project: isDual ? '摇人吧服务号提单' : draftField('project'),
        project_id: isDual ? '' : projectIdVal,
        ...(finalRemoteType ? { remote_type: finalRemoteType } : {}),
        ...(finalAttachments.length > 0 ? { attachments: finalAttachments } : {}),
        ...(specDoc ? { spec_doc: specDoc } : {}),
        // 代他人提单：以被代理人 users.id 透传，后端建立 pending 关系并通知对方。
        // 未选人时不传该字段（普通自提单，行为与改造前完全一致）。
        ...(onBehalfUser ? { on_behalf_of: onBehalfUser.id } : {}),
      };
      const res = await qaConfirmTicket(sessionId, overrides);
      if (res?.code !== 0) {
        Toast({ message: res?.message || '提交工单失败', theme: 'error' });
        return;
      }

      // 代他人提单（代理提单）：关系建立失败必须让用户看见 —— 工单已提交成功，
      // 但代提未生效；此前该结果被静默丢弃，用户全无感知（列表/详情无标记、被代理人无提醒）。
      const proxyErr = res.data?.proxy_relation_error;
      if (proxyErr) {
        Toast({ message: `代提未生效：${proxyErr}`, theme: 'warning' });
      }

      // 工单1 概览气泡数据：以 confirm_submit 返回的 ticket（实际入库的那份）为准。
      // 之前用本地 draft（弹窗时的第一版 LLM 草稿）——confirm_submit 内部会重新
      // _build_ticket 生成第二版，两次 LLM 调用有随机性，导致卡片标题/描述与
      // 历史工单页（从 DB 读）不一致。
      const ticket = res.data?.ticket as Record<string, unknown> | undefined;
      const ov1: NonNullable<Message['ticket_overview']> = {
        db_id: (res.data?.db_id as number) ?? 0,
        ticket_id: (ticket?.ticket_id as string) || draft.ticket_id || '',
        title: (ticket?.title as string) || draftField('title') || draft.title || '工单',
        type: (ticket?.type as string) || draftField('type') || draft.type,
        priority: (ticket?.priority as string) || draftField('priority') || draft.priority,
        project: (ticket?.project as string) || overrides.project || '摇人吧服务号提单',
        description: (ticket?.description as string) || draftField('description') || draft.description,
        created_at: new Date().toISOString(),
      };

      // ── 工单2（申请单，仅双工单）：POST /api/tasks/，直接指定 assigned_to=项目负责人 ──
      let ov2: NonNullable<Message['ticket_overview']> | null = null;
      if (isDual && ticketConfirm.projectOwner) {
        const owner = ticketConfirm.projectOwner;
        const expectedProj = draftField('project') || projectNameVal || '（未填写）';
        // 工单2（申请单）描述与工单1（AI 派单）保持一致：复用用户在确认窗看到/编辑的 AI 总结描述，
        // 项目负责人既能看到申请目的，又能看到用户实际问题（车型/故障/场景等），避免空泛固定模板。
        const issueDesc = (draftField('description') || draft.description || '（无问题描述）').trim();
        // ORS-1023 新项目基本信息（选填）：仅输入了列表外新项目时构造，只随申请工单（工单2）
        // 透传——落 metadata_info.new_project_info + 描述富化文本段，项目负责人在工单详情可见。
        const npInfo = newProjectName
          ? {
              name: newProjectName,
              code: newProjectInfo.code.trim(),
              customer: newProjectInfo.customer.trim(),
              region: newProjectInfo.region.trim(),
            }
          : null;
        const npDesc = npInfo
          ? [
              '\n\n【新项目基本信息】',
              `项目名称：${npInfo.name}`,
              npInfo.code ? `项目编号：${npInfo.code}` : '',
              npInfo.customer ? `客户信息：${npInfo.customer}` : '',
              npInfo.region ? `项目区域/地点：${npInfo.region}` : '',
            ]
              .filter(Boolean)
              .join('\n')
          : '';
        try {
          // ORS-11xx：选了新项目时，先在后端 project 表建 status='pending' 记录（不建工单，skip_ticket=true），
          // 拿到 target_id 后再创建工单2，metadata_info 带上 approval_type='new_project' 使 TaskDetailPage
          // 能渲染"新项目录入审核"卡片并走 admin approve/reject 闭环。
          let pendingProjectId = '';
          if (npInfo) {
            try {
              const projResp = await adminReq<{ project: { id: string; code: string; name: string } }>(
                '/users/options/project?skip_ticket=true',
                {
                  method: 'POST',
                  body: JSON.stringify({
                    name: npInfo.name,
                    code: npInfo.code,
                    customer: npInfo.customer,
                    region: npInfo.region,
                    description: issueDesc,
                  }),
                },
              );
              pendingProjectId = projResp?.project?.id || '';
            } catch (projErr) {
              // pending 项目创建失败不阻塞工单创建——工单仍带 new_project_info 供人工建档，
              // 只是不会走 admin approve/reject 闭环
              console.warn('[ChatPanel] 创建 pending 项目记录失败，工单仍会创建但无审核闭环', projErr);
            }
          }
          const created = await createTicket({
            title: '【项目申请】请求新建项目/添加用户',
            description: `用户提单时项目「${expectedProj}」不在系统项目集中，请处理：1）新建项目；2）将用户加入对应项目。${npDesc}\n\n【用户问题描述】\n${issueDesc}`,
            ticket_type: 'support',
            priority: 'medium',
            project_name: '摇人吧服务号提单',
            project_id: projectIdVal || '',
            // ORS-11xx：新项目审核闭环场景 assigned_to 改为 admin（与公司/部门审核对称，统一管理员审核）；
            // 降级场景（pending 项目创建失败）仍指派给项目负责人，走原有人工处理流程
            assigned_to: npInfo && pendingProjectId ? 'admin' : (owner.id || owner.username),
            deadline_at: overrides.curr_step_endtime || undefined,
            // 工单2 同步透传远程方式（写入 metadata_info）+ 远程截图（与工单1 共用 object_path）。
            // metadata_info 是 json 列，createTicket 透传；attachments 同 TasksView 新建路径。
            // ORS-1023：新项目基本信息一并落 metadata_info.new_project_info（结构化，便于后续建档读取）。
            // ORS-11xx：若后端已建 pending 项目记录，则一并写入 approval_type / target_id，
            // 使 TaskDetailPage 显示"新项目录入审核"卡片并走 admin approve/reject 闭环。
            ...(finalRemoteType || npInfo
              ? {
                  metadata_info: {
                    ...(finalRemoteType ? { remote_type: finalRemoteType } : {}),
                    ...(npInfo ? { new_project_info: npInfo } : {}),
                    ...(npInfo && pendingProjectId
                      ? {
                          approval_type: 'new_project',
                          target_table: 'project',
                          target_id: pendingProjectId,
                          target_name: npInfo.name,
                          target_code: npInfo.code,
                          customer: npInfo.customer,
                          region: npInfo.region,
                        }
                      : {}),
                  },
                }
              : {}),
            ...(finalAttachments.length > 0 ? { attachments: finalAttachments } : {}),
          });
          ov2 = {
            db_id: created.id,
            ticket_id: '',
            title: '【项目申请】请求新建项目/添加用户',
            type: 'support',
            priority: '中',
            project: '摇人吧服务号提单',
            description: `已向项目负责人「${owner.name || owner.username}」发送申请工单`,
            created_at: new Date().toISOString(),
          };
        } catch (err) {
          Toast({ message: `申请工单创建失败: ${err instanceof Error ? err.message : ''}`, theme: 'error' });
        }
      }

      setTicketSteps([]); // 提交完成清空阶段列表
      setProjectMatch([]); // ORS-713：提交完成清空智能匹配
      setRemoteShots([]); // 提交完成清空本地远程截图暂存
      setNewProjectName(''); // ORS-1023：提交完成清空新项目自定义态
      setNewProjectInfo({ code: '', customer: '', region: '' });
      setTicketConfirm({ visible: false, draft: null, overrides: {}, submitting: false, force_submit: false, dualTicket: false, projectOwner: null });
      setSpecDoc(null); // 提交成功后清空问题文档草稿
      resumeFollowBottom(); // 用户主动提交：工单概览气泡追加后立即贴底展示

      // 工单1 落库 + 气泡 + 轮询
      let dbMsgId1: number | null = null;
      if (convRef.current) {
        try {
          const saved = await appendMessage(convRef.current, 'assistant', JSON.stringify(ov1), {
            messageType: 'text',
            metadata: JSON.stringify({ kind: 'ticket_overview' }),
          });
          dbMsgId1 = saved.id;
        } catch { /* 落库失败也插入气泡（临时 id），仅不回写 DB */ }
      }
      const ovMsg1: Message = {
        id: dbMsgId1 != null ? String(dbMsgId1) : uid(),
        role: 'assistant',
        content: '',
        timestamp: new Date().toISOString(),
        subtype: 'ticket_overview',
        ticket_overview: ov1,
      };
      setMessages((prev) => [...prev, ovMsg1]);
      if (ov1.db_id) startDispatchPoll(ovMsg1.id, ov1.db_id, ov1);

      // 工单2 落库 + 气泡 + 轮询（与工单1同处理，刷新/切会话后可恢复）
      if (ov2) {
        let dbMsgId2: number | null = null;
        if (convRef.current) {
          try {
            const saved2 = await appendMessage(convRef.current, 'assistant', JSON.stringify(ov2), {
              messageType: 'text',
              metadata: JSON.stringify({ kind: 'ticket_overview' }),
            });
            dbMsgId2 = saved2.id;
          } catch { /* ignore */ }
        }
        const ovMsg2: Message = {
          id: dbMsgId2 != null ? String(dbMsgId2) : uid(),
          role: 'assistant',
          content: '',
          timestamp: new Date().toISOString(),
          subtype: 'ticket_overview',
          ticket_overview: ov2,
        };
        setMessages((prev) => [...prev, ovMsg2]);
        if (ov2.db_id) startDispatchPoll(ovMsg2.id, ov2.db_id, ov2);
      }

      refreshTasks(); // 刷新「历史工单」待派单列表
      Toast({ message: isDual ? '双工单已生成' : '工单已生成', theme: 'success' });
    } catch (err) {
      Toast({ message: `提交工单失败: ${err instanceof Error ? err.message : ''}`, theme: 'error' });
    } finally {
      setTicketConfirm((s) => ({ ...s, submitting: false }));
    }
  };

  /** 上传远程方式截图：走评论附件接口拿到 object_path，本地暂存，随提单一并落库。
   *  注意：这里只接收单张图片（picker 只取 e.target.files[0]）；如需多张可以扩展。 */
  const handleRemoteShotChange = async (e: React.ChangeEvent<HTMLInputElement>) => {
    const file = e.target.files?.[0];
    // 清空 value，保证再次选择同一文件也能触发 onChange
    e.target.value = '';
    if (!file) return;
    if (!file.type.startsWith('image/')) {
      Toast({ message: '仅支持上传图片截图', theme: 'warning' });
      return;
    }
    if (file.size > 5 * 1024 * 1024) {
      Toast({ message: '截图不能超过 5MB', theme: 'warning' });
      return;
    }
    setUploadingShot(true);
    try {
      const tempId = `remote-${Date.now()}-${Math.random().toString(36).slice(2)}`;
      const objectPath = await uploadCommentAttachment(file, tempId);
      if (!objectPath) throw new Error('未获取到附件路径');
      setRemoteShots((p) => [...p, { objectPath, fileName: file.name }]);
    } catch (err) {
      Toast({ message: `截图上传失败: ${err instanceof Error ? err.message : ''}`, theme: 'error' });
    } finally {
      setUploadingShot(false);
    }
  };

  const toggleReaction = useCallback((id: string, type: 'like' | 'dislike') => {
    const msg = messagesRef.current.find((m) => m.id === id);
    if (!msg) return;
    const next: 'like' | 'dislike' | null = msg.reaction === type ? null : type;
    setMessages((prev) => prev.map((m) => {
      if (m.id !== id) return m;
      // 点👍 也视为已反馈：顺手隐藏「不满意？点此反馈」入口
      return next === 'like'
        ? { ...m, reaction: next, feedbackPrompt: false, feedbackDone: true }
        : { ...m, reaction: next };
    }));
    if (next === 'like') {
      Toast({ message: '感谢您的反馈！', theme: 'success' });
      markFeedbackDone(String(msg.dbId || msg.id));
    }
    // 落库（未落库的乐观气泡没有 DB id，跳过；态度记录失败不阻断对话）
    const mid = Number(msg.dbId || msg.id);
    if (!Number.isFinite(mid) || mid <= 0) return;
    void submitReaction({
      message_id: mid,
      conversation_id: convRef.current ?? undefined,
      session_id: sessionId || undefined,
      sentiment: next ?? '',
      answer_excerpt: (msg.content || '').slice(0, 4000),
    }).then((res) => {
      if (!res) return;
      const actual = res.sentiment ?? null;
      if (actual !== next) {
        // 已有详细反馈时，「点赞」无法覆盖点踩语义 → 按服务端回正
        setMessages((prev) => prev.map((m) => (m.id === id ? { ...m, reaction: actual } : m)));
      }
    });
  }, [sessionId]);

  const copyContent = useCallback((content: string) => {
    // Clipboard API（安全上下文可用），否则降级 execCommand
    if (navigator.clipboard && window.isSecureContext) {
      navigator.clipboard.writeText(content).then(
        () => Toast({ message: '已复制', theme: 'success' }),
        () => fallbackCopy(content),
      );
      return;
    }
    fallbackCopy(content);
  }, []);

  const fallbackCopy = (content: string) => {
    const ta = document.createElement('textarea');
    ta.value = content;
    ta.style.position = 'fixed';
    ta.style.left = '-9999px';
    document.body.appendChild(ta);
    ta.select();
    try {
      document.execCommand('copy');
      Toast({ message: '已复制', theme: 'success' });
    } catch {
      Toast({ message: '复制失败', theme: 'error' });
    } finally {
      document.body.removeChild(ta);
    }
  };

  // 长按菜单「复制」：复用 copyContent（Clipboard API + execCommand 降级），
  // 先关菜单再复制——Toast 与菜单不同层，关了再弹不冲突
  const handlePressCopy = useCallback(() => {
    if (!pressMenu) return;
    const sel = window.getSelection();
    // 0922 微信式：复制跟随当前选区——未拖动手柄时选区=整条消息。
    // 用 Range.toString：Selection.toString 在 Chrome 对程序化选区可能返回空串
    const selText = sel && !sel.isCollapsed && sel.rangeCount > 0
      ? sel.getRangeAt(0).toString() : '';
    const m = messages.find((x) => x.id === pressMenu.id);
    setPressMenu(null);   // effect 统一清选区
    if (selText.trim()) copyContent(selText);
    else if (m?.content) copyContent(m.content);
  }, [pressMenu, messages, copyContent]);

  // 长按菜单渲染参数：可复制判定 + 代理锚点样式 + 上/下翻转（贴近容器顶部时翻到下方）
  const pressMenuMsg = pressMenu ? messages.find((x) => x.id === pressMenu.id) : undefined;
  // 可复制=有文本内容的消息；工单卡片/纯图片不出复制项（与微信一致，卡片没有可复制的正文）
  const pressMenuCopyable = !!pressMenuMsg?.content?.trim() && pressMenuMsg.subtype !== 'ticket_overview';
  const pressAnchorStyle: CSSProperties = pressMenu ? {
    position: 'fixed',
    left: pressMenu.rect.left,
    top: pressMenu.rect.top,
    width: pressMenu.rect.width,
    height: pressMenu.rect.height,
    pointerEvents: 'none',
    background: 'transparent',
    padding: 0,
  } : { display: 'none' };
  const pressPlacement: 'top' | 'bottom' = pressMenu && messagesContainerRef.current
    && (pressMenu.rect.top - messagesContainerRef.current.getBoundingClientRect().top) >= 64 ? 'top' : 'bottom';

  // 「猜你想问」：仅首次新建会话（无消息）且输入为空 → 随机 3 条（可换一批）；有输入 → 基于防抖关键词检索（最多 3 条）
  const suggestedList: string[] = debouncedKeyword
    ? matchQuestions(debouncedKeyword, 3)
    : (messages.length === 0 ? randomPool : []);
  const showSuggestedRefresh = !debouncedKeyword;

  const isKbSplit = chatMode === 'knowledge' && !!knowledgeDocId;
  const isKbVisible = isKbSplit && !knowledgeDocCollapsed;
  const startDocResize = useCallback((event: React.PointerEvent<HTMLDivElement>) => {
    event.preventDefault();
    const move = (e: PointerEvent) => {
      const width = ((window.innerWidth - e.clientX) / window.innerWidth) * 100;
      setKnowledgeDocWidth(Math.min(70, Math.max(30, width)));
    };
    const stop = () => { window.removeEventListener('pointermove', move); window.removeEventListener('pointerup', stop); };
    window.addEventListener('pointermove', move);
    window.addEventListener('pointerup', stop, { once: true });
  }, []);

  return (
    <div className={`chat-panel${compact ? ' is-compact' : ''}${isKbVisible ? ' chat-panel--kb-split' : ''}`} style={{ '--kb-doc-width': `${knowledgeDocWidth}%` } as CSSProperties}>

      {/* 左屏容器：普通模式全宽透传；knowledge 分栏模式收进左侧 50% 宽，
          避免右屏文档面板（绝对定位右侧 50%）盖住左屏输入栏 */}
      <div className={isKbSplit ? 'chat-left-pane' : 'chat-left-pane chat-left-pane--full'}>
      {/* 长按消息区禁微信原生菜单（iOS callout/文本选择、安卓 contextmenu）——复制由长按
          菜单接管（0918：原生复制被 0911 转发禁掉后手机端无复制出口），桌面端走每条消息的复制钮 */}
      <div
        className="chat-view__messages"
        ref={messagesContainerRef}
        onContextMenu={(e) => e.preventDefault()}
      >
        {selectMode && (
          <div className="chat-select-bar">
            <button className="chat-select-bar__btn" onClick={exitSelect}>取消</button>
            <span className="chat-select-bar__info">已选 {selectedIds.size} 条 · 点消息勾选</span>
            <button className="chat-select-bar__btn" onClick={selectAllVisible}>全选</button>
          </div>
        )}
        {messages.length === 0 && (
          <div className="chat-view__empty">
            {!isCall && <div className="chat-view__empty-emoji">{cfg.emptyEmoji}</div>}
            {!isCall && <p>{cfg.emptyTitle}</p>}
            <p className="chat-view__empty-sub">
              {isCall ? `你好${name || username ? `，${name || username}` : ''}，请描述你的问题，U老师先帮你初步诊断。` : '关于系统任务的问题，可以随时问我。'}
            </p>
            {isCall && (
              <button
                type="button"
                className="chat-knowledge-entry"
                onClick={() => navigate('/knowledge/contribute')}
              >
                <BookOpen size={18} strokeWidth={2} />
                <span>点我分享你的问题排查经验，通过有现金奖励哦！</span>
              </button>
            )}
            {isCall && (
              <button type="button" className="chat-release-entry" onClick={() => navigate('/call/usp-releases')}>
                <Newspaper size={18} strokeWidth={2} />
                了解 USP 发布说明
                <ChevronRight size={16} />
              </button>
            )}
          </div>
        )}

        {messages
          // 渲染层兜底：空白 AI 气泡（空内容/纯空白，且非流式占位、无附件、非工单概览）不渲染
          .filter((m) => m.role !== 'assistant' || !!m.streaming || m.content.trim().length > 0 || !!m.imageUrl || !!m.attachment || m.subtype === 'ticket_overview')
          .map((msg, i, arr) => {
          // 项目题派生态（纯计算不持久化，重放历史自动还原）：题后已有用户消息 →
          // 整组按钮禁用防重复发序号；答复是纯序号（点按钮发出的即序号，手打
          // 「2」「2号」「第3个」同效）→ 对应按钮加深
          let answered: boolean | undefined;
          let selectedChoice: number | undefined;
          if (msg.project_choices?.length) {
            const nextUser = arr.slice(i + 1).find((x) => x.role === 'user');
            if (nextUser) {
              answered = true;
              const mm = (nextUser.content || '').trim().match(/^(?:第\s*)?(\d+|[一二三四五])\s*(?:号|个)?$/);
              if (mm) {
                const cn: Record<string, number> = { 一: 1, 二: 2, 三: 3, 四: 4, 五: 5 };
                const n = cn[mm[1]] ?? Number(mm[1]);
                if (Number.isInteger(n)) selectedChoice = n;
              }
            }
          }
          // 车型选项派生态（0930，纯计算不持久化）：题后已有用户消息 → 整组
          // 禁用；答复与某选项全文等值 → 该按钮加深（用户打字走「其他」路径
          // 仅禁用不加深）
          let vehicleAnswered: boolean | undefined;
          let vehiclePicked: string | undefined;
          if (msg.vehicle_choices?.length) {
            const nextUserV = arr.slice(i + 1).find((x) => x.role === 'user');
            if (nextUserV) {
              vehicleAnswered = true;
              const tv = (nextUserV.content || '').trim();
              // 折叠类目也算命中：用户展开后点的那条要能在收起时保持加深显示
              if ([...msg.vehicle_choices, ...(msg.vehicle_collapsed || [])].includes(tv)) vehiclePicked = tv;
            }
          }
          // 居中时间节点（ORS-1551）：首条或与上一条可见消息间隔 ≥ 1 分钟时插入，
          // 类似讨论区；格式当天 HH:mm、非当天 M月D日 HH:mm。
          const prevMsg = i > 0 ? arr[i - 1] : undefined;
          const dividerText = shouldShowTimeDivider(msg.timestamp, prevMsg?.timestamp, CHAT_TIME_DIVIDER_GAP_MS)
            ? formatChatDividerTime(msg.timestamp)
            : '';
          return (
          <Fragment key={msg.id}>
            {dividerText && (
              <div className="chat-time-divider" role="separator" aria-label={`时间节点 ${dividerText}`}>
                <span className="chat-time-divider__pill">{dividerText}</span>
              </div>
            )}
            <MessageBubble
              key={msg.id}
              msg={msg}
              editingId={editingId}
              compact={compact}
              onToggleReaction={toggleReaction}
              onOpenFeedback={handleOpenFeedback}
              onCopy={copyContent}
              onEditStart={setEditingId}
              onEditChange={handleEditChange}
              onEditSave={handleEditSave}
              onEditCancel={handleEditCancel}
              onImageClick={setPreviewUrl}
              onOpenTicket={handleOpenTicket}
              onRedispatch={openRedispatch}
              onProjectChoice={handleProjectChoice}
              onProjectNone={handleProjectNone}
              answered={answered}
              selectedChoice={selectedChoice}
              onVehicleChoice={handleVehicleChoice}
              vehicleAnswered={vehicleAnswered}
              vehiclePicked={vehiclePicked}
              vehicleExpanded={expandedVehicleIds.has(msg.id)}
              onToggleVehicleExpand={toggleVehicleExpanded}
              onOpenSopDoc={openSopDoc}
              onDownloadArtifact={handleDownloadArtifact}
              expandedDesc={expandedMsgIds.has(msg.id)}
              onToggleDesc={toggleMsgExpanded}
              selectMode={isCall && selectMode}
              checked={selectedIds.has(msg.id)}
              onCheck={toggleCheck}
              onLongPress={openPressMenu}
              selActive={selMsgId === msg.id}
            />
          </Fragment>
          );
        })}
        <div ref={messagesEndRef} />
        {/* SOP 文档在线查看抽屉（0930）：全屏覆盖，点遮罩/关闭退出 */}
        {sopViewing && (
          <div className="chat-veh-sop-viewer" onClick={() => setSopViewing(null)}>
            <div className="chat-veh-sop-viewer__panel" onClick={(e) => e.stopPropagation()}>
              <div className="chat-veh-sop-viewer__head">
                <span className="chat-veh-sop-viewer__title">{sopViewing.title}</span>
                <button type="button" className="chat-veh-sop-viewer__close"
                  onClick={() => setSopViewing(null)}>关闭</button>
              </div>
              <div className="chat-veh-sop-viewer__body">
                <MarkdownRenderer content={sopViewing.content} />
              </div>
            </div>
          </div>
        )}
      </div>

      {/* 长按操作菜单：TDesign Popover（自带箭头/动画/外点关闭），代理锚点定位到被长按气泡。
          复制=有正文的文本消息；多选=进入转发勾选（原长按行为挪到此处） */}
      <Popover
        visible={!!pressMenu}
        placement={pressPlacement}
        showArrow
        theme="light"
        closeOnClickOutside
        onVisibleChange={(v) => { if (!v) setPressMenu(null); }}
        style={pressAnchorStyle}
        content={
          pressMenu ? (
            <div className="chat-press-menu">
              {pressMenuCopyable && (
                <>
                  <button type="button" className="chat-press-menu__item" onClick={handlePressCopy}>复制</button>
                  {IS_IOS && (
                    <button type="button" className="chat-press-menu__item" onClick={handlePressSelectText}>选择文字</button>
                  )}
                </>
              )}
              <button type="button" className="chat-press-menu__item" onClick={handlePressSelect}>多选</button>
            </div>
          ) : null
        }
      />
      {/* 「猜你想问」：文档流内嵌于消息区与输入栏之间（不遮挡对话内容） */}
      {suggestedList.length > 0 && (
        <SuggestedQuestions
          questions={suggestedList}
          onPick={(q) => send(q)}
          onRefresh={showSuggestedRefresh ? () => setRandomPool(pickRandomQuestions(3)) : undefined}
        />
      )}

      {/* 转工单信息不足引导卡片（方案A）：常驻输入区上方，列出缺失项，点按钮重试 prepare */}
      {isCall && ticketMissing && ticketMissing.info.length > 0 && (
        <div className="chat-ticket-missing" role="status">
          <div className="chat-ticket-missing__title">
            <span className="chat-ticket-missing__badge">缺 {ticketMissing.info.length} 项</span>
            <span>转工单前请补全以下信息</span>
            <button
              type="button"
              className="chat-ticket-missing__close"
              onClick={() => setTicketMissing(null)}
              aria-label="关闭"
            >✕</button>
          </div>
          <ul className="chat-ticket-missing__list">
            {ticketMissing.info.map((item) => (
              <li key={item} className="chat-ticket-missing__item">{item}</li>
            ))}
          </ul>
          <button
            type="button"
            className="chat-ticket-missing__retry"
            onClick={handleSubmitTicket}
            disabled={submittingTicket}
          >
            {submittingTicket ? '检查中…' : '重新检测转工单'}
          </button>
        </div>
      )}

      {/* 转工单悬浮球（设计稿 FloatingTicketButton：52px 液态玻璃 + 可拖拽自由定位，
          拖拽超过 8px 视为移动、否则触发点击；位置限制在窗口内，底部避开导航） */}
      {isCall && (
        <div
          className="chat-panel__ticket-fab"
          title="转为工单"
          aria-label="转为工单"
          style={fabPos ? { left: fabPos.x, top: fabPos.y, right: 'auto', bottom: 'auto' } : undefined}
        >
          <button
            ref={fabRef}
            data-testid="chat-transfer-ticket"
            className={`chat-ticket-btn${messages.length > 0 ? ' has-content' : ''}${submittingTicket ? ' is-submitting' : ''}${ticketMissing && ticketMissing.info.length ? ' has-missing' : ''}`}
            onPointerDown={onFabPointerDown}
            onPointerMove={onFabPointerMove}
            onPointerUp={onFabPointerUp}
            onPointerCancel={onFabPointerUp}
            onClick={() => {
              // 拖拽结束时抑制本次 click（避免拖动误触发提交）
              if (fabDragRef.current.justDragged) { fabDragRef.current.justDragged = false; return; }
              handleSubmitTicket();
            }}
            disabled={submittingTicket}
            aria-label="转工单"
          >
            {submittingTicket ? (
              <span className="chat-ticket-spinner" />
            ) : (
              <TicketPlus size={20} strokeWidth={2} />
            )}
            {ticketMissing && ticketMissing.info.length > 0 && (
              <span className="chat-ticket-btn__badge">{ticketMissing.info.length}</span>
            )}
          </button>
          <span className="chat-ticket-btn__label">{submittingTicket ? '提交中…' : '转工单'}</span>
        </div>
      )}

      {/* 输入区（设计稿单行横排：上传 + 输入框 + 发送 + 新建会话） */}
      {/* 多选模式：输入区上方出现转发操作条，输入栏本体禁用（防误触） */}
      {selectMode && (
        <div className="chat-forward-bar">
          <button className="chat-forward-bar__btn" onClick={copyForwardText} disabled={!selectedIds.size}>
            复制文本
          </button>
          <button
            className="chat-forward-bar__btn is-primary"
            onClick={makeForwardImage}
            disabled={!selectedIds.size || forwardBusy}
          >
            {forwardBusy ? '生成中…' : `生成转发图（${selectedIds.size} 条）`}
          </button>
        </div>
      )}
      {/* 车型 SOP 快捷气泡（0930）：豆包式输入框上方小气泡横排，点击在线查看 md */}
      {vehicleSopDocs.length > 0 && !selectMode && (
        <div className="chat-veh-sop-bar">
          {vehicleSopDocs.map((d) => (
            <button key={d.url} type="button" className="chat-veh-sop-chip"
              onClick={() => void openSopDoc(d)}>{d.title}</button>
          ))}
        </div>
      )}
      {isCall && !selectMode && (
        <div className="chat-tools-wrap" ref={toolsRef}>
          <div className="chat-websearch-bar chat-toolbar-bar">
            <button
              type="button"
              className={`chat-websearch-chip${skillsOpen || selectedSkill || referenceTickets.length > 0 ? ' is-on' : ''}`}
              onClick={() => {
                const next = !skillsOpen;
                setSkillsOpen(next);
                if (next) setWebSearch(false); // 工具与联网搜索互斥
              }}
              aria-expanded={skillsOpen}
              aria-controls="chat-skills-panel"
              aria-label="工具"
              data-testid="skills-entry"
            >
              <Wrench size={13} strokeWidth={2} />
              <span>工具</span>
            </button>
            {selectedSkill && (
              <button
                type="button"
                className="chat-websearch-chip is-on"
                onClick={() => setSelectedSkill(null)}
                title="点击取消已选工具"
                aria-label={`取消选择工具 ${selectedSkill.title}`}
                data-testid="selected-skill"
              >
                <span>{selectedSkill.title}</span>
                <X size={12} strokeWidth={2} />
              </button>
            )}
            {referenceTickets.map((ticket) => (
              <button
                key={ticket.id}
                type="button"
                className="chat-websearch-chip is-on chat-ticket-ref-chip"
                onClick={() => removeReferenceTicket(ticket)}
                title="点击取消引用"
                aria-label={`取消引用工单 #${ticket.id} ${ticket.title}`}
                data-testid={`selected-ticket-ref-${ticket.id}`}
              >
                <span className="chat-ticket-ref-chip__text">
                  #{ticket.id} {ticket.title}
                </span>
                <X size={12} strokeWidth={2} />
              </button>
            ))}
            <button
              type="button"
              className={`chat-websearch-chip${webSearch ? ' is-on' : ''}`}
              onClick={() => {
                const next = !webSearch;
                setWebSearch(next);
                if (next) {
                  // 工具与联网搜索互斥：开联网搜索时清掉已选工具与引用工单
                  setSelectedSkill(null);
                  clearReferenceTickets();
                  setSkillsOpen(false);
                }
              }}
              title={webSearch ? '联网搜索已开启，点击关闭' : '联网搜索已关闭，点击开启'}
              aria-label="联网搜索"
              aria-pressed={webSearch}
            >
              <Globe size={13} strokeWidth={2} />
              <span>联网搜索</span>
            </button>
          </div>
          {skillsOpen && (
            <div className="chat-skills-panel" id="chat-skills-panel" data-testid="skills-panel">
              <div className="chat-skills-panel__head">
                <div className="chat-skills-panel__title">可用工具</div>
                <input
                  type="search"
                  className="chat-skills-panel__search"
                  placeholder="搜索工具"
                  aria-label="搜索工具"
                  data-testid="skills-search"
                  value={skillsQuery}
                  onChange={(e) => setSkillsQuery(e.target.value)}
                />
                <button
                  type="button"
                  className="chat-skills-panel__close"
                  onClick={() => setSkillsOpen(false)}
                  aria-label="关闭工具面板"
                  data-testid="skills-close"
                >
                  <X size={16} strokeWidth={2} />
                </button>
              </div>
              {filteredSkills.length === 0 ? (
                <div className="chat-skills-panel__empty">
                  {skillsLoading ? '正在加载工具…' : '没有匹配的工具'}
                </div>
              ) : (
                <div className="chat-skills-panel__list">
                  {filteredSkills.map((skill) => {
                    const isRefTool = skill.id === REFERENCE_TICKET_SKILL_ID;
                    const unavailable = !isRefTool && skill.requires_attachment && !hasJsonSource;
                    const selected = isRefTool
                      ? referenceTickets.length > 0
                      : selectedSkill?.id === skill.id;
                    return (
                      <button
                        key={skill.id}
                        type="button"
                        className={`chat-skills-panel__item${selected ? ' is-selected' : ''}${unavailable ? ' is-disabled' : ''}`}
                        onClick={() => selectSkill(skill)}
                        aria-disabled={unavailable}
                        aria-label={`${unavailable ? '需先上传 JSON，' : ''}选择 ${skill.title}`}
                        data-testid={`skill-${skill.id}`}
                      >
                        <span className="chat-skills-panel__name">{skill.title}</span>
                        <span className="chat-skills-panel__desc">{skill.description}</span>
                        {unavailable && (
                          <span className="chat-skills-panel__hint">需先上传 .json 文件</span>
                        )}
                      </button>
                    );
                  })}
                  {skillsLoading && (
                    <div className="chat-skills-panel__empty">正在加载工具…</div>
                  )}
                </div>
              )}
            </div>
          )}
        </div>
      )}
      <div
        className={`chat-input-bar${selectMode ? ' is-select-disabled' : ''}`}
        onKeyDown={(e) => {
          if (e.key === 'Enter' && !e.shiftKey) { e.preventDefault(); send(input); }
        }}
      >
        {pendingItems.length > 0 && (
          <div className="chat-pending-files">
            {pendingItems.map((p, i) => (
              <div className="chat-pending-file" key={`${p.file.name}-${i}`}>
                {p.url ? (
                  <img src={p.url} alt="附件预览" className="chat-pending-file__thumb" />
                ) : (
                  <Paperclip className="chat-pending-file__icon" size={20} strokeWidth={1.8} />
                )}
                <span className="chat-pending-file__name">{p.file.name}</span>
                <button type="button" className="chat-pending-file__remove" onClick={() => removePendingFile(i)} aria-label="移除附件">✕</button>
              </div>
            ))}
            {pendingItems.length > 3 && (
              <div className="chat-pending-files__count">共 {pendingItems.length} 个附件</div>
            )}
          </div>
        )}
        {voiceMode ? (
          <div className="chat-input-bar__voice-row">
            <button className="chat-input-btn" onClick={exitVoiceMode} title="键盘输入" aria-label="键盘输入">
              <svg viewBox="0 0 24 24" width="24" height="24" fill="none" stroke="currentColor" strokeWidth="1.8" strokeLinecap="round" strokeLinejoin="round">
                <rect x="2" y="5" width="20" height="14" rx="2" />
                <line x1="6" y1="9" x2="6" y2="9" strokeWidth="2" strokeLinecap="round" />
                <line x1="10" y1="9" x2="14" y2="9" />
                <line x1="6" y1="13" x2="10" y2="13" />
                <line x1="12" y1="13" x2="16" y2="13" />
                <line x1="6" y1="17" x2="12" y2="17" />
              </svg>
            </button>
            <button
              ref={voiceBtnRef}
              className={`chat-voice-hold-btn${isRecording ? ' is-recording' : ''}${voiceWillCancel ? ' is-cancelling' : ''}`}
              onPointerDown={onVoiceBtnDown}
              onPointerUp={onVoiceBtnUp}
            >
              {isRecording ? (
                voiceWillCancel ? '松开 取消' : (
                  <span className="voice-wave-dots">
                    {voiceLevels.map((lv, i) => (
                      <span key={i} className="voice-dot" style={{ height: `${5 + lv * 15}px`, opacity: 0.4 + lv * 0.6 }} />
                    ))}
                  </span>
                )
              ) : '轻触或按住 说话'}
            </button>
            <button className="chat-input-btn" onClick={() => setShowUploadMenu(true)} title="上传" aria-label="上传文件或拍照">
              <Plus size={22} strokeWidth={2} />
            </button>
          </div>
        ) : (
          /* 设计稿单行横排输入区：[+ 上传] [输入框] [↑ 发送] [💬 新建会话]，底部对齐 */
          <div className="chat-input-bar__row">
            <button className="chat-input-btn chat-input-btn--secondary" onClick={() => setShowUploadMenu(true)} title="上传" aria-label="上传文件或拍照">
              <Plus size={16} strokeWidth={2} />
            </button>
            <div ref={textareaContainerRef} className="chat-input-bar__textarea" onPaste={handlePaste}>
              <Textarea
                data-testid="chat-input"
                value={input}
                onChange={(v) => setInput(String(v))}
                placeholder={rotatingPlaceholder}
                autosize={{ minRows: 1, maxRows: 6 }}
              />
              {textareaMaxed && !textareaFullscreen && (
                <button
                  type="button"
                  className="chat-input-bar__expand-btn"
                  onClick={() => setTextareaFullscreen(true)}
                  aria-label="全屏输入"
                >
                  <svg viewBox="0 0 24 24" width="16" height="16" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round">
                    <polyline points="15 3 21 3 21 9" />
                    <polyline points="9 21 3 21 3 15" />
                    <line x1="21" y1="3" x2="14" y2="10" />
                    <line x1="3" y1="21" x2="10" y2="14" />
                  </svg>
                </button>
              )}
            </div>
            <button data-testid="chat-send" type="button" className="chat-send-btn" onClick={() => send(input)} disabled={(!input.trim() && pendingItems.length === 0) || loading} aria-label="发送">
              {loading ? (
                <span className="chat-send-btn__spinner" />
              ) : (
                <ArrowUp size={16} strokeWidth={2.4} />
              )}
            </button>
            <button data-testid="chat-new-conversation" className="chat-input-btn chat-input-btn--blue" onClick={requestNewConversation} title="新建会话" aria-label="新建会话">
              <MessageSquarePlus size={16} strokeWidth={2} />
            </button>
          </div>
        )}
        <input ref={cameraInputRef} type="file" accept="image/*" capture="environment" onChange={handleFileChange} style={{ display: 'none' }} />
        <input ref={albumInputRef} type="file" accept="image/*" multiple onChange={handleFileChange} style={{ display: 'none' }} />
        <input ref={fileInputRef} type="file" accept="*/*" multiple onChange={handleFileChange} style={{ display: 'none' }} />
        {textareaFullscreen && (
          <div className="chat-input-bar__fullscreen-overlay" onClick={() => setTextareaFullscreen(false)}>
            <div className="chat-input-bar__fullscreen-panel" onClick={(e) => e.stopPropagation()}>
              <div className="chat-input-bar__fullscreen-header">
                <button
                  type="button"
                  className="chat-input-bar__clear-btn"
                  onClick={() => { setInput(''); }}
                >
                  清空
                </button>
                <button
                  type="button"
                  className="chat-input-bar__collapse-btn"
                  onClick={() => setTextareaFullscreen(false)}
                  aria-label="收起"
                >
                  <svg viewBox="0 0 24 24" width="20" height="20" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round">
                    <polyline points="4 8 12 16 20 8" />
                  </svg>
                </button>
              </div>
              <textarea
                className="chat-input-bar__fullscreen-textarea"
                value={input}
                onChange={(e) => setInput(e.target.value)}
                onPaste={handlePaste}
                placeholder={rotatingPlaceholder}
                autoFocus
              />
              <div className="chat-input-bar__fullscreen-footer">
                <button data-testid="chat-send" type="button" className="chat-send-btn" onClick={() => { send(input); setTextareaFullscreen(false); }} disabled={(!input.trim() && pendingItems.length === 0) || loading} aria-label="发送">
                  {loading ? (
                    <span className="chat-send-btn__spinner" />
                  ) : (
                    <ArrowUp size={18} strokeWidth={2.4} />
                  )}
                </button>
              </div>
            </div>
          </div>
        )}
        {/* 回答反馈弹层（1203）：点「点此反馈」或点踩打开 */}
        <AnswerFeedbackSheet
          visible={!!feedbackTarget}
          submitting={feedbackSubmitting}
          onClose={() => { if (!feedbackSubmitting) setFeedbackTarget(null); }}
          onSubmit={handleFeedbackSubmit}
          onSupplement={handleSupplementFromFeedback}
        />

        {/* 快速提单（ORS-1332）：USP产品 版本选择面板 */}
        <QuickVersionSheet
          visible={!!quickVersionAsk?.visible}
          preferPreviousForBug={quickVersionAsk?.isBug}
          onClose={() => {
            const ask = quickVersionAsk;
            setQuickVersionAsk(null);
            // 取消版本选择 = 放弃本次快速提单：清后端快速状态（无草稿时才清，
            // 有草稿的弹窗取消走 handleCancelTicketConfirm 的既有路径）
            if (ask?.sessionId) qaClearDraft(String(ask.sessionId)).catch(() => {});
          }}
          onConfirm={handleQuickVersionConfirm}
        />

        {/* 快速提单 USP产品 简化确认弹窗（Bug 文档字段 / 需求指派+参与人） */}
        <QuickTicketConfirmModal
          visible={!!quickConfirm?.visible}
          draft={quickConfirm?.draft ?? null}
          onSubmit={handleQuickSubmit}
          onSaveDraft={handleQuickSaveDraft}
          onClose={() => setQuickConfirm(null)}
        />

        {isCall && (
          <Popup
            visible={refPickerOpen}
            onClose={() => setRefPickerOpen(false)}
            placement="bottom"
            showOverlay
          >
            <div className="chat-ticket-ref-sheet" data-testid="ticket-ref-picker">
              <div className="chat-ticket-ref-sheet__head">
                <div>
                  <div className="chat-ticket-ref-sheet__title">引用历史工单</div>
                  <div className="chat-ticket-ref-sheet__sub">
                    最多选 {MAX_REFERENCE_TICKETS} 张你提过或负责的工单，基于它们提问或提扩展单（已选 {referenceTickets.length}/{MAX_REFERENCE_TICKETS}）
                  </div>
                </div>
                <button
                  type="button"
                  className="chat-ticket-ref-sheet__close"
                  onClick={() => setRefPickerOpen(false)}
                  aria-label="关闭引用工单选择器"
                  data-testid="ticket-ref-close"
                >
                  <X size={16} strokeWidth={2} />
                </button>
              </div>
              <input
                type="search"
                className="chat-ticket-ref-sheet__search"
                placeholder="搜索工单号或标题"
                aria-label="搜索历史工单"
                data-testid="ticket-ref-search"
                value={refQuery}
                onChange={(e) => setRefQuery(e.target.value)}
              />
              <div className="chat-ticket-ref-sheet__list">
                {refTicketsLoading && refTickets.length === 0 ? (
                  <div className="chat-ticket-ref-sheet__empty">正在加载历史工单…</div>
                ) : refTickets.length === 0 ? (
                  <div className="chat-ticket-ref-sheet__empty">
                    {refQuery.trim() ? '没有匹配的历史工单' : '还没有可引用的历史工单'}
                  </div>
                ) : (
                  refTickets.map((t) => {
                    const isSelected = referenceTickets.some((item) => item.id === t.id);
                    const atLimit = !isSelected && referenceTickets.length >= MAX_REFERENCE_TICKETS;
                    return (
                      <button
                        key={t.id}
                        type="button"
                        className={`chat-ticket-ref-item${isSelected ? ' is-selected' : ''}${atLimit ? ' is-disabled' : ''}`}
                        onClick={() => toggleReferenceTicket(t)}
                        aria-pressed={isSelected}
                        aria-disabled={atLimit}
                        aria-label={`${isSelected ? '取消引用' : '引用'}工单 #${t.id} ${t.title || ''}`}
                        data-testid={`ticket-ref-item-${t.id}`}
                      >
                        <div className="chat-ticket-ref-item__head">
                          <span className="chat-ticket-ref-item__id">#{t.id}</span>
                          <span className="chat-ticket-ref-item__title">{t.title || '（无标题）'}</span>
                          <span className="chat-ticket-ref-item__check" aria-hidden="true">
                            {isSelected && <Check size={14} strokeWidth={2.5} />}
                          </span>
                        </div>
                        <div className="chat-ticket-ref-item__meta">
                          <span>{STATUS_DISPLAY_MAP[t.status] || t.status || '—'}</span>
                          {t.type && <span>{TICKET_TYPE_DISPLAY_MAP[t.type] || t.type}</span>}
                          {t.project && <span>{t.project}</span>}
                          {t.assigned_to_name && <span>处理人：{t.assigned_to_name}</span>}
                        </div>
                      </button>
                    );
                  })
                )}
              </div>
              <div className="chat-ticket-ref-sheet__foot">
                <span className="chat-ticket-ref-sheet__hint" data-testid="ticket-ref-hint">
                  最多引用 {MAX_REFERENCE_TICKETS} 张，已选 {referenceTickets.length}/{MAX_REFERENCE_TICKETS}
                </span>
                <button
                  type="button"
                  className="chat-ticket-ref-sheet__done"
                  onClick={() => setRefPickerOpen(false)}
                  data-testid="ticket-ref-done"
                >
                  完成
                </button>
              </div>
            </div>
          </Popup>
        )}
        <Popup visible={showUploadMenu} onClose={() => setShowUploadMenu(false)} placement="bottom" showOverlay>
          <div className="upload-menu">
            <button type="button" className="upload-menu__item" onClick={() => { setShowUploadMenu(false); cameraInputRef.current?.click(); }}>拍摄</button>
            <button type="button" className="upload-menu__item" onClick={() => { setShowUploadMenu(false); albumInputRef.current?.click(); }}>从相册选择</button>
            <button type="button" className="upload-menu__item" onClick={() => { setShowUploadMenu(false); fileInputRef.current?.click(); }}>上传文件</button>
            <button type="button" className="upload-menu__cancel" onClick={() => setShowUploadMenu(false)}>取消</button>
          </div>
        </Popup>

        {/* 转工单二次确认弹窗：核对草稿字段，problem 类型必填 project */}
        <Popup visible={ticketConfirm.visible} onClose={handleCancelTicketConfirm} placement="bottom" showOverlay closeOnOverlayClick={false}>
          <div data-testid="chat-ticket-draft-modal" className="ticket-confirm">
            <h4 className="ticket-confirm__title">确认工单信息</h4>
            {ticketConfirm.draft && (
              <div className="ticket-confirm__body">
                <div className="ticket-confirm__tags">
                  {ticketConfirm.draft.priority && <Tag theme="warning">{ticketConfirm.draft.priority}</Tag>}
                </div>
                {ticketConfirm.force_submit && (
                  <div className="ticket-confirm__banner">⚠️ 信息收集超限，请重点核对项目、车型等关键字段</div>
                )}
                <label className="ticket-confirm__label">工单类型</label>
                <select
                  className="ticket-confirm__select"
                  value={draftField('type')}
                  onChange={(e) => {
                    const t = e.target.value;
                    setDraftField('type', t);
                    // 工单类型切换后，处理阶段模板随类型变化：清空已选阶段并重新拉取该类型阶段列表
                    setDraftField('curr_step_id', '');
                    void loadTicketSteps(t);
                  }}
                >
                  {/* 不展示空占位项：用户误选「请选择工单类型」会提交生成空类型工单。
                      AI 草稿 type 缺失时 select 显示第一项（报障），但 state 仍为空，
                      由 handleConfirmTicket 的非空校验兜底拦截。 */}
                  {Object.entries(TICKET_TYPE_LABEL).map(([value, label]) => (
                    <option key={value} value={value}>{label}</option>
                  ))}
                </select>
                <label className="ticket-confirm__label">标题</label>
                <input
                  data-testid="chat-ticket-title"
                  className="ticket-confirm__input"
                  value={draftField('title')}
                  onChange={(e) => setDraftField('title', e.target.value)}
                  placeholder="工单标题"
                />
                <label className="ticket-confirm__label">描述</label>
                <textarea
                  data-testid="chat-ticket-description"
                  className="ticket-confirm__textarea"
                  value={draftField('description')}
                  onChange={(e) => setDraftField('description', e.target.value)}
                  placeholder="问题描述"
                  rows={3}
                />
                {/* 问题共享文档设置：先选项目 → 勾选要带入的项目背景信息标签（缺信息出感叹号），
                    缺信息时可选「补充信息 / 提单给他人补充 / 暂时跳过」；
                    文档正文的系统段随勾选自动重算，分隔线以下的补充内容不被覆盖。 */}
                <TicketShareDocSetting
                  projectId={draftField('project_id')}
                  projectName={draftField('project')}
                  value={specDoc}
                  onChange={setSpecDoc}
                  disabled={ticketConfirm.submitting}
                  sourceItems={shareDocSourceItems}
                />
                <label className="ticket-confirm__label">优先级</label>
                <select
                  className="ticket-confirm__select"
                  value={draftField('priority')}
                  onChange={(e) => {
                    const p = e.target.value;
                    setDraftField('priority', p);
                  }}
                >
                  <option value="紧急">紧急</option>
                  <option value="高">高</option>
                  <option value="中">中</option>
                  <option value="低">低</option>
                </select>
                {/* 处理阶段（当前步骤，必填）：按 AI 识别的工单类型拉取 task_steps 模板 */}
                <label className="ticket-confirm__label">处理阶段</label>
                <select
                  className="ticket-confirm__select"
                  value={selectedStepId ?? ''}
                  onChange={(e) => setDraftField('curr_step_id', e.target.value)}
                >
                  {stepsLoading && <option value="">加载中…</option>}
                  {ticketSteps.map((s) => (
                    <option key={s.id} value={s.id}>{s.step_name}</option>
                  ))}
                </select>
                {/* 当前阶段截止时间（SLA，必填）：快捷选项 + 自定义精确到分钟 */}
                <label className="ticket-confirm__label">当前阶段截止时间</label>
                <div className="ticket-confirm__quick-options">
                  {STEP_QUICK_OPTIONS.map((o) => {
                    const active = stepEndtimeValue
                      && stepEndtimeValue.isSame(dayjs().add(o.value, 'day'), 'minute');
                    return (
                      <button
                        key={o.value}
                        type="button"
                        className={`ticket-confirm__quick-option${active ? ' ticket-confirm__quick-option--active' : ''}`}
                        onClick={() => setDraftField('curr_step_endtime', dayjs().add(o.value, 'day').toISOString())}
                      >
                        {o.label}
                      </button>
                    );
                  })}
                </div>
                <DatePicker
                  style={{ width: '100%' }}
                  placeholder="点击选择"
                  format="YYYY-MM-DD HH:mm"
                  showTime={{ format: 'HH:mm', showNow: true }}
                  showNow
                  placement="topLeft"
                  getPopupContainer={(trigger) => trigger.parentElement || document.body}
                  value={stepEndtimeValue}
                  onChange={(d: dayjs.Dayjs | null) => setDraftField('curr_step_endtime', d ? d.second(0).millisecond(0).toISOString() : '')}
                  styles={{ popup: { root: { zIndex: 12000 } } }}
                />
                {/* 远程方式：默认无需填（空），下拉可选 ToDesk/向日葵/其他。
                    值落到 overrides.remote_type（TicketDraft 索引签名透传），确认提交时塞给后端落 metadata_info.remote_type。 */}
                <label className="ticket-confirm__label">远程方式</label>
                <select
                  className="ticket-confirm__select"
                  value={String(ticketConfirm.overrides.remote_type ?? '')}
                  onChange={(e) => setDraftField('remote_type', e.target.value)}
                >
                  {REMOTE_TYPE_OPTIONS.map((opt) => (
                    <option key={opt.value} value={opt.value}>{opt.label}</option>
                  ))}
                </select>
                {/* 远程截图：选择远程方式后才出现（todesk/sunflower/other），
                    走 uploadCommentAttachment 上传拿 object_path，提交时塞 overrides.attachments 落 tasks.attachments。 */}
                {String(ticketConfirm.overrides.remote_type ?? '') && (
                  <div className="ticket-confirm__remote">
                    <p className="ticket-confirm__remote-tip">
                      请上传 {REMOTE_TYPE_OPTIONS.find((o) => o.value === String(ticketConfirm.overrides.remote_type ?? ''))?.label || '远程'} 的设备码/连接码截图，便于远程协助（选填）。
                    </p>
                    {remoteShots.length > 0 && (
                      <ul className="ticket-confirm__remote-list">
                        {remoteShots.map((s, i) => (
                          <li key={s.objectPath} className="ticket-confirm__remote-item">
                            <span className="ticket-confirm__remote-name">{s.fileName}</span>
                            <button
                              type="button"
                              className="ticket-confirm__remote-remove"
                              onClick={() => setRemoteShots((p) => p.filter((_, idx) => idx !== i))}
                              aria-label="移除截图"
                            >
                              移除
                            </button>
                          </li>
                        ))}
                      </ul>
                    )}
                    <input
                      ref={remoteShotInputRef}
                      type="file"
                      accept="image/*"
                      style={{ display: 'none' }}
                      onChange={handleRemoteShotChange}
                    />
                    <button
                      type="button"
                      className="ticket-confirm__remote-upload"
                      onClick={() => remoteShotInputRef.current?.click()}
                      disabled={uploadingShot || ticketConfirm.submitting}
                    >
                      {uploadingShot ? '上传中…' : '+ 上传截图'}
                    </button>
                  </div>
                )}
                <label className="ticket-confirm__label">绑定项目 {!ticketConfirm.dualTicket && <span style={{ color: 'var(--danger)' }}>*</span>}</label>
                <ProjectSelect
                  value={draftField('project_id') || null}
                  nameHint={draftField('project') || null}
                  matched={projectMatch.length ? projectMatch : null}
                  allowCustom
                  onCustomPick={(name) => {
                    // ORS-1023：选了列表外的新项目 → 落自定义名、清 project_id、自动勾选兜底双工单
                    setNewProjectName(name);
                    setDraftField('project', name);
                    setDraftField('project_id', '');
                    setTicketConfirm((s) => ({ ...s, dualTicket: true }));
                  }}
                  onChange={(p) => {
                    // 改选正常项目 = 放弃新项目方式：清掉自定义名与已填信息
                    if (newProjectName) {
                      setNewProjectName('');
                      setNewProjectInfo({ code: '', customer: '', region: '' });
                    }
                    setDraftField('project', p.name);
                    setDraftField('project_id', p.project_code);
                  }}
                />
                {!draftField('project_id').trim() && !ticketConfirm.dualTicket && (
                  <span className="ticket-confirm__hint">项目为必选项，未绑定项目无法提交</span>
                )}
                {/* 代他人提单：AI 从对话识别到「帮张三提个单」时预填姓名，由用户确认到具体人。
                    选填 —— 不选即普通自提单，行为与改造前一致。 */}
                {/* 标题固定「被代理人」，不再追加「· 代提」标记；未选时仅提示选填 */}
                <label className="ticket-confirm__label">
                  被代理人 {!onBehalfUser && <span className="ticket-confirm__hint">（选填）</span>}
                </label>
                {/* AI 从对话里识别到「帮张三提个单」时只给姓名，这里提示用户手动选到具体人 */}
                {!onBehalfUser && ticketConfirm.draft?.on_behalf_of_name ? (
                  <span className="ticket-confirm__hint">
                    AI 识别到你可能想代「{String(ticketConfirm.draft.on_behalf_of_name)}」提交，请在下方选择确认
                  </span>
                ) : null}
                <OnBehalfSelect
                  value={onBehalfUser?.id}
                  projectId={draftField('project_id') || undefined}
                  placeholder="为他人提单时选择被代理人"
                  onChange={(u) => setOnBehalfUser(u)}
                />
                {onBehalfUser && (
                  <span className="ticket-confirm__hint">
                    本单将以 {onBehalfUser.name || onBehalfUser.username} 的名义建立，对方会收到提醒并可确认跟进；撤回权仍归你。
                  </span>
                )}
                {/* 兜底双工单：项目不在项目集时勾选，生成申请单派给项目负责人。
                    ORS-1023：选了列表外新项目时自动勾选；手动取消勾选 = 放弃新项目方式，
                    连带清掉自定义名与已填信息，回到正常选项目。 */}
                <label className="ticket-confirm__checkbox">
                  <input
                    type="checkbox"
                    checked={ticketConfirm.dualTicket}
                    onChange={(e) => {
                      const checked = e.target.checked;
                      setTicketConfirm((s) => ({ ...s, dualTicket: checked, projectOwner: checked ? s.projectOwner : null }));
                      if (!checked && newProjectName) {
                        setNewProjectName('');
                        setNewProjectInfo({ code: '', customer: '', region: '' });
                        setDraftField('project', '');
                      }
                    }}
                  />
                  <span>我的项目不在所属项目集中，向项目负责人发送申请工单</span>
                </label>
                {ticketConfirm.dualTicket && (
                  <>
                    <div className="ticket-confirm__banner ticket-confirm__banner--info">
                      项目不在项目集中，将默认提单至「摇人吧服务号提单」项目，同时向项目负责人发送申请工单
                    </div>
                    <label className="ticket-confirm__label">项目负责人 <span style={{ color: 'var(--danger)' }}>*</span></label>
                    <UserSelect
                      value={ticketConfirm.projectOwner?.id ?? null}
                      onChange={(u) => setTicketConfirm((s) => ({ ...s, projectOwner: u }))}
                      placeholder="请选择项目负责人"
                      title="选择项目负责人"
                    />
                    {/* ORS-1023 新项目基本信息：输入列表外项目名才出现（普通勾选兜底不出现），
                        字段与后台-项目信息管理的一级标签对齐取高频三项，全部选填，
                        提交时随申请工单（工单2）发给项目负责人。 */}
                    {newProjectName && (
                      <div className="ticket-confirm__newproject" data-testid="new-project-info">
                        <div className="ticket-confirm__newproject-title">
                          新项目基本信息
                          <span className="ticket-confirm__newproject-name">「{newProjectName}」</span>
                          <span className="ticket-confirm__newproject-tag">全部选填</span>
                        </div>
                        <label className="ticket-confirm__label">项目编号</label>
                        <input
                          data-testid="new-project-code"
                          className="ticket-confirm__input"
                          value={newProjectInfo.code}
                          onChange={(e) => setNewProjectInfo((s) => ({ ...s, code: e.target.value }))}
                          placeholder="选填，如 ERP 项目编号"
                          disabled={ticketConfirm.submitting}
                        />
                        <label className="ticket-confirm__label">客户信息</label>
                        <input
                          data-testid="new-project-customer"
                          className="ticket-confirm__input"
                          value={newProjectInfo.customer}
                          onChange={(e) => setNewProjectInfo((s) => ({ ...s, customer: e.target.value }))}
                          placeholder="选填，客户名称 / 联系人"
                          disabled={ticketConfirm.submitting}
                        />
                        <label className="ticket-confirm__label">项目区域 / 地点</label>
                        <input
                          data-testid="new-project-region"
                          className="ticket-confirm__input"
                          value={newProjectInfo.region}
                          onChange={(e) => setNewProjectInfo((s) => ({ ...s, region: e.target.value }))}
                          placeholder="选填，项目所在城市 / 场地"
                          disabled={ticketConfirm.submitting}
                        />
                      </div>
                    )}
                  </>
                )}
              </div>
            )}
            <div className="ticket-confirm__btns">
              <button
                type="button"
                className="ticket-confirm__btn ticket-confirm__btn--cancel"
                onClick={handleCancelTicketConfirm}
              >取消</button>
              <button
                data-testid="chat-ticket-confirm"
                type="button"
                className="ticket-confirm__btn ticket-confirm__btn--confirm"
                onClick={handleConfirmTicket}
                disabled={ticketConfirm.submitting}
              >{ticketConfirm.submitting ? '提交中…' : '确认提交'}</button>
            </div>
          </div>
        </Popup>

        {/* 重新派单弹窗：对话内工单概览气泡「重新派单」，选倾向处理人 + 备注 */}
        <Popup visible={showRedispatchPopup} onClose={() => setShowRedispatchPopup(false)} placement="bottom" showOverlay>
          <div className="conv-dialog">
            <h4 className="conv-dialog__title">重新派单</h4>
            <p className="conv-dialog__msg">将强制重新智能派单，请选择倾向处理人（意向人不保证100%采纳，仅作为派单加权参考）</p>
            <div style={{ marginBottom: 16 }}>
              <RedispatchCandidateList
                candidates={redispatchCands}
                refDept={redispatchRefDept}
                value={redispatchCand?.engineer_id ?? null}
                onChange={setRedispatchCand}
                loading={redispatchLoading}
              />
            </div>
            <input
              className="conv-dialog__input"
              placeholder="备注（可选）：换人原因或给新处理人的说明"
              value={redispatchRemark}
              onChange={(e) => setRedispatchRemark(e.target.value)}
              maxLength={200}
            />
            <div className="conv-dialog__btns">
              <button type="button" className="ticket-confirm__btn ticket-confirm__btn--cancel" onClick={() => setShowRedispatchPopup(false)}>取消</button>
              <button type="button" className="ticket-confirm__btn ticket-confirm__btn--confirm" disabled={!redispatchCand || redispatching} onClick={handleRedispatchConfirm}>{redispatching ? '提交中…' : '确定重新派单'}</button>
            </div>
          </div>
        </Popup>

        {/* 图片预览：点击用户气泡图片放大查看 + 复制/下载 */}
        <ImageLightbox
          src={previewUrl || ''}
          alt="预览"
          open={!!previewUrl}
          onClose={() => setPreviewUrl(null)}
        />

        {/* 转发图预览：小框居中+图片区可滚动+长按提示。
            必须 createPortal 挂 body——渲染在面板树内会被带 transform 的祖先
            劫持 fixed 定位基准（iOS 微信贴下半屏的根因）；样式 inline 绕开
            旧内核 CSS 兼容与样式缓存 */}
        {forwardImage && createPortal(
          <div
            onClick={() => setForwardImage(null)}
            style={{
              position: 'fixed', top: 0, left: 0, right: 0, bottom: 0, zIndex: 1200,
              background: 'rgba(10, 12, 20, .72)', display: 'flex',
              alignItems: 'center', justifyContent: 'center', padding: 16, boxSizing: 'border-box',
            }}
          >
            {/* 右上角悬浮关闭：不占卡片空间，点遮罩也可关 */}
            <button
              aria-label="关闭"
              onClick={() => setForwardImage(null)}
              style={{
                position: 'absolute', top: 10, right: 12, width: 34, height: 34,
                borderRadius: '50%', border: 'none', cursor: 'pointer',
                background: 'rgba(255,255,255,.14)', color: '#fff', fontSize: 18, lineHeight: 1,
                display: 'flex', alignItems: 'center', justifyContent: 'center',
                WebkitTouchCallout: 'none', userSelect: 'none', WebkitUserSelect: 'none',
              }}
            >
              ✕
            </button>
            <div
              onClick={(e) => e.stopPropagation()}
              style={{
                background: 'var(--card)', borderRadius: 'var(--radius-xl)', maxWidth: 420, width: '100%',
                maxHeight: '80vh', display: 'flex', flexDirection: 'column',
                overflow: 'hidden', boxSizing: 'border-box',
              }}
            >
              <div style={{ flex: 1, minHeight: 0, overflowY: 'auto', padding: 12, WebkitOverflowScrolling: 'touch' }}>
                <img src={forwardImage} alt="转发图" style={{ width: '100%', display: 'block', borderRadius: 'var(--radius-sm)' }} />
              </div>
              {/* 提示放底部（微信式）：长按动作发生在图上，视线看完图自然下落；0909 的
                  「下载图片」按钮删除——微信里长按即可保存/转发，按钮冗余 */}
              <div
                onContextMenu={(e) => e.preventDefault()}
                style={{
                  padding: '10px 14px 12px', fontSize: '12.5px', color: 'var(--muted-foreground)', textAlign: 'center', flexShrink: 0,
                  // 禁长按弹原生菜单（只设在文本上，不设在容器——安卓长按图片的
                  // 保存/转发菜单走 contextmenu，容器级拦截会杀掉它）
                  WebkitTouchCallout: 'none', userSelect: 'none', WebkitUserSelect: 'none',
                }}
              >
                长按图片可直接发送给朋友，或保存图片
              </div>
            </div>
          </div>,
          document.body,
        )}

        {/* 选择文字全文视图（0922 恢复，仅 iOS 出入口）：长按拖蓝出系统选择菜单，
            复制的是选中的那部分；挂 body 不受消息区禁选规则影响 */}
        {textViewMsgId && (() => {
          const m = messages.find((x) => x.id === textViewMsgId);
          if (!m) return null;
          return createPortal(
            <div
              onClick={() => setTextViewMsgId(null)}
              style={{
                position: 'fixed', top: 0, left: 0, right: 0, bottom: 0, zIndex: 1200,
                background: 'rgba(10, 12, 20, .72)', display: 'flex',
                alignItems: 'center', justifyContent: 'center', padding: 16, boxSizing: 'border-box',
              }}
            >
              <button
                aria-label="关闭"
                onClick={() => setTextViewMsgId(null)}
                style={{
                  position: 'absolute', top: 10, right: 12, width: 34, height: 34,
                  borderRadius: '50%', border: 'none', cursor: 'pointer',
                  background: 'rgba(255,255,255,.14)', color: '#fff', fontSize: 18, lineHeight: 1,
                  display: 'flex', alignItems: 'center', justifyContent: 'center',
                  WebkitTouchCallout: 'none', userSelect: 'none', WebkitUserSelect: 'none',
                }}
              >
                ✕
              </button>
              <div
                onClick={(e) => e.stopPropagation()}
                style={{
                  background: 'var(--card)', borderRadius: 'var(--radius-xl)', maxWidth: 420, width: '100%',
                  maxHeight: '80vh', display: 'flex', flexDirection: 'column',
                  overflow: 'hidden', boxSizing: 'border-box',
                }}
              >
                <div
                  style={{
                    flex: 1, minHeight: 0, overflowY: 'auto', padding: 16, WebkitOverflowScrolling: 'touch',
                    userSelect: 'text', WebkitUserSelect: 'text', WebkitTouchCallout: 'default',
                  }}
                >
                  <MarkdownRenderer content={m.content} compact={compact} breaks={m.role === 'user'} />
                </div>
                <div
                  style={{
                    padding: '10px 14px 12px', fontSize: '12.5px', color: 'var(--muted-foreground)', textAlign: 'center', flexShrink: 0,
                    WebkitTouchCallout: 'none', userSelect: 'none', WebkitUserSelect: 'none',
                  }}
                >
                  长按文字拖动选区，即可复制选中部分
                </div>
              </div>
            </div>,
            document.body,
          );
        })()}

      </div>
      </div>

      {/* 右屏需求文档视图：仅 knowledge 模式 + 已有 docId 时渲染（AC-1：无 docId 不占位） */}
      {isKbSplit && (
        <>
        {!isKbVisible && (
          <button type="button" className="kb-doc-panel__reopen-btn" onClick={() => setKnowledgeDocCollapsed(false)}>
            展开需求文档
          </button>
        )}
        <div className={isKbVisible ? '' : 'kb-doc-panel--collapsed'}>
        {isKbVisible && <div className="kb-doc-panel__resize-handle" onPointerDown={startDocResize} role="separator" aria-label="调整文档区域宽度" />}
        <KnowledgeDocPanel
          ref={knowledgeDocPanelRef}
          docId={knowledgeDocId}
          title={knowledgeDocTitle}
          refreshKey={knowledgeDocRefreshKey}
          onCollapse={() => setKnowledgeDocCollapsed(true)}
        />
        </div>
        </>
      )}
    </div>
  );
}
