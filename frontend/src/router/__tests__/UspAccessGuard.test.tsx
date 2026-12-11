import { act, render, screen } from '@testing-library/react';
import { MemoryRouter, Route, Routes } from 'react-router-dom';
import { beforeEach, describe, expect, it } from 'vitest';
import { useAuthStore } from '@/stores/auth';
import { UspAccessGuard } from '../UspAccessGuard';

function renderGuard(product = 'usp') {
  render(<MemoryRouter initialEntries={[`/admin/${product}`]}><Routes>
    <Route path={`/admin/${product}`} element={<UspAccessGuard><p>USP content</p></UspAccessGuard>} />
    <Route path="/no-permission" element={<p>Access denied</p>} />
  </Routes></MemoryRouter>);
}

describe('USP route access', () => {
  beforeEach(() => useAuthStore.setState({
    isLoggedIn: true, isLoading: false, isAdmin: false, uspProductAccess: false, uspAccessLoading: false,
  }));

  it.each(['usp', 'ors'])('denies %s direct navigation even for an administrator', (product) => {
    useAuthStore.setState({ isAdmin: true, permissions: ['admin'] });
    renderGuard(product);
    expect(screen.getByText('Access denied')).toBeInTheDocument();
    expect(screen.queryByText('USP content')).not.toBeInTheDocument();
  });

  it.each(['usp', 'ors'])('allows %s with the effective grant from the backend', (product) => {
    useAuthStore.setState({ uspProductAccess: true });
    renderGuard(product);
    expect(screen.getByText('USP content')).toBeInTheDocument();
  });

  it.each(['usp', 'ors'])('waits for the current profile for %s instead of redirecting during hydration', (product) => {
    useAuthStore.setState({ uspAccessLoading: true });
    renderGuard(product);
    expect(screen.queryByText('Access denied')).not.toBeInTheDocument();
    expect(screen.queryByText('USP content')).not.toBeInTheDocument();
    act(() => useAuthStore.setState({ uspAccessLoading: false, uspProductAccess: true }));
    expect(screen.getByText('USP content')).toBeInTheDocument();
  });
});
