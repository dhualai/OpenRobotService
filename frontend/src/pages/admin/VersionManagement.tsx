import { Suspense } from 'react';
import { ArrowLeft } from 'lucide-react';
import { Link, NavLink, Outlet } from 'react-router-dom';
import { useAuthStore } from '@/stores/auth';
import './VersionManagement.css';

export default function VersionManagement() {
  const { uspProductAccess, uspAccessLoading } = useAuthStore();

  return (
    <div className="version-management">
      <header className="version-management__header">
        <Link to="/admin" aria-label="返回后台管理" className="version-management__back">
          <ArrowLeft size={20} aria-hidden="true" />
        </Link>
        <h1>版本管理</h1>
        <nav aria-label="版本管理页面" className="version-management__nav">
          {!uspAccessLoading && uspProductAccess && <>
            <NavLink to="release">USP Release</NavLink>
            <NavLink to="features">USP 功能表</NavLink>
          </>}
        </nav>
      </header>
      <div className="version-management__content">
        <Suspense fallback={<div role="status">加载中…</div>}>
          <Outlet />
        </Suspense>
      </div>
    </div>
  );
}
