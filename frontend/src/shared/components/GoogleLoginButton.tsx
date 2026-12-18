// 谷歌登录按钮（ORS-1521）：点击直接打开 Google OAuth 2.0 授权弹窗，不依赖 GIS 脚本。
// 为什么放弃 GIS：accounts.google.com/gsi/client 脚本境内经代理冷加载常要 6~10 秒，
// 脚本加载完成前没有真正的 Google 按钮，用户点击只能干等（「点了没反应」）；
// 直接 window.open 授权端点：点击即同步开弹窗（不会被拦截），Google 页面加载/授权都在弹窗内完成。
// 流程：window.open(accounts.google.com/o/oauth2/v2/auth?response_type=id_token&...) →
//   Google 回调到本站静态页 google-oauth-callback.html（id_token 在 URL fragment，不进服务端日志/Referer）→
//   回调页同源 postMessage 回传 {type, idToken, state, error} → 本组件校验 state → onCredential(idToken)
//   → Login 页 POST /auth/google（后端仍用 JWKS 镜验签，链路不变）→ 回调页/本组件关闭弹窗。
// 前置配置：Google Cloud Console 该 OAuth 客户端需登记 Authorized redirect URI：
//   `https://usp.ep-zl.com/t/app/google-oauth-callback.html`（test）、
//   `https://usp.ep-zl.com/p/app/google-oauth-callback.html`（prod）、
//   `https://usp.ep-zl.com/d/app/google-oauth-callback.html`（dev，按需）。
import { useCallback, useEffect, useRef, useState } from 'react';
import { GOOGLE_CONFIG } from '@/config/google';

const GOOGLE_AUTH_ENDPOINT = 'https://accounts.google.com/o/oauth2/v2/auth';
const OAUTH_CALLBACK_FILE = 'google-oauth-callback.html';
const OAUTH_MESSAGE_TYPE = 'ors-google-oauth-result';
const POPUP_NAME = 'ors-google-oauth';
const POPUP_POLL_MS = 500;
// 弹窗关闭后给回调页 postMessage 留的到达时间（避免「消息刚到就被判取消」的竞态）
const POPUP_CANCEL_GRACE_MS = 300;
const POPUP_WIDTH = 480;
const POPUP_HEIGHT = 640;

interface OAuthResultMessage {
  type?: string;
  idToken?: string;
  state?: string;
  error?: string;
}

// 官方 Google「G」四色图标（品牌规范要求保留原色，不随主题改色）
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

function normalizeBase(base: string): string {
  if (!base) return '/';
  return base.endsWith('/') ? base : `${base}/`;
}

function buildRedirectUri(explicit?: string): string {
  const trimmed = (explicit ?? GOOGLE_CONFIG.redirectUri ?? '').trim();
  if (trimmed) return trimmed;
  return `${window.location.origin}${normalizeBase(import.meta.env.BASE_URL || '/')}${OAUTH_CALLBACK_FILE}`;
}

function randomState(): string {
  try {
    const buf = new Uint8Array(16);
    window.crypto.getRandomValues(buf);
    return Array.from(buf, (b) => b.toString(16).padStart(2, '0')).join('');
  } catch {
    return `${Date.now().toString(36)}${Math.random().toString(36).slice(2)}`;
  }
}

function buildAuthUrl(clientId: string, redirectUri: string, state: string): string {
  const params = new URLSearchParams({
    client_id: clientId,
    redirect_uri: redirectUri,
    response_type: 'id_token',
    scope: 'openid email profile',
    state,
    nonce: state,
  });
  return `${GOOGLE_AUTH_ENDPOINT}?${params.toString()}`;
}

export default function GoogleLoginButton({
  onCredential,
  clientId,
  redirectUri,
}: {
  onCredential: (credential: string) => void | Promise<void>;
  /** 可注入 client_id（测试用）；缺省读全局配置 VITE_GOOGLE_CLIENT_ID */
  clientId?: string;
  /** 可注入回调地址（测试/本地调试用）；缺省 `${origin}${BASE_URL}google-oauth-callback.html` */
  redirectUri?: string;
}) {
  const effectiveClientId = (clientId ?? GOOGLE_CONFIG.clientId).trim();
  const hidden = !effectiveClientId;
  const [phase, setPhase] = useState<'idle' | 'waiting' | 'submitting'>('idle');
  const [errorMsg, setErrorMsg] = useState('');
  const popupRef = useRef<Window | null>(null);
  const stateRef = useRef('');
  const pollRef = useRef<number | null>(null);
  const graceRef = useRef<number | null>(null);
  const mountedRef = useRef(true);
  const credentialRef = useRef(onCredential);
  credentialRef.current = onCredential;

  const clearTimers = useCallback(() => {
    if (pollRef.current !== null) {
      window.clearInterval(pollRef.current);
      pollRef.current = null;
    }
    if (graceRef.current !== null) {
      window.clearTimeout(graceRef.current);
      graceRef.current = null;
    }
  }, []);

  useEffect(() => {
    mountedRef.current = true;
    const handleMessage = (event: MessageEvent) => {
      if (event.origin !== window.location.origin) return;
      const data = event.data as OAuthResultMessage | null;
      if (!data || data.type !== OAUTH_MESSAGE_TYPE) return;
      // state 防伪：只接受本次点击发起的那一轮回调
      if (!stateRef.current || data.state !== stateRef.current) return;
      stateRef.current = '';
      clearTimers();
      popupRef.current = null;
      if (!data.idToken) {
        setPhase('idle');
        setErrorMsg(data.error === 'access_denied' ? '已取消 Google 登录' : 'Google 登录未完成，请重试');
        return;
      }
      setErrorMsg('');
      setPhase('submitting');
      Promise.resolve()
        .then(() => credentialRef.current(data.idToken as string))
        .catch(() => { /* 错误提示由调用方 Toast 处理 */ })
        .finally(() => {
          if (mountedRef.current) setPhase('idle');
        });
    };
    window.addEventListener('message', handleMessage);
    return () => {
      mountedRef.current = false;
      window.removeEventListener('message', handleMessage);
      clearTimers();
      try { popupRef.current?.close(); } catch { /* ignore */ }
      popupRef.current = null;
      stateRef.current = '';
    };
  }, [clearTimers]);

  if (hidden) return null;

  const handleClick = () => {
    if (phase !== 'idle') return;
    setErrorMsg('');
    const state = randomState();
    stateRef.current = state;
    const url = buildAuthUrl(effectiveClientId, buildRedirectUri(redirectUri), state);
    const left = Math.max(0, Math.round(window.screenX + (window.outerWidth - POPUP_WIDTH) / 2));
    const top = Math.max(0, Math.round(window.screenY + (window.outerHeight - POPUP_HEIGHT) / 2));
    const features = `popup=yes,width=${POPUP_WIDTH},height=${POPUP_HEIGHT},left=${left},top=${top},menubar=no,toolbar=no,location=yes,resizable=yes,scrollbars=yes`;
    let popup: Window | null = null;
    try {
      popup = window.open('about:blank', POPUP_NAME, features);
    } catch {
      popup = null;
    }
    if (!popup) {
      stateRef.current = '';
      setErrorMsg('登录窗口被浏览器拦截，请允许本站弹出窗口后重试');
      return;
    }
    popupRef.current = popup;
    // 先给弹窗写个同源加载中页面（弹窗立即有内容，不像白屏）；随后跳转 Google 授权页
    try {
      popup.document.title = 'Google 登录';
      popup.document.body.textContent = '正在连接 Google 登录…';
      popup.document.body.style.cssText = 'margin:0;min-height:90vh;display:flex;align-items:center;justify-content:center;font:15px/1.6 system-ui,sans-serif;color:#475569;';
    } catch { /* 部分浏览器不允许改新窗口文档，忽略 */ }
    try {
      popup.location.href = url;
    } catch { /* ignore */ }
    setPhase('waiting');

    // 用户手动关闭弹窗（没走回调）→ 复位按钮，给出「已取消」提示
    clearTimers();
    pollRef.current = window.setInterval(() => {
      const p = popupRef.current;
      if (!p || !p.closed) return;
      clearTimers();
      popupRef.current = null;
      graceRef.current = window.setTimeout(() => {
        graceRef.current = null;
        if (!stateRef.current) return; // 已收到回调结果
        stateRef.current = '';
        if (mountedRef.current) {
          setPhase('idle');
          setErrorMsg('已取消 Google 登录');
        }
      }, POPUP_CANCEL_GRACE_MS);
    }, POPUP_POLL_MS);
  };

  const text = phase === 'waiting'
    ? '正在等待 Google 登录…'
    : phase === 'submitting'
      ? '正在完成登录…'
      : '使用 Google 账号登录';

  return (
    <>
      <button
        type="button"
        className="google-login"
        data-testid="google-login"
        onClick={handleClick}
        disabled={phase !== 'idle'}
        aria-busy={phase !== 'idle'}
      >
        <span className="google-login__view">
          {phase === 'idle' ? (
            <>
              <GoogleGlyph />
              <span>{text}</span>
            </>
          ) : (
            <span>{text}</span>
          )}
        </span>
      </button>
      {errorMsg && (
        <p className="google-login__error" role="status">
          {errorMsg}
        </p>
      )}
    </>
  );
}
