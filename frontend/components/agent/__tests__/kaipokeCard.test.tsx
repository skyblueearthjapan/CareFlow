/**
 * カイポケの確認を人に渡すカード: 会話のイベント → 画面。
 * つながったかは中継が決めるので、画面は見に行ってもらうだけ(自分で済みにしない)。
 */
import * as React from 'react';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { fireEvent, render, screen, waitFor } from '@testing-library/react';

const m = vi.hoisted(() => ({
  role: 'admin',
  fetcher: vi.fn(),
  check: vi.fn(),
  cancel: vi.fn(),
  live: {} as Record<string, unknown>,
  cached: null as Record<string, unknown> | null,
}));
vi.mock('next-auth/react', () => ({
  useSession: () => ({
    data: { user: { role: m.role }, accessToken: 'tok', refreshToken: 'ref' },
    status: 'authenticated',
  }),
}));
vi.mock('@/lib/api/fetcher', () => ({ fetcher: m.fetcher, refreshAccessToken: vi.fn() }));
vi.mock('sonner', () => ({ toast: { success: vi.fn(), error: vi.fn() } }));
vi.mock('../AgentProvider', () => ({
  useAgent: () => ({
    answer: vi.fn(),
    decide: vi.fn(),
    undo: vi.fn(),
    kaipokeCheck: m.check,
    kaipokeCancel: m.cancel,
  }),
  useAgentMaybe: () => null,
}));

import { Conversation } from '../Conversation';
import { agentReducer, initialStore, plansOf } from '../reducer';
import { HttpRelay } from '../relay';
import type { AgentEvent, SessionView } from '../types';

const REQUEST = {
  type: 'kaipoke.assist.request',
  card_id: 'kw_1',
  can_assist: true,
  lost: false,
} as const;
const connected = { type: 'kaipoke.assist.result', card_id: 'kw_1', state: 'connected' } as const;
const IDLE = { type: 'status', state: 'idle' } as const;

function sessionOf(...evs: Array<Record<string, unknown>>): SessionView {
  const s0 = agentReducer(initialStore, {
    type: 'sessions',
    list: [{ id: 's1', title: 't', last_active_at: '2026-12-26T00:00:00Z' }],
  });
  return evs.reduce(
    (s, e, i) =>
      agentReducer(s, {
        type: 'event',
        sessionId: 's1',
        ev: { seq: i + 1, ...e } as unknown as AgentEvent,
      }),
    s0,
  ).sessions['s1']!;
}

const page = (client: QueryClient, onEsc: () => void, ...evs: Array<Record<string, unknown>>) => (
  <QueryClientProvider client={client}>
    <div onKeyDown={(e) => e.key === 'Escape' && onEsc()}>
      <Conversation session={sessionOf(...evs)} onOpenPlan={() => {}} />
    </div>
  </QueryClientProvider>
);
function show(...evs: Array<Record<string, unknown>>) {
  const client = new QueryClient();
  if (m.cached) client.setQueryData(['integrations', 'live'], m.cached);
  const onEsc = vi.fn();
  const r = render(page(client, onEsc, ...evs));
  return { client, onEsc, next: (...more: typeof evs) => r.rerender(page(client, onEsc, ...more)) };
}

const stopped = {
  reachable: true,
  humanCheck: { blocked: true },
  humanAssist: { enabled: true, active: false },
};
const PASS = '確認を通してつなぐ';
const OFF = '連携は止まっています。急ぐ予定は、保存した CSV から取り込めます。';

beforeEach(() => {
  vi.clearAllMocks();
  m.role = 'admin';
  m.live = stopped;
  m.cached = null;
  m.fetcher.mockImplementation(async (path: string) => {
    if (path.startsWith('/api/v1/integrations/live')) return m.live;
    if (path.endsWith('/assist')) return { assistId: 'a-1', state: 'starting' };
    return { state: 'starting' };
  });
});

describe('会話の状態', () => {
  it('カードは 1 枚だけ。同じカードがまた来たら下へ出し直す', () => {
    const s = sessionOf(REQUEST, { type: 'user.message', text: 'まだですか' }, REQUEST);
    expect(s.items.map((i) => i.kind)).toEqual(['user', 'kaipoke']);
  });

  it('待っている間は「決めてほしいもの」に入り、済んだら外れる', () => {
    expect(sessionOf(REQUEST, IDLE).needs_you).toBe(true);
    expect(sessionOf(REQUEST, IDLE, connected).needs_you).toBe(false);
  });
});

describe('カイポケの確認のカード', () => {
  it('ボタンを押すと、連携のページと同じ窓が開く。窓の Esc は小窓まで届かない', async () => {
    const { onEsc } = show(REQUEST);
    expect(screen.getByText('カイポケにつなぐには、確認が要ります')).toBeInTheDocument();
    expect(screen.getByText('カイポケの確認は、パソコンで行ってください。')).toHaveClass(
      'sm:[@media(any-pointer:fine)]:hidden',
    );
    fireEvent.click(screen.getByRole('button', { name: '確認を通してつなぐ' }));
    const dialog = await screen.findByRole('dialog');
    expect(screen.getByText('この確認は、必ずご自身で操作してください。')).toBeInTheDocument();
    expect(screen.getByTestId('rk-kaipoke')).toHaveAttribute('data-assisting', 'true');
    fireEvent.keyDown(dialog, { key: 'Escape' });
    expect(onEsc).not.toHaveBeenCalled();
    expect(m.check).not.toHaveBeenCalled();
  });

  it('確認の途中で「つながった」が先に届いても、窓を消さない(やめたことにしない)', async () => {
    const { next } = show(REQUEST);
    fireEvent.click(screen.getByRole('button', { name: '確認を通してつなぐ' }));
    await screen.findByRole('dialog');
    next(REQUEST, connected);
    expect(screen.getByRole('dialog')).toBeInTheDocument();
    expect(m.fetcher.mock.calls.some(([p]) => String(p).endsWith('/cancel'))).toBe(false);
  });

  it('つながって見えたら中継に見に行ってもらう。済みにするのは中継の返事だけ', async () => {
    m.live = { reachable: true, humanCheck: { blocked: false }, humanAssist: { enabled: true } };
    show(REQUEST);
    await waitFor(() => expect(m.check).toHaveBeenCalled());
    expect(screen.getByRole('status')).toHaveTextContent('つながったかを確かめています');
    expect(screen.queryByText('カイポケにつながりました')).toBeNull();
    expect(screen.queryByRole('button', { name: PASS })).toBeNull();
  });

  it('ほかの人が確認中・連携が読めないときは、見に行かない', async () => {
    m.live = {
      reachable: true,
      humanCheck: { blocked: false },
      humanAssist: { enabled: true, active: true },
    };
    show(REQUEST);
    expect(await screen.findByText(/ほかの人が確認中です/)).toBeInTheDocument();
    expect(m.check).not.toHaveBeenCalled();
  });

  it('旗が切のときはボタンを出さない', () => {
    show({ ...REQUEST, can_assist: false });
    expect(screen.getByText(OFF)).toBeInTheDocument();
    expect(screen.queryByRole('button', { name: PASS })).toBeNull();
  });

  it('出した後に旗が切になったら、ボタンを引っ込める', async () => {
    m.live = { reachable: true, humanCheck: { blocked: true } };
    show(REQUEST);
    expect(await screen.findByText(OFF)).toBeInTheDocument();
    expect(screen.queryByRole('button', { name: PASS })).toBeNull();
  });

  it('カードが出る前に読んだ古い状態では決めない', () => {
    m.cached = { ...stopped, humanCheck: { blocked: false } };
    show({ ...REQUEST, can_assist: false });
    expect(screen.getByText(OFF)).toBeInTheDocument();
    expect(m.check).not.toHaveBeenCalled();
  });

  it('管理者でない人にはボタンを出さない', () => {
    m.role = 'staff';
    show(REQUEST);
    expect(screen.queryByRole('button', { name: PASS })).toBeNull();
  });

  it.each([
    ['管理者', 'admin', true],
    ['旗が切', 'admin', false],
    ['管理者でない人', 'staff', true],
  ])('待っている間は［続けない］で取りやめられる(%s)', async (_, role, can_assist) => {
    m.role = role;
    if (!can_assist) m.live = { reachable: true, humanCheck: { blocked: true } };
    m.cancel.mockResolvedValue(undefined);
    show({ ...REQUEST, can_assist });
    const b = screen.getByRole('button', { name: '続けない' });
    fireEvent.click(b);
    fireEvent.click(b);
    await waitFor(() => expect(b).toBeDisabled());
    expect(m.cancel).toHaveBeenCalledTimes(1);
    expect(m.cancel).toHaveBeenCalledWith('kw_1');
  });

  it('［続けない］が届かなかったら、そう伝えて、もう一度押せるようにする', async () => {
    m.cancel.mockRejectedValue(new Error('x'));
    show(REQUEST);
    fireEvent.click(screen.getByRole('button', { name: '続けない' }));
    expect(await screen.findByRole('alert')).toHaveTextContent('まだやめられていません');
    expect(screen.getByRole('button', { name: '続けない' })).toBeEnabled();
  });

  it('続けないことにしたカード', () => {
    show(REQUEST, { ...connected, state: 'cancelled' });
    expect(screen.getByText('カイポケの続きは、やめました')).toBeInTheDocument();
    expect(screen.getByText(/前の了承は、もう使われません/)).toBeInTheDocument();
    expect(screen.queryByRole('button')).toBeNull();
  });

  it('済んだカードは、開き直してもボタンを出さず、連携の状態も読まない', () => {
    show(REQUEST, connected);
    expect(screen.getByText('カイポケにつながりました')).toBeInTheDocument();
    expect(screen.queryByText(/確認が要ります/)).toBeNull();
    expect(screen.queryByRole('button')).toBeNull();
    expect(m.fetcher).not.toHaveBeenCalled();
  });

  it('待つのをやめたカード', () => {
    show(REQUEST, { ...connected, state: 'expired' });
    expect(screen.getByText(/待つのをやめました/)).toBeInTheDocument();
    expect(screen.queryByRole('button')).toBeNull();
  });
});

it('中継への頼み方: 会話の番号だけを送る', async () => {
  const f = vi.fn(async () => new Response('{"connected":false}'));
  vi.stubGlobal('fetch', f);
  await new HttpRelay(() => 't').kaipokeCheck('s1');
  expect(f).toHaveBeenCalledWith(
    '/agent-relay/sessions/s1/kaipoke-check',
    expect.objectContaining({ method: 'POST', body: '{}' }),
  );
  await new HttpRelay(() => 't').kaipokeCancel('s1', 'kw_1');
  expect(f).toHaveBeenLastCalledWith(
    '/agent-relay/sessions/s1/kaipoke-cancel',
    expect.objectContaining({ method: 'POST', body: '{"card_id":"kw_1"}' }),
  );
  vi.unstubAllGlobals();
});

describe('カイポケを読む・送る・取り込む了承のカード', () => {
  const plan = (purpose?: string) => ({
    type: 'plan',
    plan_id: 'p1',
    version: 1,
    title: 'カイポケを読む（10/12〜10/18 の週）',
    summary: [
      'カイポケを読んで確かめます（10/12〜10/18 の週）。らく助の予定も、カイポケの予定も変わりません。',
      '見るもの: 送る前の違い',
    ],
    status: 'draft',
    ...(purpose ? { purpose } : {}),
  });
  const ask = { type: 'approval.request', kind: 'apply', version: 1, plan_id: 'p1' };
  const decided = (decision: string) => ({
    type: 'approval.result',
    kind: 'apply',
    version: 1,
    decision,
  });
  const show = (...evs: Array<Record<string, unknown>>) =>
    render(page(new QueryClient(), vi.fn(), ...evs));

  it('読む了承は、読むだけと分かる文とボタンで、カードは 1 枚だけ', () => {
    show(plan('read'), ask);
    expect(screen.getByText('カイポケを読んでもよいですか？')).toBeInTheDocument();
    expect(screen.getAllByText(/らく助の予定も、カイポケの予定も変わりません/)).toHaveLength(1);
    expect(screen.getByRole('button', { name: 'カイポケを読む' })).toBeInTheDocument();
    expect(screen.queryByText(/反映/)).toBeNull();
    expect(screen.queryByRole('button', { name: '案を開く' })).toBeNull();
    expect(plansOf(sessionOf(plan('read'), ask))).toEqual([]);
  });

  it.each([
    ['approve', '読むことをお願いされました'],
    ['reject', '読まずに止めました'],
  ])('決まった後はボタンが無い(%s)', (d, text) => {
    show(plan('read'), ask, decided(d));
    expect(screen.getByText(new RegExp(text))).toBeInTheDocument();
    expect(screen.queryByRole('button', { name: 'カイポケを読む' })).toBeNull();
  });

  it.each([
    ['send', /この内容をカイポケへ送ります。らく助の予定は変わりません/],
    ['import', /カイポケの内容を取り込んで、らく助の予定が変わります/],
    [undefined, /カイポケへはまだ送りません/], // ふつうの案と、種類を返さない古い中継
  ])('書く了承は、何が変わるかを言う(%s)', (purpose, text) => {
    show(plan(purpose), ask);
    expect(screen.getByText(text)).toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'この案で反映する' })).toBeInTheDocument();
  });
});
