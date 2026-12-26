/**
 * ［確認を通してつなぐ］の窓 (kaipoke-human-check-design-2026-12-26 案 B)。
 */
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { act, fireEvent, render, screen, waitFor } from '@testing-library/react';

const m = vi.hoisted(() => ({
  role: 'admin',
  fetcher: vi.fn(),
  success: vi.fn(),
}));
vi.mock('next-auth/react', () => ({
  useSession: () => ({
    data: { user: { role: m.role }, accessToken: 'tok', refreshToken: 'ref' },
    status: 'authenticated',
  }),
}));
vi.mock('@/lib/api/fetcher', () => ({ fetcher: m.fetcher }));
vi.mock('sonner', () => ({ toast: { success: m.success, error: vi.fn() } }));

import { ApiError } from '@/lib/api-client';

import { thinPoints, toFramePoint } from '../KaipokeAssist';
import { KaipokeHoldNote, KaipokeHumanCheckNotice } from '../KaipokeHumanCheck';

const BASE = '/api/v1/integrations/human-check/assist';
const server = {
  state: 'waiting_human',
  reason: null as string | null,
  start: null as Error | null,
  onCancel: 'cancelled',
  input: null as Error | null,
  seq: '7' as string | null,
};
const calls = (suffix: string) =>
  m.fetcher.mock.calls.filter(([path]) => path === `${BASE}${suffix}`);
const inputs = () =>
  calls('/a-1/input').map(([, init]) => JSON.parse((init as { body: string }).body));

const notice = (over: { blocked?: boolean; enabled?: boolean } = {}) => (
  <QueryClientProvider client={client}>
    <KaipokeHumanCheckNotice
      blocked={over.blocked ?? true}
      since={null}
      assist={{ enabled: over.enabled ?? true, active: false }}
      csvHref="#trouble-csv"
    />
  </QueryClientProvider>
);
let client: QueryClient;
let frameFetch: ReturnType<typeof vi.fn>;

beforeEach(() => {
  vi.clearAllMocks();
  m.role = 'admin';
  Object.assign(server, {
    state: 'waiting_human',
    reason: null,
    start: null,
    onCancel: 'cancelled',
    input: null,
    seq: '7',
  });
  client = new QueryClient();
  m.fetcher.mockImplementation(async (path: string) => {
    if (path === `${BASE}/start`) {
      if (server.start) throw server.start;
      return { assistId: 'a-1', state: 'starting' };
    }
    if (path === `${BASE}/a-1/cancel`) return { assistId: 'a-1', state: server.onCancel };
    if (path === `${BASE}/a-1`) {
      return { assistId: 'a-1', state: server.state, reason: server.reason, remainingSec: 245 };
    }
    if (server.input) throw server.input;
    return null;
  });
  frameFetch = vi.fn(
    async () =>
      new Response(new Blob(['x']), {
        status: 200,
        headers: server.seq === null ? {} : { 'X-Frame-Seq': server.seq },
      }),
  );
  vi.stubGlobal('fetch', frameFetch);
  URL.createObjectURL = vi.fn(() => 'blob:frame');
  URL.revokeObjectURL = vi.fn();
});
afterEach(() => vi.unstubAllGlobals());

const open = () => fireEvent.click(screen.getByTestId('kaipoke-assist-open'));

/** 写し 1280x720 を、左上 (100, 50)・半分の大きさ (640x360) で出している。 */
async function shownFrame() {
  const img = (await screen.findByTestId('kaipoke-assist-frame')) as HTMLImageElement;
  Object.defineProperty(img, 'naturalWidth', { value: 1280, configurable: true });
  Object.defineProperty(img, 'naturalHeight', { value: 720, configurable: true });
  img.getBoundingClientRect = () => ({ left: 100, top: 50, width: 640, height: 360 }) as DOMRect;
  return img;
}
const pointer = (el: Element, type: string, clientX: number, clientY: number, button = 0) =>
  fireEvent(
    el,
    new MouseEvent(type, { bubbles: true, cancelable: true, clientX, clientY, button }),
  );

describe('座標', () => {
  it('写しを縮めても広げても、写しの画素に合わせる。外に出た分は端にする', () => {
    const frame = { width: 1280, height: 720 };
    const half = { left: 100, top: 50, width: 640, height: 360 };
    expect(toFramePoint(100, 50, half, frame)).toEqual([0, 0]);
    expect(toFramePoint(420, 230, half, frame)).toEqual([640, 360]);
    expect(toFramePoint(5000, -10, half, frame)).toEqual([1279, 0]);
    const wide = { left: 0, top: 0, width: 2560, height: 1440 };
    expect(toFramePoint(2559, 1439, wide, frame)).toEqual([1279, 719]);
    // 低い画面 (高さ 768) で、縦横比を保って縮めたとき。
    const low = { left: 300, top: 200, width: 688, height: 387 };
    expect(toFramePoint(300 + 344, 200 + 193.5, low, frame)).toEqual([640, 360]);
    expect(toFramePoint(300 + 172, 200 + 290.25, low, frame)).toEqual([320, 540]);
  });

  it('点が多いときは、始めと終わりを残して間引く', () => {
    const points = Array.from({ length: 1000 }, (_, i): [number, number] => [i, i]);
    const thin = thinPoints(points);
    expect(thin).toHaveLength(200);
    expect([thin[0], thin[199]]).toEqual([
      [0, 0],
      [999, 999],
    ]);
  });
});

describe('出し分け', () => {
  it('使えるときだけ［確認を通してつなぐ］を出し、［停止を解く］は隠す', () => {
    const { rerender } = render(notice());
    expect(screen.getByTestId('kaipoke-assist-open')).toHaveTextContent('確認を通してつなぐ');
    expect(screen.queryByTestId('kaipoke-human-check-clear')).toBeNull();
    rerender(notice({ enabled: false }));
    expect(screen.queryByTestId('kaipoke-assist-open')).toBeNull();
    expect(screen.getByTestId('kaipoke-human-check-clear')).toBeInTheDocument();
    rerender(notice({ blocked: false }));
    expect(screen.queryByTestId('kaipoke-human-check')).toBeNull();
  });

  it('管理者でない人には出さない', () => {
    m.role = 'staff';
    render(notice());
    expect(screen.queryByTestId('kaipoke-assist-open')).toBeNull();
    expect(screen.queryByTestId('kaipoke-human-check-clear')).toBeNull();
  });

  it('保っている間だけ「つながっています」と出す', () => {
    const since = new Date(2026, 11, 26, 14, 5).toISOString();
    const { rerender } = render(<KaipokeHoldNote hold={{ held: true, since }} />);
    expect(screen.getByTestId('kaipoke-hold-note')).toHaveTextContent(
      'つながっています（12/26 14:05 から）',
    );
    for (const hold of [undefined, null, { held: false, since }]) {
      rerender(<KaipokeHoldNote hold={hold} />);
      expect(screen.queryByTestId('kaipoke-hold-note')).toBeNull();
    }
  });
});

describe('確認の窓', () => {
  it('写しと残り時間を出し、押す・なぞる・文字・キーを写しの画素で順に渡し、すぐ写しを取り直す', async () => {
    render(notice());
    open();
    expect(screen.getByText('この確認は、必ずご自身で操作してください。')).toBeInTheDocument();
    const img = await shownFrame();
    expect(screen.getByTestId('kaipoke-assist-remaining')).toHaveTextContent('残り 4:05');
    expect(frameFetch).toHaveBeenCalledWith(
      `${BASE}/a-1/frame`,
      expect.objectContaining({ cache: 'no-store', headers: { Authorization: 'Bearer tok' } }),
    );

    const before = frameFetch.mock.calls.length;
    pointer(img, 'pointerdown', 420, 230);
    pointer(img, 'pointerup', 421, 230);
    await waitFor(() => expect(inputs()).toHaveLength(1));
    await waitFor(() => expect(frameFetch.mock.calls.length).toBeGreaterThan(before));

    pointer(img, 'pointerdown', 100, 50);
    pointer(img, 'pointermove', 200, 100);
    pointer(img, 'pointerup', 300, 150);
    pointer(img, 'pointerdown', 420, 230, 2); // 右クリックは渡さない
    pointer(img, 'pointerup', 420, 230, 2);
    const area = screen.getByRole('application');
    fireEvent.keyDown(area, { key: 'a' });
    fireEvent.keyDown(area, { key: 'Enter' });
    fireEvent.keyDown(area, { key: 'v', ctrlKey: true });
    fireEvent.keyDown(area, { key: 'Tab', shiftKey: true });
    fireEvent.keyDown(area, { key: 'F5' });
    await waitFor(() => expect(inputs()).toHaveLength(4));
    expect(inputs()).toEqual([
      { type: 'click', x: 640, y: 360, frame_seq: 7 },
      {
        type: 'drag',
        points: [
          [0, 0],
          [200, 100],
          [400, 200],
        ],
        frame_seq: 7,
      },
      { type: 'text', text: 'a' },
      { type: 'key', key: 'Enter' },
    ]);
  });

  it('返りを待つ間に続けて打った文字は、順のまま 1 つにまとめる。キーや押す操作では切る', async () => {
    const waits: (() => void)[] = [];
    const reply = m.fetcher.getMockImplementation()!;
    m.fetcher.mockImplementation((path: string) =>
      path === `${BASE}/a-1/input`
        ? new Promise<null>((resolve) => waits.push(() => resolve(null)))
        : reply(path),
    );
    render(notice());
    open();
    const img = await shownFrame();
    const area = screen.getByRole('application');
    const type = (text: string) => [...text].forEach((key) => fireEvent.keyDown(area, { key }));
    type('abc');
    fireEvent.keyDown(area, { key: 'Backspace' });
    type('de');
    pointer(img, 'pointerdown', 420, 230);
    pointer(img, 'pointerup', 420, 230);
    type('x'.repeat(101));
    // 返りが来るまで、次は渡さない。
    expect(inputs()).toEqual([{ type: 'text', text: 'a' }]);
    for (let i = 0; i < 7; i += 1) {
      await waitFor(() => expect(waits).toHaveLength(i + 1));
      await act(async () => waits[i]!());
    }
    expect(inputs()).toEqual([
      { type: 'text', text: 'a' },
      { type: 'text', text: 'bc' },
      { type: 'key', key: 'Backspace' },
      { type: 'text', text: 'de' },
      { type: 'click', x: 640, y: 360, frame_seq: 7 },
      { type: 'text', text: 'x'.repeat(100) },
      { type: 'text', text: 'x' },
    ]);
    // 全部渡した後の 1 字も、すぐ渡す。
    type('z');
    expect(inputs().at(-1)).toEqual({ type: 'text', text: 'z' });
  });

  it('写しの番号が無い RPA では付けない。画面が変わって断られたら、取り直して押し直してもらう', async () => {
    server.seq = null;
    server.input = new ApiError('API 409', 409, { detail: 'x' });
    render(notice());
    open();
    const img = await shownFrame();
    const before = frameFetch.mock.calls.length;
    pointer(img, 'pointerdown', 420, 230);
    pointer(img, 'pointerup', 420, 230);
    expect(
      await screen.findByText('画面が変わりました。もう一度押してください'),
    ).toBeInTheDocument();
    expect(inputs()).toEqual([{ type: 'click', x: 640, y: 360 }]);
    expect(frameFetch.mock.calls.length).toBeGreaterThan(before);
    // その操作で通っていたら、押し直しの知らせは消す。
    server.state = 'starting';
    await screen.findByText(/通りました。つないでいます/, {}, { timeout: 3000 });
    expect(screen.queryByText(/もう一度押してください/)).toBeNull();
  });

  it('通った後の続きの間は、始めの準備と違う文を出す', async () => {
    server.state = 'starting';
    render(notice());
    expect(screen.getByText(/続けて 3 回通らないと、30 分ほど/)).toBeInTheDocument();
    open();
    await screen.findByText(/カイポケの画面を開いています/);
    server.state = 'waiting_human';
    await screen.findByTestId('kaipoke-assist-frame', {}, { timeout: 3000 });
    server.state = 'starting';
    expect(
      await screen.findByText(/通りました。つないでいます/, {}, { timeout: 3000 }),
    ).toBeInTheDocument();
    expect(screen.queryByTestId('kaipoke-assist-frame')).toBeNull();
  });

  it('通ったら閉じて知らせる。やめるは送らない', async () => {
    server.state = 'passed';
    render(notice());
    open();
    await waitFor(() =>
      expect(m.success).toHaveBeenCalledWith('つながりました。取り込みと送信を使えます'),
    );
    await waitFor(() => expect(screen.queryByRole('dialog')).toBeNull());
    expect(calls('/a-1/cancel')).toHaveLength(0);
    expect(m.success).toHaveBeenCalledTimes(1);
  });

  it.each([
    ['failed', '答えが違いました', '答えが違いました', '新しい確認画面が出ます'],
    ['failed', null, '確認が通りませんでした', '続けて 3 回通らないと'],
    ['expired', null, '時間切れになりました', 'もう一度つなぐ'],
  ])('%s のときは、理由と次にすることを出す', async (state, reason, title, next) => {
    Object.assign(server, { state, reason });
    render(notice());
    open();
    const problem = await screen.findByTestId('kaipoke-assist-problem');
    expect(problem).toHaveTextContent(title);
    expect(problem).toHaveTextContent(next);
    server.state = 'waiting_human';
    fireEvent.click(screen.getByTestId('kaipoke-assist-retry'));
    await screen.findByTestId('kaipoke-assist-frame');
    expect(calls('/start')).toHaveLength(2);
  });

  it.each([
    [409, 'ほかの人が確認を通しています', '終わるまで待ってから', true],
    [429, '続けて通らなかったため休んでいます', '時間をおいてから', false],
    [404, '今は使えません', '少し待ってから', false],
  ])(
    '始められないとき (%i) は、サーバーの理由と次にすることを出す',
    async (code, text, next, retry) => {
      server.start = new ApiError('API', code, { detail: text });
      render(notice());
      open();
      const problem = await screen.findByTestId('kaipoke-assist-problem');
      expect(problem).toHaveTextContent(text);
      expect(problem).toHaveTextContent(next);
      expect(Boolean(screen.queryByTestId('kaipoke-assist-retry'))).toBe(retry);
    },
  );

  it('［やめる］・画面が消えるときは、やめるを 1 回送り、写しを捨てる', async () => {
    const { unmount } = render(notice());
    open();
    await screen.findByTestId('kaipoke-assist-frame');
    fireEvent.click(screen.getByRole('button', { name: 'やめる' }));
    await waitFor(() => expect(calls('/a-1/cancel')).toHaveLength(1));
    expect(URL.revokeObjectURL).toHaveBeenCalledWith('blob:frame');
    expect(m.success).not.toHaveBeenCalled();
    open();
    await screen.findByTestId('kaipoke-assist-frame');
    unmount();
    expect(calls('/a-1/cancel')).toHaveLength(2);
  });

  it('始める返事の前に閉じても、返事が来たらやめるを送る', async () => {
    let answer: (v: unknown) => void = () => {};
    m.fetcher.mockImplementationOnce(() => new Promise((resolve) => (answer = resolve)));
    render(notice());
    open();
    fireEvent.click(screen.getByRole('button', { name: 'やめる' }));
    await act(async () => answer({ assistId: 'a-1', state: 'starting' }));
    expect(calls('/a-1/cancel')).toHaveLength(1);
  });

  it('閉じるのと同時に通っていたら、つながったと知らせる', async () => {
    server.onCancel = 'passed';
    render(notice());
    open();
    await screen.findByTestId('kaipoke-assist-frame');
    fireEvent.click(screen.getByRole('button', { name: 'やめる' }));
    await waitFor(() => expect(m.success).toHaveBeenCalledTimes(1));
  });

  it('停止の状態が一時読めなくなっても、窓は閉じない', async () => {
    const { rerender } = render(notice());
    open();
    await screen.findByTestId('kaipoke-assist-frame');
    rerender(notice({ blocked: false, enabled: false }));
    expect(screen.getByTestId('kaipoke-assist-frame')).toBeInTheDocument();
    expect(calls('/a-1/cancel')).toHaveLength(0);
  });
});
