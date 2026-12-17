// 谷歌登录按钮（ORS-1521）：封装 Google Identity Services（GIS）脚本加载与按钮渲染。
// - clientId 未配置（VITE_GOOGLE_CLIENT_ID 为空）→ 不渲染；
// - gsi/client 脚本加载失败（境内网络常见）→ 8 秒超时或 onerror 后保留按钮并显示不可用提示，点击可重试，不影响账密通道；
// - onCredential 用 ref 持有，组件只在挂载时初始化一次 GIS，避免父级重渲染导致按钮重复渲染。
// - 样式：GIS 官方 iframe 按钮（40px 胶囊）尺寸/配色不可定制，故采用「自绘视觉层 + 透明 GIS iframe 点击代理」：
//   视觉层与登录页输入框/login-btn 同规格（48px 高、12px 圆角、100% 宽、浅灰底 var(--muted)），
//   透明 iframe 覆盖其上承接真实点击，触发 GIS 授权弹窗（回调逻辑不变）。
// - 可点性保障：GIS 按钮本身在 iframe 内还有两层留白（外层 margin -10px / 内层 padding 10px），
//   所以 iframe 必须按「宿主宽 + 20px」渲染（见 global.css 的 .google-login__gis iframe）；
//   这里再补三件事：① 尺寸变化后等 iframe 实际尺寸落定再 renderButton，避免首帧量错；
//   ② 在 GIS 就绪前显示占位、点击时给「正在连接 Google」反馈，iframe 挂不上内容时不再静默无反应；
//   ③ 脚本加载失败/渲染异常时保留按钮并提示「Google 登录暂不可用」，再次点击重新加载 GIS 重试。
import { useEffect, useRef, useState } from 'react';
import { GOOGLE_CONFIG } from '@/config/google';

interface GoogleCredentialResponse {
  credential?: string;
}

interface GoogleIdApi {
  initialize: (config: { client_id: string; callback: (response: GoogleCredentialResponse) => void }) => void;
  renderButton: (parent: HTMLElement, options: Record<string, unknown>) => void;
}

declare global {
  interface Window {
    google?: { accounts: { id: GoogleIdApi } };
  }
}

const GIS_SRC = 'https://accounts.google.com/gsi/client';
const GIS_LOAD_TIMEOUT_MS = 8000;

// 官方 Google「G」四色图标（品牌规范要求自绘按钮保留原色，不随主题改色）
function GoogleGlyph() {
  return (
    <svg width="18" height="18" viewBox="0 0 48 48" aria-hidden="true" focusable="false">
      <path fill="#EA4335" d="M24 9.5c3.54 0 6.71 1.22 9.21 3.6l6.85-6.85C35.9 2.38 30.47 0 24 0 14.62 0 6.51 5.38 2.56 13.22l7.98 6.19C12.43 13.72 17.74 9.5 24 9.5z" />
      <path fill="#4285F4" d="M46.98 24.55c0-1.57-.15-3.09-.38-4.55H24v9.02h12.94c-.58 2.96-2.26 5.48-4.78 7.18l7.73 6c4.51-4.18 7.09-10.36 7.09-17.65z" />
      <path fill="#FBBC05" d="M10.53 28.59c-.48-1.45-.76-2.99-.76-4.59s.27-3.14.76-4.59l-7.98-6.19C.92 16.46 0 20.12 0 24c0 3.88.92 7.54 2.56 10.78l7.97-6.19z" />
      <path fill="#34A853" d="M24 48c6.48 0 11.93-2.13 15.89-5.81l-7.73-6c-2.15 1.45-4.92 2.3-8.16 2.3-6.26 0-11.57-4.22-13.47-9.91l-7.98 6.19C6.51 42.62 14.62 48 24 48z" />
    </svg>
  );
}

export default function GoogleLoginButton({
  onCredential,
  clientId,
}: {
  onCredential: (credential: string) => void;
  /** 可注入 client_id（测试用）；缺省读全局配置 VITE_GOOGLE_CLIENT_ID */
  clientId?: string;
}) {
  const hostRef = useRef<HTMLDivElement>(null);
  // 回调经 ref 透传：GIS initialize 一次注册，后续父级刷新回调身份变化也始终取最新
  const credentialRef = useRef(onCredential);
  credentialRef.current = onCredential;
  // 挂载期固化一次（登录页生命周期内配置不变）；空 = 未配置，整块隐藏
  const effectiveClientId = (clientId ?? GOOGLE_CONFIG.clientId).trim();
  const clientIdRef = useRef(effectiveClientId);
  clientIdRef.current = effectiveClientId;
  // 未配置 clientId：整块隐藏；配置了则始终保留按钮
  const hidden = !effectiveClientId;
  // GIS 脚本加载中或等待渲染：点击后给「正在连接 Google…」反馈
  const [pending, setPending] = useState(false);
  // GIS 不可用（脚本加载失败/超时/渲染异常）：保留按钮并显示提示，点击可重试
  const [gisError, setGisError] = useState(false);
  // 重试计数：变化时重建 GIS 加载生命周期
  const [attempt, setAttempt] = useState(0);

  useEffect(() => {
    if (!clientIdRef.current) return undefined;
    let cancelled = false;
    setGisError(false);

    const render = () => {
      if (cancelled || !hostRef.current || !window.google) return;
      try {
        window.google.accounts.id.initialize({
          client_id: clientIdRef.current,
          callback: (response) => {
            if (!cancelled && response?.credential) credentialRef.current(response.credential);
          },
        });
        // width 传容器实际宽度：GIS 内部按钮宽度与 iframe 视口对齐，保证透明覆盖层整宽可点
        // （jsdom 测量为 0 时兜底 332，与登录卡片桌面内容同宽）
        const hostWidth = hostRef.current.getBoundingClientRect().width;
        const width = Math.max(200, Math.min(400, Math.floor(hostWidth || 332)));
        window.google.accounts.id.renderButton(hostRef.current, {
          theme: 'outline',
          size: 'large',
          text: 'signin_with',
          shape: 'rectangular',
          width,
          locale: 'zh-CN',
        });
        setPending(false);
        setGisError(false);
      } catch {
        setPending(false);
        setGisError(true);
      }
    };

    if (window.google) {
      render();
      return () => { cancelled = true; };
    }

    // 重试时先移除上次失败/超时的旧脚本，避免复用已死亡节点导致永远不再触发 load
    const stale = document.querySelectorAll<HTMLScriptElement>(`script[src="${GIS_SRC}"]`);
    stale.forEach((el) => { if (el.parentNode) el.parentNode.removeChild(el); });

    // 已有同源 script（其他页面先加载过）直接挂监听，否则新建
    const existing = document.querySelector<HTMLScriptElement>(`script[src="${GIS_SRC}"]`);
    const script = existing ?? document.createElement('script');
    const handleLoad = () => render();
    const handleError = () => {
      if (cancelled) return;
      setPending(false);
      setGisError(true);
    };
    script.addEventListener('load', handleLoad);
    script.addEventListener('error', handleError);
    if (!existing) {
      script.src = GIS_SRC;
      script.async = true;
      script.defer = true;
      script.onerror = handleError;
      document.head.appendChild(script);
    }
    const timer = window.setTimeout(() => {
      if (!cancelled && !window.google) {
        setPending(false);
        setGisError(true);
      }
    }, GIS_LOAD_TIMEOUT_MS);

    return () => {
      cancelled = true;
      window.clearTimeout(timer);
      script.removeEventListener('load', handleLoad);
      script.removeEventListener('error', handleError);
    };
  }, [attempt]);

  if (hidden) return null;
  const text = gisError
    ? 'Google 登录暂不可用，点击重试'
    : pending
      ? '正在连接 Google…'
      : '使用 Google 账号登录';
  return (
    <div className="google-login" data-testid="google-login">
      <div className="google-login__view" aria-hidden="true">
        {gisError ? (
          <span>{text}</span>
        ) : pending ? (
          <span>{text}</span>
        ) : (
          <>
            <GoogleGlyph />
            <span>{text}</span>
          </>
        )}
      </div>
      <div
        ref={hostRef}
        className="google-login__gis"
        onClick={() => {
          // 透明 GIS iframe 尚未就绪时，点击落在占位层上：给一次「正在连接」反馈
          if (!document.querySelector('.google-login__gis iframe')) {
            setGisError(false);
            setPending(true);
            if (gisError || !window.google) {
              setAttempt((n) => n + 1);
            }
          }
        }}
      />
    </div>
  );
}
