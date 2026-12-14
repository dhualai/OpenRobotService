// 个人信息中心 —— 固定在 Navbar 右上角的用户入口
// 触发器：有头像显示头像缩略图，否则显示 UserCircleIcon（tdesign 图标）。
// 点击从顶部弹出面板：头像（点击可更换）/ 姓名（点击铅笔可编辑）/ 用户 ID / 退出登录。
// 复用 api/profile.ts 的 getMyProfile / updateMyProfile / uploadAvatar / avatarUrl，无需后端改动。
import { useEffect, useRef, useState } from 'react';
import { useNavigate } from 'react-router-dom';
import { Popup, Button, Toast } from 'tdesign-mobile-react';
import ClearableInput from '@/shared/components/ClearableInput';
import AvatarImg from '@/shared/components/AvatarImg';
import { UserCircleIcon, CameraIcon, LogoutIcon, EditIcon, CheckIcon, CloseIcon } from 'tdesign-icons-react';
import { useAuthStore } from '@/stores/auth';
import { getMyProfile, updateMyProfile, uploadAvatar, avatarUrl } from '@/api/profile';
import { getClientMode } from '@/shared/utils/clientMode';
import { createRequest } from '@/api/client';
import API_CONFIG from '@/config/api';

const ALLOWED_TYPES = ['image/jpeg', 'image/png', 'image/webp', 'image/gif'];
const MAX_SIZE = 5 * 1024 * 1024; // 5MB
const MAX_NAME_LENGTH = 20;

export default function UserAvatarMenu() {
  const navigate = useNavigate();
  const { username, name, avatarResourceId, setProfile, logout } = useAuthStore();
  const [visible, setVisible] = useState(false);
  const [previewVisible, setPreviewVisible] = useState(false);
  const [uploading, setUploading] = useState(false);
  const [editingName, setEditingName] = useState(false);
  const [newName, setNewName] = useState('');
  const [savingName, setSavingName] = useState(false);
  const fileInputRef = useRef<HTMLInputElement>(null);
  // 自助修改密码（ORS-1250）：面板内二级视图。微信账号（wechat_*）的自定义密码
  // 会被其下次微信静默登录自动重置回系统值，故对微信用户隐藏此入口。
  const [panelView, setPanelView] = useState<'main' | 'password'>('main');
  const [oldPwd, setOldPwd] = useState('');
  const [newPwd, setNewPwd] = useState('');
  const [confirmPwd, setConfirmPwd] = useState('');
  const [pwdSaving, setPwdSaving] = useState(false);

  const isWechatAccount = (username || '').startsWith('wechat_');

  const handleChangePassword = async () => {
    if (!oldPwd || !newPwd || !confirmPwd) {
      Toast({ message: '请填写完整', theme: 'warning' });
      return;
    }
    if (newPwd.length < 8) {
      Toast({ message: '新密码至少 8 位', theme: 'warning' });
      return;
    }
    if (newPwd !== confirmPwd) {
      Toast({ message: '两次输入的新密码不一致', theme: 'warning' });
      return;
    }
    setPwdSaving(true);
    try {
      const request = createRequest(API_CONFIG.AUTH.BASE_URL, '认证服务');
      await request('/change-password', {
        method: 'POST',
        body: JSON.stringify({ old_password: oldPwd, new_password: newPwd }),
      });
      Toast({ message: '密码已更新', theme: 'success' });
      setPanelView('main');
      setOldPwd(''); setNewPwd(''); setConfirmPwd('');
    } catch (err) {
      Toast({ message: `修改失败: ${err instanceof Error ? err.message : '未知错误'}`, theme: 'error' });
    } finally {
      setPwdSaving(false);
    }
  };

  // 打开面板时拉取最新昵称（头像 id 不在此覆盖——见下注释）
  useEffect(() => {
    if (!visible) return;
    (async () => {
      try {
        const profile = await getMyProfile();
        // 仅刷新昵称；头像 id 已由登录/刷新时 fetchUserDetails（/users/{username}/detail）写入 store，
        // 与 /auth/me 同源，无需重复覆盖——避免 /auth/me 返回 null 时把 store 里正确的头像 id 清空，
        // 导致「打开面板头像显示一下又变回图标」。
        setProfile({ name: profile.name || undefined });
      } catch { /* 静默失败，展示 store 已有信息 */ }
    })();
  }, [visible, setProfile]);

  const handlePickAvatar = () => {
    if (uploading) return;
    fileInputRef.current?.click();
  };

  const handleFileChange = async (e: React.ChangeEvent<HTMLInputElement>) => {
    const file = e.target.files?.[0];
    e.target.value = ''; // 允许重复选择同一文件
    if (!file) return;
    if (!ALLOWED_TYPES.includes(file.type)) {
      Toast({ message: '仅支持 JPG/PNG/WebP/GIF 图片', theme: 'warning' });
      return;
    }
    if (file.size > MAX_SIZE) {
      Toast({ message: '图片不能超过 5MB', theme: 'warning' });
      return;
    }
    setUploading(true);
    try {
      const resource = await uploadAvatar(file, username);
      await updateMyProfile(username, { avatar_resource_id: resource.id });
      setProfile({ avatarResourceId: resource.id });
      Toast({ message: '头像已更新', theme: 'success' });
    } catch (err) {
      Toast({ message: `上传失败: ${err instanceof Error ? err.message : ''}`, theme: 'error' });
    } finally {
      setUploading(false);
    }
  };

  // 姓名编辑：进入编辑态时以当前姓名填充输入框
  const handleStartEditName = () => {
    setNewName(name || '');
    setEditingName(true);
  };

  const handleCancelEditName = () => {
    setEditingName(false);
    setNewName('');
  };

  const handleSaveName = async () => {
    const trimmed = newName.trim();
    if (!trimmed) {
      Toast({ message: '姓名不能为空', theme: 'warning' });
      return;
    }
    if (trimmed === name) {
      setEditingName(false);
      return;
    }
    setSavingName(true);
    try {
      await updateMyProfile(username, { name: trimmed });
      setProfile({ name: trimmed });
      setEditingName(false);
      Toast({ message: '姓名已更新', theme: 'success' });
    } catch (err) {
      Toast({ message: `保存失败: ${err instanceof Error ? err.message : ''}`, theme: 'error' });
    } finally {
      setSavingName(false);
    }
  };

  const handleLogout = () => {
    setVisible(false);
    logout();
    navigate('/login?reason=logout', { replace: true });
  };

  const displayName = name || username || '用户';
  const avatarSrc = avatarResourceId ? avatarUrl(avatarResourceId) : '';

  return (
    <>
      {/* 隐藏的文件选择器 */}
      <input
        ref={fileInputRef}
        type="file"
        accept="image/jpeg,image/png,image/webp,image/gif"
        style={{ display: 'none' }}
        onChange={handleFileChange}
      />

      {/* Navbar 右上角触发器 */}
      <button
        className="user-avatar-menu__trigger"
        onClick={() => setVisible(true)}
        aria-label="个人信息中心"
      >
        <AvatarImg
          className="user-avatar-menu__thumb"
          src={avatarSrc}
          alt="头像"
          fallback={<UserCircleIcon size="24px" />}
        />
      </button>

      {/* 个人信息面板（顶部弹出） */}
      <Popup visible={visible} placement="top" onVisibleChange={setVisible}>
        <div className="user-panel">
          <div className="user-panel__profile">
            <button className="user-panel__avatar" onClick={handlePickAvatar} aria-label="更换头像">
              <AvatarImg
                src={avatarSrc}
                alt="头像"
                onClick={(e) => {
                  e.stopPropagation();
                  setPreviewVisible(true);
                }}
                fallback={<UserCircleIcon size="56px" />}
              />
              <span
                className="user-panel__avatar-badge"
                onClick={(e) => {
                  e.stopPropagation();
                  handlePickAvatar();
                }}
              >
                <CameraIcon size="12px" />
              </span>
            </button>
            <div className="user-panel__info">
              {editingName ? (
                <div className="user-panel__name-edit">
                  <ClearableInput
                    value={newName}
                    onChange={(v) => setNewName(String(v))}
                    placeholder="请输入姓名"
                    maxlength={MAX_NAME_LENGTH}
                    disabled={savingName}
                  />
                  <button
                    className="user-panel__name-action user-panel__name-action--confirm"
                    onClick={handleSaveName}
                    disabled={savingName}
                    aria-label="确认修改"
                  >
                    <CheckIcon size="18px" />
                  </button>
                  <button
                    className="user-panel__name-action"
                    onClick={handleCancelEditName}
                    disabled={savingName}
                    aria-label="取消修改"
                  >
                    <CloseIcon size="18px" />
                  </button>
                </div>
              ) : (
                <div className="user-panel__name-row">
                  <span className="user-panel__name">{displayName}</span>
                  <button
                    className="user-panel__name-edit-btn"
                    onClick={handleStartEditName}
                    aria-label="编辑姓名"
                  >
                    <EditIcon size="15px" />
                  </button>
                </div>
              )}
              <div className="user-panel__id">ID: {username || '-'}</div>
            </div>
          </div>

          <div className="user-panel__hint">
            {uploading ? '头像上传中…' : '点击头像可更换'}
          </div>

          {/* 修改密码（ORS-1250）：账密账号可见；微信账号隐藏（自定义密码会被自动登录重置） */}
          {panelView === 'main' && !isWechatAccount && (
            <Button
              block
              theme="primary"
              variant="outline"
              data-testid="change-password-entry"
              style={{ marginBottom: 8 }}
              onClick={() => setPanelView('password')}
            >
              修改密码
            </Button>
          )}

          {panelView === 'password' && (
            <div data-testid="change-password-form" style={{ marginBottom: 8 }}>
              <ClearableInput value={oldPwd} onChange={(v) => setOldPwd(String(v))} placeholder="当前密码" type="password" style={{ marginBottom: 6 }} />
              <ClearableInput value={newPwd} onChange={(v) => setNewPwd(String(v))} placeholder="新密码（至少 8 位）" type="password" style={{ marginBottom: 6 }} />
              <ClearableInput value={confirmPwd} onChange={(v) => setConfirmPwd(String(v))} placeholder="确认新密码" type="password" style={{ marginBottom: 6 }} />
              <div style={{ display: 'flex', gap: 8 }}>
                <Button block variant="outline" disabled={pwdSaving} onClick={() => { setPanelView('main'); setOldPwd(''); setNewPwd(''); setConfirmPwd(''); }}>
                  返回
                </Button>
                <Button block theme="primary" disabled={pwdSaving} data-testid="change-password-submit" onClick={handleChangePassword}>
                  {pwdSaving ? '提交中…' : '确认修改'}
                </Button>
              </div>
            </div>
          )}

          {/* 我的奖励（微信商家转账提现）仅微信内展示；网页版隐藏入口（ORS-1250/E13） */}
          {panelView === 'main' && getClientMode() === 'wechat' && (
            <Button
              block
              theme="primary"
              variant="outline"
              style={{ marginBottom: 8 }}
              onClick={() => {
                setVisible(false);
                navigate('/rewards');
              }}
            >
              我的奖励
            </Button>
          )}

          {/* 我的知识投稿（ORS-1332）：查看审核状态/奖励，修改驳回稿 */}
          {panelView === 'main' && (
            <Button
              block
              theme="primary"
              variant="outline"
              style={{ marginBottom: 8 }}
              onClick={() => {
                setVisible(false);
                navigate('/knowledge/mine');
              }}
            >
              我的知识投稿
            </Button>
          )}

          <Button
            block
            theme="primary"
            variant="outline"
            style={{ marginBottom: 8 }}
            onClick={() => {
              setVisible(false);
              navigate('/admin/profile');
            }}
          >
            完善个人资料
          </Button>

          <Button
            block
            theme="danger"
            variant="outline"
            icon={<LogoutIcon size="18px" />}
            onClick={handleLogout}
          >
            退出登录
          </Button>
        </div>
      </Popup>

      {/* 头像全屏预览：点击上传后的头像图片进入，点击遮罩关闭 */}
      {previewVisible && avatarSrc && (
        <div className="avatar-fullscreen" onClick={() => setPreviewVisible(false)}>
          <AvatarImg
            className="avatar-fullscreen__img"
            src={avatarSrc}
            alt="头像大图"
            fallback={<UserCircleIcon size="96px" />}
          />
        </div>
      )}
    </>
  );
}
