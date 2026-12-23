// 登录页 —— 机器人开源平台风格（移动端 H5）
// 未登录时由 AuthGuard 跳转至此（携带 ?from=原路径，登录成功回到来源页）。
import { useState, useEffect, useCallback, type FormEvent } from 'react';
import { useNavigate, useSearchParams } from 'react-router-dom';
import { Toast } from 'tdesign-mobile-react';
import { RobotIcon } from 'tdesign-icons-react';
import { useAuthStore, isManualLogout } from '@/stores/auth';
import { createRequest } from '@/api/client';
import API_CONFIG from '@/config/api';
import { WECHAT_CONFIG } from '@/config/wechat';
import { getClientMode } from '@/shared/utils/clientMode';
import GoogleLoginButton from '@/shared/components/GoogleLoginButton';
import WechatQrLoginButton from '@/shared/components/WechatQrLoginButton';
import { buildWechatAuthUrl, buildStateFromPath } from '@/shared/utils/url';

/* ---------- 图标 ---------- */
/* 机器人徽标用 tdesign-icons-react（描边几何风，硬朗）；其余表单图标为内联 SVG。 */

function UserIcon() {
  return (
    <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round" aria-hidden>
      <circle cx="12" cy="8" r="4" />
      <path d="M4 20c0-4 4-6.2 8-6.2s8 2.2 8 6.2" />
    </svg>
  );
}

function LockIcon() {
  return (
    <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round" aria-hidden>
      <rect x="4.5" y="10" width="15" height="10" rx="2.6" />
      <path d="M8 10V7a4 4 0 0 1 8 0v3" />
      <circle cx="12" cy="15" r="1.5" fill="currentColor" stroke="none" />
    </svg>
  );
}

function EyeIcon() {
  return (
    <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round" aria-hidden>
      <path d="M2 12s3.6-7 10-7 10 7 10 7-3.6 7-10 7-10-7-10-7z" />
      <circle cx="12" cy="12" r="3" />
    </svg>
  );
}

function EyeOffIcon() {
  return (
    <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round" aria-hidden>
      <path d="M3 3l18 18" />
      <path d="M10.6 6.1A10.9 10.9 0 0 1 12 6c6.4 0 10 6 10 6a16.2 16.2 0 0 1-3.4 4" />
      <path d="M6.2 6.2A16.2 16.2 0 0 0 2 12s3.6 6 10 6a10.9 10.9 0 0 0 4.2-.8" />
      <path d="M9.5 9.5a3 3 0 0 0 4.2 4.2" />
    </svg>
  );
}

function MailIcon() {
  return (
    <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round" aria-hidden>
      <rect x="3" y="5" width="18" height="14" rx="2" />
      <path d="M3 7l9 6 9-6" />
    </svg>
  );
}

function TicketIcon() {
  return (
    <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round" aria-hidden>
      <path d="M3 9a2 2 0 0 0 0 6v3a1 1 0 0 0 1 1h16a1 1 0 0 0 1-1v-3a2 2 0 0 0 0-6V6a1 1 0 0 0-1-1H4a1 1 0 0 0-1 1z" />
      <path d="M13 5v2M13 11v2M13 17v2" strokeDasharray="0.1 3.3" />
    </svg>
  );
}

export default function Login() {
  const navigate = useNavigate();
  const [params] = useSearchParams();
  // 登录成功后回到来源页（AuthGuard 未登录跳转时携带），缺省进工作台
  const from = params.get('from') || '/call';
  const login = useAuthStore((s) => s.login);
  const isLoggedIn = useAuthStore((s) => s.isLoggedIn);
  // debug=true 时强制显示账密登录表单（便于后台人员登录）；否则走微信登录
  const debugMode = params.get('debug') === 'true';
  // 客户端形态（ORS-1250）：微信内自动跳 OAuth；浏览器（网页版）直接展示账密表单
  const isWechat = getClientMode() === 'wechat';
  // reason=logout：来自「退出登录」，停留在登录页由用户手动重新登录
  const reason = params.get('reason');

  // 与守卫页面保持一致的跳转策略：
  // 已登录且非登出 → 直接回来源页；登出(reason=logout)或同会话已手动登出 → 停留；
  // 启用微信登录且非 debug 且非登出 → 跳微信授权；其余 → 显示账密表单
  useEffect(() => {
    // 已登录且非「刚登出」场景：回到来源页（登录成功后的正常回跳）。
    // ?debug=true 除外（网页版账密通道）：localStorage 里可能残留乐观恢复的
    // 过期/串环境脏 token（checkLoginStatus 会先标成已登录），若照常 navigate
    // 用户根本见不到表单，业务请求 401 → 刷新失败 → 被兜底跳转带走；
    // debug 通道强制停留表单，登录成功后新 token 覆盖旧值，链路自净。
    if (isLoggedIn && !debugMode && reason !== 'logout' && !isManualLogout()) {
      navigate(from, { replace: true });
      return;
    }
    // 登出后停留在登录页，由用户手动重新登录，避免自动跳微信 OAuth 导致「登出后又被自动登录」跳回原页面
    if (reason === 'logout' || isManualLogout()) return;
    // 微信内才自动跳 OAuth；浏览器打开（网页版）停留在账密表单，
    // 避免非微信环境被整页带去微信授权页卡死（与 authGuard 的分流口径一致）。
    if (WECHAT_CONFIG.loginEnabled && !debugMode && isWechat) {
      // 携带完整来源地址（含部署前缀）的 base64url state，后端解码后原样回跳
      const state = buildStateFromPath(from);
      window.location.href = buildWechatAuthUrl(state);
    }
  }, [isLoggedIn, debugMode, isWechat, from, navigate, reason]);

  const [username, setUsername] = useState('');
  const [password, setPassword] = useState('');
  const [showPwd, setShowPwd] = useState(false);
  const [loading, setLoading] = useState(false);
  // 视图模式（ORS-1250 邀请码注册）：login = 账密登录；register = 邀请码注册（仅网页版可切）
  const [mode, setMode] = useState<'login' | 'register'>('login');
  const [regUsername, setRegUsername] = useState('');
  const [regName, setRegName] = useState('');
  const [regEmail, setRegEmail] = useState('');
  const [regPassword, setRegPassword] = useState('');
  const [regConfirm, setRegConfirm] = useState('');
  const [regInvite, setRegInvite] = useState('');

  const handleSubmit = async (e: FormEvent) => {
    e.preventDefault();
    if (mode === 'register') return handleRegister();
    if (!username.trim() || !password) {
      Toast({ message: '请输入账号和密码', theme: 'warning' });
      return;
    }
    setLoading(true);
    try {
      const request = createRequest(API_CONFIG.AUTH.BASE_URL, '认证服务');
      const data = await request<{ access_token: string; refresh_token: string; expires_in: number; username?: string }>(
        '/login',
        { method: 'POST', body: JSON.stringify({ username: username.trim(), password }), skipAuth: true },
      );
      // 关键：必须用后端返回的 username（系统主账号），而不是前端输入框的值
      // —— USP 路径登录时输入框填的是 external_credentials.usp.username，
      //    但 JWT sub 和后续所有鉴权都按 users.username（主账号）来。
      login(data, data.username || username.trim());
      Toast({ message: '登录成功', theme: 'success' });
      navigate(from, { replace: true });
    } catch (err) {
      Toast({ message: `登录失败: ${err instanceof Error ? err.message : '未知错误'}`, theme: 'error' });
    } finally {
      setLoading(false);
    }
  };

  // 谷歌登录（ORS-1521）：GIS 按钮回调 → 后端 /auth/google 验签签发登录态
  // 响应额外带 username（token 载荷 sub 即它），用于回填 store 与拉取头像/姓名
  const handleGoogleCredential = useCallback(async (credential: string) => {
    setLoading(true);
    try {
      const request = createRequest(API_CONFIG.AUTH.BASE_URL, '认证服务');
      const data = await request<{ access_token: string; refresh_token: string; expires_in: number; username: string }>(
        '/google',
        { method: 'POST', body: JSON.stringify({ credential }), skipAuth: true },
      );
      login(data, data.username);
      Toast({ message: '登录成功', theme: 'success' });
      navigate(from, { replace: true });
    } catch (err) {
      Toast({ message: `谷歌登录失败: ${err instanceof Error ? err.message : '未知错误'}`, theme: 'error' });
    } finally {
      setLoading(false);
    }
  }, [login, navigate, from]);

  // 微信扫码登录（ORS-1521 二期）：弹窗回调页回传一次性 ticket → /auth/wechat/qr/exchange 换双 token
  const handleWechatQrTicket = useCallback(async (ticket: string) => {
    setLoading(true);
    try {
      const request = createRequest(API_CONFIG.AUTH.BASE_URL, '认证服务');
      const data = await request<{ access_token: string; refresh_token: string; expires_in: number; username: string }>(
        '/wechat/qr/exchange',
        { method: 'POST', body: JSON.stringify({ ticket }), skipAuth: true },
      );
      login(data, data.username);
      Toast({ message: '登录成功', theme: 'success' });
      navigate(from, { replace: true });
    } catch (err) {
      Toast({ message: `微信扫码登录失败: ${err instanceof Error ? err.message : '未知错误'}`, theme: 'error' });
    } finally {
      setLoading(false);
    }
  }, [login, navigate, from]);

  // 邀请码注册（ORS-1250）：成功即返回登录态，直接进系统（免二次登录）
  const handleRegister = async () => {
    if (!regUsername.trim() || !regPassword || !regInvite.trim()) {
      Toast({ message: '请填写账号、密码和邀请码', theme: 'warning' });
      return;
    }
    if (regPassword.length < 8) {
      Toast({ message: '密码至少 8 位', theme: 'warning' });
      return;
    }
    if (regPassword !== regConfirm) {
      Toast({ message: '两次输入的密码不一致', theme: 'warning' });
      return;
    }
    setLoading(true);
    try {
      const request = createRequest(API_CONFIG.AUTH.BASE_URL, '认证服务');
      const data = await request<{ access_token: string; refresh_token: string; expires_in: number; username?: string }>(
        '/register',
        {
          method: 'POST',
          skipAuth: true,
          body: JSON.stringify({
            username: regUsername.trim(),
            password: regPassword,
            invite_code: regInvite.trim(),
            name: regName.trim(),
            email: regEmail.trim(),
          }),
        },
      );
      login(data, data.username || regUsername.trim());
      Toast({ message: '注册成功', theme: 'success' });
      navigate(from, { replace: true });
    } catch (err) {
      Toast({ message: `注册失败: ${err instanceof Error ? err.message : '未知错误'}`, theme: 'error' });
    } finally {
      setLoading(false);
    }
  };

  return (
    <div className="login-page">
      <div className="login-card">
        <div className="login-card__brand">
          <div className="login-logo"><RobotIcon size={42} /></div>
          <h1 className="login-card__title">OpenRobotService</h1>
          <p className="login-card__subtitle">机器人开源平台 · 摇人吧</p>
        </div>

        <form className="login-form" onSubmit={handleSubmit}>
          {mode === 'login' ? (
            <>
              <div className="login-field">
                <span className="login-field__icon"><UserIcon /></span>
                <input
                  data-testid="login-username"
                  className="login-field__input"
                  type="text"
                  placeholder="系统账号或 USP 账号"
                  value={username}
                  onChange={(e) => setUsername(e.target.value)}
                  autoComplete="username"
                />
              </div>

              <div className="login-field">
                <span className="login-field__icon"><LockIcon /></span>
                <input
                  data-testid="login-password"
                  className="login-field__input"
                  type={showPwd ? 'text' : 'password'}
                  placeholder="请输入密码"
                  value={password}
                  onChange={(e) => setPassword(e.target.value)}
                  autoComplete="current-password"
                />
                <button
                  type="button"
                  className="login-field__eye"
                  onClick={() => setShowPwd((v) => !v)}
                  aria-label={showPwd ? '隐藏密码' : '显示密码'}
                >
                  {showPwd ? <EyeOffIcon /> : <EyeIcon />}
                </button>
              </div>
            </>
          ) : (
            <>
              <div className="login-field">
                <span className="login-field__icon"><UserIcon /></span>
                <input
                  data-testid="register-username"
                  className="login-field__input"
                  type="text"
                  placeholder="账号（字母开头，3~32 位）"
                  value={regUsername}
                  onChange={(e) => setRegUsername(e.target.value)}
                  autoComplete="username"
                />
              </div>
              <div className="login-field">
                <span className="login-field__icon"><UserIcon /></span>
                <input
                  data-testid="register-name"
                  className="login-field__input"
                  type="text"
                  placeholder="称呼（选填）"
                  value={regName}
                  onChange={(e) => setRegName(e.target.value)}
                />
              </div>
              <div className="login-field">
                <span className="login-field__icon"><MailIcon /></span>
                <input
                  data-testid="register-email"
                  className="login-field__input"
                  type="email"
                  placeholder="邮箱（选填，用于日后找回密码）"
                  value={regEmail}
                  onChange={(e) => setRegEmail(e.target.value)}
                  autoComplete="email"
                />
              </div>
              <div className="login-field">
                <span className="login-field__icon"><LockIcon /></span>
                <input
                  data-testid="register-password"
                  className="login-field__input"
                  type={showPwd ? 'text' : 'password'}
                  placeholder="密码（至少 8 位）"
                  value={regPassword}
                  onChange={(e) => setRegPassword(e.target.value)}
                  autoComplete="new-password"
                />
                <button
                  type="button"
                  className="login-field__eye"
                  onClick={() => setShowPwd((v) => !v)}
                  aria-label={showPwd ? '隐藏密码' : '显示密码'}
                >
                  {showPwd ? <EyeOffIcon /> : <EyeIcon />}
                </button>
              </div>
              <div className="login-field">
                <span className="login-field__icon"><LockIcon /></span>
                <input
                  data-testid="register-confirm"
                  className="login-field__input"
                  type={showPwd ? 'text' : 'password'}
                  placeholder="确认密码"
                  value={regConfirm}
                  onChange={(e) => setRegConfirm(e.target.value)}
                  autoComplete="new-password"
                />
              </div>
              <div className="login-field">
                <span className="login-field__icon"><TicketIcon /></span>
                <input
                  data-testid="register-invite"
                  className="login-field__input"
                  type="text"
                  placeholder="邀请码（向对接人索取）"
                  value={regInvite}
                  onChange={(e) => setRegInvite(e.target.value)}
                />
              </div>
            </>
          )}

        <button
          data-testid={mode === 'login' ? 'login-submit' : 'register-submit'}
          className="login-btn"
          type="submit"
          disabled={loading}
        >
          {loading ? <span className="login-btn__spinner" /> : (mode === 'login' ? '登录' : '注册并登录')}
        </button>

        {/* 网页版切换登录/注册（ORS-1250）：微信内不显示（微信用户走 OAuth 无需注册） */}
        {!isWechat && (
          <button
            type="button"
            data-testid="login-mode-toggle"
            className="login-card__hint"
            style={{ background: 'none', border: 'none', padding: '8px 0 0', cursor: 'pointer', width: '100%' }}
            onClick={() => { setMode(mode === 'login' ? 'register' : 'login'); setShowPwd(false); }}
          >
            {mode === 'login' ? '没有账号？使用邀请码注册' : '已有账号？返回登录'}
          </button>
        )}

        {/* 其他登录方式（ORS-1521）：谷歌（OAuth 弹窗直连）+ 微信扫码（开放平台 qrconnect，未配置时自动隐藏） */}
        {!isWechat && mode === 'login' && (
          <>
            <div className="login-divider">其他登录方式</div>
            <GoogleLoginButton onCredential={handleGoogleCredential} />
            <WechatQrLoginButton onTicket={handleWechatQrTicket} />
          </>
        )}

        {WECHAT_CONFIG.loginEnabled && isWechat && (
          <button
            type="button"
            className="login-btn"
            style={{ marginTop: 12, background: '#07c160' }}
            onClick={() => {
              const state = buildStateFromPath(from);
              window.location.href = buildWechatAuthUrl(state);
            }}
          >
            使用微信登录
          </button>
        )}
      </form>

        {/* 隐私政策与服务条款（ORS-1521）：登录方式底部小字，主流网站做法；
            用 BASE_URL 拼绝对路径（/p/app/privacy.html、/t/app/privacy.html），避免嵌套路由下相对路径解析错位 */}
        <p className="login-card__hint">
          <a href={`${import.meta.env.BASE_URL}privacy.html`} target="_blank" rel="noreferrer" style={{ color: '#1a73e8' }}>
            隐私政策与服务条款
          </a>
        </p>

        {/* 网页版（浏览器）提示：公众号用户的正确入口是微信菜单（ORS-1250/E7 缓解） */}
        {!isWechat && WECHAT_CONFIG.loginEnabled && (
          <p className="login-card__hint">公众号用户请在微信内打开本页，可自动登录</p>
        )}
        {!isWechat && (
          <p className="login-card__hint">USP 账号登录需先在个人中心设置 USP 密码</p>
        )}
        <p className="login-card__foot">© OpenRobotService · {isWechat ? '服务号 H5' : 'Web'}</p>
      </div>
    </div>
  );
}
