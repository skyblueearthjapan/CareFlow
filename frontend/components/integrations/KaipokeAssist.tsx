'use client';

/**
 * ［確認を通してつなぐ］と、その窓 (設計 kaipoke-human-check-design-2026-12-26 案 B)。
 *
 * 管理者が、カイポケの確認画面の写しの上で自分で操作する。らく助は、した操作を写しの画素に
 * 合わせてそのまま渡すだけで、自分では押さない・解かない。写しは保存しない。
 */
import {
  useCallback,
  useEffect,
  useRef,
  useState,
  type KeyboardEvent,
  type PointerEvent,
} from 'react';
import { useQuery, useQueryClient } from '@tanstack/react-query';
import { useSession } from 'next-auth/react';
import { toast } from 'sonner';

import { Button } from '@/components/ui/button';
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from '@/components/ui/dialog';
import { ApiError } from '@/lib/api-client';
import { apiErrorMessage } from '@/lib/api/errorMessage';
import {
  cancelAssist,
  readAssist,
  readAssistFrame,
  sendAssistInput,
  startAssist,
  type AssistAuth,
  type AssistInput,
  type AssistRead,
  type FramePoint,
} from '@/lib/queries/kaipokeAssist';

const FRAME_MS = 1_000;
/** これより動かなければ「押した」、動いたら「なぞった」(画面の px)。 */
const DRAG_PX = 4;
/** なぞった点の上限 (サーバーも 200 まで)。 */
const MAX_POINTS = 200;
/** 1 回に渡す文字の上限 (サーバーも 100 まで)。 */
const MAX_TEXT = 100;
const KEYS = new Set([
  'Enter',
  'Tab',
  'Backspace',
  'Delete',
  'ArrowLeft',
  'ArrowRight',
  'ArrowUp',
  'ArrowDown',
]);

/** 画面の位置 → 写しの画素。写しを縮めて・広げて出していても、同じ場所を指す。 */
export function toFramePoint(
  clientX: number,
  clientY: number,
  rect: { left: number; top: number; width: number; height: number },
  frame: { width: number; height: number },
): FramePoint {
  const scale = (pos: number, shown: number, real: number) =>
    shown > 0 ? Math.min(real - 1, Math.max(0, Math.floor((pos * real) / shown))) : 0;
  return [
    scale(clientX - rect.left, rect.width, frame.width),
    scale(clientY - rect.top, rect.height, frame.height),
  ];
}

/** 点が多すぎるときは、始めと終わりを残して間引く。 */
export function thinPoints(points: FramePoint[], max = MAX_POINTS): FramePoint[] {
  if (points.length <= max) return points;
  const step = (points.length - 1) / (max - 1);
  return Array.from({ length: max }, (_, i) => points[Math.round(i * step)] as FramePoint);
}

interface Problem {
  title: string;
  next: string;
  retry: boolean;
}

/** 始める前の知らせと、通らなかったときに出す。 */
export const LIMIT_HINT =
  '続けて 3 回通らないと、30 分ほど始められなくなります（途中でやめたとき・時間切れも数えます）。';
const CSV_HINT = '急ぐ予定は、カイポケで保存した CSV から取り込めます。';

function endProblem(got: AssistRead): Problem {
  if (got.state === 'expired') {
    return {
      title: '時間切れになりました',
      next: `もう一度つなぐと、新しい確認画面が出ます。${LIMIT_HINT}`,
      retry: true,
    };
  }
  if (got.state === 'cancelled') {
    return {
      title: '確認をやめました',
      next: 'つなぐときは、もう一度始めてください。',
      retry: true,
    };
  }
  return {
    title: got.reason || '確認が通りませんでした',
    next: `もう一度つなぐと、新しい確認画面が出ます。${LIMIT_HINT}${CSV_HINT}`,
    retry: true,
  };
}

function errorProblem(e: unknown, title: string): Problem {
  const status = e instanceof ApiError ? e.status : 0;
  const message = e instanceof ApiError ? apiErrorMessage(e, title) : title;
  if (status === 409) {
    return {
      title: message,
      next: '終わるまで待ってから、もう一度つないでください。確認は長くても 5 分で終わります。',
      retry: true,
    };
  }
  if (status === 429) {
    return {
      title: message,
      next: `時間をおいてから、もう一度つないでください。${CSV_HINT}`,
      retry: false,
    };
  }
  return {
    title: message,
    next: '少し待ってから、もう一度つないでください。',
    retry: status !== 404,
  };
}

export function KaipokeAssistButton({
  onOpenChange,
}: {
  /** 窓が開いている間は、停止の状態が読めなくなっても、この部品を残してもらう。 */
  onOpenChange: (open: boolean) => void;
}) {
  const { data: session } = useSession();
  const qc = useQueryClient();
  const auth: AssistAuth = {
    accessToken: session?.accessToken ?? null,
    refreshToken: session?.refreshToken ?? null,
  };
  const authRef = useRef(auth);
  authRef.current = auth;

  const [open, setOpen] = useState(false);
  const [assistId, setAssistId] = useState<string | null>(null);
  const [problem, setProblem] = useState<Problem | null>(null);
  /** いま続いている確認。窓を閉じたとき・ページを離れるときに「やめる」を送る相手。 */
  const activeId = useRef<string | null>(null);
  /** 始める返事を待つ間に窓を閉じたか、始め直したかを見分ける番号。 */
  const attempt = useRef(0);

  useEffect(() => onOpenChange(open), [open, onOpenChange]);

  const refreshLive = useCallback(
    () => void qc.invalidateQueries({ queryKey: ['integrations', 'live'] }),
    [qc],
  );
  const succeed = useCallback(() => {
    toast.success('つながりました。取り込みと送信を使えます');
    refreshLive();
  }, [refreshLive]);

  const sendCancel = useCallback(
    (id: string) => {
      cancelAssist(id, authRef.current)
        // 閉じるのと同時に通っていたら、つながったことを伝える。
        .then((got) => (got.state === 'passed' ? succeed() : refreshLive()))
        .catch(() => refreshLive());
    },
    [refreshLive, succeed],
  );

  const leave = useCallback(() => {
    attempt.current += 1;
    const id = activeId.current;
    activeId.current = null;
    if (id) sendCancel(id);
  }, [sendCancel]);

  // 画面の部品が消えるとき・ページを離れるときも、やめるを送る。
  useEffect(() => {
    window.addEventListener('pagehide', leave);
    return () => {
      window.removeEventListener('pagehide', leave);
      leave();
    };
  }, [leave]);

  const begin = async () => {
    const mine = ++attempt.current;
    setOpen(true);
    setProblem(null);
    setAssistId(null);
    try {
      const got = await startAssist(authRef.current);
      if (attempt.current !== mine) {
        sendCancel(got.assistId);
        return;
      }
      activeId.current = got.assistId;
      setAssistId(got.assistId);
    } catch (e) {
      if (attempt.current === mine) setProblem(errorProblem(e, '確認を始められませんでした'));
    }
  };

  const close = () => {
    leave();
    setOpen(false);
    setAssistId(null);
    setProblem(null);
  };

  const onEnd = useCallback(
    (got: AssistRead | { error: unknown }) => {
      activeId.current = null;
      setAssistId(null);
      if ('error' in got) {
        setProblem(errorProblem(got.error, '確認を続けられませんでした'));
      } else if (got.state === 'passed') {
        setOpen(false);
        succeed();
      } else {
        setProblem(endProblem(got));
      }
    },
    [succeed],
  );

  return (
    <>
      <Button
        type="button"
        size="sm"
        onClick={() => void begin()}
        data-testid="kaipoke-assist-open"
      >
        確認を通してつなぐ
      </Button>
      <Dialog open={open} onOpenChange={(next) => !next && close()}>
        <DialogContent className="max-w-4xl" onInteractOutside={(e) => e.preventDefault()}>
          <DialogHeader>
            <DialogTitle>確認を通してつなぐ</DialogTitle>
            <DialogDescription className="font-medium text-text-primary">
              この確認は、必ずご自身で操作してください。
            </DialogDescription>
          </DialogHeader>
          {problem ? (
            <div role="alert" className="space-y-1 text-sm" data-testid="kaipoke-assist-problem">
              <p className="font-medium text-warning-strong">{problem.title}</p>
              <p>{problem.next}</p>
            </div>
          ) : (
            <>
              <ol className="list-decimal space-y-0.5 pl-5 text-sm text-text-secondary">
                <li>下に、カイポケの確認画面の写しが出ます。</li>
                <li>
                  写しの上で、案内のとおりに押す・なぞる・文字を打つ操作をします。文字は、先に写しの中の欄を押してから打ちます。
                </li>
                <li>確認が通ると、この窓は自動で閉じます。</li>
              </ol>
              {assistId ? (
                <AssistScreen key={assistId} id={assistId} auth={auth} onEnd={onEnd} />
              ) : (
                <Preparing />
              )}
            </>
          )}
          {/* 低い画面・文が折り返すスマホでも、［やめる］はいつも見える所に置く。 */}
          <DialogFooter className="sticky -bottom-6 -mx-6 -mb-6 bg-bg-base px-6 pb-6 pt-2">
            {problem?.retry && (
              <Button onClick={() => void begin()} data-testid="kaipoke-assist-retry">
                もう一度つなぐ
              </Button>
            )}
            <Button variant="outline" onClick={close}>
              {problem ? '閉じる' : 'やめる'}
            </Button>
          </DialogFooter>
        </DialogContent>
      </Dialog>
    </>
  );
}

function Preparing({ connecting = false }: { connecting?: boolean }) {
  return (
    <p role="status" className="py-8 text-center text-sm text-text-muted">
      {connecting
        ? '通りました。つないでいます。少しお待ちください…'
        : 'カイポケの画面を開いています。少しお待ちください…'}
    </p>
  );
}

function AssistScreen({
  id,
  auth,
  onEnd,
}: {
  id: string;
  auth: AssistAuth;
  onEnd: (got: AssistRead | { error: unknown }) => void;
}) {
  const authRef = useRef(auth);
  authRef.current = auth;

  const status = useQuery<AssistRead>({
    queryKey: ['integrations', 'assist', id],
    queryFn: () => readAssist(id, authRef.current),
    refetchInterval: FRAME_MS,
    retry: false,
    gcTime: 0,
  });
  const got = status.data;
  const waiting = got?.state === 'waiting_human';
  // 確認画面を一度出した後の starting は、通った後の続き (始めの準備とは文を分ける)。
  const waited = useRef(false);
  if (waiting) waited.current = true;

  useEffect(() => {
    if (got && got.state !== 'starting' && got.state !== 'waiting_human') onEnd(got);
  }, [got, onEnd]);
  // 続けられないと分かったとき (本人でない・もう無い) だけ終える。通信の失敗は次の回を待つ。
  const error = status.error;
  useEffect(() => {
    if (error instanceof ApiError && (error.status === 403 || error.status === 404)) {
      onEnd({ error });
    }
  }, [error, onEnd]);

  // ── 写し: 1 秒に 1 回。操作の直後はすぐ取り直す。保存せず、替えるたびに捨てる。
  const [frame, setFrame] = useState<string | null>(null);
  const frameUrl = useRef<string | null>(null);
  const asked = useRef(0);
  const shown = useRef(0);
  const loading = useRef(0);
  const frameSeq = useRef<number | undefined>(undefined);

  const showFrame = useCallback((url: string | null) => {
    if (frameUrl.current) URL.revokeObjectURL(frameUrl.current);
    frameUrl.current = url;
    setFrame(url);
  }, []);

  /** 出している写しを捨て、待っている返事も使わない。 */
  const dropFrame = useCallback(() => {
    shown.current = asked.current;
    showFrame(null);
  }, [showFrame]);

  const loadFrame = useCallback(async () => {
    const mine = ++asked.current;
    loading.current += 1;
    const next = await readAssistFrame(id, authRef.current);
    loading.current -= 1;
    // 後から頼んだ写しが先に出ていたら、古い写しで上書きしない。
    if (!next || mine <= shown.current) return;
    shown.current = mine;
    frameSeq.current = next.seq;
    showFrame(URL.createObjectURL(next.blob));
  }, [id, showFrame]);

  useEffect(() => {
    if (!waiting) return;
    void loadFrame();
    const timer = window.setInterval(() => {
      if (loading.current === 0) void loadFrame();
    }, FRAME_MS);
    return () => {
      window.clearInterval(timer);
      dropFrame();
    };
  }, [waiting, loadFrame, dropFrame]);

  // ── 操作: した順に 1 つずつ渡す。返りを待つ間に続けて打った文字は、1 つにまとめる。
  const [notSent, setNotSent] = useState<'changed' | 'failed' | null>(null);
  const pending = useRef<AssistInput[]>([]);
  const sending = useRef(false);
  const send = async (input: AssistInput) => {
    const last = pending.current.at(-1);
    if (
      input.type === 'text' &&
      last?.type === 'text' &&
      last.text.length + input.text.length <= MAX_TEXT
    ) {
      last.text += input.text;
    } else {
      pending.current.push(input);
    }
    if (sending.current) return;
    sending.current = true;
    for (let next = pending.current.shift(); next; next = pending.current.shift()) {
      try {
        await sendAssistInput(id, next, authRef.current);
        setNotSent(null);
      } catch (e) {
        setNotSent(e instanceof ApiError && e.status === 409 ? 'changed' : 'failed');
      }
      void loadFrame();
    }
    sending.current = false;
  };

  const imgRef = useRef<HTMLImageElement>(null);
  const trail = useRef<{
    x: number;
    y: number;
    moved: boolean;
    points: FramePoint[];
    /** 押したときに見えていた写しの番号 (無ければ付けない)。 */
    seen: { frame_seq?: number };
  } | null>(null);
  const pointOf = (e: PointerEvent): FramePoint | null => {
    const img = imgRef.current;
    if (!img) return null;
    const width = img.naturalWidth || got?.width || 0;
    const height = img.naturalHeight || got?.height || 0;
    if (!width || !height) return null;
    return toFramePoint(e.clientX, e.clientY, img.getBoundingClientRect(), { width, height });
  };

  const onPointerDown = (e: PointerEvent<HTMLImageElement>) => {
    const p = pointOf(e);
    if (e.button !== 0 || !p) return;
    e.currentTarget.setPointerCapture?.(e.pointerId);
    const seen = frameSeq.current === undefined ? {} : { frame_seq: frameSeq.current };
    trail.current = { x: e.clientX, y: e.clientY, moved: false, points: [p], seen };
  };
  const onPointerMove = (e: PointerEvent<HTMLImageElement>) => {
    const t = trail.current;
    const p = t && pointOf(e);
    if (!t || !p) return;
    if (Math.hypot(e.clientX - t.x, e.clientY - t.y) >= DRAG_PX) t.moved = true;
    t.points.push(p);
  };
  const onPointerUp = (e: PointerEvent<HTMLImageElement>) => {
    const t = trail.current;
    trail.current = null;
    if (!t) return;
    const [x, y] = t.points[0] as FramePoint;
    if (!t.moved) {
      void send({ type: 'click', x, y, ...t.seen });
      return;
    }
    const last = pointOf(e);
    void send({
      type: 'drag',
      points: thinPoints(last ? [...t.points, last] : t.points),
      ...t.seen,
    });
  };

  const onKeyDown = (e: KeyboardEvent) => {
    // 変換中の文字・ショートカット・Shift+Tab (写しの外へ出る) は渡さない。
    if (e.nativeEvent.isComposing || e.ctrlKey || e.metaKey || e.altKey) return;
    if (e.key === 'Tab' && e.shiftKey) return;
    // 打つたびに写しが変わるので、続けて打てるように番号は付けない。
    if (e.key.length === 1) void send({ type: 'text', text: e.key });
    else if (KEYS.has(e.key)) void send({ type: 'key', key: e.key });
    else return;
    e.preventDefault();
  };

  // 操作の知らせは、確認画面が出ている間だけ (通った後に「もう一度押して」と出さない)。
  const trouble =
    waiting && notSent === 'changed'
      ? '画面が変わりました。もう一度押してください'
      : waiting && notSent === 'failed'
        ? '今の操作を渡せませんでした。写しを見て、もう一度操作してください。'
        : status.isError
          ? 'やり取りが途切れています。続くときは［やめる］を押して、始めからお試しください。'
          : null;
  const note = trouble && (
    <p role="status" className="text-sm text-warning-strong">
      {trouble}
    </p>
  );

  if (!waiting || !frame) {
    return (
      <div>
        <Preparing connecting={!waiting && waited.current} />
        {note}
      </div>
    );
  }
  const left = got?.remainingSec;
  return (
    <div className="space-y-2">
      <p className="text-sm" data-testid="kaipoke-assist-remaining">
        {left == null
          ? '確認画面が出ています'
          : `残り ${Math.floor(left / 60)}:${String(left % 60).padStart(2, '0')}`}
      </p>
      <div
        role="application"
        aria-label="カイポケの確認画面の写し。ここで押す・なぞる・文字を打つ操作をします"
        tabIndex={0}
        onKeyDown={onKeyDown}
        className="mx-auto w-fit max-w-full outline outline-1 outline-border-default focus:outline-2 focus:outline-brand-primary"
      >
        {/* eslint-disable-next-line @next/next/no-img-element -- 保存しない写し (blob) */}
        <img
          ref={imgRef}
          src={frame}
          alt="カイポケの確認画面の写し"
          draggable={false}
          className="block h-auto max-h-[max(10rem,calc(90dvh-19rem))] w-auto max-w-full touch-none select-none"
          onPointerDown={onPointerDown}
          onPointerMove={onPointerMove}
          onPointerUp={onPointerUp}
          onPointerCancel={() => {
            trail.current = null;
          }}
          data-testid="kaipoke-assist-frame"
        />
      </div>
      {note}
    </div>
  );
}
