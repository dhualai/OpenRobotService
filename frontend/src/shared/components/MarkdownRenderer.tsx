/**
 * MarkdownRenderer —— AI 流式返回内容的 Markdown 解析 + 媒体渲染组件
 *
 * 功能：
 *  - GitHub Flavored Markdown（表格/任务列表/删除线/链接/代码块）
 *  - 图片 URL 自动识别渲染（支持后端 API 鉴权图片、外部图片直链）
 *  - 视频 URL 自动识别渲染
 *  - XSS 防护（react-markdown 输出 React 元素，天然防 XSS）
 *  - 多层安全兜底（Error Boundary + 简易 Markdown 渲染）
 *
 * 注意：不使用 DOMPurify 清洗 markdown 源码 —— react-markdown 输出的是
 * React 虚拟 DOM（非 raw HTML），不存在 XSS 注入路径。
 */
import { Component, useMemo, useState, useCallback, useEffect, useRef, createContext, useContext } from 'react';
import ReactMarkdown from 'react-markdown';
import remarkGfm from 'remark-gfm';
import remarkBreaks from 'remark-breaks';
import remarkMath from 'remark-math';
import rehypeKatex from 'rehype-katex';
import 'katex/dist/katex.min.css';
import { Link } from 'react-router-dom';
import { appUrlTransform } from '@/shared/utils/markdown';
import { encodePathSegment } from '@/shared/utils/attachmentPreview';
import { WECHAT_EMOJI_URL_SET } from '@/shared/emoji/wechat';
import { useAuthStore } from '@/stores/auth';
import { ENV_PREFIX, RAW_BASE } from '@/config/api';
import API_CONFIG from '@/config/api';
import ImageLightbox from '@/shared/components/ImageLightbox';
import { loadAuthImage, getAuthImgCache, setAuthImgCache } from '@/shared/utils/authImageFetch';

// ---------------------------------------------------------------------------
// 媒体 URL 检测正则
// ---------------------------------------------------------------------------

/** 已知图片扩展名 */
const IMAGE_EXT_RE = /\.(png|jpe?g|gif|webp|svg|bmp|ico)(\?.*)?$/i;
/** 视频扩展名 */
const VIDEO_EXT_RE = /\.(mp4|webm|ogg|mov|avi|mkv|flv|wmv)(\?.*)?$/i;
const LEARNING_MEDIA_RE = /\/learning\/articles\/[^/]+\/media\/([^/?#]+)\/content(?:[?#]|$)/i;

function getLearningMediaKind(url: string): 'image' | 'video' | null {
  const mediaId = url.match(LEARNING_MEDIA_RE)?.[1] || '';
  if (/\.(png|jpe?g|gif|webp)$/i.test(mediaId)) return 'image';
  if (/\.(mp4|webm|ogg|mov|avi|mkv|flv|wmv)$/i.test(mediaId)) return 'video';
  return null;
}
/** 已知图片 MIME-type Content-Type 前缀 */
const IMAGE_MIME_RE = /^image\//;
/** 已知视频 MIME-type Content-Type 前缀 */
const VIDEO_MIME_RE = /^video\//;

// ---------------------------------------------------------------------------
// 占位图重写：国内不可达的占位图服务 → 本地 SVG（data URI）
// ---------------------------------------------------------------------------
// AI 回复里的占位图（via.placeholder.com 等）在国内基本打不开，且这类 URL 是
// LLM 即时生成的、不可预测，无法在后端/模板里预先替换。这里在渲染前把已知的
// 占位图域名重写为等价的本地 SVG，无网络依赖、必定可见，并保留尺寸与文字。

/** 已知国内不可达的占位图服务域名 */
const PLACEHOLDER_HOST_RE = /\/\/(?:via\.placeholder\.com|placehold\.(?:it|co)|dummyimage\.com)\//i;

function escapeXml(s: string): string {
  return s.replace(/[<>&'"]/g, (c) =>
    c === '<' ? '&lt;' : c === '>' ? '&gt;' : c === '&' ? '&amp;' : c === "'" ? '&apos;' : '&quot;',
  );
}

/** 生成内联 SVG 占位图的 data URI（base64，规避 markdown destination 对 `)` 的截断） */
function svgPlaceholderDataUri(w: number, h: number, text: string): string {
  const fontSize = Math.max(12, Math.round(Math.min(w, h) / 8));
  const svg =
    `<svg xmlns="http://www.w3.org/2000/svg" width="${w}" height="${h}" viewBox="0 0 ${w} ${h}">` +
    `<rect width="${w}" height="${h}" fill="#eef1f5"/>` +
    `<rect x="0.5" y="0.5" width="${w - 1}" height="${h - 1}" fill="none" stroke="#c9ced6"/>` +
    `<text x="50%" y="50%" font-family="-apple-system,'PingFang SC','Microsoft YaHei',sans-serif" font-size="${fontSize}" fill="#7a8294" text-anchor="middle" dominant-baseline="middle">${escapeXml(text)}</text>` +
    `</svg>`;
  // TextEncoder → btoa，对中文安全（btoa 直接处理 UTF-8 字符串会抛错）
  const bytes = new TextEncoder().encode(svg);
  let binary = '';
  for (let i = 0; i < bytes.length; i++) binary += String.fromCharCode(bytes[i]);
  return `data:image/svg+xml;base64,${btoa(binary)}`;
}

/** 把已知的国内不可达占位图 URL 重写为本地 SVG data URI；其余 URL 原样返回 */
function rewritePlaceholder(src: string): string {
  if (!src || !PLACEHOLDER_HOST_RE.test(src)) return src;
  const sizeMatch = src.match(/\/(\d+)(?:x(\d+))?/);
  const w = sizeMatch ? Math.min(parseInt(sizeMatch[1], 10) || 320, 1600) : 320;
  const h = sizeMatch && sizeMatch[2] ? Math.min(parseInt(sizeMatch[2], 10) || w, 1600) : w;
  const textMatch = src.match(/[?&]text=([^&]+)/i);
  let text = '示意图';
  if (textMatch) {
    try {
      text = decodeURIComponent(textMatch[1]).replace(/\+/g, ' ');
    } catch {
      text = textMatch[1].replace(/\+/g, ' ');
    }
  }
  return svgPlaceholderDataUri(w, h, text);
}

// 内联 base64 图片大小上限：超过则降级为占位，避免浏览器同步解码超大图阻塞主线程
const MAX_INLINE_B64 = 500 * 1024;

// ---------------------------------------------------------------------------
// 预处理：@# 跨工单引用 → 可点击链接
// ---------------------------------------------------------------------------
// 讨论区/回复里出现的 "@#44123" 是"引用另一个工单"的语法，
// 渲染时转成可点击链接，点击跳转到对应工单详情页（Q4-A 跳转入口）。
// 保护范围：已被 markdown 链接语法包裹的 "@#xxx"（如 [x](...)）不重复转换。
const TICKET_REF_RE = /@#(\d{1,8})/g;

/** 把 "@#编号" 转换为指向工单详情页的 markdown 链接 */
function preprocessTicketRef(text: string): string {
  if (!text) return text;
  return text.replace(TICKET_REF_RE, (_full, id) => `[@#${id}](/tasks/${id})`);
}

/** #clipboard(207行) → 可点击芯片链接，点击由 ClipboardRefContext 打开附件正文 */
const CLIPBOARD_TOKEN_RE = /#clipboard\(([^)]+)\)/g;

export const ClipboardRefContext = createContext<((filename: string) => void) | null>(null);

function preprocessClipboardRef(text: string): string {
  if (!text) return text;
  return text.replace(CLIPBOARD_TOKEN_RE, (full, core, offset, src) => {
    if (offset > 0 && src[offset - 1] === '[') return full;
    const file = encodePathSegment(`clipboard(${core}).txt`);
    // 尖括号保护目标：避免 markdown 在未编码的 ) 处截断链接。
    return `[${full}](<clipboard:${file}>)`;
  });
}

/**
 * 提取 text 中所有 @#工单号 的 id（去重、保序）。
 * 用于渲染评论时按需拉取对应工单标题，把 "@#编号" 显示成工单标题。
 */
function extractTicketRefIds(text: string): number[] {
  const ids: number[] = [];
  const seen = new Set<number>();
  const re = /@#(\d{1,8})/g;
  let m: RegExpExecArray | null;
  while ((m = re.exec(text || '')) !== null) {
    const id = Number(m[1]);
    if (!seen.has(id)) { seen.add(id); ids.push(id); }
  }
  return ids;
}

// 模块级缓存：工单 id → 标题。跨组件/评论复用，同一工单只请求一次。
// 值为空串表示「已确认无标题」（工单已删 / 无权限），避免反复请求。
const ticketTitleCache = new Map<number, string>();

/**
 * 把 @#工单号 解析为「编号 → 标题」映射（仅当 content 含 @# 引用时才会发请求）。
 * 评论里存的 "@#320" 是纯文本引用，发送后渲染需显示对应工单标题，故按需向后端
 * GET /api/tasks/{id} 拉取。带模块级缓存去重；无 @# 引用时零请求、零副作用。
 *
 * @param content 原始 markdown 文本（streaming 期间传空串，定稿后才解析）
 */
function useTicketRefTitles(content: string): Map<number, string> {
  const ids = useMemo(() => extractTicketRefIds(content), [content]);
  const idKey = ids.join(',');
  const [titles, setTitles] = useState<Map<number, string>>(() => {
    const m = new Map<number, string>();
    for (const id of ids) {
      const t = ticketTitleCache.get(id);
      if (t) m.set(id, t);
    }
    return m;
  });

  useEffect(() => {
    // 全部命中缓存：把已在缓存但 state 里还没有的标题补进来
    if (ids.every((id) => ticketTitleCache.has(id))) {
      setTitles((prev) => {
        let changed = false;
        const next = new Map(prev);
        for (const id of ids) {
          const t = ticketTitleCache.get(id);
          if (t && !next.has(id)) { next.set(id, t); changed = true; }
        }
        return changed ? next : prev;
      });
      return;
    }

    const missing = ids.filter((id) => !ticketTitleCache.has(id));
    let cancelled = false;
    (async () => {
      const { createRequest } = await import('@/api/client');
      const request = createRequest(API_CONFIG.TASKS.BASE_URL, '工单服务');
      const results = await Promise.all(
        missing.map(async (id): Promise<{ id: number; title: string }> => {
          try {
            const res = await request<{ title?: string }>(`/${id}`, { skipCache: true });
            return { id, title: (res && res.title) || '' };
          } catch {
            return { id, title: '' };
          }
        }),
      );
      if (cancelled) return;
      setTitles((prev) => {
        const next = new Map(prev);
        let changed = false;
        for (const r of results) {
          if (r.title) { next.set(r.id, r.title); ticketTitleCache.set(r.id, r.title); changed = true; }
        }
        // 未命中（已删/无权限）也写入缓存空串，避免下次重复请求
        for (const id of missing) {
          if (!ticketTitleCache.has(id)) ticketTitleCache.set(id, '');
        }
        return changed ? next : prev;
      });
    })();
    return () => { cancelled = true; };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [idKey]);

  return titles;
}

// ---------------------------------------------------------------------------
// 内部 SPA 路由链接识别（@# 工单引用等）
// ---------------------------------------------------------------------------
// 生产部署下前端挂载在带前缀 base（/p/app、/t/app）下，React Router 以
// RAW_BASE 作为 basename。若 '@#44123' 这类引用渲染成普通 <a href="/tasks/44123">，
// 点击会整页刷新到不带 base 前缀的裸路径 /tasks/44123，nginx 匹配不到前缀 location
// 而落到兜底 return 404（表现为 nginx 404 错误页）。
//
// 修复：识别这类内部路由路径，改用 React Router <Link> 渲染 —— 它会经 basename
// 自动拼接 /p/app|/t/app 前缀，并走 SPA 前端路由（不整页刷新）。
// 仅命中前端 SPA 路由前缀，避免误伤 /api/*、媒体、外部链接等。
const SPA_ROUTE_RE = /^\/(?:tasks\/|call\/|admin\/|login|no-permission|module-tree|download)/;

/** 判断某链接 href 是否为本站内部 SPA 路由路径（不含 base 前缀的 /tasks/… 等） */
function isSpaRoutePath(url: string): boolean {
  if (!url || !url.startsWith('/')) return false;
  const withBase = RAW_BASE && RAW_BASE !== '/' && url.startsWith(RAW_BASE);
  return SPA_ROUTE_RE.test(url) || Boolean(withBase);
}

/** 剥离已带的 base 前缀，得到 React Router <Link> 所需的裸路由路径（/tasks/…） */
function stripBase(url: string): string {
  if (RAW_BASE && RAW_BASE !== '/' && url.startsWith(RAW_BASE)) {
    return url.slice(RAW_BASE.length - 1); // 保留前导 '/'
  }
  return url;
}

// ---------------------------------------------------------------------------
// 预处理：将原始媒体 URL 转为 Markdown 图片/视频语法
// ---------------------------------------------------------------------------

/**
 * 检测文本中的原始 URL（不在 markdown 语法内的），将其转为 markdown 格式：
 *   - 图片 URL → ![image](url)
 *   - 视频 URL → ![▶ Video](url)
 *
 * 保护范围：
 *   - 已有的 ![alt](url) 图片语法
 *   - 已有的 [text](url) 链接语法
 *   - 已有的 HTML <img>/<video> 标签
 */
function preprocessMediaUrls(text: string): string {
  let processed = text;

  // ---- 步骤 1：将原始 HTML <img> / <video> 转为 markdown 语法 ----
  // react-markdown 默认不渲染 raw HTML（安全性），所以提前转换
  processed = processed.replace(
    /<img\b[^>]*?\bsrc\s*=\s*["']([^"']+)["'][^>]*\/?>/gi,
    (_full, srcUrl) => {
      if (VIDEO_EXT_RE.test(srcUrl)) return `![▶ Video](${srcUrl})`;
      return `![image](${srcUrl})`;
    }
  );
  processed = processed.replace(
    /<video\b[^>]*?\bsrc\s*=\s*["']([^"']+)["'][^>]*>[\s\S]*?<\/video>/gi,
    (_full, srcUrl) => `![▶ Video](${srcUrl})`
  );

  // ---- 步骤 2：收集受保护的区间（已在 markdown 语法内的 URL） ----
  const protectedRanges: Array<[number, number]> = [];

  // 保护 ![alt](url) 和 [text](url) 语法
  for (const m of processed.matchAll(/(!?)\[([^\]]*)\]\(([^)]+)\)/g)) {
    protectedRanges.push([m.index!, m.index! + m[0].length]);
  }

  const isProtected = (idx: number): boolean =>
    protectedRanges.some(([s, e]) => idx >= s && idx < e);

  // ---- 步骤 3：将裸露的媒体 URL 转为 markdown 语法 ----
  const RAW_URL_RE = /(?<![("'=])(https?:\/\/[^\s<>"')\]]+)/gi;

  const lines = processed.split('\n');
  const result = lines.map((line) => {
    return line.replace(RAW_URL_RE, (url, _groups, offset) => {
      if (isProtected(offset)) return url;

      // 去掉尾部标点和括号
      const cleaned = url.replace(/[,;.!?，。！？；、)\]]+$/, '');

      if (VIDEO_EXT_RE.test(cleaned)) {
        return `![▶ Video](${cleaned})`;
      }
      if (IMAGE_EXT_RE.test(cleaned)) {
        return `![image](${cleaned})`;
      }
      // 无扩展名的 URL 也可能是图片/视频（如 CDN 签名链接），保持原样
      return url;
    });
  });

  return result.join('\n');
}

// ---------------------------------------------------------------------------
// 安全网：剥离后端可能泄漏的 ``` 标记
// ---------------------------------------------------------------------------

function stripCodeFences(text: string): string {
  let t = text.trim();
  t = t.replace(/^```\w*\s*\n?/, '');
  t = t.replace(/\n?```\s*$/, '');
  return t;
}

// ---------------------------------------------------------------------------
// 简易 markdown→HTML（纯字符串替换，不依赖任何库）
// 作为 react-markdown 完全崩溃时的终极兜底
// ---------------------------------------------------------------------------

function simpleMarkdownToHtml(text: string): string {
  let html = text
    // 标题
    .replace(/^#### (.+)$/gm, '<h4>$1</h4>')
    .replace(/^### (.+)$/gm, '<h3>$1</h3>')
    .replace(/^## (.+)$/gm, '<h2>$1</h2>')
    .replace(/^# (.+)$/gm, '<h1>$1</h1>')
    // 粗体+斜体
    .replace(/\*\*\*(.+?)\*\*\*/g, '<strong><em>$1</em></strong>')
    // 粗体
    .replace(/\*\*(.+?)\*\*/g, '<strong>$1</strong>')
    // 斜体
    .replace(/\*(.+?)\*/g, '<em>$1</em>')
    // 行内代码
    .replace(/`([^`]+)`/g, '<code>$1</code>')
    // 无序列表项
    .replace(/^- (.+)$/gm, '<li>$1</li>')
    .replace(/^\* (.+)$/gm, '<li>$1</li>')
    // 有序列表项
    .replace(/^\d+\. (.+)$/gm, '<li>$1</li>')
    // 水平线
    .replace(/^---+$/gm, '<hr>')
    // 引用
    .replace(/^&gt; (.+)$/gm, '<blockquote>$1</blockquote>')
    // 段落：连续非空行 → <p>
    .replace(/\n\n/g, '</p><p>');

  // 包裹连续 li → ul
  html = html.replace(/(<li>.*?<\/li>)\s*(?=<li>|$)/gs, (match) => {
    return `<ul>${match}</ul>`;
  });

  // 包裹首尾
  html = `<p>${html}</p>`;

  // 清理嵌套异常
  html = html.replace(/<p><\/p>/g, '');
  html = html.replace(/<p>(\s*<h[1-4])/g, '$1');
  html = html.replace(/(<\/h[1-4]>)\s*<\/p>/g, '$1');
  html = html.replace(/<p>(\s*<ul)/g, '$1');
  html = html.replace(/(<\/ul>)\s*<\/p>/g, '$1');

  return html;
}

// ---------------------------------------------------------------------------
// 鉴权图片组件 —— 智能处理多种 URL 类型
// ---------------------------------------------------------------------------

interface AuthImageProps {
  src?: string;
  alt?: string;
}

/**
 * 从 alt 文本中提取可选的尺寸语法：
 *   ![架构图|50%](url) → { alt: '架构图', width: '50%' }
 *   ![截图|300](url)  → { alt: '截图', width: '300px' }  (纯数字默认 px)
 *   ![截图|300px](url)→ { alt: '截图', width: '300px' }
 *   ![普通图](url)    → { alt: '普通图', width: undefined }
 *
 * 不匹配时原样返回 alt，现有 Markdown 不受影响。
 */
function parseAltSize(alt: string): { alt: string; width?: string } {
  if (!alt) return { alt: '' };
  const m = alt.match(/^(.*?)\|\s*(\d+(?:px|%)?)\s*$/);
  if (!m) return { alt };
  const raw = m[2];
  // 纯数字 → 默认 px；带单位 → 原样
  const width = /^\d+$/.test(raw) ? `${raw}px` : raw;
  return { alt: m[1], width };
}

/** AuthImage 的缓存条目：status 为最终/进行中状态。 */
type AuthCacheEntry =
  | { status: 'direct' | 'error' }
  | { status: 'loaded'; blobUrl: string };

/**
 * 鉴权图片组件：
 *   - 外部绝对 URL（非同源）→ 直接 <img> 加载
 *   - 同源直链 URL → 直接 <img> 加载（cookie 自动携带）
 *   - 相对路径 / /api/ 前缀 → fetch + Bearer Token 鉴权后转 blob URL
 *   - 加载失败 → 显示连接 + 点击新窗口打开
 * 加载结果走共享缓存（authImageFetch），流式 remount 复用不闪烁。
 */
function AuthImage({ src, alt = '' }: AuthImageProps) {
  const [imgState, setImgState] = useState<{
    status: 'idle' | 'loading' | 'loaded' | 'direct' | 'error';
    blobUrl?: string;
  }>({ status: 'idle' });
  const [previewOpen, setPreviewOpen] = useState(false);
  const blobUrlRef = useRef<string | null>(null);

  // 从 alt 中提取可选尺寸语法（如 `![图|50%](url)` → width=50%）
  const { alt: cleanAlt, width: imgWidth } = parseAltSize(alt);
  // 统一的 img 样式：有尺寸语法时用其作 max-width；无则保持 100%（原行为）
  const imgStyle: React.CSSProperties = {
    maxWidth: imgWidth || '100%',
    borderRadius: 8,
    margin: '8px 0',
    display: 'block',
  };

  // 同步解析 URL 类型
  const urlInfo = useMemo(() => {
    if (!src) return { type: 'empty' as const, url: '' };
    const isAbsolute = /^https?:\/\//i.test(src);
    const isData = /^data:/i.test(src);
    const isSameOrigin = isAbsolute && src.startsWith(window.location.origin);
    // data: 内联资源（如 base64 图片）不走鉴权 fetch，直接交给 <img> 解码渲染；
    // 旧逻辑会把它误判成相对路径 → fetch('/data:image/...') 15s 超时，既发无效请求又长期 loading。
    const isRelative = !isAbsolute && !isData;
    const needsAuth = isRelative || isSameOrigin;
    const fullUrl = isData
      ? src
      : isAbsolute
        ? src
        : src.startsWith('/api/')
          ? `${ENV_PREFIX}${src}`
          : src.startsWith('/')
            ? src
            : `/${src}`;
    return { type: needsAuth ? 'auth' as const : 'direct' as const, url: src, fullUrl };
  }, [src]);

  // 触发加载：优先从模块级缓存立即恢复（remount 不闪烁），未命中才走鉴权加载
  useEffect(() => {
    setImgState({ status: 'idle' });
    // 不复用共享 blob：blobUrlRef 若指向缓存 blob，此处 revoke 会让仍在展示的同 URL 图片失效闪断，
    // 故只清空引用，由缓存层统一持有。
    blobUrlRef.current = null;

    if (!src || urlInfo.type === 'empty') return;

    // 直接渲染类型（绝对外链/同源/无 token）→ 不用 fetch，缓存为 direct
    if (urlInfo.type === 'direct') {
      if (getAuthImgCache(urlInfo.fullUrl)?.status === 'direct') {
        setImgState({ status: 'direct' });
      } else {
        setAuthImgCache(urlInfo.fullUrl, { status: 'direct' });
        setImgState({ status: 'direct' });
      }
      return;
    }

    // 需要鉴权：同步查缓存，命中立即恢复（拿缓存 blobUrl 也即时更新 blobUrlRef）
    const cached = getAuthImgCache(urlInfo.fullUrl);
    if (cached?.status === 'loaded') {
      blobUrlRef.current = cached.blobUrl;
      setImgState({ status: 'loaded', blobUrl: cached.blobUrl });
      return;
    }
    if (cached?.status === 'direct' || cached?.status === 'error') {
      setImgState({ status: cached.status });
      return;
    }

    // 未命中 → 走异步鉴权加载（带并发去重）
    setImgState({ status: 'loading' });
    let cancelled = false;
    loadAuthImage(urlInfo.fullUrl).then((entry) => {
      if (cancelled) return;
      if (entry.status === 'loaded') {
        blobUrlRef.current = entry.blobUrl;
        setImgState({ status: 'loaded', blobUrl: entry.blobUrl });
      } else {
        setImgState({ status: entry.status === 'error' ? 'error' : 'direct' });
      }
    });

    return () => {
      cancelled = true;
    };
  }, [src, urlInfo.type, urlInfo.fullUrl]);

  // 卸载清理：blob URL 由模块级缓存统一持有（跨实例共享），此处在卸载时 revoke 会
  // 让仍在展示的同 URL 图片（缓存复用）失效闪断，故不再 revoke，仅清空本次引用。
  useEffect(() => {
    return () => {
      blobUrlRef.current = null;
    };
  }, []);

  const handleImgError = useCallback(() => {
    setImgState({ status: 'error' });
  }, []);

  // ---- 渲染 ----
  // 预览地址：有 blob（走 Bearer 鉴权拉回来的附件图）就用 blob——`/api/tasks/attachments/download`
  // 这类接口不带 Authorization 直接 401，灯箱里会显示「图片加载失败」（1202 实锤：待补充审核页点图）。
  // 没 blob（公开静态资源 / direct 路径，如 /api/ai/media/* 无鉴权）才用真实 URL：
  // 微信内置浏览器长按「保存图片」会对 URL 二次下载，blob: 无法解析，公开图仍保留保存能力。
  const previewSrc = imgState.blobUrl || urlInfo.fullUrl || '';
  const openPreview = () => setPreviewOpen(true);

  if (!src || urlInfo.type === 'empty') {
    return null;
  }

  if (imgState.status === 'idle') {
    if (urlInfo.type === 'direct') {
      // 超大内联 base64 图片（>500KB）直接解码会阻塞主线程，降级为占位提示
      if (urlInfo.url.startsWith('data:') && urlInfo.url.length > MAX_INLINE_B64) {
        return (
          <span className="md-media-fallback">图片数据过大（{(urlInfo.url.length / 1024).toFixed(0)}KB），已省略内联显示</span>
        );
      }
      return (
        <>
          <img
            src={urlInfo.url}
            alt={cleanAlt}
            className="md-image md-image--clickable"
            loading="eager"
            onClick={openPreview}
            onError={handleImgError}
            style={imgStyle}
          />
          <ImageLightbox src={previewSrc} alt={cleanAlt} open={previewOpen} onClose={() => setPreviewOpen(false)} />
        </>
      );
    }
    return (
      <span className="md-media-loading">
        正在加载…
      </span>
    );
  }

  if (imgState.status === 'error') {
    return (
      <span className="md-media-fallback">
        <a href={urlInfo.url} target="_blank" rel="noopener noreferrer">{cleanAlt || '查看图片'}</a>
      </span>
    );
  }

  if (imgState.status === 'loading') {
    return (
      <span className="md-media-loading">
        正在加载图片…
      </span>
    );
  }

  const finalSrc = imgState.blobUrl || urlInfo.fullUrl;

  return (
    <>
      <img
        src={finalSrc}
        alt={cleanAlt}
        className="md-image md-image--clickable"
        loading="eager"
        onClick={openPreview}
        onError={handleImgError}
        style={imgStyle}
      />
      <ImageLightbox src={previewSrc} alt={cleanAlt} open={previewOpen} onClose={() => setPreviewOpen(false)} />
    </>
  );
}

// ---------------------------------------------------------------------------
// Error Boundary —— 组件树异常时降级为简易 HTML 渲染
// ---------------------------------------------------------------------------

class MdErrorBoundary extends Component<
  { children: React.ReactNode; fallbackText: string },
  { hasError: boolean }
> {
  constructor(props: { children: React.ReactNode; fallbackText: string }) {
    super(props);
    this.state = { hasError: false };
  }

  static getDerivedStateFromError() {
    return { hasError: true };
  }

  componentDidCatch(error: Error) {
    console.error('[MarkdownRenderer Error Boundary]', error.message);
  }

  render() {
    if (this.state.hasError) {
      const fallbackHtml = simpleMarkdownToHtml(stripCodeFences(this.props.fallbackText));
      return (
        <div
          className="markdown-body"
          dangerouslySetInnerHTML={{ __html: fallbackHtml }}
        />
      );
    }
    return this.props.children;
  }
}

// ---------------------------------------------------------------------------
// 消息渲染器组件
// ---------------------------------------------------------------------------

interface MarkdownRendererProps {
  content: string;
  /** 是否处于紧凑模式（系统任务场景），影响字号等 */
  compact?: boolean;
  /**
   * 是否处于流式生成中：true 时「不渲染真实图片/视频」，以稳定占位代替。
   * 原因：流式 content 每帧增长，react-markdown 用 passKeys(true) 按位置生成 key，
   * 图片前的文字/格式变化会让图片节点 remount → 重新加载 → 图片反复闪烁。
   * 流式期间用占位占住排版，定稿（streaming=false）后才一次性精确加载真实媒体，彻底防闪。
   */
  streaming?: boolean;
  /**
   * 是否按「回车即换行」渲染：单个换行符输出 <br>（标准 CommonMark 里单换行
   * 是软换行→空格，普通用户写的多行文字预览会被并成一段）。仅对「人手写/粘贴
   * 的文字」开启：聊天的用户气泡、问题文档编辑器与展示态；AI 回复保持标准
   * Markdown 口径不传。
   */
  breaks?: boolean;
}

/** 判断 alt 文本是否标记为视频 */
function isVideoAlt(alt: string): boolean {
  return /^▶\s*(Video|视频)/i.test(alt);
}

/**
 * 流式期间对「未闭合的半截媒体语法」进行中和，避免它们以原始文本闪现：
 *   - 只处理「成形的图片 markdown 保留给 img component 走占位块」，
 *   - 这里仅中和「半截」的 `![`（如 `![架构图](htt`，URL 还没敲完 → react-markdown
 *     不识别为 img，会当普通文本把 `![架构图](htt...` 原样显示，很丑），替换为占位文本。
 * 成形的 `![alt](url)` 不影响（进入 ReactMarkdown → img → streaming 占位块）。
 */
const MASK_MEDIA_PLACEHOLDER = '⏳ 图片加载中…';
function maskMediaForStreaming(text: string): string {
  if (!text) return text;
  // 未闭合的半截 ![（有 `![` 但行尾仍无闭合 ））：中和为占位，避免原样丑字闪现
  return text.replace(/!\[[^\]]*\]\([^)\n]*$/g, MASK_MEDIA_PLACEHOLDER);
}

/**
 * MarkdownRenderer
 *
 * 处理管线：
 *   1. stripCodeFences —— 剥离可能泄漏的 ``` 包裹
 *   2. preprocessMediaUrls —— 原始媒体 URL 转 markdown 图片/视频语法（streaming 时跳过，避免流式渲染真实媒体）
 *   3. maskMediaForStreaming —— streaming 时把图片 markdown 替换为稳定占位
 *   4. react-markdown —— 将 markdown 解析为 React 虚拟 DOM
 *   5. 自定义 components —— img/a/pre/code/table/p 使用定制渲染
 *   6. Error Boundary —— 异常时降级为简易 HTML 渲染，不白屏
 *
 * 不做 DOMPurify 预清洗：
 *   react-markdown 输出 React.createElement() 调用，不是 innerHTML，
 *   天然不存在 XSS 注入路径，DOMPurify 反而会破坏 markdown 结构。
 */
export default function MarkdownRenderer({ content, compact = false, streaming = false, breaks = false }: MarkdownRendererProps) {
  // @# 工单引用标题解析（streaming 期间不请求，定稿后才渲染标题）
  const titleById = useTicketRefTitles(streaming ? '' : content);

  // 剥离 ``` → @# 工单引用链接 → 媒体预处理
  const processedContent = useMemo(() => {
    const stripped = stripCodeFences(content);
    // remark-math uses $ delimiters. Normalize the TeX delimiters also emitted by
    // doc-service so both Markdown conventions render through the same KaTeX path.
    const normalizedMath = stripped
      .replace(/\\\[([\s\S]*?)\\\]/g, (_m, body) => `$$\n${body}\n$$`)
      .replace(/\\\(([^\n]*?)\\\)/g, (_m, body) => `$${body}$`);
    // 流式期间不识别/不渲染真实媒体；定稿后才走完整媒体管线
    if (streaming) {
      return maskMediaForStreaming(preprocessClipboardRef(preprocessTicketRef(normalizedMath)));
    }
    return preprocessMediaUrls(preprocessClipboardRef(preprocessTicketRef(normalizedMath)));
  }, [content, streaming]);

  // ⚠️ 稳定性关键——流式带图回复「一闪一闪」的根因修复：
  // react-markdown 每次渲染都全量重建元素树，React 按「组件函数引用」协调类型。
  // 若 components 内联新建（六个函数每帧都是新 identity），React 判定为不同类型 →
  // 整棵 markdown DOM（含 <img>）被卸载重挂 → 流式期间（content 每 80~90ms 更新一帧）
  // 图片被浏览器反复重新加载/解码，页面持续闪烁。
  // 故按 [titleById, streaming] 记忆化：titleById 为 hook state（引用稳定），
  // streaming 单条流内不变 → 流式期间 components 身份稳定，DOM 跨帧复用不重载。
  // openClipboard 不放进依赖：DiscussionPanel 的 Provider 传的是内联 lambda（每帧新引用），
  // 改由 a 组件内部 useContext 直接获取。
  const components = useMemo(() => ({
    // ---- 图片 / 视频渲染 ----
    // eslint-disable-next-line @typescript-eslint/no-explicit-any
    img({ src, alt, ...props }: any) {
      const altText: string = alt || '';
      const srcUrl: string = src || '';

      // 微信经典表情：静态打包资源直渲（不走 AuthImage 鉴权 fetch / 灯箱预览），
      // 行内小图展示，尺寸/对齐由 .md-emoji 样式控制。
      if (WECHAT_EMOJI_URL_SET.has(srcUrl)) {
        return <img src={srcUrl} alt={altText} className="md-emoji" draggable={false} />;
      }

      if (isVideoAlt(altText)) {
        return (
          <span className="md-media-wrap" style={{ display: 'block', margin: '8px 0' }}>
            <video
              src={srcUrl}
              controls
              preload="metadata"
              style={{ maxWidth: '100%', borderRadius: 8, background: '#000' }}
            >
              您的浏览器不支持视频播放。
            </video>
          </span>
        );
      }

      // 流式期间：不渲染真实图片，用稳定的块级占位占住图片位置（不混进行内文字流），
      // 回答定稿（streaming=false）后才渲染真实 <img>。占位块无异步副作用，
      // 即使流式 remount 也不闪烁。
      if (streaming) {
        return <span className="md-media-loading">⏳ 图片加载中…</span>;
      }

      // key 按 src 稳定：流式期间整段 markdown 每帧重解析重建，若无稳定 key，
      // 图片前内容变化（如未闭合加粗/新增段落）会导致图片节点位置/父节点变化，
      // React 判定为新节点 → AuthImage remount → 重置 imgState 重新 fetch → 图片闪烁。
      // 以 src 作 key 让同 URL 图片跨帧复用同实例，保留加载状态不重置。
      return <AuthImage key={srcUrl} src={srcUrl} alt={altText} />;
    },

    // ---- 链接：外部链接新窗口打开 + 媒体链接自动渲染 ----
    // 命名函数表达式（大写开头）：函数体内使用 useContext，需满足 rules-of-hooks 的组件命名要求
    // eslint-disable-next-line @typescript-eslint/no-explicit-any
    a: function MdLink({ href, children, ...props }: any) {
      // 从 context 直接取（不占 MarkdownRenderer 闭包）：DiscussionPanel 的 Provider
      // 传内联 lambda，放进 components 依赖会破坏身份稳定性（见上方说明）。
      const openClipboard = useContext(ClipboardRefContext);
      const url: string = href || '';
      if (url.startsWith('clipboard:')) {
        let filename = url.slice('clipboard:'.length);
        try {
          filename = decodeURIComponent(filename);
        } catch {
          /* 保持未解码文件名 */
        }
        return (
          <a
            {...props}
            href="#clipboard-preview"
            className={[props.className, 'md-clipboard-ref'].filter(Boolean).join(' ')}
            title="查看粘贴正文"
            onClick={(e) => {
              e.preventDefault();
              e.stopPropagation();
              openClipboard?.(filename);
            }}
          >
            {children}
          </a>
        );
      }
      const isExternal = /^https?:\/\//i.test(url);
      const learningMediaKind = getLearningMediaKind(url);
      const isMediaUrl = IMAGE_EXT_RE.test(url) || VIDEO_EXT_RE.test(url) || learningMediaKind !== null;

      if (isMediaUrl) {
        if (VIDEO_EXT_RE.test(url) || learningMediaKind === 'video') {
          return (
            <span className="md-media-wrap" style={{ display: 'block', margin: '8px 0' }}>
              <video
                src={url}
                controls
                preload="metadata"
                style={{ maxWidth: '100%', borderRadius: 8, background: '#000' }}
              >
                您的浏览器不支持视频播放。
              </video>
            </span>
          );
        }
        if (streaming) {
          return <span className="md-media-loading">⏳ 图片加载中…</span>;
        }
        return <AuthImage key={url} src={url} alt={String(children || '')} />;
      }

      // 内部 SPA 路由链接（如 @#工单引用 → /tasks/44123）：
      // 用 <Link> 经 basename 拼接部署前缀并走前端路由，避免裸路径被 nginx 404。
      if (!isExternal && isSpaRoutePath(url)) {
        // @#工单引用：命中 /tasks/{id} 时，若能查到标题则以标题作为链接文字，
        // 让评论里显示的是「工单标题」而非「@#编号」；hover 提示保留工单号。
        // 加 md-ticket-ref 样式类，使其呈现为可辨识的「工单引用标签」，与普通文字/链接区分。
        const ticketMatch = /^\/tasks\/(\d+)$/.exec(stripBase(url));
        const ticketId = ticketMatch ? Number(ticketMatch[1]) : null;
        const refTitle = ticketId !== null ? titleById.get(ticketId) : undefined;
        return (
          <Link
            to={stripBase(url)}
            {...props}
            className={[props.className, 'md-ticket-ref'].filter(Boolean).join(' ')}
            title={typeof refTitle === 'string' && refTitle ? `工单 #${ticketId} · ${refTitle}` : `工单 #${ticketId}`}
          >
            {refTitle || children}
          </Link>
        );
      }

      return (
        <a
          href={url}
          target={isExternal ? '_blank' : undefined}
          rel={isExternal ? 'noopener noreferrer' : undefined}
          {...props}
        >
          {children}
        </a>
      );
    },

    // ---- 代码块 ----
    // notranslate：代码/命令/编号（设备号、错误码）不参与浏览器自动翻译，
    // 防止机翻破坏原义（ORS-1250）
    // eslint-disable-next-line @typescript-eslint/no-explicit-any
    pre({ children, ...props }: any) {
      return (
        <pre className="md-code-block notranslate" translate="no" {...props}>
          {children}
        </pre>
      );
    },

    // eslint-disable-next-line @typescript-eslint/no-explicit-any
    code({ className, children, ...props }: any) {
      const isInline = !className;
      return (
        <code
          className={`${className || ''}${isInline ? ' md-inline-code' : ''} notranslate`}
          translate="no"
          {...props}
        >
          {children}
        </code>
      );
    },

    // ---- 表格 ----
    // eslint-disable-next-line @typescript-eslint/no-explicit-any
    table({ children, ...props }: any) {
      return (
        <div className="md-table-wrap" style={{ overflowX: 'auto' }}>
          <table className="md-table" {...props}>
            {children}
          </table>
        </div>
      );
    },

    // ---- 段落 ----
    // eslint-disable-next-line @typescript-eslint/no-explicit-any
    p({ children, ...props }: any) {
      return (
        <p className="md-paragraph" {...props}>
          {children}
        </p>
      );
    },
  }), [titleById, streaming]);

  return (
    <MdErrorBoundary fallbackText={content}>
      <div className={`markdown-body${compact ? ' md-compact' : ''}`}>
        <ReactMarkdown
          remarkPlugins={breaks ? [remarkGfm, remarkMath, remarkBreaks] : [remarkGfm, remarkMath]}
          rehypePlugins={[rehypeKatex]}
          urlTransform={appUrlTransform}
          components={components}
        >
          {processedContent}
        </ReactMarkdown>
      </div>
    </MdErrorBoundary>
  );
}
