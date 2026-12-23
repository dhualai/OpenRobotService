// 微信扫码登录按钮（ORS-1521 二期）：点击弹窗打开微信开放平台 qrconnect 扫码页。
// 为什么用弹窗：和谷歌登录一致，不离开登录页；微信官方扫码页在独立窗体里展示，扫码确认后
// 回调到后端 /auth/wechat/qr/callback，后端处理完返回极简结果页，同源 postMessage
// {type:'ors-wechat-qr-result', ticket|error} 回登录页 → 本组件校验来源 → onTicket(ticket)
// → Login 页 POST /wechat/qr/exchange 用一次性 ticket 换双 token（token 不进 URL）。
import { useCallback, useEffect, useRef, useState } from 'react';
import { createRequest } from '@/api/client';
import API_CONFIG from '@/config/api';

const QR_MESSAGE_TYPE = 'ors-wechat-qr-result';
const POPUP_NAME = 'ors-wechat-qr';
const POPUP_POLL_MS = 500;
// 弹窗关闭后给回调页 postMessage 留的到达时间（避免「消息刚到就被判取消」的竞态）
const POPUP_CANCEL_GRACE_MS = 300;
const POPUP_WIDTH = 480;
const POPUP_HEIGHT = 640;

interface QrResultMessage {
  type?: string;
  ticket?: string;
  error?: string;
}

// 微信双气泡图标（绿色，微信扫码登录通用观感）
function WeChatGlyph() {
  return (
    <svg width="20" height="20" viewBox="0 0 24 24" aria-hidden="true" focusable="false">
      <path
        fill="#07c160"
        d="M9.2 3C4.9 3 1.5 5.9 1.5 9.4c0 2 1.1 3.8 2.8 4.9L3.5 16l2.4-1.2c1 .3 2.1.5 3.3.5.3 0 .5 0 .8-.1a5.9 5.9 0 0 1-.3-1.9c0-3.4 3.2-6.1 7.2-6.1h.4C16.5 4.8 13.2 3 9.2 3zm-2.6 4.2a.9.9 0 1 1 0-1.8.9.9 0 0 1 0 1.8zm5.2 0a.9.9 0 1 1 0-1.8.9.9 0 0 1 0 1.8z"
      />
      <path
        fill="#07c160"
        d="M22.5 13.2c0-2.9-2.8-5.2-6.2-5.2s-6.2 2.3-6.2 5.2 2.8 5.2 6.2 5.2c.9 0 1.7-.1 2.5-.4l2 1-.5-1.5c1.4-1 2.2-2.5 2.2-4.3zm-8.2-1a.75.75 0 1 1 0-1.5.75.75 0 0 1 0 1.5zm4.1 0a.75.75 0 1 1 0-1.5.75.75 0 0 1 0 1.5z"
      />
    </svg>
  );
}

export default function WechatQrLoginButton({
  onTicket,
}: {
  onTicket: (ticket: string) => void | Promise<void>;
}) {
  const [enabled, setEnabled] = useState(false);
  const [phase, setPhase] = useState<'idle' | 'waiting' | 'submitting'>('idle');
  const [errorMsg, setErrorMsg] = useState('');
  const popupRef = useRef<Window | null>(null);
  const pollRef = useRef<number | null>(null);
  const graceRef = useRef<number | null>(null);
  const gotResultRef = useRef(false);
  const mountedRef = useRef(true);
  const ticketCallbackRef = useRef(onTicket);
  ticketCallbackRef.current = onTicket;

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
    let cancelled = false;
    // 后端 AppID/Secret/回调地址缺省时 enabled=false → 不渲染入口
    (async () => {
      try {
        const request = createRequest(API_CONFIG.AUTH.BASE_URL, '认证服务');
        const data = await request<{ enabled: boolean }>('/wechat/qr/status', { skipAuth: true });
        if (!cancelled && mountedRef.current) setEnabled(Boolean(data?.enabled));
      } catch {
        if (!cancelled && mountedRef.current) setEnabled(false);
      }
    })();

    const handleMessage = (event: MessageEvent) => {
      if (event.origin !== window.location.origin) return;
      const data = event.data as QrResultMessage | null;
      if (!data || data.type !== QR_MESSAGE_TYPE) return;
      gotResultRef.current = true;
      clearTimers();
      popupRef.current = null;
      if (!data.ticket) {
        setPhase('idle');
        setErrorMsg((data.error || '').trim() || '微信扫码登录未完成，请重试');
        return;
      }
      setErrorMsg('');
      setPhase('submitting');
      Promise.resolve()
        .then(() => ticketCallbackRef.current(data.ticket as string))
        .catch(() => { /* 错误提示由调用方 Toast 处理 */ })
        .finally(() => {
          if (mountedRef.current) setPhase('idle');
        });
    };
    window.addEventListener('message', handleMessage);
    return () => {
      cancelled = true;
      mountedRef.current = false;
      window.removeEventListener('message', handleMessage);
      clearTimers();
      try { popupRef.current?.close(); } catch { /* ignore */ }
      popupRef.current = null;
    };
  }, [clearTimers]);

  if (!enabled) return null;

  const handleClick = async () => {
    if (phase !== 'idle') return;
    setErrorMsg('');
    gotResultRef.current = false;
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
      setErrorMsg('登录窗口被浏览器拦截，请允许本站弹出窗口后重试');
      return;
    }
    popupRef.current = popup;
    try {
      popup.document.title = '微信扫码登录';
      popup.document.body.textContent = '正在加载微信扫码页面…';
      popup.document.body.style.cssText = 'margin:0;min-height:90vh;display:flex;align-items:center;justify-content:center;font:15px/1.6 system-ui,sans-serif;color:#475569;';
    } catch { /* 部分浏览器不允许改新窗口文档，忽略 */ }
    setPhase('waiting');

    try {
      const request = createRequest(API_CONFIG.AUTH.BASE_URL, '认证服务');
      const data = await request<{ url: string }>('/wechat/qr/authorize', { method: 'POST', skipAuth: true });
      if (!data?.url) throw new Error('微信扫码登录暂不可用');
      const p = popupRef.current;
      if (p) {
        try { p.location.href = data.url; } catch { /* ignore */ }
      }
    } catch (err) {
      clearTimers();
      try { popupRef.current?.close(); } catch { /* ignore */ }
      popupRef.current = null;
      if (mountedRef.current) {
        setPhase('idle');
        setErrorMsg(err instanceof Error && err.message ? `微信扫码登录不可用：${err.message}` : '微信扫码登录暂不可用，请稍后重试');
      }
      return;
    }

    // 用户手动关闭弹窗（没走回调）→ 复位按钮，给出「已取消」提示
    clearTimers();
    pollRef.current = window.setInterval(() => {
      const p = popupRef.current;
      if (!p || !p.closed) return;
      clearTimers();
      popupRef.current = null;
      graceRef.current = window.setTimeout(() => {
        graceRef.current = null;
        if (gotResultRef.current) return;
        if (mountedRef.current) {
          setPhase('idle');
          setErrorMsg('已取消微信扫码登录');
        }
      }, POPUP_CANCEL_GRACE_MS);
    }, POPUP_POLL_MS);
  };

  const text = phase === 'waiting'
    ? '正在等待微信扫码…'
    : phase === 'submitting'
      ? '正在完成登录…'
      : '微信扫码登录';

  return (
    <>
      <button
        type="button"
        className="wechat-qr-login"
        data-testid="wechat-qr-login"
        onClick={handleClick}
        disabled={phase !== 'idle'}
        aria-busy={phase !== 'idle'}
      >
        <span className="wechat-qr-login__view">
          {phase === 'idle' ? (
            <>
              <WeChatGlyph />
              <span>{text}</span>
            </>
          ) : (
            <span>{text}</span>
          )}
        </span>
      </button>
      {errorMsg && (
        <p className="wechat-qr-login__error" role="status">
          {errorMsg}
        </p>
      )}
    </>
  );
}
