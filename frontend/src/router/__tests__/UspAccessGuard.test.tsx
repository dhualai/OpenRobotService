import { act, render, screen } from '@testing-library/react';
import { MemoryRouter, Route, Routes } from 'react-router-dom';
import { beforeEach, describe, expect, it } from 'vitest';
import { useAuthStore } from '@/stores/auth';
import { UspAccessGuard } from '../UspAccessGuard';

function renderGuard() {
  render(<MemoryRouter initialEntries={['/admin/usp']}><Routes>
    <Route path="/admin/usp" element={<UspAccessGuard><p>USP content</p></UspAccessGuard>} />
    <Route path="/no-permission" element={<p>Access denied</p>} />
  </Routes></MemoryRouter>);
}

describe('USP route access', () => {
  beforeEach(() => useAuthStore.setState({
    isLoggedIn: true, isLoading: false, isAdmin: false, uspProductAccess: false, uspAccessLoading: false,
  }));

  it('denies direct navigation even for an administrator', () => {
    useAuthStore.setState({ isAdmin: true, permissions: ['admin'] });
    renderGuard();
    expect(screen.getByText('Access denied')).toBeInTheDocument();
    expect(screen.queryByText('USP content')).not.toBeInTheDocument();
  });

  it('allows the effective grant from the backend', () => {
    useAuthStore.setState({ uspProductAccess: true });
    renderGuard();
    expect(screen.getByText('USP content')).toBeInTheDocument();
  });

  it('waits for the current profile instead of redirecting during hydration', () => {
    useAuthStore.setState({ uspAccessLoading: true });
    renderGuard();
    expect(screen.queryByText('Access denied')).not.toBeInTheDocument();
    expect(screen.queryByText('USP content')).not.toBeInTheDocument();
    act(() => useAuthStore.setState({ uspAccessLoading: false, uspProductAccess: true }));
    expect(screen.getByText('USP content')).toBeInTheDocument();
  });
});
