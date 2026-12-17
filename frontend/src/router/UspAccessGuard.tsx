import type { ReactNode } from 'react';
import { Navigate } from 'react-router-dom';
import { useAuthStore } from '@/stores/auth';

export function UspAccessGuard({ children }: { children: ReactNode }) {
  const { isLoggedIn, isLoading, uspProductAccess, uspAccessLoading } = useAuthStore();
  if (isLoading || uspAccessLoading) return null;
  if (!isLoggedIn || !uspProductAccess) return <Navigate to="/no-permission" replace />;
  return <>{children}</>;
}
