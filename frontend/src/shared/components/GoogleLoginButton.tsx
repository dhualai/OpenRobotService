// 谷歌登录按钮（ORS-1521）：封装 Google Identity Services（GIS）脚本加载与按钮渲染。
// - clientId 未配置（VITE_GOOGLE_CLIENT_ID 为空）→ 不渲染；
// - gsi/client 脚本加载失败（境内网络常见）→ 8 秒超时或 onerror 后整块隐藏，不影响账密通道；
// - onCredential 用 ref 持有，组件只在挂载时初始化一次 GIS，避免父级重渲染导致按钮重复渲染。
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
  // failed=true 整块隐藏：clientId 未配置、脚本加载失败或超时
  const [failed, setFailed] = useState(!effectiveClientId);

  useEffect(() => {
    if (!clientIdRef.current) return undefined;
    let cancelled = false;

    const render = () => {
      if (cancelled || !hostRef.current || !window.google) return;
      try {
        window.google.accounts.id.initialize({
          client_id: clientIdRef.current,
          callback: (response) => {
            if (!cancelled && response?.credential) credentialRef.current(response.credential);
          },
        });
        window.google.accounts.id.renderButton(hostRef.current, {
          theme: 'outline',
          size: 'large',
          text: 'signin_with',
          shape: 'pill',
          width: 280,
          locale: 'zh-CN',
        });
      } catch {
        setFailed(true);
      }
    };

    if (window.google) {
      render();
      return () => { cancelled = true; };
    }

    // 已有同源 script（其他页面先加载过）直接挂监听，否则新建
    const existing = document.querySelector<HTMLScriptElement>(`script[src="${GIS_SRC}"]`);
    const script = existing ?? document.createElement('script');
    const handleLoad = () => render();
    const handleError = () => { if (!cancelled) setFailed(true); };
    script.addEventListener('load', handleLoad);
    script.addEventListener('error', handleError);
    if (!existing) {
      script.src = GIS_SRC;
      script.async = true;
      script.defer = true;
      document.head.appendChild(script);
    }
    const timer = window.setTimeout(() => {
      if (!cancelled && !window.google) setFailed(true);
    }, GIS_LOAD_TIMEOUT_MS);

    return () => {
      cancelled = true;
      window.clearTimeout(timer);
      script.removeEventListener('load', handleLoad);
      script.removeEventListener('error', handleError);
    };
  }, []);

  if (failed) return null;
  return <div ref={hostRef} data-testid="google-login" />;
}
