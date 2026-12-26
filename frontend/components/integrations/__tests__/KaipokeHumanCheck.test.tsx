import { beforeEach, describe, expect, it, vi } from 'vitest';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { render, screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';

const m = vi.hoisted(() => ({
  role: 'admin',
  fetcher: vi.fn(),
  success: vi.fn(),
  error: vi.fn(),
}));
vi.mock('next-auth/react', () => ({
  useSession: () => ({ data: { user: { role: m.role } }, status: 'authenticated' }),
}));
vi.mock('@/lib/api/fetcher', () => ({ fetcher: m.fetcher }));
vi.mock('sonner', () => ({ toast: { success: m.success, error: m.error } }));

import { ApiError } from '@/lib/api-client';

import { KaipokeHumanCheckNotice } from '../KaipokeHumanCheck';

const show = () =>
  render(
    <QueryClientProvider client={new QueryClient()}>
      <KaipokeHumanCheckNotice blocked since="2026-12-26T05:05:00Z" csvHref="#trouble-csv" />
    </QueryClientProvider>,
  );

beforeEach(() => {
  vi.clearAllMocks();
  m.role = 'admin';
});

describe('KaipokeHumanCheckNotice', () => {
  it('理由と CSV の入口を出し、確かめの窓を通ってから停止を解く', async () => {
    m.fetcher.mockResolvedValue({ blocked: false, since: null });
    const user = userEvent.setup();
    show();
    expect(
      screen.getByText('カイポケの確認画面が出たため、連携を止めています'),
    ).toBeInTheDocument();
    expect(screen.getByTestId('kaipoke-human-check-csv')).toHaveAttribute('href', '#trouble-csv');
    await user.click(screen.getByTestId('kaipoke-human-check-clear'));
    expect(m.fetcher).not.toHaveBeenCalled();
    expect(
      screen.getByText(/カイポケから自動の連携を続けてよいと回答をもらってから/),
    ).toBeInTheDocument();
    await user.click(screen.getByRole('button', { name: '停止を解く' }));
    await waitFor(() => expect(m.success).toHaveBeenCalled());
    expect(m.fetcher).toHaveBeenCalledWith(
      '/api/v1/integrations/human-check/clear',
      expect.objectContaining({ method: 'POST' }),
    );
  });

  it('解けなかったときは、サーバーの理由を出す', async () => {
    m.fetcher.mockRejectedValue(new ApiError('API 502', 502, { detail: 'つながりません' }));
    const user = userEvent.setup();
    show();
    await user.click(screen.getByTestId('kaipoke-human-check-clear'));
    await user.click(screen.getByRole('button', { name: '停止を解く' }));
    await waitFor(() => expect(m.error).toHaveBeenCalledWith('つながりません'));
  });

  it('管理者でない人には、停止を解くボタンを出さない', () => {
    m.role = 'staff';
    show();
    expect(screen.queryByTestId('kaipoke-human-check-clear')).toBeNull();
  });
});
